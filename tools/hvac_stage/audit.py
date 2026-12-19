"""Cross-check saved evidence, independently of the producer's 'ok' flags."""

import collections
import json
import math
import re

from eng import require

from .floor import parse
from .store import (
    BASE,
    case,
    closed,
    index,
    number,
    regular,
    sha,
    short_id,
    trusted,
    xyz,
)

AIR = "H10/核验/风系统端口映射.json"
READ = "H10/核验/天正重开回读.json"
REPORT = "H10/核验/原图与交付核对.json"
H10 = "gz-5f-h10"


def snapshot(arg):
    if arg == {"case": H10}:
        return case(AIR), case(READ), True
    closed(arg, ["air", "readback"])
    require(len(json.dumps(arg, ensure_ascii=False)) < 2_000_000, "快照过大")
    return arg["air"], arg["readback"], False


def _ids(arr):
    require(
        type(arr) is list and len(arr) <= 5000 and len(set(arr)) == len(arr), "选集重复或数据格式错误"
    )
    return set(arr)


def selected(row, expected):
    require(
        _ids(row["expected"]) == _ids(row.get("selected", row.get("keys"))) == expected
        and row["passed"] is True
        and row["message"].strip() in ("所选系统无连接错误。", "所选系统无连接错误"),
        "系统选择、提示或预期成员不符",
    )


def walk(adj, start):
    parent = {start: None}
    queue = [start]
    for x in queue:
        for y in adj[x]:
            if y not in parent:
                parent[y] = x
                queue.append(y)
    require(
        set(parent) == set(adj) and sum(len(s) for s in adj.values()) == 2 * (len(adj) - 1),
        "不是独立连通树，或有回路",
    )
    return parent


def native_audit(arg, limit=5.0):
    number(limit, "比较风速", 0, 50)
    A, R, locked = snapshot(arg)
    try:
        return _audit(A, R, locked, limit)
    except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
        raise ValueError("快照缺字段、端点或类型错误；不推断未知对象") from exc


