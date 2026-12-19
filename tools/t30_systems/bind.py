"""Build physical paths from the independent disk reader. Only then align a ledger in WCS."""

from collections import defaultdict
from copy import deepcopy
import math
import csv
from eng import require, water
from hvac_stage import floor
from hvac_stage.store import closed, trusted, case
from t30_local.model import fingerprint, valid_hash
from t30_disk import store, query, evidence
from t30_engine import air
from . import VERSION

H10 = "gz-5f-h10"
H10_SHA = "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397"


def series(curves):
    if not curves or any(c is None for c in curves):
        return None
    require(all(len(c) == 24 for c in curves), "缺少同日逐时值")
    return [math.fsum(day) for day in zip(*curves, strict=True)]


def peak(profile):
    if profile is None:
        return None
    q = max(profile)
    return dict(kw=round(q, 6), hours=[i for i, v in enumerate(profile) if abs(q - v) < 1e-8])


def rows_of(name):
    with trusted("H10/核验/" + name).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
        by = {item["句柄"]: item for item in rows}
        require(len(rows) == len(by), "重复明细句柄")
        return by


def bind(index, master, source, reference=False):
    s = index["summary"]
    master = floor.parse(deepcopy(master))
    require(master.get("origin_mm") is not None, "必须给本层 WCS 平移基准")
    m, trees, proof = evidence.projection_basis(index)
    raw = index["rows"]
    zids = {z["id"] for z in master["zones"]}
    require(
        len(trees) == len(zids) and all(raw[h]["kind"] == "fcu" for h in trees),
        "盘管分区与台账数量不一致",
    )
    origin = master["origin_mm"]
    units = {}
    terms = {}
    systems = {}
    routes = {}
    ducts = {}
    pipes = {}
    connected = set()
    services = defaultdict(set)
    selected = set()
    owners = set()

    def wcs(a):
        return [x + y for x, y in zip(a, origin, strict=True)]

    def match(pt, candidates):
        ids = [h for h in candidates if math.dist(raw[h]["geometry"]["PT0"], wcs(pt)) <= 0.15]
        require(len(ids) == 1 and ids[0] not in selected, "无唯一 WCS 对应或已占用：" + str(pt))
        selected.add(ids[0])
        return ids[0]

    for z in master["zones"]:
        name = z["id"]
        require(
            "equipment_mm" in z and all(r.get("terminals") for r in z["rooms"]),
            "缺盘管或风口定位：" + name,
        )
        unit = match(z["equipment_mm"], trees)
        units[unit] = name
        g = trees[unit]
        r = raw[unit]
        net = air.network(m, unit)
        connected.update(net["rows"])
        require(not owners.intersection(net["rows"]), "风系统重叠")
        owners.update(net["rows"])
        if reference:
            require(r["fields"]["S5"] == "FCU-" + name + "-待选", "H10 代号和坐标指向不同分区")
        paths = {}
        rids = []
        for room in z["rooms"]:
            for terminal in room["terminals"]:
                t = match(terminal["point_mm"], g["terminals"])
                rids.append(t)
                row = g["terminals"][t]
                require(abs(terminal["flow_m3h"] - row["flow_m3h"]) < 1e-5, "点位和台账风量不同 " + t)
                route = net["paths"][t]
                require(len(route) == len(set(route)) and route[0] == unit, "重复路径")
                parts = [h for h in route[1:] if h not in net["ducts"]]
                data = dict(
                    zone=name,
                    room=room["id"],
                    terminal=t,
                    flow_m3h=row["flow_m3h"],
                    terminal_wcs=raw[t]["geometry"]["PT0"],
                    ducts=list(row["ducts"]),
                    parts=parts,
                    route=route + [t],
                )
                paths[t] = data
                terms[t] = data
        require(set(rids) == set(g["terminals"]), "台账遗漏风口：" + name)
        require(
            abs(math.fsum(t["flow_m3h"] for t in paths.values()) - g["total_m3h"]) < 1e-5, "风量不平衡"
        )
        first = next(h for h in net["order"] if h in net["ducts"])
        for h in sorted(net["ducts"]):
            ref = raw[h]
            a = ref["geometry"]["START"]
            b = ref["geometry"]["END"]
            q = ref["fields"]["R27"]
            w, height = proof[h]["value"]
            users = sorted(net["loads"][h])
            rooms = sorted({paths[t]["room"] for t in users})
            role = "connection" if h == first else "main" if len(users) > 1 else "branch"
            require(
                abs(math.fsum(terms[t]["flow_m3h"] for t in users) - q) <= 0.00001, "下游重算不符：" + h
            )
            require(w > 0 and height > 0 and h not in ducts, "错误截面或重复管段")
            if h == first and "throat_mm" in z:
                require([w, height] == z["throat_mm"], "台账与设备喉口不一致")
            ducts[h] = dict(
                handle=h,
                zone=name,
                terminals=users,
                rooms=rooms,
                start=a,
                end=b,
                role=role,
                flow_m3h=q,
                width_mm=w,
                height_mm=height,
                length_m=math.dist(a, b) / 1000,
                section_basis=proof[h]["basis"],
                limit_ms=z.get("main_ms" if role != "branch" else "branch_ms"),
            )
        qwater = query.water(index, unit)["water"]
        routes[name] = qwater
        for slot, arm in qwater.items():
            connected.update(arm["path"])
            services[slot].add(arm["root_candidate"])
            require(set(arm["attached_fcus"]) == set(trees), "非同一对供回水干管")
            if "water_dn" in z:
                require(
                    raw[arm["pipe"]]["fields"]["DN_LABEL"] == "DN" + str(z["water_dn"]),
                    "设备口 DN 标签不同 " + name,
                )
            for seg in arm["segments"]:
                h = seg["handle"]
                a, b = [raw[h]["geometry"][k] for k in ("START", "END")]
                if not seg["start_to_end"]:
                    a, b = b, a
                require(
                    math.dist(a, raw[seg["from_node"]]["geometry"]["PT0"]) <= 0.15
                    and math.dist(b, raw[seg["to_node"]]["geometry"]["PT0"]) <= 0.15,
                    "水路方向与对应端点不同 " + h,
                )
                row = dict(
                    handle=h,
                    slot=slot,
                    service=arm["system"],
                    inlet=seg["from_node"],
                    outlet=seg["to_node"],
                    start=a,
                    end=b,
                    forward=seg["start_to_end"],
                    dn_label=seg["dn_label"],
                    length_m=seg["length_mm"] / 1000,
                )
                old = pipes.setdefault(h, dict(**row, zones=[]))
                require(
                    all(old[k] == v for k, v in row.items()) and name not in old["zones"],
                    "共享管段重复、方向不一或跨系统",
                )
                old["zones"].append(name)
        systems[name] = dict(
            handle=unit,
            tag=r["fields"].get("S5"),
            terminals=sorted(paths),
            first_duct=first,
            flow_m3h=g["total_m3h"],
            tees=g["tees"],
            water_pair={k: v["pipe"] for k, v in qwater.items()},
            profile=series([item.get("hourly_kw") for item in z["rooms"]]),
            allowance_m3h=z.get("allowance_m3h"),
            room_ids=sorted(a["id"] for a in z["rooms"]),
        )
    require(
        set(services) == {"2", "3"}
        and all(len(v) == 1 for v in services.values())
        and set(raw) == connected,
        "存在未覆盖构件或多对供回根",
    )
    roots = {slot: next(iter(keys)) for slot, keys in services.items()}
    for p in pipes.values():
        p["zones"].sort()
    # Compress the two different device-side cap nodes to one terminal for the independent graph checker.
    eq = {arm["cap"]: systems[name]["handle"] for name, pair in routes.items() for arm in pair.values()}
    require(len(eq) == 2 * len(units), "接管点复用")
    tags = {roots["2"]: "supply_root", roots["3"]: "return_root", **{h: "terminal" for h in units}}
    edges = []
    for h, r in raw.items():
        if r["kind"] != "pipe_fitting" or h in tags or h in eq:
            continue
        require(len(r["ports"]) in (2, 3), "存在其他单端件")
        tags[h] = "tee" if len(r["ports"]) == 3 else "junction"
    for h, p in pipes.items():
        a, b = p["inlet"], p["outlet"]
        edges.append(
            {
                "from": eq.get(a, a),
                "to": eq.get(b, b),
                "system": "supply" if p["slot"] == "2" else "return",
            }
        )
    graph = dict(nodes=[dict(id=h, type=k) for h, k in sorted(tags.items())], edges=edges)
    top = water(graph)
    require(not top["issues"], "水网校核发现：" + str(top["issues"][:3]))
    ctx = dict(
        source=source,
        sha256=s["sha256"],
        master=master,
        master_sha256=fingerprint(master),
        summary=floor.summarize(master),
        units=units,
        zones=systems,
        outlets=terms,
        ducts=ducts,
        pipes=pipes,
        water_paths=routes,
        roots=roots,
        topology=top,
        graph=graph,
        scope="仅核一层、同一对供回和盘管送风。风口为平面定位，供回由服务和端面互指推演，不代替工程审查。",
    )
    if reference:
        ctx["crosscheck"] = validate_tables(ctx)
    return ctx


