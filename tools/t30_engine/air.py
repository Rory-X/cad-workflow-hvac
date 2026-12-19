"""Air topology and sizing from measured endpoint/slot data; never infer a crossing or a physical diffuser ID."""

from collections import defaultdict
from decimal import Decimal, ROUND_CEILING
import math
from eng import require
from t30_local.model import point_dist, handle

AIR = {"fcu", "flex", "duct", "tee", "reducer", "elbow", "flange", "terminal"}
PARTS = {"tee", "reducer", "elbow"}
TOL = 0.15
WIDTHS = (160, 200, 250, 320, 400, 500, 630, 800, 1000, 1250)


def num(x, low=0, high=1e6):
    require(type(x) in (int, float) and low < x <= high and math.isfinite(x), "数值非有限、非正或超界")
    return x


def vec(a, b):
    return [v - u for u, v in zip(a, b, strict=True)]


def dot(a, b):
    return sum(u * v for u, v in zip(a, b, strict=True))


def direction(a, b):
    gap = math.dist(a, b)
    require(gap > 0.001, "零长构件")
    return [v / gap for v in vec(a, b)]


def add(a, d, t=1):
    return [round(x + v * t, 6) for x, v in zip(a, d, strict=True)]


def coord(o, slot):
    return ({"1": "START", "2": "END"} if o["kind"] == "duct" else {"1": "PT0", "2": "PT2", "3": "PT3"})[
        slot
    ]


def slot_for(r, h):
    keys = [s for s, t in r["ports"].items() if t == h]
    require(len(keys) == 1, "端口缺失或重复：" + h)
    return keys[0]


def section(o, slot):
    k = o["kind"]
    f = o["fields"]
    if k in ("duct", "flange", "flex"):
        return f["R2"], f["R3"]
    if k in PARTS:
        if slot == "1":
            return f["R5"], f["R6" if k == "reducer" else "R3"]
        if slot == "2":
            return f["R7"], f["R3" if k == "tee" else "R8"]
        if k == "tee" and slot == "3":
            return f["R9"], f["R10"]
    raise ValueError("无截面证据")


