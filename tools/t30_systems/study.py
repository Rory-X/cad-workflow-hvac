"""Merge simultaneous loads, design allowances, paths, and pressure budgets without double-counting shared legs."""

import math
from collections import defaultdict, Counter
from copy import deepcopy
from eng import require
from hvac_stage.store import number, short_id, closed
from t30_local.model import fingerprint
from t30_engine.air import required
from .bind import series, peak
from . import VERSION, climate, loss


def prepare(ctx, options):
    base = climate.h10_settings(ctx) if ctx.get("crosscheck") else {}
    cfg = closed(
        {} if options is None else deepcopy(options),
        [],
        [
            "air",
            "coolant",
            "water",
            "climate",
            "air_extra",
            "water_extra",
            "fan",
            "water_budget",
            "loss_case_id",
            "water_velocity_screen_ms",
        ],
    )
    for v in cfg.values():
        require(v is not None, "缺参数请省略，不传 null")
    params = base | cfg
    if "water_velocity_screen_ms" in params:
        number(params["water_velocity_screen_ms"], "水侧限速", 0, 10)
    if "water" in cfg and type(cfg["water"]) is dict and "limit_ms" in cfg["water"]:
        require(
            "water_velocity_screen_ms" not in cfg
            or cfg["water_velocity_screen_ms"] == cfg["water"]["limit_ms"],
            "两套水速筛查值冲突",
        )
        params["water_velocity_screen_ms"] = cfg["water"]["limit_ms"]
    if any(k in params for k in ("air_extra", "water_extra", "fan", "water_budget")):
        short_id(params.get("loss_case_id"), "必须声明同工况阻力依据")
        require(params.get("air") or not {"fan", "air_extra"} & params.keys(), "缺空气状态")
        require(params.get("water") or not {"water_budget", "water_extra"} & params.keys(), "缺水物性")
    for k, keys in [("air_extra", ctx["outlets"]), ("water_extra", ctx["zones"]), ("fan", ctx["zones"])]:
        data = params.setdefault(k, {})
        require(
            type(data) is dict
            and set(data) <= keys.keys()
            and all(type(v) is dict for v in data.values()),
            "附加阻力或可用压力对象不符：" + k,
        )
    if "loss_case_id" in params:
        short_id(params["loss_case_id"], "工况组合编号")
        for row in [
            *params["air_extra"].values(),
            *params["water_extra"].values(),
            *params["fan"].values(),
            *([params["water_budget"]] if "water_budget" in params else []),
        ]:
            require(
                type(row) is dict and row.get("basis_id") == params["loss_case_id"],
                "逐路附件、风机或楼层水侧压差不是同一个工况组合",
            )
    if "coolant" in params:
        c = closed(params["coolant"], ["basis_id", "density_kg_m3", "specific_heat_kj_kgk", "delta_k"])
        short_id(c["basis_id"], "热容依据")
        number(c["density_kg_m3"], "热量换算密度", 900, 1100)
        number(c["specific_heat_kj_kgk"], "比热", 3.5, 4.5)
        number(c["delta_k"], "温差", 0, 25)
    return params


def water_conversion(cfg):
    if not cfg:
        return None
    return 3600 / (cfg["density_kg_m3"] * cfg["specific_heat_kj_kgk"] * cfg["delta_k"])


def volume(q, k):
    return None if q is None or k is None else q * k


def external(inputs, k, ids, values, q):
    if inputs is None:
        return None
    args = closed(inputs, ["basis_id", "operating_m3h", k, *values])
    short_id(args["basis_id"], "局阻依据")
    require(
        q is not None and abs(number(args["operating_m3h"], "工况风水量") - q) < 1e-5,
        "路径附加阻力不可套用不同流量",
    )
    indexed = args[k]
    require(type(indexed) is dict and set(indexed) == set(ids), "路径附件不完整、含额外对象或错版")
    return math.fsum(
        number(x, "阻力 Pa", 0, 1e7, True) for x in [*indexed.values(), *[args[k] for k in values]]
    )


def agree_loss(shared, route, ids, values):
    """Identical traversal of a fitting in a fixed flow study must have one loss.
    Different exits at a tee are separate traversals and may have different losses."""
    require(len(route) == len(set(route)), "同一路径中存在重复构件")
    for h in ids:
        i = route.index(h)
        require(0 < i < len(route) - 1, "局阻必须在有方向的路径中")
        key = (route[i - 1], h, route[i + 1])
        now = values[h]
        require(
            abs(shared.setdefault(key, now) - now) < 1.0e-7, "同一构件同一进出方向存在矛盾的局阻：" + h
        )