def validate_tables(net):
    air_rows = rows_of("送风直管52段.csv")
    water_rows = rows_of("冷冻水管54段.csv")
    require(
        air_rows.keys() == net["ducts"].keys() and water_rows.keys() == net["pipes"].keys(),
        "明细和管段句柄不同",
    )
    maxgap = 0
    max_l = 0
    max_q = 0
    conflicts = []
    history = case("H10/核验/天正重开回读.json")
    require(history["sha256"] == net["sha256"], "回读证据不同版")
    reference = history["st"]["water"]
    for group, table in [("ducts", air_rows), ("pipes", water_rows)]:
        for h, item in table.items():
            r = net[group][h]
            water_side = group == "pipes"
            pre = "顺流" if water_side else ""
            for label, xy in [("起", "start"), ("止", "end")]:
                xyz = [
                    float(item[(pre if axis == "X" else "") + label + axis + " mm"]) for axis in "XYZ"
                ]
                gap = math.dist(r[xy], xyz)
                maxgap = max(maxgap, gap)
                require(gap <= 0.15, "端点或流向不同 " + h)
            max_l = max(max_l, abs(float(item["长m"]) - r["length_m"]))
            require(max_l <= 0.00015, "长度不匹配：" + h)
            if water_side:
                q = math.fsum(net["zones"][z]["allowance_m3h"] for z in r["zones"])
                max_q = max(max_q, abs(q - float(item["水量预留m³/h"])))
                require(
                    max_q <= 1.1e-6
                    and r["zones"] == sorted(item["下挂盘管"].split(" / "))
                    and item["天正系统"] == r["service"]
                    and item["公称试径"] == r["dn_label"],
                    "水路方向、服务范围、预留量或标签冲突 " + h,
                )
                field = item["天正流向字段"]
                expected = "起点->终点" if r["forward"] else "终点->起点"
                require(
                    reference[h]["FLOWDIR"] == field
                    and field in ("起点->终点", "终点->起点")
                    and reference[h]["DNDIAMETER"] == float(r["dn_label"][2:]),
                    "原回读字段与明细不同 " + h,
                )
                r["flowdir_recorded"] = field
                r["flowdir_if_disk_order"] = expected
                r["requires_direction_review"] = expected != field
                if expected != field:
                    conflicts.append(
                        dict(
                            handle=h,
                            zones=r["zones"],
                            system=r["service"],
                            disk_first=r["start"] if r["forward"] else r["end"],
                            disk_second=r["end"] if r["forward"] else r["start"],
                            required_from=r["inlet"],
                            required_to=r["outlet"],
                            historical_flowdir=field,
                            if_disk_order=expected,
                        )
                    )
            else:
                require(
                    r["zone"] == item["分区"]
                    and r["flow_m3h"] == float(item["试排风量m³/h"])
                    and [r["width_mm"], r["height_mm"]]
                    == [float(item["净宽mm"]), float(item["净高mm"])],
                    "风量或宽高与明细不符 " + h,
                )
                r["section_basis"] = "neighbour_inference_and_H10_reopened_schedule"
    return dict(
        ducts=len(air_rows),
        pipes=len(water_rows),
        flow_direction_schedule=len(water_rows),
        matched_if_disk_order=len(water_rows) - len(conflicts),
        flowdir_ambiguities=conflicts,
        max_xyz_difference_mm=round(maxgap, 6),
        max_length_difference_mm=round(max_l * 1000, 6),
        max_water_difference_m3h=round(max_q, 10),
        scope="按供回服务重建后核对登记明细。FLOWDIR 参数与文件第一端到第二端解读有分歧时，保留两套值，须实核；不可按包围盒直接断言顺逆流。",
    )


