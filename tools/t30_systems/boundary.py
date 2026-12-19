"""Room/return paths, and coincident cooling and heat rejection on a declared one-day boundary."""

import math
from collections import defaultdict
from eng import require
from hvac_stage.store import closed, short_id, number, case
from t30_local.model import fingerprint
from . import VERSION
from .bind import peak, series, H10, H10_SHA


def _rate(value):
    return number(value, "风量 m³/h", 0, 1e6, True)


def _sum(vals):
    vals = list(vals)
    return math.fsum(vals) if vals and None not in vals else None


def _q24(values):
    require(type(values) is list and len(values) == 24, "同一时区、同一设计日需 24 个逐时值")
    return [number(v, "逐时量 kW", 0, 1e7, True) for v in values]


def balance(ctx, paths=None):
    """Do not assume all airborne transfer through an open plenum or count transfer twice."""
    source = {r["id"]: (z["id"], r) for z in ctx["master"]["zones"] for r in z["rooms"]}
    fresh = _sum(r.get("fresh_m3h") for _, r in source.values())
    supply = math.fsum(r["flow_m3h"] for _, r in source.values())
    baseline = None
    if ctx.get("crosscheck"):
        wc = case("H09/核验/房间逐时与分区试算.json")["floor"]["wcflow"]
        baseline = dict(
            trial_wc_exhaust_m3h=wc,
            unassigned_if_only_wc_m3h=fresh - wc,
            scope="旧稿卫生间排风单独对照，非已落实路径，不用于补全输入。",
        )
    meta = dict(
        source_sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        fresh_m3h=fresh,
        circulation_m3h=supply,
        comparison=baseline,
        can_write=False,
        engineering_clearance=False,
        scope="各量须折算至同一室内状态。设备回流、房间进出、转移与对外边界分别复算。算术守恒不等于已建回流通道、压差、隔声或防火达标。",
    )
    if paths is None:
        return dict(
            **meta,
            status="missing_paths",
            floor_residual_m3h=None,
            rooms={
                i: dict(
                    zone=z,
                    flow_m3h=r["flow_m3h"],
                    fresh_m3h=r.get("fresh_m3h"),
                    return_m3h=None,
                    required_disposal_if_all_recirc_returned_m3h=r.get("fresh_m3h"),
                )
                for i, (z, r) in source.items()
            },
            issues=["未给回流、排风、转移及泄压路径，不判定风量平衡"],
        )
    closed(paths, ["basis_id", "spaces", "transfers"])
    short_id(paths["basis_id"], "风量依据")
    spaces = paths["spaces"]
    edges = paths["transfers"]
    require(
        type(spaces) is dict
        and source.keys() <= spaces.keys()
        and len(spaces) <= 350
        and type(edges) is list
        and len(edges) <= 900,
        "须明确全部送风房间、转移空间和转移边",
    )
    require(len(set(short_id(x).casefold() for x in spaces)) == len(spaces), "空间编号重复")
    require(fresh is not None, "独立新风未齐，不能核算风量平衡")
    pairs = set()
    outflow = defaultdict(list)
    inflow = defaultdict(list)
    issues = []
    capacity = []

    def check_opening(k, r, q):
        if q == 0:
            return
        require("route_id" in r, "缺回流或转移路径编号")
        short_id(r["route_id"], "路径编号")
        require(("net_area_m2" in r) == ("max_ms" in r), "有效净面积和比较风速需成对提供")
        if "net_area_m2" not in r:
            capacity.append(dict(item=k, route_id=r["route_id"], velocity_ms=None, screen=None))
            return
        a = number(r["net_area_m2"], "净面积", 0, 10000)
        limit = number(r["max_ms"], "比较风速", 0, 60)
        speed = q / 3600 / a
        capacity.append(
            dict(item=k, route_id=r["route_id"], velocity_ms=round(speed, 5), screen=speed <= limit)
        )
        if speed > limit:
            issues.append(k + " 超过声明的净面风速")

    for row in edges:
        closed(row, ["from", "to", "flow_m3h", "route_id"], ["net_area_m2", "max_ms"])
        a, b = row["from"], row["to"]
        require(a in spaces and b in spaces and a != b, "转移端点缺失或自环")
        require((a, b) not in pairs and (b, a) not in pairs, "重复或相互对冲的转移边")
        pairs.add((a, b))
        q = number(row["flow_m3h"], "转移量", 0, 1e6)
        outflow[a].append(q)
        inflow[b].append(q)
        check_opening(a + "→" + b, row, q)
    rooms = {}
    ret = defaultdict(list)
    external_in = []
    external_out = []
    for i, r in spaces.items():
        closed(
            r,
            ["makeup_m3h", "exhaust_m3h", "relief_m3h", "return_m3h"],
            ["return_zone", "route_id", "net_area_m2", "max_ms"],
        )
        z, base = source.get(i, (None, {}))
        circ = base.get("flow_m3h", 0)
        independent = base.get("fresh_m3h", 0)
        makeup, exhaust, relief, returned = [
            _rate(r[k]) for k in ("makeup_m3h", "exhaust_m3h", "relief_m3h", "return_m3h")
        ]
        qout = math.fsum(outflow[i])
        qin = math.fsum(inflow[i])
        if "exhaust_m3h" in base:
            require(
                abs(base["exhaust_m3h"] - exhaust - relief - qout) < 1e-5,
                "房间总排出或转移量与楼层台账冲突 " + i,
            )
        if returned:
            dest = r.get("return_zone")
            require(dest in ctx["zones"], "缺回流归属或未知盘管")
            require(z == dest, "跨区或辅助空间回流需单独分析")
            ret[dest].append(returned)
            check_opening(i + " 回流", r, returned)
        else:
            require(
                not set(r) & {"return_zone", "route_id", "max_ms", "net_area_m2"},
                "无回流量时不得伪称已有回流路径",
            )
        residual = circ + independent + makeup + qin - returned - exhaust - relief - qout
        if abs(residual) > 1e-5:
            issues.append(i + " 进出不平衡")
        rooms[i] = dict(
            zone=z,
            circulation_m3h=circ,
            fresh_m3h=independent,
            makeup_m3h=makeup,
            transfer_in_m3h=qin,
            transfer_out_m3h=qout,
            return_m3h=returned,
            exhaust_m3h=exhaust,
            relief_m3h=relief,
            residual_m3h=round(residual, 6),
        )
        external_in.extend((independent, makeup))
        external_out.extend((exhaust, relief))
    zones = {}
    for z, unit in ctx["zones"].items():
        total = math.fsum(ret[z])
        residual = unit["flow_m3h"] - total
        zones[z] = dict(
            circulation_m3h=unit["flow_m3h"], return_m3h=total, residual_m3h=round(residual, 6)
        )
        if abs(residual) > 1e-5:
            issues.append(z + " 回流量与机组循环量不同")
    overall = math.fsum(external_in) - math.fsum(external_out)
    if abs(overall) > 1e-5:
        issues.append("对外边界不平衡")
    require(
        len(set(r["route_id"].casefold() for r in capacity)) == len(capacity),
        "共用路径需单独建中间节点，不能重复使用同一净面积",
    )
    return dict(
        **meta,
        basis_id=paths["basis_id"],
        input_sha256=fingerprint(paths),
        rooms=rooms,
        zones=zones,
        floor_residual_m3h=round(overall, 6),
        openings=capacity,
        unverified_openings=sum(r["screen"] is None for r in capacity),
        issues=issues,
        status="needs_review" if issues else "arithmetic_only",
    )


