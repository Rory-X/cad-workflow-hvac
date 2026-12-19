"""Identify possible twins in separate drawings on one model, without transferring identities or hydraulic links."""

from collections import Counter
from decimal import Decimal
import re
import math
from eng import require
from hvac_stage.store import closed
from t30_recovery.store import focus_key
from t30_metric.survey import inside
from t30_local.model import fingerprint as fp
from . import registration
from .piping import xyz, sub, order, TOL

LEVEL = r"((?:负)?[一二三四五六七八九十百零〇两0-9、至～~\-]{1,18}层)"
NUM = r"[+-]?(?:[0-9]{1,12}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})"


def sheet(s, area, air):
    closed(area, ["title", "relative_box"], ["title_handle"])
    text = area["title"]
    bounds = area["relative_box"]
    h = focus_key(area.get("title_handle"))
    require(
        all(v is not None for v in area.values()) and type(text) is str and 0 < len(text) < 80,
        "图名或可选参数不符",
    )
    match = re.fullmatch(LEVEL + ("(通风及)?空调风系统平面图" if air else "空调水系统平面图"), text)
    require(match, "仅显式同层空调风、水系统平面图名")
    require(
        type(bounds) is list
        and len(bounds) == 4
        and all(type(v) in (int, float) and abs(v) <= 1e8 and math.isfinite(v) for v in bounds)
        and bounds[0] < bounds[2]
        and bounds[1] < bounds[3],
        "需要相对图名的有限矩形",
    )
    found = [
        k
        for k, r in s.rows.items()
        if r["kind"] == "drawing_name"
        and r["fields"]["title"] == text
        and s.w.headers[k][0] == s.w.model
        and (not h or k == h)
    ]
    require(len(found) == 1, "显式图名不唯一或不在模型空间，必须先消歧")
    key = found[0]
    r = s.rows[key]
    o = xyz(r["geometry"]["PT0"])
    require(key not in s.frame.issues and not s.w.headers[key][3], "图名不可可靠定位")
    return dict(
        handle=key,
        title=text,
        level=match[1],
        origin=o,
        scale=r["fields"]["scale"],
        relative_box=bounds,
        bounds=[x + o[i % 2] for i, x in enumerate(bounds)],
        candidate_only=True,
    )


def matching(g, base, water):
    def key(r):
        f = r["fields"]
        k = tuple(f.get(x) for x in ("S5", "R2", "R3", "R28"))
        if not k[0] or not all(type(v) in (int, float) and v > 0 and math.isfinite(v) for v in k[1:]):
            return None
        return k

    candidates = []
    records = g.rows
    for i in base:
        r = records[i]
        x = key(r)
        if not x or i in g.hidden or i in g.layer_issues:
            continue
        for j in water:
            if key(records[j]) != x or j in g.hidden or j in g.layer_issues:
                continue
            v = sub(records[j]["geometry"]["PT0"][:2], r["geometry"]["PT0"][:2])
            candidates.append((i, j, v))
    require(len(candidates) <= 2000, "同型组合过多，缩小图窗")

    def around(d):
        hits = [(i, j) for i, j, p in candidates if math.dist(d, p) <= TOL]
        a = Counter(i for i, j in hits)
        b = Counter(j for i, j in hits)
        return tuple((i, j) for i, j in hits if a[i] == b[j] == 1)

    def center(pairs):
        vec = [
            sub(records[j]["geometry"]["PT0"][:2], records[i]["geometry"]["PT0"][:2]) for i, j in pairs
        ]
        return [round(math.fsum(d[k] for d in vec) / len(vec), 6) for k in range(2)]

    def spread(pairs):
        points = [records[i]["geometry"]["PT0"][:2] for i, j in pairs]
        a = points[0]
        b = max(points, key=lambda p: math.dist(a, p))
        axis = sub(b, a)
        n = math.hypot(*axis)
        if n <= TOL:
            return 0
        return max(abs(axis[0] * (y - a[1]) - axis[1] * (x - a[0])) / n for x, y in points)

    solutions = {}
    for p in {around(d) for _, _, d in candidates}:
        if len(p) < 3:
            continue
        v = center(p)
        z = around(v)
        if len(z) < 3:
            continue
        v = center(z)
        if around(v) != z:
            continue
        solutions[z] = v
    ranked = sorted(solutions, key=lambda z: (-len(z), z))
    best = ranked[0] if ranked else ()
    runner = len(ranked[1]) if len(ranked) > 1 else 0
    result = dict(
        candidates=len(candidates),
        support=len(best),
        runner_up=runner,
        translation_xy=None,
        noncollinear=False,
        reason=None,
    )
    if not best or len(best) * 2 <= max(len(base), len(water)):
        return result | dict(reason="insufficient_consensus"), []
    if len(best) == runner:
        return result | dict(reason="translation_tie"), []
    return result | dict(translation_xy=solutions[best], noncollinear=spread(best) > 2 * TOL), list(
        best
    )


def differences(a, b):
    out = []
    for k in sorted(a.keys() | b.keys()):
        if not k.startswith("EquParm_"):
            continue
        x = a.get(k)
        y = b.get(k)
        if x == y:
            continue
        numeric = all(type(v) is str and re.fullmatch(NUM, v) for v in (x, y))
        label = (
            "numeric_equal_format_only"
            if numeric and Decimal(x) == Decimal(y)
            else "numeric_difference"
            if numeric
            else "not_numeric_or_missing"
        )
        out.append(dict(field=k, air_raw=x, water_raw=y, comparison=label, units_verified=False))
    return out


