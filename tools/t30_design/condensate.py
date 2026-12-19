"""Category 9: Condensate pipe sizing, slope, water-seal trap height, and drainage check."""

import math
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id

# GB 50736-2012 reference empirical table (cooling kW -> min nominal DN when slope >= 1%)
_CONDENSATE_TABLE = (
    (7.0, 20, "DN20"),
    (17.6, 25, "DN25"),
    (100.0, 32, "DN32"),
    (176.0, 40, "DN40"),
    (598.0, 50, "DN50"),
    (1055.0, 65, "DN65"),
    (1512.0, 80, "DN80"),
)
_CONSERVATIVE_CONDENSATE_L_PER_H_KW = 0.65


def _min_dn_for_cooling_kw(q_kw: float) -> tuple[int, str]:
    for cap_kw, dn_num, dn_lbl in _CONDENSATE_TABLE:
        if q_kw <= cap_kw:
            return dn_num, dn_lbl
    return 100, "DN100"


def calc_condensate_sizing(data: dict[str, Any]) -> dict[str, Any]:
    """Verify condensate pipe DN, minimum slope (>= 1%), trap seal height (>= ESP_mmAq + 50 mm), and insulation."""
    closed_keys(
        data,
        ["basis_id", "unit_id"],
        [
            "cooling_kw",
            "condensate_rate_l_h",
            "pipe_dn",
            "slope_pct",
            "min_slope_pct",
            "fan_static_pa",
            "fan_chamber_polarity",
            "trap_seal_mm",
            "insulation_mm",
            "drain_destination",
        ],
    )
    basis_id = short_id(data["basis_id"], "凝结水依据")
    unit_id = short_id(data["unit_id"], "设备编号")

    missing: list[str] = []
    issues: list[str] = []

    q_kw = data.get("cooling_kw")
    rate_lh = data.get("condensate_rate_l_h")
    if q_kw is None and rate_lh is None:
        missing.append("缺少设备冷量 cooling_kw 或实算凝结水量 condensate_rate_l_h")
    if data.get("pipe_dn") is None:
        missing.append("缺少凝结水接管公称直径 pipe_dn")
    if data.get("slope_pct") is None:
        missing.append("缺少凝结水管安装坡度 slope_pct (%)")
    if data.get("insulation_mm") is None:
        missing.append("缺少凝结水管防结露保温厚度 insulation_mm (mm)")
    if data.get("drain_destination") is None:
        missing.append("缺少凝结水排水去向 drain_destination (须间接排水至地漏/水封井)")

    # If unit has fan static pressure (esp), trap height check is mandatory for negative-pressure chambers
    polarity = data.get("fan_chamber_polarity", "negative")
    require(polarity in ("negative", "positive", "neutral"), "积水盘段静压极性须为 negative/positive/neutral")
    fan_pa = data.get("fan_static_pa")
    trap_mm = data.get("trap_seal_mm")
    if polarity != "neutral":
        if fan_pa is None:
            missing.append("缺少积水盘段静压 fan_static_pa (Pa) 以校核水封高度")
        if trap_mm is None:
            missing.append("缺少存水弯水封高度 trap_seal_mm (mm)")

    if missing:
        return envelope(
            category="condensate_sizing",
            status="pending_missing_data",
            formula="Min_DN = max(table(Q_kw), table(rate_lh/0.65)) at slope >= 1%; Trap_seal_mm >= |P_fan_pa| / 9.80665 + 50 mm",
            input_source={"basis_id": basis_id, "unit_id": unit_id},
            units={"cooling": "kW", "condensate": "L/h", "slope": "%", "pressure": "Pa", "trap": "mm"},
            tolerance="坡度 >= 1.0%; 水封高度 >= 负压水柱 + 50 mm; 最小管径 >= DN20",
            missing=missing,
            result={"unit_id": unit_id, "recommended_min_dn": None, "required_trap_mm": None},
            scope="缺冷量/凝结水量、管径、坡度、保温或水封高度时不默认合格。",
        )

    q_val = num(q_kw, "制冷量 kW") if q_kw is not None else None
    rate_val = (
        num(rate_lh, "凝结水量 L/h", 0.0, 10000.0, allow_zero=False)
        if rate_lh is not None
        else round(q_val * _CONSERVATIVE_CONDENSATE_L_PER_H_KW, 3)
    )

    dn_candidates: list[tuple[int, str]] = []
    if q_val is not None:
        dn_candidates.append(_min_dn_for_cooling_kw(q_val))
    if rate_lh is not None:
        equiv_kw = rate_val / _CONSERVATIVE_CONDENSATE_L_PER_H_KW
        dn_candidates.append(_min_dn_for_cooling_kw(equiv_kw))

    rec_dn_num, rec_dn_label = max(dn_candidates, key=lambda x: x[0])

    pipe_dn_raw = str(data["pipe_dn"]).strip().upper()
    require(pipe_dn_raw.startswith("DN") and pipe_dn_raw[2:].isdigit(), f"无效凝结水管径：{pipe_dn_raw}")
    pipe_dn_num = int(pipe_dn_raw[2:])

    slope = num(data["slope_pct"], "坡度 %", 0.0, 20.0, allow_zero=True)
    min_slope = num(data.get("min_slope_pct", 1.0), "最小坡度 %", 0.1, 10.0)

    if pipe_dn_num < rec_dn_num:
        basis_desc = f"冷量 {q_val} kW" if q_val is not None else f"凝结水量 {rate_val} L/h (折算 {round(rate_val / _CONSERVATIVE_CONDENSATE_L_PER_H_KW, 1)} kW)"
        issues.append(f"凝结水管径 {pipe_dn_raw} 小于 GB 50736 参考最小管径 {rec_dn_label} ({basis_desc})")
    if slope + 1e-6 < min_slope:
        issues.append(f"凝结水坡度 {slope}% 小于最小要求 {min_slope}%")

    req_trap_mm = None
    actual_trap_mm = None
    if polarity != "neutral":
        p_abs = abs(num(fan_pa, "积水盘段静压 Pa", -10000.0, 10000.0, allow_zero=True))
        req_trap_mm = round(p_abs / 9.80665 + 50.0, 2)
        actual_trap_mm = num(trap_mm, "实设水封高度 mm", 0.0, 2000.0, allow_zero=True)
        if actual_trap_mm + 1e-6 < req_trap_mm:
            issues.append(
                f"存水弯水封高度 {actual_trap_mm} mm 小于所需 {req_trap_mm} mm (|ΔP|/9.807 + 50 mm)"
            )

    insul_mm = num(data["insulation_mm"], "保温厚度 mm", 0.0, 100.0, allow_zero=True)
    if insul_mm <= 0.0:
        issues.append("凝结水管未设防结露保温层 (insulation_mm <= 0)")

    status = "ok" if not issues else "failed_check"
    return envelope(
        category="condensate_sizing",
        status=status,
        formula="Min_DN = table(Q_kw) at slope >= 1.0%; H_trap_min = |P_fan_pa| / 9.80665 + 50 mm",
        input_source={"basis_id": basis_id, "unit_id": unit_id, "standard": "GB 50736-2012"},
        units={"cooling": "kW", "condensate": "L/h", "slope": "%", "trap": "mm"},
        tolerance="坡度 >= 1.0%; 水封高度 >= 计算要求 (容差 0 mm)",
        missing=missing,
        issues=issues,
        result={
            "unit_id": unit_id,
            "cooling_kw": q_val,
            "estimated_condensate_l_h": rate_val,
            "pipe_dn": pipe_dn_raw,
            "recommended_min_dn": rec_dn_label,
            "slope_pct": slope,
            "min_slope_pct": min_slope,
            "required_trap_mm": req_trap_mm,
            "actual_trap_mm": actual_trap_mm,
            "drain_destination": data["drain_destination"],
        },
        scope="凝结水管径按冷量与坡度校核，存水弯水封按机组正负静压加50mm余量校核；不替代现场排水坡高测量。",
    )
