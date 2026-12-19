"""Paired cross-layout evidence. Same handle alone is never proof of lineage or semantic equality."""

from collections import Counter
from eng import require
from t30_local.model import fingerprint
from t30_recovery import compare as recovery
from t30_recovery.store import focus_key
from .store import counts, order, paged, page

VIEWS = (
    "summary",
    "changes",
    "auxiliary",
    "unsupported",
    "all",
    "layer_issues",
    "ordinary",
    "other_records",
)
PARTS = ("kind", "fields", "geometry", "ports", "interface_hints", "other_references", "auxiliary")


def changes(x, y):
    def value(d, k):
        return dict(present=k in d, value=d.get(k))

    return {
        k: {"source": value(x, k), "candidate": value(y, k)}
        for k in PARTS
        if (k in x) != (k in y) or x.get(k) != y.get(k)
    }


def identity(s, h):
    if h not in s.frame.native:
        return None
    w = s.w
    owner, cls, layer, hidden = w.headers[h]
    return dict(
        owner=owner,
        dxf_class=cls,
        layer=layer,
        hidden=hidden,
        scope=s.frame.location(h),
        record_sha256=s.frame.hashes[h],
        status="decoded" if h in s.rows else "rejected" if h in s.rejected else "unsupported",
    )


def one(a, b, h):
    left = identity(a, h)
    r = identity(b, h)
    out = dict(
        handle=h,
        source=left,
        candidate=r,
        comparable=False,
        change_keys=[],
        raw_same=bool(left and r and left["record_sha256"] == r["record_sha256"]),
    )
    if not left or not r:
        return out | dict(status="added" if r else "removed")
    identity_keys = ("owner", "scope", "dxf_class")
    if any(left[k] != r[k] for k in identity_keys):
        return out | dict(status="identity_changed")
    if h not in a.rows or h not in b.rows:
        return out | dict(status="unverified")
    delta = changes(a.rows[h], b.rows[h])
    delta.update(
        {k: dict(source=left[k], candidate=r[k]) for k in ["layer", "hidden"] if left[k] != r[k]}
    )
    ra = a.book["heads"].get(h)
    rb = b.book["heads"].get(h)
    if ra != rb:
        delta["reactor_header"] = dict(source=ra, candidate=rb)
    return out | dict(
        status="observed_difference" if delta else "matched_projection",
        comparable=True,
        change_keys=sorted(delta),
        delta=delta,
    )


def proof(a, b, handle):
    x = a.frame
    y = b.frame
    h = handle
    src = x.describe(h) if h in x.rows else None
    dest = y.describe(h) if h in y.rows else None
    mask = recovery.layer_proof(x, y, h)
    rx = x.rows.get(h)
    ry = y.rows.get(h)
    verified = bool(
        x.issues.get(h) == "null_reference"
        and h not in y.issues
        and rx
        and ry
        and rx[2] == "0"
        and ry[2] == ry[3]
        and ry[2] in y.layers
        and mask == "same_payload_except_pointer"
    )
    return dict(
        handle=h,
        source=src,
        candidate=dest,
        masked_payload=mask,
        old_issue=x.issues.get(h),
        new_issue=y.issues.get(h),
        verified_pointer_only=verified,
        destination=dest["resolved_layer"] if dest else None,
        destination_is_new_layer=bool(dest and ry[2] in y.layers and ry[2] not in x.layers),
        named_zero=bool(dest and dest["resolved_layer"] == "0"),
    )


def water_items(a, b, h):
    left = a.rows[h]
    right = b.rows[h]
    if left["kind"] != right["kind"] or left["kind"] != "pipe":
        return []
    p = left.get("auxiliary", [])
    q = right.get("auxiliary", [])
    items = []
    for j in order(set(p) | set(q)):
        if p.count(j) == q.count(j):
            continue

        def reverse(s):
            v = s.rows.get(j)
            valid = (
                v is not None
                and v["kind"] in ("air_equipment", "fcu")
                and s.w.headers[h][0] == s.w.headers[j][0]
            )
            return (
                None
                if not valid
                else dict(
                    role=v["fields"].get("S4"),
                    tag=v["fields"].get("S5"),
                    device_auxiliary=h in v.get("auxiliary", []),
                    slots=[k for k, vv in v["ports"].items() if vv == h],
                )
            )

        x, y = reverse(a), reverse(b)
        items.append(
            dict(
                pipe=h,
                device=j,
                system=right["fields"].get("SYSTYPE"),
                dn_label=right["fields"].get("DN_LABEL"),
                source_count=p.count(j),
                candidate_count=q.count(j),
                source_device=x,
                candidate_device=y,
                peer_same_scope=bool(x and y and a.w.headers[j][:2] == b.w.headers[j][:2]),
                pipe_slots_match=left["ports"] == right["ports"],
                connected=None,
            )
        )
    return items


