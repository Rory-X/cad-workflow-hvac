"""Prove contraction eligibility independently of width selection. Coordinates are drawing WCS mm."""

from collections import Counter
from itertools import combinations
from decimal import Decimal
import math
from eng import require
from t30_engine import air
from t30_local.model import fingerprint
from t30_multizone import project


def axis_chain(rows, chain, previous):
    """Require a continuous forward run. A kink, reversal or lateral offset is not an inline reducer."""
    pts = []
    for h in chain:
        r = rows[h]
        incoming = air.slot_for(r, previous)
        if r["kind"] == "duct" and len(r["ports"]) == 1:
            require(h == chain[-1], "上游断口")
        else:
            require(set(r["ports"]) == {"1", "2"}, "有额外连接或缺口")
        other = "2" if incoming == "1" else "1"
        if h != chain[-1]:
            require(r["ports"][other] == chain[chain.index(h) + 1], "非连续路径")
        p, q = (r["geometry"][air.coord(r, s)] for s in (incoming, other))
        require(not pts or math.dist(pts[-1], p) <= air.TOL, "管件端点不重合")
        pts.extend((p, q))
        previous = h
    a, b = pts[0], pts[-1]
    u = air.direction(a, b)
    require(
        max(abs(u[0]), abs(u[1])) > 1 - 1e-10 and min(abs(u[0]), abs(u[1])) < 1e-7 and abs(u[2]) < 1e-7,
        "非平面正交",
    )
    for p, q in zip(pts[::2], pts[1::2], strict=True):
        require(air.dot(air.direction(p, q), u) > 0.999999, "存在反向或折弯")
    require(
        all(math.dist(air.add(a, u, air.dot(air.vec(a, p), u)), p) <= air.TOL for p in pts),
        "存在偏心或异高",
    )
    return list(a), list(b), round(math.dist(a, b), 6)


def check_protection(handles, rows, book, protected):
    raw = book["disk"]
    heads = book["heads"]
    layers = book["layers"]
    require(not (set(handles) & set(protected)), "触及指定保护对象")
    for h in sorted(handles):
        v = rows[h]
        r = raw[h]
        info = heads.get(h)
        flags, on = layers[v["layer"]]
        require(on and not (flags & (1 | 4 | 16 | 32)), "图层关闭、冻结、锁定或依赖外部：" + h)
        require(
            v["layer"] == r["layer"] and v["dxf_class"] == r["dxf_class"] and v["kind"] == r["kind"],
            "原对象身份不符：" + h,
        )
        require(not r.get("other_references") and h not in book["other_incoming"], "存在辅助引用：" + h)
        if v["kind"] == "duct":
            require(
                info
                and info["dxf_class"] == v["dxf_class"]
                and info["layer"] == v["layer"]
                and info["flags"] == flags
                and info["on"] == on,
                "直管公共头不符：" + h,
            )
        if info:
            require(
                not (info["incoming"] or info["outgoing"] or info["issues"]),
                "存在专业标注或其它反应器：" + h,
            )


