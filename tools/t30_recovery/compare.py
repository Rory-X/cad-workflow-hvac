"""Layer references, whole mapped records, and decoded TCH comparisons. No authority to repair."""

from eng import require
from t30_placements import store as placement
from t30_local.model import fingerprint
from . import store, VERSION

VIEWS = ("changes", "original_issues", "new_issues", "native", "other_records", "outside")
EVIDENCE = "仅比较同源磁盘版；图层/块/实体模板及句柄表内记录分别计。图层指针以外相符限简单块内填充的对象载荷；未证明整库、视觉、外参、端口或宿主可用。不是写入、清理或修复许可。"


def same_scope(a, b):
    require(a.units == b.units and a.model == b.model, "单位或模型标识不同，禁止自动对齐")
    require(
        a.key == b.key or (a.family and a.family == b.family),
        "文件家族指纹不一致或缺失，不按相同句柄推断同一对象",
    )
    ax = {h for h, r in a.rows.items() if r[1] == a.model and r[4]}
    bx = {h for h, r in b.rows.items() if r[1] == b.model and r[4]}
    overlap = sum(a.rows[h][:2] == b.rows[h][:2] for h in ax & bx)
    require(
        a.key == b.key or (overlap > 0 and overlap >= 0.8 * max(len(ax), len(bx))),
        "模型同句柄同类覆盖不足 80%，需另行配准",
    )
    return overlap


def read_native(source, f):
    if not f.native:
        return {}
    w = placement.load(source, f.key)
    ids = {h for h, r in w.headers.items() if r[1].startswith("TCH_")}
    require(
        ids == f.native
        and w.model == f.model
        and w.units == f.units
        and w.top == f.top
        and w.total == f.summary["owned_entities"],
        "两种读法的天正范围或对象数量不一致",
    )
    data = {}
    for h in sorted(ids):
        r = f.rows[h]
        owner, typ, ly, hidden = w.headers[h]
        require(
            r[4] and owner == r[1] and typ == r[0] and (h in f.issues or f.layers[r[2]][0] == ly),
            "对象身份或图层不一致",
        )
        fields = w.objects.get(h)
        data[h] = dict(
            status="decoded" if fields else "rejected" if h in w.rejected else "unsupported",
            stream=w.records.get(h),
            visible_flag=not hidden,
            layer=ly,
        )
        if fields:
            for attr in (
                "kind",
                "layout_tag",
                "fields",
                "geometry",
                "ports",
                "auxiliary",
                "other_references",
            ):
                if attr in fields:
                    data[h][attr] = fields[attr]
    placement.check(source, f.key)
    return data


def differences(old, new):
    if old == new:
        return []
    if old is None or new is None:
        return ["presence"]
    paths = []
    for attr in sorted(old.keys() | new.keys()):
        if attr not in old or attr not in new:
            paths.append(attr)
            continue
        a, b = old[attr], new[attr]
        if isinstance(a, dict) and isinstance(b, dict):
            paths.extend(
                f"{attr}.{k}"
                for k in sorted(a.keys() | b.keys(), key=str)
                if k not in a or k not in b or a[k] != b[k]
            )
        elif a != b:
            paths.append(attr)
    return paths


def reduced(row):
    if row is None:
        return None
    keys = (
        "R2",
        "R3",
        "R27",
        "R28",
        "S1",
        "S3",
        "S4",
        "S5",
        "DNDIAMETER",
        "DN_LABEL",
        "SYSTYPE",
        "EquParm_AirCap",
        "EquParm_Refri",
    )

    def limited(v):
        return v if type(v) in (int, float, bool) or v is None else str(v)[:120]

    return dict(
        status=row["status"],
        kind=row.get("kind"),
        fields={k: limited(v) for k, v in row.get("fields", {}).items() if k in keys},
        port_count=len(row.get("ports", {})),
    )


def layer_state(f, h):
    if h not in f.hashes:
        return "absent_record"
    if h not in f.rows:
        return "not_entity_template"
    return f.issues.get(h, "resolved")


def layer_proof(a, b, h):
    if not (h in a.rows and h in b.rows):
        return "no_pair"
    x, y = a.rows[h], b.rows[h]
    if x[:2] != y[:2] or x[4] != y[4]:
        return "identity_changed"
    if x[2] == y[2]:
        return "same_pointer"
    if (
        not (x[5] and y[5])
        or x[0] != "HATCH"
        or a.location(h) != "definition"
        or b.location(h) != "definition"
    ):
        return "unproved"
    if a.hashes[h] == b.hashes[h]:
        return "inconsistent_raw"
    if x[5] != y[5]:
        return "additional_payload_difference"
    return "same_payload_except_pointer"


