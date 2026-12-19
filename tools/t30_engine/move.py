"""FCU translation: solve orthogonal legs up to the first fixed main, never infer pipe direction from a box."""

from copy import deepcopy
import math
from eng import require
from t30_local.model import fingerprint, handle
from .air import TOL, network, add, slot_for, coord, direction, vec, dot
from .resize import fields_delta
from . import VERSION


def shift(o, delta):
    o["geometry"] = {k: add(v, delta) for k, v in o["geometry"].items()}


def axis(a, b):
    active = [i for i in range(3) if abs(b[i] - a[i]) > TOL]
    require(len(active) == 1, "仅支持轴向直段，不用斜管包围盒推断端点")
    return active[0]


def pipe_ends(r):
    g = r["geometry"]
    lo, hi = g["lo"], g["hi"]
    i = axis(lo, hi)
    f = r["fields"]
    require(
        all(u <= v for u, v in zip(lo, hi))
        and abs(hi[i] - lo[i] - f["LENGTH"]) <= TOL
        and all(
            abs(a - b) <= TOL for a, b in zip(sorted((f["SELEVATION"], f["EELEVATION"])), (lo[2], hi[2]))
        ),
        "水管长度或标高与端点不符",
    )
    return lo, hi


def water_chain(m, fcu, slot):
    rows = m["rows"]
    fr = m["frame"]
    h = fr[fcu]["ports"][slot]
    service = {"2": "空冷供水", "3": "空冷回水"}[slot]

    def adjacent(h):
        return sorted(n["handle"] for n in rows[h]["neighbors"] if n["basis"] == "water_node_xyz")

    def point(h):
        obj = fr[h]
        g = obj["geometry"]
        require(
            obj["kind"] == "pipe_fitting"
            and math.dist(g["lo"], g["hi"]) <= TOL
            and obj["fields"]["INUMBER"] == len(adjacent(h)),
            "未证实的管件节点 " + h,
        )
        return g["lo"]

    ends = adjacent(h)
    require(len(ends) == 2, "未覆盖设备管段的两端")
    hints = rows[fcu].get("water_port_mm", {})
    basis = "登记水口 + XYZ + 设备引用"
    if slot in hints:
        candidates = [k for k in ends if math.dist(point(k), hints[slot]) <= TOL]
    else:
        require(m["lineage"] == "hydro", "缺设备接管点证据")
        candidates = [k for k in ends if fr[k]["fields"]["FITTINGTYPE"] == "堵头"]
        basis = "Hydro 历史试件的唯一设备侧堵头 + 设备引用；非直接测得设备口坐标"
    require(len(candidates) == 1, "设备侧管件不明确")
    start = candidates[0]
    require(
        fr[start]["fields"]["FITTINGTYPE"] == "堵头" and adjacent(start) == [h], "接管点不是已测单连接族"
    )
    chain = [start]
    legs = []
    for _ in range(3):
        r = fr[h]
        require(r["kind"] == "pipe" and r["fields"]["SYSTYPE"] == service, "供回交叉")
        ends = adjacent(h)
        require(len(ends) == 2 and start in ends and h in adjacent(start), "水路图不互指")
        end = next(k for k in ends if k != start)
        a, b = point(start), point(end)
        lo, hi = pipe_ends(r)
        require(
            min(max(math.dist(a, p), math.dist(b, q)) for p, q in [(lo, hi), (hi, lo)]) <= TOL
            and h in adjacent(end),
            "管件与对应水管端点不重合 " + h,
        )
        legs.append((h, start, end, axis(a, b)))
        chain.extend([h, end])
        if len(legs) == 3:
            break
        require(
            fr[end]["fields"]["FITTINGTYPE"] == "弯头" and len(adjacent(end)) == 2,
            "无法跨越三通、阀门或固定节点",
        )
        start = end
        h = next(j for j in adjacent(start) if j != h)
    require(
        len(set(chain)) == 7 and {legs[0][3], legs[2][3]} == {0, 1} and legs[1][3] == 2,
        "仅支持正交水平—竖向—水平连接",
    )
    require(fr[end]["fields"]["FITTINGTYPE"] in ("堵头", "三通"), "末端不是已测固定件")
    return dict(service=service, slot=slot, basis=basis, legs=legs, chain=chain)


def water_project(m, frame, chain, delta, blocking):
    orig = m["frame"]
    out = []
    remaining = list(delta)
    for h, start, end, i in chain["legs"]:
        a, b = orig[start]["geometry"]["lo"], orig[end]["geometry"]["lo"]
        move = list(remaining)
        remaining[i] = 0.0
        shift(frame[start], move)
        A = add(a, move)
        B = add(b, remaining)
        obj = frame[h]
        signed = round((B[i] - A[i]) * (1 if b[i] > a[i] else -1), 6)
        if signed <= TOL:
            blocking.append(h + " 跨过固定端，必须重新走管")
        elif i != 2 and signed < 100:
            blocking.append(h + " 剩余水平长度小于试件预警值 100 mm")
        obj["geometry"] = {
            "lo": [min(x, y) for x, y in zip(A, B)],
            "hi": [max(x, y) for x, y in zip(A, B)],
        }
        if move[i] != 0:
            obj["fields"]["LENGTH"] = signed
        if signed > TOL:
            pipe_ends(obj)
        out.append(
            dict(
                handle=h,
                start_node=start,
                end_node=end,
                axis="XYZ"[i],
                length_before_mm=orig[h]["fields"]["LENGTH"],
                signed_after_mm=signed,
                from_mm=A,
                to_mm=B,
                nominal_dn=obj["fields"]["DNDIAMETER"],
            )
        )
    require(remaining == [0, 0, 0] and orig[end] == frame[end], "不应改动主干固定点")
    return dict(
        service=chain["service"], port=chain["slot"], basis=chain["basis"], fixed_handle=end, legs=out
    )