def _point(raw, coefficient=None):
    if raw is None:
        return None
    values = [n * coefficient for n in raw] if coefficient is not None else raw
    top = peak(values)
    return dict(values=[round(q, 6) for q in values], maximum=top["kw"], hours=top["hours"])


def _flow(cfg, profile):
    if cfg is None or profile is None:
        return None
    closed(cfg, ["basis_id", "delta_k", "specific_heat_kj_kgk", "density_kg_m3"])
    short_id(cfg["basis_id"])
    dt = number(cfg["delta_k"], "水温差", 0, 25)
    cp = number(cfg["specific_heat_kj_kgk"], "比热", 3.5, 4.5)
    rho = number(cfg["density_kg_m3"], "密度", 900, 1100)
    return _point(profile, 3600 / (rho * dt * cp))


def plant(inputs, ctx=None):
    """A source-side worksheet, not a claim about all nine stories or a selected chiller."""
    closed(
        inputs,
        ["day_id", "basis_id", "expected_groups", "groups"],
        ["additional_cooling_kw", "rejection_add_kw", "chilled_water", "condenser_water"],
    )
    for field in ("day_id", "basis_id"):
        short_id(inputs[field], field)
    expected = inputs["expected_groups"]
    groups = inputs["groups"]
    require(
        type(groups) is list
        and type(expected) is list
        and 1 <= len(groups) <= 200
        and len(groups) == len(expected),
        "需声明全部计算单元",
    )
    keys = {short_id(x).casefold() for x in expected}
    require(len(keys) == len(expected), "计算边界重复")
    used = set()
    cold = []
    split = []
    analysis = {}
    unresolved = []
    owner = set()
    source_links = {}
    separate = []
    for item in groups:
        closed(
            item,
            ["id", "day_id", "room_system", "fresh_mode"],
            ["rooms", "bound_zone", "room_kw", "net_oa_kw", "oa_coil_kw", "room_credit_kw"],
        )
        name = short_id(item["id"])
        require(
            name in expected and name not in used and item["day_id"] == inputs["day_id"],
            "异日、重复或不在边界内",
        )
        used.add(name)
        kind = item["room_system"]
        mode = item["fresh_mode"]
        require(
            kind in ("central", "split")
            and mode in ("no_oa", "central_net", "central_coil", "offplant"),
            "未知系统边界",
        )
        if "bound_zone" in item:
            z = item["bound_zone"]
            require(
                ctx
                and z in ctx["zones"]
                and kind == "central"
                and "room_kw" not in item
                and "rooms" not in item,
                "绑定单元不允许覆盖房号或负荷",
            )
            unit = ctx["zones"][z]
            members = unit["room_ids"]
            q = unit["profile"]
            require(q is not None, "未取得已绑定分区逐时数据")
            source_links[name] = z
            if mode == "no_oa":
                require(
                    all(
                        r.get("fresh_m3h") == 0
                        for v in ctx["master"]["zones"]
                        if v["id"] == z
                        for r in v["rooms"]
                    ),
                    "台账有新风或未知，不能直接置零",
                )
        else:
            members = item.get("rooms")
            require(type(members) is list and 1 <= len(members) <= 200, "每个单元必须列出不重复的房号")
            q = _q24(item.get("room_kw"))
        for m in members:
            label = short_id(m, "带层号的稳定房号").casefold()
            require(label not in owner, "房间重复计入冷源或分体机：" + m)
            owner.add(label)
        allowed = {
            "central_net": {"net_oa_kw"},
            "central_coil": {"oa_coil_kw", "room_credit_kw"},
            "offplant": set(),
            "no_oa": set(),
        }[mode]
        require(
            (set(item) & {"net_oa_kw", "oa_coil_kw", "room_credit_kw"}) == allowed,
            "新风口径冲突或数据未齐",
        )
        room = q
        fresh = None
        if mode == "central_net":
            fresh = _q24(item["net_oa_kw"])
        elif mode == "central_coil":
            fresh = _q24(item["oa_coil_kw"])
            credit = _q24(item["room_credit_kw"])
            require(
                all(v <= min(a, b) + 1e-7 for v, a, b in zip(credit, q, fresh, strict=True)),
                "新风抵扣超过房间或盘管负荷，需另算过冷或再热",
            )
            room = [max(0, v - u) for v, u in zip(q, credit, strict=True)]
        elif mode == "offplant":
            separate.append(name)
        if kind == "central":
            cold.append(room)
        else:
            split.append(room)
        if fresh is not None:
            cold.append(fresh)
        analysis[name] = dict(
            room_system=kind,
            fresh_mode=mode,
            rooms=members,
            raw_room_peak=peak(q),
            terminal_peak=peak(room),
            oa_peak=peak(fresh),
        )
    if ctx is not None:
        require(
            len(source_links) == len(ctx["zones"]) and set(source_links.values()) == set(ctx["zones"]),
            "必须覆盖本次绑定楼层全部分区，不得漏区或重计",
        )
    require(cold, "未声明任何集中冷源负荷")
    served = series(cold)
    partial = sum(max(v) for v in cold)
    chiller = (
        series([served, _q24(inputs["additional_cooling_kw"])])
        if "additional_cooling_kw" in inputs
        else None
    )
    if chiller is None:
        unresolved.append("未给冷源侧其他冷量项，不将末端合计当作机组负荷")
    extra_heat = _q24(inputs["rejection_add_kw"]) if "rejection_add_kw" in inputs else None
    rejection = series([chiller, extra_heat]) if extra_heat is not None and chiller is not None else None
    if rejection is None:
        unresolved.append("未齐逐时蒸发负荷和进入冷却系统的附加散热量，不给塔热负荷")
    if "chilled_water" not in inputs:
        unresolved.append("缺冷冻水温差和介质参数")
    if "condenser_water" not in inputs:
        unresolved.append("缺冷却水温差和介质参数")
    for k in ("chilled_water", "condenser_water"):
        if k in inputs:
            require(type(inputs[k]) is dict, "水侧参数需完整给出")
            _flow(inputs[k], [0.0] * 24)
    return dict(
        version=VERSION,
        basis_id=inputs["basis_id"],
        day_id=inputs["day_id"],
        inputs_sha256=fingerprint(
            [inputs, ctx["master_sha256"] if ctx else None, ctx["sha256"] if ctx else None]
        ),
        groups=analysis,
        central_end_kw=_point(served),
        separate_split_kw=_point(series(split)),
        sum_noncoincident_kw=round(partial, 6),
        offplant_ventilation=separate,
        chiller_kw=_point(chiller),
        heat_rejection_kw=_point(rejection),
        chilled_flow_m3h=_flow(inputs.get("chilled_water"), chiller),
        condenser_flow_m3h=_flow(inputs.get("condenser_water"), rejection),
        missing=unresolved,
        engineering_clearance=False,
        can_write=False,
        scope="仅声明单元的逐时制冷与散热边界。分体机室内负荷排除，但独立集中新风可计。未核全楼覆盖、冷机性能、泵扬程或屋顶塔实际能力。",
    )


