"""Join the thermal constraints, route projection, external losses and equipment evidence without a CAD host."""

import math
from eng import require
from hvac_stage.store import closed, short_id, number
from t30_local.model import fingerprint, valid_hash
from t30_disk import store, evidence
from t30_systems import bind, study, climate, boundary, equipment
from . import VERSION, control, pressure, project


def configuration(ctx, options):
    cfg = control.check_input(ctx, options)
    allowed = {k: v for k, v in cfg.items() if k in ("air", "climate")}
    result = study.evaluate(ctx, allowed)
    data = result["assumptions"]
    if "air" in data and "climate" in data:
        require(
            data["air"]["pressure_pa"] == data["climate"]["pressure_pa"]
            and data["air"]["temperature_c"] == data["climate"]["fcu_supply_c"],
            "送风与阻力试算须同温同压",
        )
    return cfg, result


def zone_control(ctx, result, cfg, zone, step):
    short_id(zone)
    require(zone in ctx["zones"], "未知分区")
    unit = ctx["zones"][zone]
    throat = project.neck(ctx, zone, unit["flow_m3h"])
    t = control.limits(ctx, result, zone, cfg)
    return control.analyze(t, throat["capacity_m3h"], step)


def volume_comparison(res, throat, thermal):
    """Sensitivity only. Same dry-air mass flow, no leakage or OA mixing on this branch."""
    cfg = res["assumptions"].get("air")
    if not cfg or "rh_pct" not in cfg or not res["climate"]:
        return None
    import psychrolib as psy

    psy.SetUnitSystem(psy.SI)
    p, temp, rh = cfg["pressure_pa"], cfg["temperature_c"], cfg["rh_pct"] / 100
    room = res["climate"]["conditions"]["room"]
    w = psy.GetHumRatioFromRelHum(temp, rh, p)
    v = psy.GetMoistAirVolume(temp, w, p)
    factor = v / room["volume"]
    require(0 < factor < 2 and math.isfinite(factor), "试算体积口径异常")
    q = throat["flow_m3h"]
    at_neck = q * factor
    cap = throat["capacity_m3h"]
    return dict(
        supply_specific_m3_kgda=v,
        room_specific_m3_kgda=room["volume"],
        supply_per_room=factor,
        if_room_basis_supply_m3h=at_neck,
        if_room_basis_velocity_ms=at_neck / cap * throat["limit_ms"],
        if_room_basis_exceeds=at_neck > cap,
        if_supply_basis_room_m3h=q / factor,
        if_supply_basis_exceeds=q > cap,
        comparison_flips=(at_neck > cap) != (q > cap),
        point_only_supply_floor_m3h=thermal * factor if thermal is not None else None,
        actual_basis_confirmed=False,
        used_for_projection=False,
    )


def summary(ctx, res, cfg, zone, step):
    a = zone_control(ctx, res, cfg, zone, step)
    u = ctx["zones"][zone]
    current = a["current"]
    grid = a["grid"]
    split = a["split_test"]
    t = project.neck(ctx, zone, u["flow_m3h"])
    thermal = None
    if all(x["point_target_m3h"] is not None for x in a["rooms"].values()):
        thermal = math.fsum(x["point_target_m3h"] for x in a["rooms"].values())
    return dict(
        zone=zone,
        fcu=u["handle"],
        control_sha256=a["control_sha256"],
        mode=a["mode"],
        rooms=u["room_ids"],
        terminals=u["terminals"],
        throat=t,
        volume_sensitivity=volume_comparison(res, t, thermal),
        registered_m3h=u["flow_m3h"],
        point_only_floor_m3h=thermal,
        point_only_excess_m3h=max(0, thermal - t["capacity_m3h"]) if thermal is not None else None,
        room_peak=bind.peak(u["profile"]),
        share_conflict_hours=current["share_conflict_hours"] if current else None,
        capacity_conflict_hours=current["capacity_conflict_hours"] if current else None,
        any_fixed_split_excluded=split["any_fixed_split_excluded"] if split else None,
        minimum_grid_m3h=sum(grid["minimum"].values()) if grid and grid["minimum"] else None,
        same_total_flows=grid["same_total"] if grid else None,
        same_total_state=grid["same_total_state"] if grid else None,
        air_pressure=res["air"]["pressure"][zone],
        water_direction_review=res["water"]["circuits"][zone]["direction_review"],
        actual_selection=None,
    )