def circuit(rows, extra):
    values = [r["straight_pa"] for r in rows]
    straight = loss.total(values)
    available = [n for n in values + [extra] if n is not None]
    known = loss.total(available)
    return dict(
        straight_pa=straight,
        extras_pa=extra,
        known_loss_pa=known,
        full_pa=loss.total([straight, extra]),
        missing_straights=sum(p is None for p in values),
        missing_extras=extra is None,
    )


def air_side(ctx, params):
    prop = loss.model(params.get("air"), "Air")
    ducts = {}
    paths = {}
    by_zone = {}
    speed = []
    for h, ref in ctx["ducts"].items():
        q, w, ht = ref["flow_m3h"], ref["width_mm"], ref["height_mm"]
        v = q * 1e6 / 3600 / w / ht
        limit = ref["limit_ms"]
        need = required(q, limit, ht) if limit is not None else None
        if need is not None and need > w:
            speed.append(h)
        a = (
            loss.evaluate(prop, q, ref["length_m"], [w, ht])
            if prop
            else dict(velocity_ms=round(v, 7), straight_pa=None)
        )
        ducts[h] = {
            **ref,
            **a,
            "min_width_by_velocity_mm": need,
            "velocity_exceeds": need > w if need is not None else None,
        }
    shared = {}
    for t, p in ctx["outlets"].items():
        rows = [ducts[h] for h in p["ducts"]]
        extra = external(
            params["air_extra"].get(t),
            "parts_pa",
            p["parts"],
            ("outlet_pa", "return_path_pa", "misc_external_pa"),
            p["flow_m3h"],
        )
        if extra is not None:
            agree_loss(shared, p["route"], p["parts"], params["air_extra"][t]["parts_pa"])
        paths[t] = {
            **p,
            **circuit(rows, extra),
            "length_m": round(math.fsum(r["length_m"] for r in rows), 6),
        }
    for z, unit in ctx["zones"].items():
        ids = unit["terminals"]
        available = params["fan"].get(z)
        by_zone[z] = loss.pressure(paths, ids, unit["flow_m3h"], available, True)
        by_zone[z]["longest_m"] = max(paths[t]["length_m"] for t in ids)
        by_zone[z]["straight_max_at"] = [
            t
            for t in ids
            if paths[t]["straight_pa"] is not None
            and paths[t]["straight_pa"] == by_zone[z]["straight_only_max_pa"]
        ]
    return dict(
        properties=prop,
        ducts=ducts,
        paths=paths,
        pressure=by_zone,
        above_velocity=sorted(speed),
        length_m=round(math.fsum(r["length_m"] for r in ducts.values()), 6),
    )


def junctions(pipes, ctx):
    nodes = defaultdict(lambda: dict(incoming=[], outgoing=[]))
    for h, r in pipes.items():
        nodes[r["inlet"]]["outgoing"].append(h)
        nodes[r["outlet"]]["incoming"].append(h)
    balance = {}
    for j, legs in nodes.items():
        a = legs["incoming"]
        b = legs["outgoing"]
        all_legs = a + b
        sl = {pipes[h]["slot"] for h in all_legs}
        require(len(sl) == 1, "跨系统水节点 " + j)
        if len(all_legs) == 1:
            continue
        slot = next(iter(sl))
        require((len(a), len(b)) in ((1, 1), (1, 2) if slot == "2" else (2, 1)), "不合理分流或合流 " + j)

        def cover(ids):
            return Counter(z for h in ids for z in pipes[h]["zones"])

        require(cover(a) == cover(b) and max(cover(a).values()) == 1, "分支重叠、漏接或错接 " + j)

        def residual(mode, i=None):
            def amount(h):
                v = pipes[h][mode]
                return v if i is None or v is None else v[i]

            if any(amount(h) is None for h in all_legs):
                return None
            return abs(math.fsum(amount(h) for h in a) - math.fsum(amount(h) for h in b))

        delta = residual("allowance_m3h")
        hours = [residual("hourly_m3h", i) for i in range(24)]
        hourly = max(hours) if None not in hours else None
        require((delta is None or delta < 1e-7) and (hourly is None or hourly < 1e-7), "水量不守恒 " + j)
        if len(all_legs) == 3:
            balance[j] = dict(
                system=slot,
                incoming=sorted(a),
                outgoing=sorted(b),
                residual_m3h=delta,
                day_max_residual_m3h=hourly,
            )
    require(len(balance) == 2 * (len(ctx["zones"]) - 1), "三通数量与单供单回树不符")
    return balance