def _audit(A, R, locked, limit):
    origin = xyz(A["origin_for_local_coordinates_mm"])
    require(origin == xyz(R["origin_for_local_coordinates_mm"]) and R["unit"] == 4, "坐标基准或单位不同")
    raw = A["raw"]
    zones = A["groups"]
    st = R["st"]
    wet = st["water"]
    ports = st["ports"]
    require(0 < len(raw) <= 5000 and 0 < len(wet) <= 5000 and 0 < len(zones) <= 50, "检查快照大小")
    require(
        set(zones) == set(R["air"]) == set(ports) and not set(raw) & set(wet),
        "对象句柄或系统重复、分区不符",
    )
    for pool in (raw, wet):
        for h, t in pool.items():
            require(re.fullmatch("[0-9A-F]{1,16}", h) and t["handle"] == h, "句柄不匹配")
    if not locked:
        require(
            all(
                isinstance(R.get(k), str) and re.fullmatch("[a-f0-9]{64}", R[k])
                for k in ("sha256", "source_sha")
            ),
            "缺少源图/回读版本标识",
        )
    if locked:
        require(
            R["sha256"] == index()["dwg_sha256"] and R["source_sha"] == index()["original_sha256"],
            "图纸版本不符",
        )
    require(
        R["read_only"] is True
        and st["air_unchanged"] is True
        and R["ok"] is True
        and set(st["linked"]) == set(zones)
        and all(t is True for t in st["linked"].values()),
        "缺少重开或完整接管证据",
    )
    all_seen = set()
    summ = []
    fcus = set()
    high = []
    airlen = 0
    points = 0
    dn_per_zone = {}
    rooms = {}
    zone_flow = {}
    for g, z in zones.items():
        short_id(g)
        hs = _ids(z["all"])
        require(hs <= raw.keys() and not hs & all_seen, "风区重叠或缺对象")
        selected(R["air"][g], hs)
        all_seen |= hs
        root = z["fcu"]
        fcus.add(root)
        machine = raw[root]
        require(
            machine["RUNTIME"] == 8
            and machine["S4"] == "风机盘管"
            and xyz(machine["PT0"]) == xyz(z["pt"])
            and set(machine["links"]) == {"4"},
            "盘管类型、位置或风口关联异常",
        )
        graph = {}
        vents = set()
        acc = collections.Counter()
        pipes = set()
        zone_flow[g] = collections.Counter()
        for h in sorted(hs):
            t = raw[h]
            kind = t["RUNTIME"]
            require(
                type(kind) in (int, float) and kind in (1, 2, 4, 5, 6, 8, 9, 11), "未识别的风侧原生类别"
            )
            cl = (
                "TCH_DBHVACDUCT"
                if kind == 1
                else ("TCH_DBHEQUIPMENT" if kind in (6, 8, 11) else "TCH_DBHFITTING")
            )
            require(t["class"] == cl, "代理或类别不符")
            require(kind == 8 or t["S3"] == "送风", "非送风介质")
            if kind == 11:
                require(t["links"] == {} and t["S4"] == "风口", "定位样件应单独以末段核对")
                vents.add(h)
                continue
            near = set(t["links"].values())
            require(
                len(near) == len(t["links"])
                and all(k in hs and k != h and h in raw[k]["links"].values() for k in near),
                "缺少双向端口或连接跨区：" + h,
            )
            require(
                (len(near) == 3 if kind == 5 else len(near) in (1, 2))
                and (kind != 8 or root == h)
                and (len(near) != 1 or kind in (1, 8)),
                "风侧三通或末端度数异常：" + h,
            )
            graph[h] = near
            if kind == 1:
                pipes.add(h)
                span_mm = math.dist(xyz(t["START"]), xyz(t["END"]))
                require(span_mm > 0, "零长风管")
                airlen += span_mm
                q = number(t["R27"], "风量")
                v = q * 1e6 / (3600 * number(t["R2"], "风管宽") * number(t["R3"], "风管高"))
                if v > limit:
                    high.append(
                        dict(
                            zone=g,
                            handle=h,
                            velocity_ms=round(v, 4),
                            kind="short" if h in z["upstream"] else "duct",
                        )
                    )
        require(
            root in graph and all(graph[h] <= graph.keys() for h in graph), "风区缺设备或端口指向风口"
        )
        parent = walk(graph, root)
        ends = set()
        counted = set()
        total = 0
        require(
            len(_ids(z["upstream"])) >= 2
            and z["upstream"][:2] == [root, machine["links"]["4"]]
            and all(x in graph and y in graph[x] for x, y in zip(z["upstream"], z["upstream"][1:])),
            "设备接头关联不符",
        )
        for route in z["segments"]:
            h = route["terminal"]
            q = number(route["flow"], "分风量")
            seq = route["ducts"]
            leaf = seq[-1]
            require(
                h in vents - counted and raw[h]["R27"] == q and leaf in pipes and len(graph[leaf]) == 1,
                "重复风口、风量或末段异常",
            )
            xyz(raw[h]["PT0"])
            counted.add(h)
            ends.add(leaf)
            total += q
            pt = raw[h]["PT0"]
            start = raw[leaf]["START"]
            end = raw[leaf]["END"]
            ab = [y - x for x, y in zip(start[:2], end[:2])]
            den = sum(x * x for x in ab)
            require(den > 0, "仅支持平面分风支路")
            u = sum(x * (y - z0) for x, y, z0 in zip(ab, pt, start)) / den
            require(
                -0.001 <= u <= 1.001 and math.dist(pt[:2], [start[i] + ab[i] * u for i in (0, 1)]) < 0.5,
                "分风点偏离所属末段：" + h,
            )
            rid = short_id(str(route["room"]), "分风房号")
            require(rooms.setdefault(rid, g) == g, "同一房号跨区")
            zone_flow[g][rid] += q
            path = []
            j = leaf
            while j is not None:
                if j in pipes:
                    path.append(j)
                    acc[j] += q
                j = parent[j]
            require(path[::-1] == seq, "风路顺序或分叉错误：" + h)
        require(
            counted == vents
            and ends == {h for h in pipes if len(graph[h]) == 1}
            and pipes == set(acc) == set(z["ducts"])
            and all(acc[h] == raw[h]["R27"] == z["ducts"][h] for h in pipes)
            and total == z["flow"],
            "风量不守恒或有未使用支路：" + g,
        )
        points += len(vents)
        summ.append(dict(zone=g, supply_m3h=total, selected=len(hs), terminals=len(vents)))
    require(all_seen == set(raw), "存在未归属的风侧对象")
    wp = {h for h, t in wet.items() if t["kind"] == "TCH_PIPE"}
    selected(R["water"], wp | fcus)
    if "keys" in R["water"]:
        require(_ids(R["water"]["keys"]) == wp | fcus, "水网选集键不符")
    sides = {}
    water_seen = set()
    port_uids = set()
    for k, typ in [("S", "空冷供水"), ("R", "空冷回水")]:
        hyd = R["hyd"][k]
        rows = hyd["rows"]
        coords = {}
        require(set(hyd["ends"]) == set(zones), "分支和设备不一一对应")
        adj = collections.defaultdict(set)
        edges = {}
        length = 0
        flow = collections.Counter()
        branches = {}
        for h, t in wet.items():
            if t["kind"] == "TCH_PIPEFITTING" and t["layer"] in ("PIPE-" + typ, "VPIPE-" + typ):
                p = xyz(t["lo"])
                require(p == xyz(t["hi"]) and p not in coords, "重合或非点状水节点")
                coords[p] = t
                water_seen.add(h)
        for e in rows:
            h = e["handle"]
            t = wet[h]
            a, b = xyz(e["start"]), xyz(e["end"])
            span_mm = math.dist(a, b)
            require(
                h not in water_seen
                and h in wp
                and t["SYSTYPE"] == e["service"] == typ
                and t["layer"] in ("PIPE-" + typ, "VPIPE-" + typ),
                "水侧系统字段、图层或重复管段：" + h,
            )
            require(
                a != b
                and a in coords
                and b in coords
                and sum(i != j for i, j in zip(a, b)) == 1
                and sorted([a, b]) == [xyz(t["lo"]), xyz(t["hi"])],
                "水管缺节点、投影相交或标高不同：" + h,
            )
            require(
                abs(number(t["LENGTH"], "管长") - span_mm) < 0.16
                and t["LENGTH"] == e["length"]
                and number(t["DNDIAMETER"], "DN") == e["dn"],
                "水管长度或尺寸不匹配：" + h,
            )
            require(
                t["FLOWDIR"] == e["field"] == e["direction"] == ("起点->终点" if a < b else "终点->起点"),
                "流向字段异常：" + h,
            )
            require(b not in adj[a], "重叠管道")
            adj[a].add(b)
            adj[b].add(a)
            edges[h] = (a, b)
            length += t["LENGTH"]
            water_seen.add(h)
        require(set(coords) == set(adj), "水侧孤立管件")
        tee = 0
        for p, t in coords.items():
            degree = len(adj[p])
            require(
                degree == t["INUMBER"]
                and {1: "堵头", 2: "弯头", 3: "三通"}.get(degree) == t["FITTINGTYPE"],
                "水管件类型或度数异常",
            )
            tee += int(degree == 3)
        for g, o in hyd["ends"].items():
            route = o["route"]
            port = xyz(o["port"])
            h = ports[g][k.lower()]
            require(
                h not in port_uids and (route[-1] if k == "S" else route[0]) == h and len(adj[port]) == 1,
                "盘管水口接错或重复：" + g,
            )
            port_uids.add(h)
            require(
                len(set(route)) == len(route)
                and all(edges[u][1] == edges[v][0] for u, v in zip(route, route[1:])),
                "水侧路径不连续",
            )
            require((edges[h][1] if k == "S" else edges[h][0]) == port, "水口未落在端部")
            q = number(o["q"], "支路水量")
            require(q == R["hyd"]["S"]["ends"][g]["q"], "供回流量不同")
            require(
                dn_per_zone.setdefault(g, wet[h]["DNDIAMETER"]) == wet[h]["DNDIAMETER"],
                "供回接管 DN 不同，超出本模板",
            )
            branches[g] = port
            for step in route:
                flow[step] += q
        free = {pt for pt, v in adj.items() if len(v) == 1} - set(branches.values())
        require(len(free) == 1 and len(set(branches.values())) == len(zones), "管路有未解释盲端")
        root = next(iter(free))
        walk(adj, root)
        require(
            all(
                (edges[x["route"][0]][0] if k == "S" else edges[x["route"][-1]][1]) == root
                for x in hyd["ends"].values()
            ),
            "水根错误",
        )
        require(
            set(flow) == set(edges)
            and all(abs(flow[e["handle"]] - e["allowance_m3h"]) < 0.0001 for e in rows),
            "支路流量分配不符",
        )
        require(tee == hyd["tee"] and abs(length / 1000 - hyd["length_m"]) < 0.0001, "水路汇总不符")
        sides[k] = dict(segments=len(rows), tees=tee, length_m=round(length / 1000, 5))
    require(water_seen == set(wet), "存在未使用水路对象")
    if locked:
        m = parse({"case": H10})
        require(set(zone_flow) == {z["id"] for z in m["zones"]}, "主数据分区不同")
        for z in m["zones"]:
            g = z["id"]
            require(
                dn_per_zone[g] == z["water_dn"]
                and {int(r["id"].split("-")[-1]): r["flow_m3h"] for r in z["rooms"]}
                == {int(k): v for k, v in zone_flow[g].items()},
                "主数据与分支不符",
            )
    return dict(
        evidence="registered" if locked else "untrusted_input",
        network_consistent=True,
        air_objects=len(raw),
        air_ducts=sum(t["RUNTIME"] == 1 for t in raw.values()),
        water_objects=len(wet),
        water_pipes=len(wp),
        air_straight_m=round(airlen / 1000, 5),
        diffusers=points,
        fcus=len(fcus),
        water_selected=len(wp | fcus),
        water=sides,
        zones=summ,
        velocity_screen_ms=limit,
        exceedances=high[:40],
        exceedance_count=len(high),
        scope="只读核验 T30 回读快照，不是本次操作 CAD。仅支持单供单回、轴对齐、带明确节点的样件。连通不等于水力平衡、噪声、选型或规范合格。",
    )