def recovery_status(a, b, h):
    if h not in a.issues:
        return None
    if h not in b.rows:
        return "missing_from_candidate"
    x, y = a.rows[h], b.rows[h]
    if x[:2] != y[:2] or x[4] != y[4] or a.location(h) != b.location(h):
        return "identity_changed"
    if h in b.issues:
        return "still_invalid"
    if x[2] == y[2]:
        return "same_pointer_resolves_differently"
    if a.issues[h] != "null_reference" or x[0] != "HATCH":
        return "other_reassignment"
    if b.layers[y[2]][0] != "0":
        return "not_named_zero"
    if a.layers.get(y[2]) != b.layers[y[2]]:
        return "layer_table_changed"
    if a.blocks.get(x[1]) != b.blocks.get(x[1]) or a.incoming.get(x[1]) != b.incoming.get(x[1]):
        return "block_scope_changed"
    return (
        "null_to_named_zero_only"
        if layer_proof(a, b, h) == "same_payload_except_pointer"
        else "new_reference_only_unproved"
    )


def compare(a, b, old, new, view="changes", focus=None, offset=0, limit=12):
    store.paging(offset, limit)
    focus = store.focus_key(focus)
    require(view in VIEWS, "筛选类型错误")
    same = same_scope(a, b)
    require(set(old) == a.native and set(new) == b.native, "专业字段范围缺失")
    ak, bk = a.hashes.keys(), b.hashes.keys()
    added = bk - ak
    removed = ak - bk
    written = {h for h in ak & bk if a.hashes[h] != b.hashes[h]}
    all_changed = written | added | removed
    entities = a.rows.keys() | b.rows.keys()
    native = a.native | b.native
    all_model = {h for f in (a, b) for h, r in f.rows.items() if r[4] and r[1] == f.model}
    projected = {h for h in entities if a.rows.get(h) != b.rows.get(h)}
    status = {h: recovery_status(a, b, h) for h in a.issues}
    resolved = {h for h, v in status.items() if v == "null_to_named_zero_only"}
    new_bad = b.issues.keys() - a.issues.keys()
    touched = {h for h in native if old.get(h) != new.get(h)}
    drift = (all_changed & entities) | projected | touched
    other = all_changed - entities
    outside = drift - resolved
    require(not focus or (focus in ak | bk and offset == 0), "句柄不存在或与偏移冲突")
    tests = dict(
        same_bytes=a.key == b.key,
        source_has_issues=bool(a.issues),
        all_original_null_to_zero=bool(a.issues) and len(resolved) == len(a.issues),
        candidate_without_flagged_layer=not b.issues,
        entity_set_same=a.rows.keys() == b.rows.keys(),
        layer_table_same=a.layers == b.layers,
        block_index_same=a.blocks == b.blocks and a.incoming == b.incoming,
        model_handle_set_same=all(
            h in a.rows and h in b.rows and a.rows[h][1] == a.model and b.rows[h][1] == b.model
            for h in all_model
        ),
        native_record_set_same=a.native == b.native,
        all_native_record_bytes_match=not (all_changed & native),
        native_projections_same=not touched,
    )
    blockers = [k for k, v in tests.items() if (v if k == "same_bytes" else not v)]
    if outside:
        blockers.append("outside_entity_changes")
    if other:
        blockers.append("other_handle_changes")
    proof = dict(
        source=a.key,
        candidate=b.key,
        source_summary=a.summary,
        candidate_summary=b.summary,
        model_common_handle_class=same,
        checks=tests,
        flagged_reference_fates=store.group(status.values()),
        new_flagged=len(new_bad),
        raw_records=dict(
            changed=len(written),
            added=len(added),
            removed=len(removed),
            unchanged=len(ak & bk) - len(written),
            other_changes=len(other),
        ),
        entity_changes=len(drift),
        model_changes=len(drift & all_model),
        outside_entity_changes=len(outside),
        native=dict(
            raw_changes=len(native & all_changed),
            observed_changes=len(touched),
            before=store.group(z["status"] for z in old.values()),
            after=store.group(z["status"] for z in new.values()),
        ),
        blockers=blockers,
        mapped_records_only_layer_redirects=not blockers,
    )

    def entry(h):
        d = dict(
            handle=h,
            record="added"
            if h in added
            else "removed"
            if h in removed
            else "changed"
            if h in written
            else "unchanged",
            before=layer_state(a, h),
            after=layer_state(b, h),
            source=a.describe(h) if h in a.rows else None,
            candidate=b.describe(h) if h in b.rows else None,
            layer_evidence=layer_proof(a, b, h),
            issue_fate=status.get(h),
        )
        if h in native:
            paths = differences(old.get(h), new.get(h))
            d.update(
                changed_fields=paths[:40],
                more_fields=len(paths) > 40,
                old_fields=reduced(old.get(h)),
                new_fields=reduced(new.get(h)),
            )
        return d

    ids = (
        [focus]
        if focus
        else {
            "changes": all_changed | drift,
            "original_issues": a.issues,
            "new_issues": new_bad,
            "native": native & drift,
            "other_records": other,
            "outside": outside,
        }[view]
    )
    return dict(
        version=VERSION,
        summary=proof,
        review_sha256=fingerprint(proof),
        view="focus" if focus else view,
        **store.page(ids, offset, limit, entry),
        scope_note=EVIDENCE,
        can_write=False,
        can_repair=False,
        host_verified=False,
        live_read=False,
    )