def history(ctx):
    require(
        ctx["source"] == H10 and ctx.get("crosscheck") and ctx["sha256"] == H10_SHA,
        "非登记五层，不能复用旧逐时依据",
    )
    from .climate import h10_settings

    c = case("H09/核验/房间逐时与分区试算.json")
    h10_settings(ctx)
    basis = "H09-旧稿同日"
    groups = []
    for z, unit in ctx["zones"].items():
        by_id = {r["id"]: r for r in c["rooms"].values() if r.get("zone") == z}
        require(set(unit["room_ids"]) == set(by_id), "历史新风房号不一致")
        fresh = series([_q24(by_id[r]["profilefresh"]) for r in unit["room_ids"]])
        groups.append(
            dict(
                id="5F-" + z,
                day_id=basis,
                bound_zone=z,
                room_system="central",
                fresh_mode="central_net",
                net_oa_kw=fresh,
            )
        )
    r = plant(
        dict(
            day_id=basis,
            basis_id="H09-旧稿新风同刻叠加",
            groups=groups,
            expected_groups=[g["id"] for g in groups],
        ),
        ctx,
    )
    require(
        all(
            abs(a - b) < 1.0e-5
            for a, b in zip(r["central_end_kw"]["values"], c["floor"]["both"]["hourly_kw"], strict=True)
        ),
        "旧稿逐时叠加不符",
    )
    r["scope"] = (
        "仅登记五层 H09 旧稿逐时房间及新风合计，与固定室外点全新风的另一口径分开。不能外推到全楼或选择冷机及冷却塔。"
    )
    return r