def verify_release(name):
    require(name == H10, "该登记项没有完整的 H10 格式证据")
    meta = index()
    dwg = trusted("H10/sample-floor.dwg")
    src = regular(BASE / "projects/SampleProject/building.dwg")
    needsha = sha(src)
    report = case(REPORT)
    r = case(READ)
    require(
        needsha == report["original_sha256"] == meta["original_sha256"]
        and sha(dwg) == r["sha256"] == report["drawing_sha256"],
        "DWG 与证据不符",
    )
    names = set()
    manifest = trusted("H10/SHA256.txt").read_text("utf-8-sig")
    for line in manifest.splitlines():
        h, file = line.split("  ", 1)
        rel = "H10/" + file
        require(rel not in names and sha(trusted(rel)) == h, "文件丢失或摘要不符")
        names.add(rel)
    require(names == set(meta["stages"]["H10"]["assets"]) - {"H10/SHA256.txt"}, "交付清单不完整")
    import pymupdf as pm

    pdf = trusted("H10/H10-五层风水套图.pdf")
    require(sha(pdf) == report["pdf_sha256"], "打印版变更")
    with pm.open(pdf) as book:
        require(
            len(book) == 4
            and all(
                abs(p.rect.width - 2384) < 2
                and abs(p.rect.height - 1684) < 2
                and (
                    "五层空调送风与冷冻水综合平面",
                    "五层空调送风平面及风量分配",
                    "五层冷冻水供回水及盘管接管平面",
                    "五层暖通综合与原建筑标注套图",
                )[i - 1]
                in p.get_text()
                and f"H10 - {i:02d}" in p.get_text()
                and "非施工图" in p.get_text()
                for i, p in enumerate(book, 1)
            ),
            "图幅或版本标志异常",
        )
    csv_check = verify_tables(case(AIR), r, parse({"case": name}))
    model = native_audit({"case": name})
    require(
        model["air_objects"] == report["air_native"]
        and model["water_objects"] == report["water_native"]
        and r["st"]["count"] == report["new_count"]
        and set(r["states"]) == set(report["layer_states"]),
        "图册与复核记录不一致",
    )
    return dict(
        integrity=True,
        csv_checked=csv_check,
        files=len(names),
        dwg_sha256=r["sha256"],
        pdf_pages=4,
        states=r["states"],
        archived_source_handles=report["source_match"],
        drawing_top_level=report["new_count"],
        network=model,
        engineering_clearance=False,
        open_items=[
            "未定型盘管和短接",
            "新风、回流与凝水",
            "完整压力、热湿及净空",
            "未接楼层外立管及消防专项",
        ],
        scope="本次核对登记副本、清单、PDF 内容及回读网络。原实体另调 compare_dwg_base 重新读取。",
    )