def verify_water(m, frame, chains):
    for c in chains:
        for h, a, b, i in c["legs"]:
            r = frame[h]
            old = m["frame"][h]
            require(
                r["fields"]["SYSTYPE"] == old["fields"]["SYSTYPE"]
                and r["fields"]["DNDIAMETER"] == old["fields"]["DNDIAMETER"]
                and r["fields"]["FLOWDIR"] == old["fields"]["FLOWDIR"],
                "管径、流向或系统被改变",
            )
            lo, hi = pipe_ends(r)
            points = [frame[k]["geometry"]["lo"] for k in (a, b)]
            require(all(min(math.dist(t, q) for q in points) <= TOL for t in (lo, hi)), "投影断口 " + h)
            for pt in (lo, hi):
                nodes = [
                    j
                    for j, v in frame.items()
                    if v["kind"] == "pipe_fitting" and math.dist(v["geometry"]["lo"], pt) <= TOL
                ]
                require(len(nodes) == 1 and nodes[0] in (a, b), "新端点与其他水节点重合或断开 " + h)
            for j in (a, b):
                pt = frame[j]["geometry"]["lo"]
                touching = set()
                for k, v in frame.items():
                    if (
                        v["kind"] == "pipe"
                        and min(math.dist(pt, pt2) for pt2 in v["geometry"].values()) <= TOL
                    ):
                        touching.add(k)
                expected = {
                    n["handle"] for n in m["rows"][j]["neighbors"] if n["basis"] == "water_node_xyz"
                }
                require(touching == expected, "投影管件连接数量或身份变化 " + j)


def move(m, fcu, dx, dy):
    h = handle(fcu)
    require(
        all(type(v) in (int, float) and abs(v) <= 10000 and round(v, 3) == v for v in (dx, dy))
        and math.hypot(dx, dy) > 0.01,
        "位移须非零，单轴不超过 10000 mm，精度到 0.001 mm",
    )
    entry = m["rows"].get(h)
    require(
        entry and entry["kind"] == "fcu" and set(entry["ports"]) == {"2", "3", "4"},
        "需要已核实三端的单台盘管",
    )
    z = entry["zone"]
    net = network(m, z)
    require(h == net["report"]["root"], "非本区供风设备")
    matrix = deepcopy(m["frame"])
    delta = [float(dx), float(dy), 0.0]
    chain = []
    blocking = []
    node = h
    while node not in net["ducts"]:
        chain.append(node)
        shift(matrix[node], delta)
        children = [j for j in net["graph"][node] if j != net["parent"][node]]
        require(len(children) == 1 and len(chain) <= 4, "设备与首段之间不是唯一柔接")
        node = children[0]
    require(
        [matrix[j]["kind"] for j in chain]
        in (["fcu", "flange", "flex", "flange"], ["fcu", "flange", "flex"]),
        "非已测柔接族",
    )
    r = matrix[node]
    slot = slot_for(r, chain[-1])
    key = coord(r, slot)
    g = r["geometry"]
    a = g[key]
    b = g["END" if key == "START" else "START"]
    u = direction(a, b)
    A = add(a, delta)
    transverse = math.dist(delta, [v * dot(u, delta) for v in u])
    signed = round(dot(u, vec(A, b)), 6)
    if transverse > TOL:
        blocking.append(node + " 偏离原轴线，须加弯或平移下游")
    if signed <= TOL:
        blocking.append(node + " 越过或到达送风固定端")
    elif signed < 100:
        blocking.append(node + " 余长小于试件预警值 100 mm")
    g[key] = A
    chains = [water_chain(m, h, s) for s in ("2", "3")]
    require(not set(chains[0]["chain"]) & set(chains[1]["chain"]), "供回意外同点")
    water = [water_project(m, matrix, c, delta, blocking) for c in chains]
    edits = fields_delta(m["frame"], matrix)
    changed = sorted({e["handle"] for e in edits})
    if not blocking:
        require(network(m, z, matrix)["report"]["total_m3h"] == net["report"]["total_m3h"], "风量变化")
        verify_water(m, matrix, chains)
    result = dict(
        version=VERSION,
        source=m["source"],
        source_sha256=m["sha256"],
        fcu=h,
        zone=z,
        delta_mm=delta,
        air=dict(
            moving=chain,
            duct=node,
            original_mm=round(math.dist(a, b), 6),
            signed_after_mm=signed,
            transverse_mm=round(transverse, 6),
            moving_end=A,
            fixed_end=b,
        ),
        water=water,
        blocking=blocking,
        geometric_check=not blocking,
        native_handles=changed,
        protected_top_count=len(m["rows"]) - len(changed),
        edits=edits if not blocking else [],
        can_write=False,
        scope="轴向、同标高移动推演；水管包围盒仅用于已证实直轴段。未核碰撞、设备检修、原生自动重接、专业标注及水力。不用于写入。",
    )
    return {**result, "plan_sha256": fingerprint(result)}