def water_side(ctx, params):
    k = water_conversion(params.get("coolant"))
    props = loss.model(params.get("water"), "Water")
    zones = ctx["zones"]
    pipes = {}
    circuits = {}
    incomplete = []
    demand = {}
    totals = {}
    exceeded = []
    if props:
        labels = {p["dn_label"] for p in ctx["pipes"].values()}
        require(
            not props.get("inner_mm") or set(props["inner_mm"]) & labels, "输入内径与本图全部标签无交集"
        )
    for z, unit in zones.items():
        curve = unit["profile"]
        computed = volume(max(curve), k) if curve else None
        headroom = (
            None
            if computed is None or unit["allowance_m3h"] is None
            else unit["allowance_m3h"] - computed
        )
        if headroom is not None and headroom < -1e-6:
            exceeded.append(z)
        demand[z] = dict(
            peak_room=peak(curve),
            allowance_m3h=unit["allowance_m3h"],
            room_peak_water_m3h=computed,
            delta_m3h=headroom,
        )
    for h, r in ctx["pipes"].items():
        branch = [zones[z] for z in r["zones"]]
        profile = series([t["profile"] for t in branch])
        flow = (
            math.fsum(t["allowance_m3h"] for t in branch)
            if all(t["allowance_m3h"] is not None for t in branch)
            else None
        )
        hourly = [q * k for q in profile] if profile and k else None
        sizing = loss.screen_pipe(props, flow, r["length_m"], r["dn_label"])
        limit = params.get("water_velocity_screen_ms")
        if limit and flow is not None:
            sizing["velocity_screen_ms"] = limit
            sizing["min_id_by_velocity_mm"] = round(
                math.sqrt(4 * flow / (3600 * math.pi * limit)) * 1000, 4
            )
            if (
                sizing.get("velocity_ms") is not None
                and sizing["velocity_ms"] > limit
                and "超过给定速度" not in sizing["comparison_issues"]
            ):
                sizing["comparison_issues"].append("超过给定速度")
        if sizing["straight_pa"] is None:
            incomplete.append(h)
        pipes[h] = {
            **r,
            "allowance_m3h": flow,
            "hourly_m3h": hourly,
            "room_peak": peak(profile),
            "room_peak_water_m3h": max(hourly) if hourly else None,
            "straight_pa": sizing["straight_pa"],
            "sizing": sizing,
        }
    balances = junctions(pipes, ctx)
    for slot, root in ctx["roots"].items():
        main = [r for r in pipes.values() if root in (r["inlet"], r["outlet"])]
        require(len(main) == 1 and set(main[0]["zones"]) == set(zones), "源端未覆盖全部盘管")
        main = main[0]
        group = [r for r in pipes.values() if r["slot"] == slot]
        totals[slot] = dict(
            root=root,
            segment=main["handle"],
            allowance_m3h=main["allowance_m3h"],
            room_peak_water_m3h=main["room_peak_water_m3h"],
            unique_segments=len(group),
            unique_length_m=round(math.fsum(t["length_m"] for t in group), 6),
            velocity_min_inner_mm=main["sizing"].get("min_id_by_velocity_mm"),
        )
    require(totals["2"]["allowance_m3h"] == totals["3"]["allowance_m3h"], "供回总量不同")
    shared = {}
    for z, pair in ctx["water_paths"].items():
        lines = [seg["handle"] for side in ("2", "3") for seg in pair[side]["segments"]]
        parts = [j for side in ("2", "3") for j in pair[side]["path"][2:-1:2]]
        require(len(set(lines)) == len(lines) and len(parts) == len(set(parts)), "路径重叠 " + z)
        rows = [pipes[t] for t in lines]
        require(all(z in v["zones"] for v in rows), "对应分区不一致")
        extra = external(
            params["water_extra"].get(z),
            "fittings_pa",
            parts,
            ("coil_pa", "valves_pa", "misc_external_pa"),
            zones[z]["allowance_m3h"],
        )
        if extra is not None:
            for arm in pair.values():
                agree_loss(
                    shared, arm["path"], arm["path"][2:-1:2], params["water_extra"][z]["fittings_pa"]
                )
        circuits[z] = dict(
            **circuit(rows, extra),
            lines=lines,
            fittings=parts,
            length_m=round(math.fsum(r["length_m"] for r in rows), 6),
            direction_review=[h for h in lines if pipes[h].get("requires_direction_review")],
        )
    pressure = loss.pressure(
        circuits, list(zones), totals["2"]["allowance_m3h"], params.get("water_budget"), True
    )
    return dict(
        properties=props,
        conversion=params.get("coolant"),
        zones=demand,
        pipes=pipes,
        totals=totals,
        tees=balances,
        circuits=circuits,
        pressure=pressure,
        unresolved_straights=sorted(incomplete),
        allowance_exceeded=exceeded,
        scope="以支路预留量叠加做输配试算；另附房间同时峰值水量。均未加独立新风机盘管。方向有歧义的环路仅按服务推演，不能发布。",
    )


