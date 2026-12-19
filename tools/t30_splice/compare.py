"""Compare a separately saved DWG against a recomputed topology alternative, never a user-submitted frame."""

from collections import Counter
from eng import require
from t30_engine import versions, identify
from t30_local import model
from t30_intent import audit, planner, scene
from t30_disk import evidence
from t30_project import records
from . import core


def raw_changes(a, b, removed, changed):
    x, y = a["signatures"], b["signatures"]
    drop = set(removed)
    allowed = set(changed)
    require(
        len(drop) == len(removed)
        and len(allowed) == len(changed)
        and not drop & allowed
        and drop | allowed <= x.keys(),
        "基准原始记录范围不符",
    )
    counts = Counter(x[h].split(":")[0] for h in drop)
    expected = [[owner, name, flag, n - counts[owner]] for owner, name, flag, n in a["blocks"]]
    require(
        {r[0] for r in expected if r[1].casefold() == "*model_space"} == set(counts)
        and all(r[-1] >= 0 for r in expected),
        "省去件不是同一模型空间实体",
    )
    # A change in byte layout is not permission for a change of owner or entity class.
    owner_type = sorted(h for h in allowed & y.keys() if x[h].split(":")[:2] != y[h].split(":")[:2])
    members = {k for k in x.keys() & y.keys() if x[k] != y[k]}
    groups = dict(
        unexpected_change=sorted(members - allowed),
        missing_change=sorted(allowed - members),
        added=sorted(y.keys() - x.keys()),
        unexpected_removal=sorted(x.keys() - y.keys() - drop),
        not_removed=sorted(drop & y.keys()),
        owner_or_class=owner_type,
    )
    keys = ("version", "units", "layers", "uncovered_top", *records.EXTERNAL)
    structure = (
        expected == b["blocks"]
        and all(a[k] == b[k] for k in keys)
        and all(a[k] - len(drop) == b[k] for k in ("top", "native", "total_scanned"))
    )
    return dict(
        structure_matches=structure,
        raw_change_set_matches=structure and not any(groups.values()),
        source=records.describe(a),
        candidate=records.describe(b),
        unchanged_records=len(x.keys() & y.keys()) - len(members),
        changed_count=len(members),
        removed_count=len(x.keys() - y.keys()),
        issues={k: dict(count=len(v), handles=v[:32]) for k, v in groups.items() if v},
        scope="模型、布局和块定义内已读实体。仅按应省去件扣所属块及实体数。不含全部字典或未解码附属数据；非字节等价证明。",
    )


def compare_trees(wanted, observed):
    _, ideal = identify.infer(wanted)
    try:
        got, trees, proof = evidence.projection_basis(observed)
    except (ValueError, KeyError):
        return dict(rebuilt=False, matches=False, reason="候选供风树未完整核成")
    frame = got["frame"]
    names = wanted.keys() | frame.keys()
    mismatches = []
    unknown = []
    for h in sorted(names):
        if h not in wanted or h not in frame:
            mismatches.append((h, "presence"))
            continue
        a, b = wanted[h], frame[h]
        for key in ("kind", "layer", "dxf_class", "object_name", "ports"):
            if a[key] != b[key]:
                mismatches.append((h, key))
        for key in ("fields", "geometry"):
            for k in sorted(a[key].keys() | b[key].keys()):
                if k not in a[key] or k not in b[key] or not audit.close(a[key][k], b[key][k]):
                    mismatches.append((h, key + "." + k))
        if a["kind"] in ("duct", "flex"):
            if h not in proof or proof[h]["value"] != [a["fields"]["R2"], a["fields"]["R3"]]:
                unknown.append(h)

    def signature(d):
        return {
            h: {
                k: b[k]
                for k in (
                    "root",
                    "members",
                    "source_type",
                    "terminals",
                    "tees",
                    "total_m3h",
                    "reciprocal_edges",
                    "section_pairs",
                    "xyz_pairs",
                )
            }
            for h, b in d.items()
        }

    summary = signature(ideal) == signature(trees)
    return dict(
        rebuilt=True,
        matches=not mismatches and not unknown and summary,
        all_roots_and_paths_match=summary,
        roots=len(trees),
        terminals=sum(len(v["terminals"]) for v in trees.values()),
        inferred_sections=len(proof),
        inference_conflict_count=len(unknown),
        inference_conflicts=unknown[:32],
        different_count=len(mismatches),
        differences=[dict(handle=h, field=k) for h, k in mismatches[:32]],
        direct_sections_verified=False,
    )