def verify_tables(A, R, m):
    """Cross-check H10 WCS schedules against local, unrounded readback coordinates."""
    import csv

    origin = A["origin_for_local_coordinates_mm"]

    def close(got, expected, tol=0.001):
        return abs(float(got) - expected) <= tol

    def pos(cols, p):
        return len(cols) == 3 and all(close(v, b + a, 0.15) for v, b, a in zip(cols, p, origin))

    def read_rows(name, key, expected):
        with trusted("H10/" + name).open(encoding="utf-8-sig", newline="") as f:
            stream = csv.reader(f)
            next(stream)
            rows = list(stream)
        out = {r[key]: r for r in rows}
        require(len(out) == len(rows) and set(out) == set(expected), "明细缺失、重复或句柄异常：" + name)
        return out

    units = read_rows("七区设备与接口.csv", 0, A["groups"])
    for g, row in units.items():
        z = A["groups"][g]
        f = A["raw"][z["fcu"]]
        ports = R["st"]["ports"][g]
        mz = next(t for t in m["zones"] if t["id"] == g)
        require(
            row[1] == f["S5"]
            and float(row[4]) == z["flow"]
            and int(row[5]) == sum(t["fresh_m3h"] for t in mz["rooms"])
            and int(row[6]) == len(z["segments"])
            and close(row[8], mz["allowance_m3h"])
            and row[9] == "DN" + str(mz["water_dn"]),
            "设备或风水量不符：" + g,
        )
        require(
            pos(row[10:13], z["pt"])
            and row[13:17] == [z["fcu"], f["links"]["4"], ports["s"], ports["r"]]
            and int(row[17]) == len(z["all"]),
            "设备位置、端口或选集错误：" + g,
        )
    ducts = {h: g for g, z in A["groups"].items() for h in z["ducts"]}
    air = read_rows("核验/送风直管52段.csv", 1, ducts)
    for h, row in air.items():
        t = A["raw"][h]
        v = t["R27"] * 1e6 / 3600 / t["R2"] / t["R3"]
        require(
            row[0] == ducts[h]
            and list(map(float, row[3:6])) == [t["R2"], t["R3"], t["R27"]]
            and close(row[6], v)
            and close(row[7], math.dist(t["START"], t["END"]) / 1000)
            and pos(row[8:11], t["START"])
            and pos(row[11:14], t["END"]),
            "风管明细有误：" + h,
        )
    pipes = {r["handle"]: r for side in R["hyd"].values() for r in side["rows"]}
    water = read_rows("核验/冷冻水管54段.csv", 1, pipes)
    for h, row in water.items():
        t = pipes[h]
        require(
            row[0] == t["service"]
            and row[2] == "DN" + str(int(t["dn"]))
            and close(row[3], t["allowance_m3h"], 0.00001)
            and close(row[4], t["length"] / 1000)
            and pos(row[5:8], t["start"])
            and pos(row[8:11], t["end"])
            and row[11] == t["direction"],
            "水管明细有误：" + h,
        )
    return dict(equipment=len(units), ducts=len(air), pipes=len(water), coordinate_tolerance_mm=0.15)