def compare(a, b, view, focus, offset, limit):
    page(offset, limit)
    require(view in VIEWS and (view != "summary" or not offset), "非法视图或偏移")
    f = focus_key(focus)
    require(
        not f
        or (
            view
            in (
                "all",
                "changes",
                "auxiliary",
                "unsupported",
                "ordinary",
                "layer_issues",
                "other_records",
            )
            and not offset
        ),
        "指定句柄需明确非摘要视图，不能同时分页",
    )
    require(
        a.key != b.key and a.profile == "map32" and b.profile == "resaved",
        "仅比较已确认同源的标记 32 基线与另存后新记录族",
    )
    x = a.frame
    y = b.frame
    common = recovery.same_scope(x, y)
    require(
        x.key == a.key and y.key == b.key and x.units == y.units and x.model == y.model, "输入不能配准"
    )
    native = x.native | y.native
    overlap = sum(a.w.headers[k][:2] == b.w.headers[k][:2] for k in x.native & y.native)
    require(
        overlap and overlap >= 0.80 * max(len(x.native), len(y.native)), "同类同归属的天正对象交集不足"
    )
    modes = Counter()
    fields = Counter()
    water = []
    comparables = 0
    compared = Counter()
    matched = Counter()
    items = []
    unknown = []
    changed = []
    invalid = []
    for h in order(native):
        it = one(a, b, h)
        modes[it["status"]] += 1
        fields.update(it["change_keys"])
        items.append(it)
        if it["comparable"]:
            comparables += 1
            for part in PARTS[1:]:
                first, second = a.rows[h].get(part), b.rows[h].get(part)
                if first or second:
                    compared[part] += 1
                    if part not in it["change_keys"]:
                        matched[part] += 1
            if "auxiliary" in it["change_keys"]:
                water.extend(water_items(a, b, h))
        else:
            unknown.append(it)
        if it["status"] not in ("matched_projection", "unverified"):
            changed.append(it)
    for h in order(x.issues.keys() | y.issues.keys()):
        invalid.append(proof(a, b, h))
    left_ids = x.hashes.keys()
    r = y.hashes.keys()
    added = r - left_ids
    removed = left_ids - r
    written = {h for h in left_ids & r if x.hashes[h] != y.hashes[h]}
    all_changes = written | added | removed
    entities = x.rows.keys() | y.rows.keys()
    other = all_changes - entities
    ordinary = (all_changes & entities) - native - x.issues.keys() - y.issues.keys()

    def note(h):
        return dict(
            handle=h,
            record="added" if h in added else "removed" if h in removed else "changed",
            source_sha256=x.hashes.get(h),
            candidate_sha256=y.hashes.get(h),
            source=x.describe(h) if h in x.rows else None,
            candidate=y.describe(h) if h in y.rows else None,
        )

    verified = [q for q in invalid if q["verified_pointer_only"]]
    removedaux = [v for v in water if v["source_count"] > v["candidate_count"]]
    reverse = [
        q for q in removedaux if q["peer_same_scope"] and q["candidate_device"]["device_auxiliary"]
    ]
    summary = dict(
        source=a.meta(),
        candidate=b.meta(),
        same_lineage_supplied=True,
        same_model_class=common,
        same_native_class_owner=overlap,
        paired_count=comparables,
        states=dict(sorted(modes.items())),
        changed_components=dict(sorted(fields.items())),
        same_fields=comparables - fields["fields"],
        same_port_maps=comparables - fields["ports"],
        same_nonempty_ports=matched["ports"],
        same_geometry=comparables - fields["geometry"],
        nonempty_record_pairs=dict(compared),
        nonempty_pairs_matched=dict(matched),
        same_interface_hints=matched["interface_hints"],
        native_raw_changes=len(native & all_changes),
        raw=dict(
            added=len(added),
            removed=len(removed),
            changed=len(written),
            unchanged=len(left_ids & r) - len(written),
            other_changes=len(other),
            ordinary_outside_layer_issues=len(ordinary),
        ),
        layer_issues=dict(
            original=len(x.issues),
            candidate=len(y.issues),
            newly_flagged=len(y.issues.keys() - x.issues.keys()),
            resolved_pointer_payload=len(verified),
            destinations=counts(q["destination"] for q in verified),
            new_layer_count=len(y.layers.keys() - x.layers.keys()),
        ),
        water_auxiliary=dict(
            pipe_count=len({q["pipe"] for q in water}),
            edge_changes=len(water),
            fewer_on_pipe=len(removedaux),
            device_auxiliary_retained=sum(bool(v["source_device"]["device_auxiliary"]) for v in reverse),
            device_slot_present=sum(bool(v["candidate_device"]["slots"]) for v in reverse),
            distinct_equipment=len({q["device"] for q in water if q["peer_same_scope"]}),
        ),
        same_insert_records=a.w.ins == b.w.ins,
        same_block_index=x.blocks == y.blocks and x.incoming == y.incoming,
        same_top_reactor_headers=a.book["heads"] == b.book["heads"],
        same_tch_headers={h: a.w.headers[h] for h in x.native} == {h: b.w.headers[h] for h in y.native},
        same_entity_handles=x.rows.keys() == y.rows.keys(),
        verified_equivalence=False,
        host_verified=False,
    )
    review = fingerprint(summary)
    if view in ("ordinary", "other_records"):
        keys = order(ordinary if view == "ordinary" else other)
        keys = [h for h in keys if not f or f == h]
        block = paged(keys, offset, limit)
        block["items"] = [note(h) for h in block["items"]]
        digest = fingerprint(keys)
    else:
        data = dict(
            summary=[],
            changes=changed,
            auxiliary=water,
            unsupported=unknown,
            all=items,
            layer_issues=invalid,
        )[view]
        if f:
            data = [q for q in data if f in (q.get("handle"), q.get("pipe"), q.get("device"))]
        block = paged(data, offset, limit)
        digest = fingerprint([(q.get("handle"), q.get("pipe"), q.get("device")) for q in data])
    require(not f or block["matched"], "当前视图内没有这个句柄")
    return dict(
        summary=summary,
        review_sha256=review,
        view=view,
        focus=f,
        ordered_set_sha256=digest,
        **block,
        limits="按同族标识、句柄、类和归属配准；不比对未解码的内部语义。精确相同仅限所列字段投影，水管辅助引用变化不代表通断。未作宿主实测。",
    )