def build(source, expected_sha256, master=None):
    valid_hash(expected_sha256)
    registered = source == H10 and master is None
    if registered:
        require(expected_sha256 == H10_SHA, "示例项目五层登记 SHA 不符")
        master = case("master.json")
    else:
        declared = None
        if type(master) is dict and "ledger" in master:
            closed(master, ["ledger", "model_sha256"])
            declared = valid_hash(master["model_sha256"])
            master = master["ledger"]
        require(
            type(master) is dict and "case" not in master and "source_sha256" in master,
            "新图需要独立楼层台账及底图摘要；不自动借用旧数据",
        )
        base = valid_hash(master["source_sha256"])
        if expected_sha256 == H10_SHA:
            require(base == case("master.json")["source_sha256"], "H10 项目底图摘要不同")
        if declared is not None:
            require(declared == expected_sha256, "台账指定的模型版本与当前 DWG 不一致")
        elif expected_sha256 != H10_SHA:
            require(
                base == expected_sha256,
                "底图与模型不是同一文件时传 {ledger,model_sha256} 明确声明模型指纹",
            )
    if registered:
        require(
            master["source_sha256"] == case("H09/核验/原图与输入摘要.json")["hashes"]["plan.dwg"],
            "楼层建筑底图摘要不同",
        )
    return bind(store.load(source, expected_sha256), master, source, registered)


def describe(ctx):
    result = dict(
        version=VERSION,
        source=ctx["source"],
        sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        base_sha256=ctx["master"]["source_sha256"],
        summary=ctx["summary"],
        topology=ctx["topology"],
        roots=ctx["roots"],
        crosscheck=ctx.get("crosscheck"),
        zones={z: {k: v for k, v in r.items() if k != "profile"} for z, r in ctx["zones"].items()},
        rooms={
            t: {k: v for k, v in r.items() if k in ("room", "flow_m3h", "zone")}
            for t, r in ctx["outlets"].items()
        },
        duct_count=len(ctx["ducts"]),
        pipe_count=len(ctx["pipes"]),
        dn_labels=sorted({p["dn_label"] for p in ctx["pipes"].values()}),
        can_write=False,
        engineering_clearance=False,
        scope=ctx["scope"],
    )
    return dict(**result, report_sha256=fingerprint(result))