def network(m, zone, frame=None):
    """Return the exact oriented tree and its independently reconstructed room paths."""
    all_rows = m["rows"]
    f = frame if frame is not None else m["frame"]
    members = {h for h, r in all_rows.items() if r["kind"] in AIR and r.get("zone") == zone}
    require(members and members <= f.keys(), "分区不存在或回读不全")
    rows = {h: f[h] for h in sorted(members)}
    terms = {h for h, o in rows.items() if o["kind"] == "terminal"}
    routes = {k: v for k, v in m["paths"].items() if k in members}
    require(
        terms and terms == set(routes) and all(path for _, path in routes.values()), "缺少分区末端路径"
    )
    roots = {path[0] for _, path in routes.values()}
    units = [h for h, r in rows.items() if r["kind"] == "fcu"]
    require(len(roots) == 1 and len(units) <= 1, "分区多源或入口不明确")
    root = units[0] if units else next(iter(roots))
    graph = {h: set() for h in rows if h not in terms}
    require(root in graph and (units or rows[root]["kind"] == "duct"), "入口非设备或直管")
    checked_sections = checked_points = 0
    peak_gap = 0
    for h, r in rows.items():
        k = r["kind"]
        ports = r["ports"]
        require(
            k == all_rows[h]["kind"]
            and r["handle"] == h
            and r["dxf_class"] == all_rows[h]["dxf_class"]
            and r["layer"] == all_rows[h]["layer"]
            and r["fields"]["RUNTIME"] == all_rows[h]["fields"]["RUNTIME"],
            "对象身份改变：" + h,
        )
        require(isinstance(ports, dict) and len(set(ports.values())) == len(ports), "端口重复：" + h)
        for xyz in r["geometry"].values():
            require(
                len(xyz) == 3
                and all(type(v) in (float, int) and abs(v) < 1e10 and math.isfinite(v) for v in xyz),
                "缺少有效 WCS 坐标",
            )
        if k == "terminal":
            require(not ports, "本模型未验证风口直连字段")
            num(r["fields"]["R27"])
            continue
        if k == "fcu":
            require(set(ports) in ({"4"}, {"2", "3", "4"}), "盘管缺口或额外端口")
            for i, service in [("2", "空冷供水"), ("3", "空冷回水")]:
                if i in ports:
                    other = f.get(ports[i])
                    require(
                        other
                        and other["kind"] == "pipe"
                        and other["fields"]["SYSTYPE"] == service
                        and all_rows[h]["ports"].get(i) == ports[i],
                        "供回水端口错误",
                    )
        elif k == "duct":
            require(set(ports) in ({"1"}, {"2"}, {"1", "2"}), "风管缺口：" + h)
            num(r["fields"]["R27"])
            g = r["geometry"]
            require(math.dist(g["START"], g["END"]) > TOL, "零长直管")
        else:
            require(
                set(ports) == ({"1", "2", "3"} if k == "tee" else {"1", "2"}), "管件端口数异常：" + h
            )
        for i, j in ports.items():
            if k == "fcu" and i in ("2", "3"):
                continue
            require(j in graph and j != h, "断开或跨区：" + h + "/" + i)
            t = rows[j]
            p = slot_for(t, h)
            graph[h].add(j)
            if h >= j:
                continue
            if "fcu" not in (k, t["kind"]):
                wh = section(r, i)
                require(
                    wh == section(t, p) and all(num(x, 0, 10000) for x in wh),
                    "端面宽高不符：" + h + "/" + j,
                )
                checked_sections += 1
            if not {"flex", "fcu"} & {k, t["kind"]}:
                gap = math.dist(r["geometry"][coord(r, i)], t["geometry"][coord(t, p)])
                require(gap <= TOL, "端点裂隙：" + h + "/" + j)
                peak_gap = max(peak_gap, gap)
                checked_points += 1
    order = [root]
    parent = {root: None}
    for h in order:
        for j in sorted(graph[h]):
            if j == parent[h]:
                continue
            require(j not in parent, "风路成环：" + j)
            order.append(j)
            parent[j] = h
    require(set(order) == set(graph), "存在孤立风管或管件")
    leaves = {h for h in order if h != root and len(graph[h]) == 1}
    require(len(graph[root]) == 1, "未确认唯一上游方向")
    ducts = {h for h in order if rows[h]["kind"] == "duct"}
    paths = {}
    loads = defaultdict(list)
    outlets = {}
    used = set()
    for h in sorted(routes):
        room, proven = routes[h]
        leaf = proven[-1]
        require(leaf in leaves and leaf in ducts and leaf not in used, "末端证据重复或指向非末支")
        point = rows[h]["geometry"]["PT0"]
        q = rows[h]["fields"]["R27"]
        candidates = []
        for j in leaves:
            if j not in ducts:
                continue
            g = rows[j]["geometry"]
            if point_dist(point[:2], g["START"][:2], g["END"][:2]) < 0.5:
                candidates.append(j)
        require(candidates == [leaf], "末端位置不唯一或未落在登记管段：" + h)
        rev = []
        cur = leaf
        while cur is not None:
            rev.append(cur)
            loads[cur].append(h)
            cur = parent[cur]
        route = rev[::-1]
        require([k for k in route if k in ducts] == proven, "登记路径与端口拓扑冲突：" + h)
        used.add(leaf)
        paths[h] = route
        outlets[h] = dict(room=room, flow_m3h=q, ducts=proven, attachment="terminal_route_xy")
    require(used == leaves and set(loads) == set(graph), "漏接或未覆盖支路")
    sums = {h: round(math.fsum(outlets[t]["flow_m3h"] for t in ts), 6) for h, ts in loads.items()}
    for h in ducts:
        require(abs(sums[h] - rows[h]["fields"]["R27"]) < 1e-5, "分段风量不守恒：" + h)
    tees = []
    for h in order:
        if rows[h]["kind"] != "tee":
            continue
        children = sorted(graph[h] - {parent[h]})
        require(len(children) == 2, "分风节点异常")
        residual = round(sums[h] - math.fsum(sums[j] for j in children), 6)
        require(abs(residual) < 1e-5, "分风不平衡")
        tees.append(
            dict(
                handle=h,
                inlet_slot=slot_for(rows[h], parent[h]),
                inlet_m3h=sums[h],
                outlets_m3h={j: sums[j] for j in children},
                residual=residual,
            )
        )
    report = dict(
        zone=zone,
        root=root,
        source_type=rows[root]["kind"],
        members=len(members),
        non_terminal=len(graph),
        reciprocal_edges=sum(len(r) for r in graph.values()) // 2,
        section_pairs=checked_sections,
        xyz_pairs=checked_points,
        max_checked_gap_mm=round(peak_gap, 6),
        ducts=len(ducts),
        terminals=outlets,
        tees=tees,
        total_m3h=sums[root],
        scope="供风树。风口按路径及平面定位，非双向端口；设备与柔性接头不以基点验证几何。",
    )
    return dict(
        rows=rows,
        order=order,
        parent=parent,
        graph=graph,
        ducts=ducts,
        paths=paths,
        loads=loads,
        report=report,
    )


