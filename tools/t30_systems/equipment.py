"""Evidence gate for same-duty fan coil candidates. A floor pressure budget must not be counted twice."""

from eng import require
from hvac_stage.store import closed, number, short_id
from t30_local.model import fingerprint
from t30_engine import design


def screen(ctx, study, z, limits, candidates):
    require(
        z in ctx["zones"]
        and ctx["sha256"] == study["source_sha256"]
        and ctx["master_sha256"] == study["master_sha256"],
        "分区或计算版本不符",
    )
    closed(
        limits,
        [
            "condition",
            "total_kw",
            "sensible_kw",
            "max_noise_db",
            "space_mm",
            "load_source",
            "cooling_boundary",
        ],
    )
    for k in ("condition", "load_source"):
        short_id(limits[k], k)
    require(limits["cooling_boundary"] in ("room_no_credit", "after_independent_air"), "制冷边界不明")
    for k in ("total_kw", "sensible_kw", "max_noise_db"):
        number(limits[k], k)
    require(
        limits["sensible_kw"] <= limits["total_kw"]
        and type(limits["space_mm"]) is list
        and len(limits["space_mm"]) == 3,
        "负荷或空间条件错误",
    )
    for d in limits["space_mm"]:
        number(d, "含检修面尺寸", 0, 100000)
    require(type(candidates) is list and 1 <= len(candidates) <= 60, "机器数据需逐个运行点给出")
    args = study["assumptions"]
    air = study["air"]["pressure"][z]
    water = study["water"]
    circuit = water["circuits"][z]
    unit = ctx["zones"][z]
    issues = []
    if args.get("loss_case_id") != limits["condition"]:
        issues.append("缺同工况风水阻力依据")
    if air["full_max_pa"] is None:
        issues.append("送风、末端及回流完整路径不足")
    if circuit["full_pa"] is None or water["pressure"]["available_pa"] is None:
        issues.append("盘管所在水路或楼层可用压差缺项")
    if unit["allowance_m3h"] is None:
        issues.append("支路水量未知")
    if circuit["direction_review"] or not ctx.get("crosscheck"):
        issues.append("实际供回方向待确认")
    if any(study["air"]["ducts"][h]["zone"] == z for h in study["air"]["above_velocity"]):
        issues.append("需重核超出输入比较值的风侧断面")
    if any(water["pipes"][h]["sizing"].get("comparison_issues") for h in circuit["lines"]):
        issues.append("水侧实际断面未满足筛查值")
    if (
        limits["cooling_boundary"] == "room_no_credit"
        and unit["profile"] is not None
        and limits["total_kw"] + 1e-6 < max(unit["profile"])
    ):
        issues.append("未抵扣新风时给定总冷量低于本区同刻峰值")
    if limits["cooling_boundary"] == "after_independent_air" and not study["climate"]:
        issues.append("缺独立新风工况")
    if z in water["allowance_exceeded"] and limits["cooling_boundary"] == "room_no_credit":
        issues.append("本区按所给温差推得的房间峰值水量高于支路预留量")
    from .study import water_conversion

    capacity = None
    if not water["conversion"]:
        issues.append("未给定冷冻水温差与热容依据")
    elif unit["allowance_m3h"] is not None:
        capacity = unit["allowance_m3h"] / water_conversion(water["conversion"])
        if limits["total_kw"] > capacity + 1.0e-6:
            issues.append("需求冷量高于支路预留流量和给定温差可承担的冷量")
    if study["climate"] and limits["cooling_boundary"] == "after_independent_air":
        rooms = [study["climate"]["rooms"][i] for i in unit["room_ids"]]
        credit = sum(
            row["sensible_kw"] + row["latent_kw"] - row["net_sensible_kw"] - row["net_latent_kw"]
            for row in rooms
        )
        if unit["profile"] is not None and limits["total_kw"] + 1e-4 < max(unit["profile"]) - credit:
            issues.append("低于同刻房间负荷抵扣给定新风室内贡献后的比较值")
    max_coil = None
    if circuit["full_pa"] is not None and water["pressure"]["available_pa"] is not None:
        old = args["water_extra"][z]["coil_pa"]
        max_coil = round(water["pressure"]["available_pa"] - (circuit["full_pa"] - old), 5)
        if max_coil <= 0:
            issues.append("扣除机外水路阻力后无可用压差")
    result = dict(
        zone=z,
        fcu=unit["handle"],
        study_sha256=study["study_sha256"],
        input_sha256=fingerprint([limits, candidates]),
        blocking=issues,
        branch_capacity_at_given_delta_kw=capacity,
        full_external_air_pa=air["full_max_pa"],
        max_coil_water_pa=max_coil,
        eligible=[],
        can_write=False,
        engineering_clearance=False,
        scope="以同一运行点替换原盘管阻力，不将它重复相加。转档、异流量或其它水路仍需复核。候选不是选定型号。",
    )
    if issues:
        return result
    duty = dict(
        condition=limits["condition"],
        air_m3h=unit["flow_m3h"],
        static_pa=air["full_max_pa"],
        total_kw=limits["total_kw"],
        sensible_kw=limits["sensible_kw"],
        max_noise_db=limits["max_noise_db"],
        space_mm=limits["space_mm"],
        max_water_m3h=unit["allowance_m3h"],
        max_water_pa=max_coil,
    )
    ranked = design.shortlist(z, duty, candidates)
    comparison = ranked["comparison"]
    keep = set()
    for answer, point in zip(comparison, candidates, strict=True):
        if answer["state"] != "candidate":
            continue
        if (
            abs(point["air_m3h"] - duty["air_m3h"]) > 1e-5
            or abs(point["water_m3h"] - duty["max_water_m3h"]) > 1e-5
        ):
            answer["state"] = "different_operating_point"
            continue
        if capacity is not None and point["total_kw"] > capacity + 1e-5:
            answer["state"] = "different_water_temperature_rise"
            continue
        keep.add((point["model"], point["speed"]))
    result.update(
        duty=duty,
        comparison=comparison,
        eligible=[pair for pair in ranked["shortlist"] if pair in keep],
        ranked_by_w=ranked["ranked_by_w"] and bool(keep),
    )
    return result