def targets(check, policy, manual):
    require(policy in ("existing", "same_total", "minimum", "manual"), "未知风量策略")
    require((policy == "manual") == (manual is not None), "仅手工方案给完整房号流量")
    if policy == "existing":
        return {i: k["flow_m3h"] for i, k in check["rooms"].items()}
    if policy == "manual":
        return manual
    grid = check["grid"]
    require(
        grid and grid[policy] is not None, "该策略没有候选；查看逐时矛盾、限额或缺项，不回落到旧风量"
    )
    return grid[policy]


def thermal(alt, res, t, flows, zone):
    sens = (
        None
        if t["mode"] == "missing_hourly"
        else control.assess(t["bands"], flows, t["cap_kw_per_m3h"])
    )
    if sens:
        sens.pop("hours")
    diagnostics = {}
    if res["climate"]:
        cond = res["assumptions"]["climate"]
        test = climate.scenario(alt, cond)
        for i in t["rooms"]:
            row = test["rooms"][i]
            require(row["zone"] == zone and row["circulation_m3h"] == flows[i], "试算与分区不符")
            diagnostics[i] = {
                k: row[k]
                for k in (
                    "sensible_margin_kw",
                    "supply_temp_candidate_c",
                    "target_max_w_gkg",
                    "supply_saturation_w_gkg",
                    "humidity_review",
                    "negative_residual",
                    "trial_return_net_m2",
                )
            }
    else:
        test = None
    return dict(
        hourly_screen=sens,
        rooms=diagnostics,
        point_comparison=test["zones"][zone] if test else None,
        room_volume_basis=True,
        flow_state_conversion_verified=False,
        moisture_balance_verified=False,
        point_shortfall=[
            i
            for i, x in t["rooms"].items()
            if x["point_target_m3h"] is not None and x["point_target_m3h"] - flows[i] > 1e-8
        ]
        if test
        else None,
    )


def thermal_gaps(data):
    current = data["hourly_screen"]
    missing = []
    if current is None:
        missing.append("missing_hourly_net_sensible_bounds")
    else:
        if current["share_conflict_hours"]:
            missing.append("fixed_share_inconsistent")
        if current["capacity_conflict_hours"]:
            missing.append("hourly_capacity_short")
    if not data["rooms"]:
        missing.append("missing_temperature_moisture_inputs")
    if data["point_shortfall"]:
        missing.append("point_sensible_short")
    if any(x["negative_residual"] for x in data["rooms"].values()):
        missing.append("oa_exceeds_room_boundary")
    if any(x["target_max_w_gkg"] <= 0 for x in data["rooms"].values()):
        missing.append("nonphysical_supply_moisture")
    return missing


def preview(ctx, m, res, cfg, zone, step, policy, manual, shrink, *, terminal_override=None):
    before = fingerprint([ctx, m])
    t = zone_control(ctx, res, cfg, zone, step)
    flows = targets(t, policy, manual)
    if terminal_override is not None:
        require(policy == "manual", "逐口意图不能与重新分配策略混用")
        policy = "explicit_terminals"
    alt, v, net = project.overlay(ctx, m, zone, flows, shrink, terminal_override=terminal_override)
    old = ctx["zones"][zone]
    water = res["water"]["circuits"][zone]
    params = res["assumptions"]
    v.update(
        version=VERSION,
        source_sha256=ctx["sha256"],
        baseline_master_sha256=ctx["master_sha256"],
        baseline_study_sha256=res["study_sha256"],
        control_sha256=t["control_sha256"],
        policy=policy,
        shrink=shrink,
        thermal_input_mode=t["mode"],
        hourly_id=t["basis_id"],
        hourly_day_id=t["day_id"],
        volume_sensitivity=volume_comparison(
            res,
            v["throat"],
            math.fsum(x["point_target_m3h"] for x in t["rooms"].values()) if res["climate"] else None,
        ),
        upper_net_sensible_peak_kw=max(
            math.fsum(e[1] for e in row) for row in zip(*t["bands"].values(), strict=True)
        )
        if t["mode"] == "explicit_net_sensible"
        else None,
        explicit_net_sensible_is_point=all(lo == hi for row in t["bands"].values() for lo, hi in row)
        if t["mode"] == "explicit_net_sensible"
        else None,
        step_m3h=step,
        original_m3h=old["flow_m3h"],
        pressure_inventory=None,
        trial_thermal=None,
        trial_air=None,
        previous_air_pressure=res["air"]["pressure"][zone],
        water_boundary=dict(
            allowance_m3h=old["allowance_m3h"],
            room_peak=bind.peak(old["profile"]),
            direction_review=water["direction_review"],
            actual_direction_verified=False,
            water_pressure_drop_pa=water["full_pa"],
            changed=False,
        ),
        existing_fan_credit=False,
        design_clearance=False,
    )
    blocks = []
    if v["layout"]["blocked"]:
        blocks.append("section_or_throat")
    if not alt:
        blocks.append("no_verified_projection")
    else:
        trial = project.routes(alt, zone, params)
        therm = thermal(alt, res, t, flows, zone)
        blocks.extend(thermal_gaps(therm))
        if trial["nearest_axis"]["axis_vs_duct_mm"] <= 0:
            blocks.append("water_axis_intersection")
        if any(v["velocity_exceeds"] for v in trial["ducts"].values()):
            blocks.append("velocity_above_input")
        reg = pressure.inventory(net, v, trial["paths"], res["air"]["properties"])
        v.update(pressure_inventory=reg, trial_thermal=therm, trial_air=trial)
        if trial["pressure"]["straight_only_max_pa"] is None:
            blocks.append("missing_straight_losses")
    v["screen_blocking"] = sorted(set(blocks))
    v["pending"] = [
        "完整同工况机外总压损失、回流及设备曲线",
        "实际风量口径及湿度、负荷与共控策略",
        "水力、设备房与噪声检修净距",
        "图纸标签、天正实测与重开核验",
    ]
    require(before == fingerprint([ctx, m]), "基准数据变化")
    v["plan_sha256"] = fingerprint(v)
    return alt, v