def check_inputs(main_ms, branch_ms, widths, changes):
    num(main_ms, 0, 50)
    num(branch_ms, 0, 50)
    require(
        isinstance(widths, (tuple, list))
        and 1 <= len(widths) <= 80
        and all(type(i) is int and 80 <= i <= 4000 for i in widths)
        and list(widths) == sorted(set(widths)),
        "净宽须为递增且唯一的整数档位",
    )
    require(isinstance(changes, dict) and len(changes) <= 64, "按风口句柄指定有限个风量")
    result = {}
    for k, v in changes.items():
        require(type(k) is str, "句柄应为字符串")
        h = handle(k)
        num(v, 0, 100000)
        require(h not in result and round(v, 4) == v, "重复句柄或风量精度超过四位小数")
        result[h] = float(v)
    return result


def required(q, limit, height):
    a = Decimal(str(q)) * 1000000 / (3600 * Decimal(str(limit)) * Decimal(str(height)))
    return int(a.to_integral_value(rounding=ROUND_CEILING))


def velocity(q, w, height):
    return round(1e6 * q / (3600 * w * height), 4)


def across(rows, h, i):
    neigh = rows[h]["ports"][i]
    slot = slot_for(rows[neigh], h)
    if rows[neigh]["kind"] == "flange":
        neigh = rows[neigh]["ports"]["2" if slot == "1" else "1"]
    require(rows[neigh]["kind"] == "duct", "管件之间缺少已核实的直段：" + h)
    return neigh


def size(net, frame, main_ms, branch_ms, widths, changes, shrink):
    rows = net["rows"]
    ducts = net["ducts"]
    require(set(changes) <= net["paths"].keys(), "只接受本区已核实风口句柄")
    require(type(shrink) is bool, "缩径必须显式设为布尔型")
    binds = {h: {h} for h in ducts}
    locked = set()
    limits = {}
    newq = {}
    mins = {}
    block = []
    for h, o in rows.items():
        if o["kind"] in ("tee", "elbow"):
            a, b = (across(rows, h, k) for k in ("1", "2"))
            union = binds[a] | binds[b]
            for t in union:
                binds[t] = union
        elif o["kind"] == "flex":
            for i, j in o["ports"].items():
                if rows[j]["kind"] == "flange" and any(
                    rows[v]["kind"] == "fcu" for v in rows[j]["ports"].values()
                ):
                    continue
                locked.add(across(rows, h, i))
        elif o["kind"] == "terminal":
            frame[h]["fields"]["R27"] = changes.get(h, o["fields"]["R27"])
    for h in ducts:
        q = round(math.fsum(frame[t]["fields"]["R27"] for t in net["loads"][h]), 6)
        num(q, 0, 100000)
        newq[h] = q
        limit = main_ms if len(net["loads"][h]) > 1 else branch_ms
        limits[h] = limit
        mins[h] = required(q, limit, rows[h]["fields"]["R3"])
        frame[h]["fields"]["R27"] = q
    out = []
    for h in net["order"]:
        if h not in ducts:
            continue
        group = binds[h]
        f = rows[h]["fields"]
        w = f["R2"]
        height = f["R3"]
        q = newq[h]
        mini = max(mins[t] for t in group)
        require(all(section(rows[t], "1") == (w, height) for t in group), "同截面耦合组的原始截面不一致")
        if group & locked:
            width = w
            why = "设备柔接固定喉口"
            if w < mini:
                block.append(f"{h} 喉口原宽 {w:g} 不足 {mini}，需核设备接口，不能单独扩大")
        elif not shrink and w >= mini:
            width = w
            why = "原宽满足，保留"
        else:
            width = next((x for x in widths if x >= mini), None)
            if width is None:
                block.append(f"{h} 耦合组需要至少 {mini} mm，候选不足")
                width = w
                why = "无可用档位，不修改"
            else:
                why = "本段限速" if mini == mins[h] else "三通直通口或弯头等宽约束"
        frame[h]["fields"]["R2"] = float(width)
        out.append(
            dict(
                handle=h,
                downstream=net["loads"][h],
                flow_before=f["R27"],
                flow_after=q,
                limit_ms=limits[h],
                width_before=w,
                width_after=width,
                height_mm=height,
                min_mm=mins[h],
                group_min_mm=mini,
                group=sorted(group),
                velocity_before_ms=velocity(f["R27"], w, height),
                velocity_after_ms=velocity(q, width, height),
                why=why,
            )
        )
    return out, block