def inspect_one(net, h, book, protected):
    rows = net["rows"]
    r = rows[h]
    kind = r["kind"]
    require(kind == "reducer", "仅处理变径")
    i = air.slot_for(r, net["parent"][h])
    j = "2" if i == "1" else "1"
    a, b = air.across(rows, h, i), air.across(rows, h, j)
    x, y = r["ports"][i], r["ports"][j]
    chain = [a, x, h, y, b]
    width, height = air.section(r, i)
    end_w, end_h = air.section(r, j)
    require(height == end_h, "异高过渡保留")
    require(width > end_w, "不是顺向缩径")
    require(len(set(chain)) == 5 and all(rows[k]["kind"] == "flange" for k in (x, y)), "两侧法兰不齐")
    parent = net["parent"]
    before = parent[a]
    require(
        before in rows
        and rows[before]["kind"] == "flange"
        and parent[before] in rows
        and rows[parent[before]]["kind"] in ("tee", "elbow"),
        "入口、设备过渡或无刚性上游",
    )
    require(all(parent[k] == p for p, k in zip(chain, chain[1:])), "端口方向与送风树不一致")
    tail = [k for k in rows[b]["ports"].values() if k != y]
    require(len(tail) <= 1, "不能跨越分流")
    downstream = "terminal"
    if tail:
        t = rows[tail[0]]
        require(t["kind"] == "flange", "下游非已测法兰")
        peer = next(k for k in t["ports"].values() if k != b)
        downstream = rows[peer]["kind"]
        require(downstream in ("tee", "elbow"), "不支持连续变径或异型件")
    require(all(net["loads"][k] == net["loads"][a] for k in chain), "下游服务对象不一致")
    require(
        all(rows[k]["fields"]["S3"] == "送风" and not rows[k]["fields"].get("I0") for k in chain),
        "服务或断面族未覆盖",
    )
    require(
        rows[a]["layer"] == rows[b]["layer"]
        and rows[a]["dxf_class"] == rows[b]["dxf_class"]
        and rows[a]["fields"] == rows[b]["fields"] | {"R2": width},
        "合并两段属性不同",
    )
    check_protection(set(chain) | {before}, rows, book, protected)
    for k in (x, h, y):
        links = book["disk"][k]["links"]
        require(
            {e["slot"]: e["handle"] for e in links} == rows[k]["ports"]
            and all(rows[e["handle"]]["ports"].get(e.get("peer_slot")) == k for e in links),
            "磁盘端口与互指不符",
        )
        require(
            len(book["disk"][k]["links"]) == 2
            and all(
                link["basis"] == "reciprocal_xyz"
                and link["reciprocal"]
                and 0 <= link["gap_drawing_units"] <= air.TOL
                for link in links
            ),
            "刚性端口证据不足",
        )
    g = r["geometry"]
    span = math.dist(g["PT0"], g["PT2"])
    require(
        "R28" in r["fields"]
        and abs(r["fields"]["R28"] - span) <= air.TOL
        and abs(max(200, (width - end_w) * math.sqrt(3) / 2) - span) <= air.TOL,
        "长度字段或管件族不明",
    )
    start, end, d = axis_chain(rows, chain, before)
    return dict(
        transition=h,
        inlet_slot=i,
        upstream_duct=a,
        retained_duct=b,
        upstream_anchor=before,
        from_kind=rows[parent[before]]["kind"],
        to_kind=downstream,
        old_widths=[int(width), int(end_w)],
        height_mm=int(height),
        served=sorted(net["loads"][h]),
        chain=chain,
        omit=chain[:-1],
        start=start,
        end=end,
        span_mm=d,
    )


def discover(net, book, protected=()):
    items = {}
    excluded = {}
    for h in net["order"]:
        if net["rows"][h]["kind"] != "reducer":
            continue
        try:
            items[h] = inspect_one(net, h, book, protected)
        except ValueError as exc:
            excluded[h] = str(exc)[:170]
    return items, excluded


def widths(net, criteria, targets, shrink):
    require(type(shrink) is bool, "渐缩参数须为布尔")
    # Use the frozen solver's section evidence and locks. Only the strict inequality at a
    # proven inline step may be relaxed. No custom or different-height transition is unlocked.
    frozen = project.sizing(net, criteria, targets, shrink)
    seg = frozen["sections"]
    catalog = {}
    minimum = {}
    locked = {}
    edges = []
    reducers = {}
    for h, r in seg.items():
        w = r["before_width"]
        q = sum(Decimal(str(targets[t])) for t in r["downstream"])
        require(Decimal(str(r["flow_m3h"])) == q, "下游风量精度不符")
        if r["lock"]:
            locked[h] = w
        floor = r["min_width_mm"]
        minimum[h] = floor
        catalog[h] = (
            [w] if h in locked else sorted({w} | {i for i in criteria["widths_mm"] if shrink or i >= w})
        )
    for x in frozen["components"]:
        tag = x["handle"]
        kind = x["kind"]
        up = x["inlet"]
        down = x["outlets"]
        if kind == "reducer":
            if x.get("constraints") is None:
                reducers[tag] = (up, down[0])
            continue
        p, q = [air.across(net["rows"], tag, i) for i in ("1", "2")]
        edges.extend([(p, q, False, "run", tag), (q, p, False, "run", tag)])
        if kind == "tee":
            side = air.across(net["rows"], tag, "3")
            edges.append((side, p, False, "side", tag))
            edges.extend((k, up, False, "no_widen", tag) for k in down)
    return dict(
        frozen=frozen, minimum=minimum, catalog=catalog, locked=locked, edges=edges, reducers=reducers
    )


