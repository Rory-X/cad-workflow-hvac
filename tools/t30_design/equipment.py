"""Category 6: Same-condition equipment screening. Pending when manufacturer curves are absent."""

from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def screen_equipment(data: dict[str, Any]) -> dict[str, Any]:
    """Screen equipment candidates strictly at the SAME operating condition and point.

    Explicitly marks status='pending_manufacturer_curves' and returns empty eligible list
    if manufacturer curves/operating-point data are absent or incomplete. NEVER invents curves or fills zeros.
    """
    closed_keys(data, ["basis_id", "zone", "duty", "candidates"])
    basis_id = short_id(data["basis_id"], "选型比较依据")
    zone = short_id(data["zone"], "分区")
    duty = closed_keys(
        data["duty"],
        [
            "condition",
            "air_m3h",
            "static_pa",
            "total_kw",
            "sensible_kw",
            "max_noise_db",
            "max_water_m3h",
            "max_water_pa",
            "space_mm",
        ],
    )
    cond = short_id(duty["condition"], "工况编号")
    req_air = num(duty["air_m3h"], "要求风量")
    req_pa = num(duty["static_pa"], "要求机外静压", 0.0, 1e5, allow_zero=True)
    req_tot = num(duty["total_kw"], "要求总冷量")
    req_sens = num(duty["sensible_kw"], "要求显冷量")
    require(req_sens <= req_tot + 1e-6, "显冷量不能大于总冷量")
    req_noise = num(duty["max_noise_db"], "噪声上限 dB(A)", 15.0, 120.0)
    req_water_q = num(duty["max_water_m3h"], "最大允许水量 m³/h")
    req_water_pa = num(duty["max_water_pa"], "最大允许水阻 Pa")
    space = duty["space_mm"]
    require(isinstance(space, list) and len(space) == 3, "安装与检修包络须为 [L, W, H] mm")
    space_vals = [num(x, "空间包络 mm", 1.0, 50000.0) for x in space]

    cands = data["candidates"]
    require(isinstance(cands, list), "candidates 须为列表")

    missing: list[str] = []
    issues: list[str] = []
    comparisons: list[dict[str, Any]] = []
    eligible: list[dict[str, Any]] = []

    if len(cands) == 0:
        missing.append("未提供同工况厂家样本性能点 (candidates 为空)，无法完成设备筛选")
        return envelope(
            category="equipment_screening",
            status="pending_manufacturer_curves",
            formula="Same condition & operating point: air_m3h == duty, static_pa >= req, total_kw >= req, sensible_kw >= req, noise_db <= limit, water_m3h <= max, water_pa <= max, envelope <= space",
            input_source={"basis_id": basis_id, "condition": cond, "zone": zone},
            units={"airflow": "m³/h", "pressure": "Pa", "cooling": "kW", "noise": "dB(A)", "water": "m³/h"},
            tolerance="风量/水量点位匹配容差 <= 1e-4; 性能裕量 >= 0",
            missing=missing,
            issues=issues,
            result={"zone": zone, "eligible": [], "selected": None, "comparisons": []},
            scope="缺厂家同工况性能曲线时明确标待核，绝不填零或用样本铭牌占位替代选型。",
        )

    required_perf_fields = (
        "air_m3h",
        "static_pa",
        "total_kw",
        "sensible_kw",
        "noise_db",
        "water_m3h",
        "water_pa",
        "envelope_mm",
    )
    any_missing_curve = False

    for c in cands:
        closed_keys(
            c,
            ["model", "speed", "condition", "source_id"],
            [*required_perf_fields, "power_w", "curve_verified"],
        )
        model = short_id(c["model"], "型号")
        speed = short_id(c["speed"], "档位")
        c_cond = short_id(c["condition"], "样本工况")
        c_src = short_id(c["source_id"], "样本来源")

        if c.get("curve_verified") is not True:
            any_missing_curve = True
            missing.append(f"{model}({speed}): 厂家曲线未显式核实 (须明确 curve_verified=true)")
            comparisons.append({"model": model, "speed": speed, "state": "pending_manufacturer_curves"})
            continue

        absent = [f for f in required_perf_fields if c.get(f) is None]
        if absent:
            any_missing_curve = True
            missing.append(f"{model}({speed}): 缺少厂家同工况参数 {absent}")
            comparisons.append(
                {"model": model, "speed": speed, "state": "pending_manufacturer_curves", "missing_fields": absent}
            )
            continue

        if c_cond != cond:
            comparisons.append({"model": model, "speed": speed, "state": "different_condition"})
            continue

        c_air = num(c["air_m3h"], f"{model} 风量")
        c_pa = num(c["static_pa"], f"{model} 静压", 0.0, 1e5, allow_zero=True)
        c_tot = num(c["total_kw"], f"{model} 总冷量")
        c_sens = num(c["sensible_kw"], f"{model} 显冷量")
        require(
            c_sens <= c_tot + 1e-6,
            f"{model}({speed}): 候选显冷量 ({c_sens} kW) 大于总冷量 ({c_tot} kW)，曲线数据违背物理约束",
        )
        c_noise = num(c["noise_db"], f"{model} 噪声", 10.0, 130.0)
        c_wq = num(c["water_m3h"], f"{model} 水量")
        c_wpa = num(c["water_pa"], f"{model} 水阻", 0.0, 1e6, allow_zero=True)
        c_env = c["envelope_mm"]
        require(isinstance(c_env, list) and len(c_env) == 3, f"{model} 尺寸包络须为3维")
        c_env_vals = [num(x, f"{model} 包络尺寸", 1.0, 50000.0) for x in c_env]

        if abs(c_air - req_air) > 1e-4:
            comparisons.append({"model": model, "speed": speed, "state": "different_operating_point"})
            continue

        reject_reasons: list[str] = []
        if c_pa + 1e-6 < req_pa:
            reject_reasons.append(f"静压不足 ({c_pa} < {req_pa} Pa)")
        if c_tot + 1e-6 < req_tot:
            reject_reasons.append(f"总冷量不足 ({c_tot} < {req_tot} kW)")
        if c_sens + 1e-6 < req_sens:
            reject_reasons.append(f"显冷量不足 ({c_sens} < {req_sens} kW)")
        if c_noise > req_noise + 1e-6:
            reject_reasons.append(f"噪声超限 ({c_noise} > {req_noise} dB)")
        if c_wq > req_water_q + 1e-6:
            reject_reasons.append(f"水量超允许 ({c_wq} > {req_water_q} m³/h)")
        if c_wpa > req_water_pa + 1e-6:
            reject_reasons.append(f"水阻超可用压差 ({c_wpa} > {req_water_pa} Pa)")
        if any(a > b + 1e-6 for a, b in zip(c_env_vals, space_vals, strict=True)):
            reject_reasons.append(f"外形及检修尺寸超空间 ({c_env_vals} > {space_vals})")

        if reject_reasons:
            comparisons.append(
                {"model": model, "speed": speed, "state": "rejected", "reasons": reject_reasons}
            )
        else:
            row = {
                "model": model,
                "speed": speed,
                "source_id": c_src,
                "state": "candidate",
                "power_w": c.get("power_w"),
            }
            comparisons.append(row)
            eligible.append(row)

    status = "pending_manufacturer_curves" if (any_missing_curve and not eligible) else ("ok" if eligible else "no_eligible_candidate")
    if not eligible and not any_missing_curve:
        issues.append("所有候选点均未满足同工况校核限值")

    return envelope(
        category="equipment_screening",
        status=status,
        formula="Same condition & operating point: static_pa >= req, total_kw >= req, sensible_kw >= req, noise_db <= limit, water_m3h <= max, water_pa <= max, envelope_mm <= space_mm",
        input_source={"basis_id": basis_id, "condition": cond, "zone": zone},
        units={"airflow": "m³/h", "pressure": "Pa", "cooling": "kW", "noise": "dB(A)", "water": "m³/h"},
        tolerance="风量点位容差 <= 1e-4 m³/h; 各性能限值容差 1e-6",
        missing=missing,
        issues=issues,
        result={
            "zone": zone,
            "eligible": eligible,
            "selected": None,  # Never auto-selects equipment; requires engineer sign-off.
            "comparisons": comparisons,
        },
        scope="候选清单不等于最终选型或工程签审；缺同工况曲线时标待核，selected 恒为空。",
    )
