"""Check a consented same-lineage reader result against one exact re-derived label projection."""

from copy import deepcopy
from eng import require
from t30_local.model import valid_hash, fingerprint
from . import links


def compare(a, b, focus, section_values, dx, dy, preview_sha256):
    plan = links.preview(a, focus, section_values, dx, dy)
    require(
        plan["proposal"] and plan["preview_sha256"] == valid_hash(preview_sha256), "预演不成立或指纹不符"
    )
    base, cand = a["data"], b["data"]
    x, y = base["summary"], cand["summary"]
    require(x["version"] == y["version"] and x["units"] == y["units"], "格式或图形单位不一致")
    p = plan["proposal"]
    t = p["dimension"]
    d = p["duct"]
    expected = {h: deepcopy(base["rows"][h]) for h in [t, d]}
    expected[t]["fields"]["S1"] = p["S1_after"]
    expected[t]["geometry"] = p["points_after"]
    expected[d]["geometry"] = p["axis_after"]
    expected[d]["fields"]["R2"] = p["section_after"][0]
    if len(p["section_after"]) == 2:
        expected[d]["fields"]["R3"] = p["section_after"][1]

    def identity(r):
        return dict(
            other_references=r.get("other_references"), historic_points=r.get("historic_points_not_wcs")
        ) | {
            k: r[k]
            for k in (
                "handle",
                "dxf_class",
                "kind",
                "layer",
                "layout_tag",
                "fields",
                "geometry",
                "ports",
            )
        }

    def diff(ra, rb):
        return sorted(h for h in ra.keys() | rb.keys() if ra.get(h) != rb.get(h))

    # Deliberately exclude derived adjacency and section inference from the protected fields.
    changed = diff(
        {h: identity(v) for h, v in base["rows"].items()},
        {h: identity(v) for h, v in cand["rows"].items()},
    )
    unexpected = [h for h in changed if h not in expected]
    header_diff = diff(a["heads"], b["heads"])
    unknown_diff = diff(base["unsupported"], cand["unsupported"])
    observed = {}
    mismatch = []
    for h, exp in expected.items():
        got = cand["rows"].get(h)
        if not got:
            mismatch.append(h + ":missing_or_unreadable")
            continue
        actual = identity(got)
        observed[h] = actual
        mismatch.extend(h + ":" + k for k, v in identity(exp).items() if actual.get(k) != v)
    if t not in b["heads"] or links.pair(b, t)[0] != d:
        mismatch.append("reactor_pair")
    if x["top"] != y["top"] or x["other_classes"] != y["other_classes"]:
        mismatch.append("scope_changed")
    if x["sha256"] == y["sha256"]:
        mismatch.append("no_new_version")
    for key, deltas in [
        ("changed_headers", header_diff),
        ("unparsed_identity_changes", unknown_diff),
        ("outside_pair", unexpected),
    ]:
        if deltas:
            mismatch.append(key)
    port_notes = [v for v in cand["rows"].get(d, {}).get("links", []) if v["basis"] != "reciprocal_xyz"]
    out = dict(
        port_review=port_notes,
        network_verified=False,
        source_sha256=x["sha256"],
        candidate_sha256=y["sha256"],
        preview_sha256=preview_sha256,
        dimension=t,
        duct=d,
        observed=observed,
        issues=mismatch,
        compared_source_records=len(base["rows"]),
        unsupported_source_count=len(base["unsupported"]),
        relevant_header_differences=len(header_diff),
        unparsed_identity_differences=len(unknown_diff),
        unexpected_count=len(unexpected),
        unexpected_handles=unexpected[:40],
        readable_projection_matches=not mismatch,
        can_write=False,
        automatic_update_verified=False,
        reopen_verified=False,
        scope="仅同源同版格式对照两次读到的公共引用、层、支持字段及点位。不能认定血缘、未知属性、普通图元或完整数据库一致；不等同于原生端口校验或重开。",
    )
    return out | dict(review_sha256=fingerprint(out))