def solve(data, omit=(), relax=()):
    require(
        set(omit) | set(relax) <= data["reducers"].keys() and not set(omit) & set(relax), "变径约束不符"
    )
    edges = list(data["edges"])
    for tag, (up, down) in data["reducers"].items():
        strict = tag not in omit and tag not in relax
        edges.append((down, up, strict, "keep_step" if strict else "nonincreasing", tag))
        if tag in omit:
            edges.append((up, down, False, "equal_at_join", tag))
    picked, blocked, _ = project.catalog_minimum(
        data["catalog"], data["minimum"], edges, data["locked"]
    )
    if not picked or blocked:
        return None, blocked
    require(
        all(picked[k] in data["catalog"][k] and picked[k] >= v for k, v in data["minimum"].items())
        and all(picked[j] >= picked[i] + int(flag) for i, j, flag, _, _ in edges),
        "联立复核失败",
    )
    return picked, []


def choose(data, eligible, policy):
    require(policy in ("required", "compact"), "策略不明")
    fixed = data["frozen"]
    exact, _ = solve(data)
    require(
        (exact is None) == (not fixed["valid_section_screen"])
        and (not exact or exact == fixed["solution"]),
        "保留拓扑复核不一致",
    )
    result = dict(
        policy=policy,
        fixed_feasible=bool(exact),
        search_scope="只比较宽度约束，按所选策略，不枚举额外增宽或全局几何。",
        fixed_issues=fixed["blocked"],
        fixed_widths=exact,
        unavoidable=[],
        equal_candidates=[],
        subsets_checked=0,
        selected=[],
        solution=None,
        other_minimum_sets=[],
        exhaustive=True,
    )
    if policy == "required" and exact:
        return result | dict(state="keep_original_topology", solution=exact)
    allowed = set(eligible) & data["reducers"].keys()
    least, bad = solve(data, relax=allowed)
    if not least:
        return result | dict(state="blocked", unavoidable=bad)
    equal = sorted(
        tag
        for tag in allowed
        if least[eligible[tag]["upstream_duct"]] == least[eligible[tag]["retained_duct"]]
    )
    result["equal_candidates"] = equal
    if not equal:
        require(exact == least, "没有等径候选但基准解不同")
        return result | dict(state="keep_original_topology", solution=exact)
    if policy == "required" and len(allowed) > 8:
        return result | dict(state="search_limit", exhaustive=False)
    require(max(Counter(k for h in equal for k in eligible[h]["chain"]).values()) == 1, "删并范围重叠")
    # The least relaxed vector is attainable by contracting all and only its equalities.
    # Required mode searches for the smallest number of cuts across all eligible steps. No speculative widening.
    if policy == "compact":
        sol, fail = solve(data, equal)
        require(sol == least and not fail, "等宽解不闭合")
        return result | dict(
            state="projection_candidate", selected=equal, solution=sol, subsets_checked=1
        )
    for n in range(1, len(equal) + 1):
        valid = []
        for group in combinations(sorted(allowed), n):
            result["subsets_checked"] += 1
            sol, fail = solve(data, relax=group)
            if sol and all(
                sol[eligible[h]["upstream_duct"]] == sol[eligible[h]["retained_duct"]] for h in group
            ):
                require(solve(data, group)[0] == sol, "等宽闭合失败")
                valid.append((sum(sol.values()), group, sol))
        if valid:
            valid.sort()
            _, group, sol = valid[0]
            return result | dict(
                state="projection_candidate",
                selected=list(group),
                solution=sol,
                other_minimum_sets=[list(x[1]) for x in valid[1:]],
            )
    raise ValueError("删并组合未收敛")


def summary(net, items, excluded):
    t = net["report"]
    data = dict(
        root=t["root"],
        source_type=t["source_type"],
        members=t["members"],
        terminals=t["terminals"],
        total_m3h=t["total_m3h"],
        eligible=items,
        excluded=excluded,
    )
    return data | dict(tree_sha256=fingerprint(data))