def rate(ctx, alt, plan, res, packet, paths=None):
    require(alt is not None and plan["validated_geometry"], "没有几何复核结果")
    require(
        plan["plan_sha256"] == fingerprint({k: v for k, v in plan.items() if k != "plan_sha256"})
        and plan["source_sha256"] == ctx["sha256"]
        and plan["baseline_master_sha256"] == ctx["master_sha256"]
        and plan["projected_master_sha256"] == alt["master_sha256"],
        "方案或台账版本不符",
    )
    require(
        plan["baseline_study_sha256"] == res["study_sha256"]
        and fingerprint(alt["master"]) == alt["master_sha256"],
        "计算条件或台账漂移",
    )
    result = pressure.benchmark(alt, plan, res["assumptions"], packet)
    if plan["thermal_input_mode"] == "explicit_net_sensible":
        require(packet["basis_id"] == plan["hourly_id"], "压力与逐时工况不同")
    if paths is not None:
        require(
            type(paths) is dict and paths.get("basis_id") == packet["basis_id"],
            "回流与机外阻力工况不符",
        )
    bal = boundary.balance(alt, paths)
    blocks = list(plan["screen_blocking"])
    issues = bal["issues"]
    if issues:
        blocks.append("return_flow_unverified")
    if bal.get("unverified_openings"):
        blocks.append("opening_area_unconfirmed")
    if result["full_max_pa"] is None:
        blocks.append("missing_external_path_loss")
    if result["available_pa"] is not None and result["status"] in (
        "insufficient",
        "insufficient_even_before_completion",
    ):
        blocks.append("pressure_deficit")
    result.update(
        blocking=sorted(set(blocks)),
        return_evidence=dict(
            status=bal["status"],
            issues=issues,
            unverified_openings=bal.get("unverified_openings"),
            floor_residual_m3h=bal["floor_residual_m3h"],
            zone=bal.get("zones", {}).get(plan["zone"]),
            basis_sha256=bal.get("input_sha256"),
        ),
        equipment_selected=False,
        actual_return_verified=False,
    )
    return result


def validate_candidates(candidates):
    # The parent screener stops on incomplete system input before reading individual machines.
    # Check the entire data contract even in that case; never populate missing ratings with zero.
    keys = ["model", "speed", "condition", "source_id"]
    ratings = [
        "air_m3h",
        "static_pa",
        "total_kw",
        "sensible_kw",
        "noise_db",
        "water_m3h",
        "water_pa",
        "power_w",
    ]
    seen = set()
    for c in candidates:
        closed(c, keys, [*ratings, "envelope_mm"])
        for k in keys:
            short_id(c[k], k)
        key = tuple(c[k].casefold() for k in keys[:3])
        require(key not in seen, "同机同档工况重复")
        seen.add(key)
        for k in ratings:
            if k in c:
                number(c[k], k)
        if "envelope_mm" in c:
            dims = c["envelope_mm"]
            require(type(dims) is list and len(dims) == 3, "需给含检修面的净尺寸")
            for val in dims:
                number(val, "净尺寸", 0, 100000)
        if "sensible_kw" in c and "total_kw" in c:
            require(c["sensible_kw"] <= c["total_kw"], "候选显冷量不合理")