def twin(idx, a, b, vec):
    g = idx.g
    s = idx.survey
    left, right = g.rows[a], g.rows[b]
    x = left["geometry"]
    y = right["geometry"]
    bias = [*vec, 0]

    def residual(p, q):
        return sub(sub(xyz(q), xyz(p)), bias)

    pivot = residual(x["PT0"], y["PT0"])
    aux = residual(x["PT1"], y["PT1"]) if "PT1" in x and "PT1" in y else None
    reasons = []
    changes = differences(left["fields"], right["fields"])
    ports = []
    if abs(pivot[2]) > TOL:
        reasons.append("base_elevation")
    for k in ("1", "2", "3", "4"):
        u, v = [r.get("interface_hints", {}).get(k) for r in (left, right)]
        if not u or not v:
            reasons.append("missing_interface_hint")
            continue
        delta = residual(u["xyz"], v["xyz"])
        agree = all(
            u.get(z) == v.get(z) and u.get(z) is not None for z in ("name", "width_raw", "height_raw")
        )
        ports.append(dict(slot=k, delta=delta, descriptor_equal=agree))
        if math.hypot(*delta) > TOL:
            reasons.append("interface_position")
        if not agree:
            reasons.append("interface_size_or_role")
    require(math.hypot(*pivot[:2]) <= TOL, "匹配残差超限")
    if "4" not in left["ports"] or "4" in right["ports"]:
        reasons.append("slot4_role_uncertain")
    wind = idx.wind(a)
    wet = s.brief(b)
    return dict(
        air_handle=a,
        water_handle=b,
        model=left["fields"]["S5"],
        base_delta=pivot,
        pt1_residual_not_used=aux,
        hints=ports,
        review=sorted(set(reasons)),
        hint_alignment=not reasons,
        field_comparisons=changes,
        air=wind,
        water=wet,
        equipment_identity_proved=False,
        scope="PT0 平面平移候选；PT1 语义不明，列残差但不当第二定位点。四口提示点另查，互不移植连接。",
    )


def pair(idx, air_area, water_area, reference_layer):
    s = idx.s
    g = idx.g
    survey = idx.survey
    a = sheet(s, air_area, True)
    b = sheet(s, water_area, False)
    p = a["bounds"]
    q = b["bounds"]
    require(
        a["level"] == b["level"] and a["scale"] == b["scale"] and a["handle"] != b["handle"],
        "图名楼层或图内比例不一致",
    )
    require(p[0] > q[2] or p[2] < q[0] or p[1] > q[3] or p[3] < q[1], "图窗重叠，不推定身份")
    left, right = (
        [h for h in survey.fcus if inside(g.rows[h]["geometry"]["PT0"], w["bounds"])] for w in (a, b)
    )
    require(max(len(left), len(right)) <= 64, "图窗内候选太多")
    evidence, matched = matching(g, left, right)
    require(
        type(reference_layer) is str
        and 0 < len(reference_layer) <= 256
        and reference_layer.isprintable(),
        "必须指定实际参考层",
    )
    plan, links = registration.fit(
        registration.lines(s, p, reference_layer), registration.lines(s, q, reference_layer)
    )
    fail = plan["reason"] or evidence["reason"]
    if not fail:
        xy = plan["translation_xy"]
        res = [
            math.dist(sub(g.rows[j]["geometry"]["PT0"][:2], g.rows[i]["geometry"]["PT0"][:2]), xy)
            for i, j in matched
        ]
        if math.dist(xy, evidence["translation_xy"]) > TOL or max(res) > TOL:
            fail = "line_fcu_disagreement"
    if fail:
        matched = []
    evidence.update(reference_layer=reference_layer, lines=plan, block=fail)
    items = [twin(idx, i, j, plan["translation_xy"]) for i, j in matched]
    remaining = [
        order(set(keys) - {x[index] for x in matched}) for index, keys in enumerate((left, right))
    ]
    possible = []
    if matched:
        for i in remaining[0]:
            x = g.rows[i]
            numbers = []
            for j in remaining[1]:
                y = g.rows[j]
                delta = sub(
                    sub(y["geometry"]["PT0"], x["geometry"]["PT0"]), [*plan["translation_xy"], 0]
                )
                numbers.append(
                    dict(
                        air=i,
                        water=j,
                        xy_gap=round(math.hypot(*delta[:2]), 6),
                        residual=delta,
                        same_tag=x["fields"].get("S5") == y["fields"].get("S5"),
                        assigned=False,
                    )
                )
            possible.extend(sorted(numbers, key=lambda v: (v["xy_gap"], v["water"]))[:3])
    require(
        len(matched) + len(remaining[0]) == len(left)
        and len(matched) + len(remaining[1]) == len(right),
        "配对重复",
    )
    summary = dict(
        air_sheet=a,
        water_sheet=b,
        air_records=len(left),
        water_records=len(right),
        evidence=evidence,
        unpaired_air=remaining[0],
        unpaired_water=remaining[1],
        matched_xy=len(items),
        same_interface_geometry=sum(t["hint_alignment"] for t in items),
        air_states=dict(sorted(Counter(t["air"]["state"] for t in items).items())),
        field_numeric_differences=dict(
            sorted(
                Counter(
                    v["field"]
                    for t in items
                    for v in t["field_comparisons"]
                    if v["comparison"] == "numeric_difference"
                ).items()
            )
        ),
        scope="两个明确同层图名窗口，独立按参考层非共线直线和盘管 PT0、原型号尺寸双重平移核对。不是设备编号、完整楼层、计量、负荷或物理连通。残余近邻不当配对。",
    )
    result = dict(summary=summary, pairs=items, unassigned_candidates=possible, reference_lines=links)
    result["pair_sha256"] = fp([idx.token, result])
    return result