def evaluate(ctx, options=None):
    params = prepare(ctx, options)
    ac = air_side(ctx, params)
    hyd = water_side(ctx, params)
    cl = climate.scenario(ctx, params["climate"]) if "climate" in params else None
    completeness = dict(
        air_paths_with_loss=sum(r["full_pa"] is not None for r in ac["paths"].values()),
        water_circuits_with_loss=sum(r["full_pa"] is not None for r in hyd["circuits"].values()),
        machines_with_fan_margin=sum(r["margin_pa"] is not None for r in ac["pressure"].values()),
        directions_requiring_review=sum(
            r.get("requires_direction_review", False) for r in hyd["pipes"].values()
        )
        if ctx.get("crosscheck")
        else None,
        unconfirmed_bore_count=sum(r["sizing"].get("inner_mm") is None for r in hyd["pipes"].values()),
    )
    mode = "registered_h10_unconfirmed_trial" if ctx.get("crosscheck") else "supplied_data_trial"
    key = fingerprint(
        dict(
            engine=VERSION,
            source_sha256=ctx["sha256"],
            master_sha256=ctx["master_sha256"],
            inputs=params,
            mode=mode,
        )
    )
    return dict(
        engine=VERSION,
        mode=mode,
        study_sha256=key,
        source_sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        assumptions=params,
        summary=ctx["summary"],
        topology=ctx["topology"],
        crosscheck=ctx.get("crosscheck"),
        air=ac,
        water=hyd,
        climate=cl,
        completeness=completeness,
        engineering_clearance=False,
        can_write=False,
        scope="单层试算；未知不填 0。未模拟真实设备性能、消防、回流、新风机接管、完整热负荷或地下与屋面系统。",
    )


def overview(study):
    a = study["air"]
    w = study["water"]
    cl = study["climate"]
    compact = {k: v for k, v in study.items() if k not in ("air", "water", "climate", "assumptions")}
    return dict(
        **compact,
        inputs={
            k: v
            for k, v in study["assumptions"].items()
            if k in ("air", "coolant", "water", "water_velocity_screen_ms", "loss_case_id")
        },
        air=dict(
            length_m=a["length_m"],
            above_velocity=[
                {
                    k: r[k]
                    for k in (
                        "zone",
                        "role",
                        "handle",
                        "velocity_ms",
                        "limit_ms",
                        "min_width_by_velocity_mm",
                    )
                }
                for r in (a["ducts"][h] for h in a["above_velocity"])
            ],
            pressure=a["pressure"],
        ),
        water=dict(
            totals=w["totals"],
            tee_count=len(w["tees"]),
            pressure=w["pressure"],
            allowance_exceeded=w["allowance_exceeded"],
            unresolved_count=len(w["unresolved_straights"]),
        ),
        climate={k: v for k, v in cl.items() if k not in ("rooms", "zones")} if cl else None,
    )


def zone_result(ctx, result, z):
    require(z in ctx["zones"], "未知分区")
    a = result["air"]
    w = result["water"]
    c = result["climate"]
    unit = ctx["zones"][z]
    return dict(
        zone=z,
        tag=unit["tag"],
        handle=unit["handle"],
        source_sha256=ctx["sha256"],
        study_sha256=result["study_sha256"],
        sensible_check=c["zones"][z] if c else None,
        rooms={k: c["rooms"][k] for k in unit["room_ids"]} if c else None,
        air_routes={h: a["paths"][h] for h in unit["terminals"]},
        air_pressure=a["pressure"][z],
        air_ducts={h: v for h, v in a["ducts"].items() if v["zone"] == z},
        water_demand=w["zones"][z],
        water_circuit=w["circuits"][z],
        water_pipes={
            h: {k: x for k, x in w["pipes"][h].items() if k != "hourly_m3h"}
            for h in w["circuits"][z]["lines"]
        },
        can_write=False,
        scope=result["scope"],
    )