def select(ctx, alt, res, plan, packet, paths, limits, candidates, water):
    """Gate the existing same-point screening on control and return evidence as well."""
    require("available" not in packet, "筛机时不得把另一台机器的余压带入")
    result = rate(ctx, alt, plan, res, packet, paths)
    k = plan["zone"]
    case = packet["basis_id"]
    require(
        type(limits) is dict
        and limits.get("condition") == case
        and type(candidates) is list
        and 1 <= len(candidates) <= 60,
        "设备工况或候选数量不符",
    )
    validate_candidates(candidates)
    duty = dict(limits)
    if plan["thermal_input_mode"] == "explicit_net_sensible":
        require(duty.pop("day_id", None) == plan["hourly_day_id"], "候选负荷和逐时设计日不同或未声明")
    inputs = closed(
        water, [], ["coolant", "water", "water_extra", "water_budget", "water_velocity_screen_ms"]
    )
    require(
        "water_extra" not in inputs
        or type(inputs["water_extra"]) is dict
        and set(inputs["water_extra"]) <= {k},
        "只接受当前区的水路附件",
    )
    params = {
        n: v
        for n, v in res["assumptions"].items()
        if n in ("air", "climate", "coolant", "water_velocity_screen_ms")
    }
    if "water" in inputs and type(inputs["water"]) is dict and "limit_ms" in inputs["water"]:
        # Only compare two *explicit* velocity caps. prepare() promotes the provided water cap.
        params.pop("water_velocity_screen_ms", None)
    _, extras = pressure.inspect(plan, packet)
    params.update(inputs)
    params.update(loss_case_id=case)
    if extras:
        params["air_extra"] = extras
    original = not plan["changes"] and ctx["master"] == alt["master"]
    model = ctx if original else alt
    require(alt["pipes"] == ctx["pipes"] and alt["water_paths"] == ctx["water_paths"], "水管基准变化")
    computed = study.evaluate(model, params)
    out = equipment.screen(model, computed, k, duty, candidates)
    blocks = list(result["blocking"]) + out["blocking"]
    if result["full_max_pa"] is not None:
        require(
            out["full_external_air_pa"] is not None
            and abs(out["full_external_air_pa"] - result["full_max_pa"]) < 0.00001,
            "调用方机外阻力不一致",
        )
    cl = computed["climate"]
    sensible = None
    if cl:
        z = [cl["rooms"][i] for i in plan["room_flows"]]
        sensible = max(x["net_sensible_kw"] for x in z)
        if sensible > limits["sensible_kw"] + 1e-6:
            blocks.append("sensible_below_single_room_point")
    else:
        blocks.append("no_climate_boundary")
    if not original:
        blocks.append("projected_not_reopened")
    if not ctx["zones"][k]["profile"]:
        blocks.append("missing_same_day_total")
    if plan["thermal_input_mode"] != "explicit_net_sensible":
        blocks.append("hourly_sensible_not_supplied")
    if plan["thermal_input_mode"] == "explicit_net_sensible":
        if plan["upper_net_sensible_peak_kw"] == 0:
            blocks.append("zero_hourly_sensible_not_equipment_basis")
        if not plan["explicit_net_sensible_is_point"]:
            blocks.append("uncertain_hourly_sensible_band")
        if limits["sensible_kw"] + 1e-6 < plan["upper_net_sensible_peak_kw"]:
            blocks.append("hourly_sensible_requirement")
    if computed["water"]["properties"] is None or any(
        k not in computed["water"]["properties"] for k in ("limit_ms", "limit_pa_m")
    ):
        blocks.append("missing_water_limits")
    if not paths:
        blocks.append("missing_return_paths")
    return dict(
        plan_sha256=plan["plan_sha256"],
        duty_case=case,
        pressure=result,
        basis_sha256=fingerprint([water, paths, limits, candidates]),
        equipment_blocking=sorted(set(blocks)),
        equipment_fields=out.get("comparison") if not blocks else None,
        duty_day_id=plan["hourly_day_id"],
        hydraulic_headroom_pa=out.get("max_coil_water_pa"),
        declared_sensible_kw=limits["sensible_kw"],
        max_individual_point_sensible_kw=sensible,
        screened_candidates=[] if blocks else out["eligible"],
        selected=None,
        manufacturer_verified=False,
        sizing_final=False,
        scope="以已换算到同一机外压力边界的逐档数据比较；水量和换热端须同一工况。未核现场、厂家出处、实际控制和湿度；不得作为选型批准。",
    )


def load(source, key, master, options):
    valid_hash(key)
    ctx = bind.build(source, key, master)
    cfg, res = configuration(ctx, options)
    m, _, _ = evidence.projection_basis(store.load(source, key))
    require(m["sha256"] == key == ctx["sha256"] == res["source_sha256"], "模型版本不一致")
    return ctx, m, res, cfg