def check(plan, data, candidate, btop, bscan, bheads):
    s = data["s"]
    left = s.disk
    atop = s.top or model.load(s.source, s.sha)
    for disk, top, scan in ((left, atop, data["scan"]), (candidate, btop, bscan)):
        require(
            disk["summary"]["sha256"] == top["sha256"] == scan["sha256"]
            and top["meta"]["total"] == scan["top"]
            and top["meta"]["native_count"] == scan["native"]
            and disk["rows"].keys() <= top["rows"].keys() <= scan["signatures"].keys(),
            "候选可见、专业或实体索引不一致",
        )
    events = [planner.event(h, "presence", True, False) for h in plan["removed"]]
    plain = audit.contrast(events, audit.top_changes(atop, btop))
    unseen = set()
    for row in plan["changes"]:
        h = row["handle"]
        field = row["field"]
        bucket, key = field.split(".")
        if any(key not in d["rows"].get(h, {}).get(bucket, {}) for d in (left, candidate)):
            if row["kind"] == "duct" and field == "fields.R2":
                unseen.add((h, field))
    native = audit.contrast(events + plan["changes"], audit.disk_changes(left, candidate), unseen)
    raw = raw_changes(data["scan"], bscan, plan["removed"], plan["changed"])
    reactor = {k: v for k, v in data["heads"].items() if k not in plan["removed"]} == bheads
    trees = compare_trees(data["after"], candidate)
    conflict = (
        not reactor
        or plain["mismatch_count"]
        or native["mismatch_count"]
        or not trees["matches"]
        or not raw["raw_change_set_matches"]
    )
    state = (
        "unchanged_source"
        if s.sha == bscan["sha256"]
        else "mismatch"
        if conflict
        else "visible_match_inference_required"
    )
    return dict(
        status=state,
        plan_sha256=plan["plan_sha256"],
        candidate_sha256=bscan["sha256"],
        native=native,
        protected_top=plain,
        raw=raw,
        reactor_sets_preserved=reactor,
        supply=trees,
        labels_verified=False,
        actual_reopen_verified=False,
        selection_verified=False,
        confirmed_output=False,
        scope="只比对删并假设，不接受重编号或附带改字。即使可见范围一致，直管宽高仍为邻件推导，不能替代原生重开、选集及图面核验。",
    )


def compare(source, key, query, plan_sha256, candidate, candidate_sha256, same_lineage):
    require(same_lineage is True, "需要另行核实同源")
    model.valid_hash(plan_sha256)
    model.valid_hash(candidate_sha256)
    plan, data = core.context(source, key, query)
    require(
        plan["validated_geometry"] and plan["plan_sha256"] == plan_sha256, "不是同一份可复算的几何投影"
    )
    if candidate_sha256 != key:
        require(candidate not in model.ALIASES, "不能用另一登记基准代替改稿")
        if candidate in versions.ALIAS:
            _, spec, _, _, result = versions.proof(versions.ALIAS[candidate])
            require(
                spec["source"] == source
                and spec["source_sha256"] == key
                and result["result_sha256"] == candidate_sha256,
                "不是同一基准的归档",
            )
    path = core.guard(candidate, candidate_sha256)
    c, book, scan = core.read_indices(candidate, candidate_sha256)
    top = (
        versions.source(candidate, candidate_sha256)
        if candidate in versions.ALIAS
        else model.load(candidate, candidate_sha256)
    )
    result = check(plan, data, c, top, scan, book["heads"])
    scene.current(data["s"])
    require(core.guard(candidate, candidate_sha256) == path, "改稿发生变化")
    core.guard(source, key)
    return result
