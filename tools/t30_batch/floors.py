"""Heterogeneous floor processors for G10 with strict domain & safety boundaries."""

import math
from typing import Any

from eng import require
from t30_design.common import closed_keys, num, short_id
from t30_design.loads import calc_hourly_cooling_load


def _check_24h(vals: Any, label: str) -> list[float]:
    require(isinstance(vals, list) and len(vals) == 24, f"{label} 须为 24 小时数组")
    return [num(x, f"{label} 逐时负荷", 0.0, 1e6, allow_zero=True) for x in vals]


def _normalize_equipment(items: list[dict[str, Any]], floor_id: str) -> list[dict[str, Any]]:
    out = []
    for eq in items:
        closed_keys(
            eq,
            ["tag", "kind", "sheet_ref"],
            ["model", "airflow_m3h", "cooling_kw", "water_m3h", "esp_pa", "power_kw", "curve_verified"],
        )
        out.append(
            {
                "tag": short_id(eq["tag"], "设备位号"),
                "kind": short_id(eq["kind"], "设备类型"),
                "floor": floor_id,
                "sheet_ref": short_id(eq["sheet_ref"], "图号来源"),
                "model": eq.get("model"),
                "airflow_m3h": eq.get("airflow_m3h"),
                "cooling_kw": eq.get("cooling_kw"),
                "water_m3h": eq.get("water_m3h"),
                "esp_pa": eq.get("esp_pa"),
                "power_kw": eq.get("power_kw"),
                "curve_verified": bool(eq.get("curve_verified", False)),
            }
        )
    return out


def _normalize_riser_ports(ports: list[dict[str, Any]], floor_id: str) -> list[dict[str, Any]]:
    out = []
    for p in ports:
        closed_keys(
            p,
            ["riser_id", "service", "direction", "flow_m3h", "dn_label"],
            ["elevation_m", "temp_supply_c", "temp_return_c"],
        )
        service = p["service"]
        require(service in ("CHW", "CW", "FAU", "EXHAUST", "CONDENSATE"), f"未知立管介质：{service}")
        direction = p["direction"]
        require(direction in ("tap_off", "main_source", "main_sink"), f"未知立管接口方向：{direction}")
        out.append(
            {
                "riser_id": short_id(p["riser_id"], "立管编号"),
                "floor": floor_id,
                "service": service,
                "direction": direction,
                "flow_m3h": num(p["flow_m3h"], f"{p['riser_id']} 流量", 0.0, 1e6, allow_zero=True),
                "dn_label": short_id(p["dn_label"], "立管管径"),
                "elevation_m": p.get("elevation_m"),
                "temp_supply_c": p.get("temp_supply_c"),
                "temp_return_c": p.get("temp_return_c"),
            }
        )
    return out


def process_standard_office(floor: dict[str, Any]) -> dict[str, Any]:
    """Process standard office floor (FCU + FAU, tapering ducts, CHW risers, sheets)."""
    closed_keys(
        floor,
        ["floor_id", "kind", "elevation_m", "rooms", "equipment", "riser_ports", "sheets"],
        ["basis_id", "day_id", "shared_base_with"],
    )
    fid = short_id(floor["floor_id"], "楼层")
    require("floor_peak_multiplier" not in floor, "严禁按单层峰值乘楼层数")
    require(
        isinstance(floor["rooms"], list) and all(rm.get("system_type") != "split_ac" for rm in floor["rooms"] if isinstance(rm, dict)),
        f"{fid}: standard_office 仅处理集中空调办公层，严禁混入 split_ac 分体机房间（请改用 dining_split_1f 异构楼层）",
    )
    load_res = calc_hourly_cooling_load(
        {
            "basis_id": floor.get("basis_id", f"{fid}-LOAD"),
            "day_id": floor.get("day_id", "SUM-0715"),
            "rooms": floor["rooms"],
            "additional_cooling_kw": [0.0] * 24,
            "rejection_add_kw": [0.0] * 24,
        }
    )
    require(load_res["status"] == "ok", f"{fid} 负荷计算未完成：{load_res['missing']}")
    r = load_res["result"]
    require(r["split_ac_excluded"]["peak_kw"] == 0.0, f"{fid}: standard_office 检测到未隔离分体机负荷")
    return {
        "floor_id": fid,
        "kind": "standard_office",
        "elevation_m": num(floor["elevation_m"], f"{fid} 标高", -50.0, 500.0, allow_zero=True),
        "status": "ok",
        "central_hourly_kw": r["central_plant"]["hourly_kw"],
        "split_hourly_kw": [0.0] * 24,
        "equipment": _normalize_equipment(floor["equipment"], fid),
        "riser_ports": _normalize_riser_ports(floor["riser_ports"], fid),
        "sheets": list(floor["sheets"]),
        "notes": [f"共控/独立层 {fid} 已按逐时曲线叠加；不借用单层乘层数。"],
    }


def process_dining_split_1f(floor: dict[str, Any]) -> dict[str, Any]:
    """Process 1F dining + wall-mounted split units; excludes split-AC cooling from central chiller."""
    closed_keys(
        floor,
        ["floor_id", "kind", "elevation_m", "rooms", "equipment", "riser_ports", "sheets"],
        ["basis_id", "day_id"],
    )
    fid = short_id(floor["floor_id"], "楼层")
    load_res = calc_hourly_cooling_load(
        {
            "basis_id": floor.get("basis_id", f"{fid}-LOAD"),
            "day_id": floor.get("day_id", "SUM-0715"),
            "rooms": floor["rooms"],
            "additional_cooling_kw": [0.0] * 24,
            "rejection_add_kw": [0.0] * 24,
        }
    )
    require(load_res["status"] == "ok", f"{fid} 负荷计算未完成：{load_res['missing']}")
    r = load_res["result"]
    split_count = sum(1 for rm in floor["rooms"] if rm.get("system_type") == "split_ac")
    require(split_count >= 1, f"{fid} 1F餐饮分体层至少应声明一个 split_ac 房间")
    return {
        "floor_id": fid,
        "kind": "dining_split_1f",
        "elevation_m": num(floor["elevation_m"], f"{fid} 标高", -50.0, 500.0, allow_zero=True),
        "status": "ok",
        "central_hourly_kw": r["central_plant"]["hourly_kw"],
        "split_hourly_kw": r["split_ac_excluded"]["hourly_kw"],
        "equipment": _normalize_equipment(floor["equipment"], fid),
        "riser_ports": _normalize_riser_ports(floor["riser_ports"], fid),
        "sheets": list(floor["sheets"]),
        "notes": [
            f"{fid} 餐饮分体机室内冷负荷已从集中冷站剔除，单列于 split_hourly_kw；集中新风（若设）已计入 central_hourly_kw。"
        ],
    }


def process_b1_chiller_plant(floor: dict[str, Any]) -> dict[str, Any]:
    """Process B1 chiller plant & risers, strictly separating CHW and CW loops."""
    closed_keys(
        floor,
        [
            "floor_id",
            "kind",
            "elevation_m",
            "chw_loop",
            "cw_loop",
            "additional_cooling_kw",
            "rejection_add_kw",
            "equipment",
            "riser_ports",
            "sheets",
        ],
    )
    fid = short_id(floor["floor_id"], "楼层")
    chw = closed_keys(floor["chw_loop"], ["loop_id", "supply_c", "return_c", "design_flow_m3h"])
    cw = closed_keys(floor["cw_loop"], ["loop_id", "supply_c", "return_c", "design_flow_m3h"])
    require(chw["loop_id"] != cw["loop_id"], "冷冻水与冷却水环路编号必须分开")
    chw_s = num(chw["supply_c"], "冷冻供水温度", 1.0, 20.0)
    chw_r = num(chw["return_c"], "冷冻回水温度", 2.0, 25.0)
    require(chw_r > chw_s, f"冷冻水回水温度 ({chw_r}°C) 必须高于供水温度 ({chw_s}°C)")
    cw_s = num(cw["supply_c"], "冷却供水温度", 15.0, 45.0)
    cw_r = num(cw["return_c"], "冷却回水温度", 16.0, 50.0)
    require(cw_r > cw_s, f"冷却水回水温度 ({cw_r}°C) 必须高于供水温度 ({cw_s}°C)")
    require(chw_s < cw_s and chw_r < cw_s, "冷冻水与冷却水温区冲突，疑似混水")
    ports = _normalize_riser_ports(floor["riser_ports"], fid)
    services = {p["service"] for p in ports}
    require("CHW" in services and "CW" in services, "B1 冷源层须同时声明 CHW 与 CW 独立立管接口")

    return {
        "floor_id": fid,
        "kind": "b1_chiller_plant",
        "elevation_m": num(floor["elevation_m"], f"{fid} 标高", -50.0, 500.0, allow_zero=True),
        "status": "ok",
        "additional_cooling_kw": _check_24h(floor["additional_cooling_kw"], f"{fid}-add_cool"),
        "rejection_add_kw": _check_24h(floor["rejection_add_kw"], f"{fid}-rej_add"),
        "chw_loop": chw,
        "cw_loop": cw,
        "equipment": _normalize_equipment(floor["equipment"], fid),
        "riser_ports": ports,
        "sheets": list(floor["sheets"]),
        "notes": ["冷冻水 (CHW) 与冷却水 (CW) 已严格分网核对，不得混用接口或水泵扬程。"],
    }


def process_roof_cooling_tower(floor: dict[str, Any]) -> dict[str, Any]:
    """Process rooftop cooling towers & condenser water loop (strictly separated from CHW)."""
    closed_keys(
        floor,
        ["floor_id", "kind", "elevation_m", "cw_supply_c", "cw_return_c", "design_cw_flow_m3h", "equipment", "riser_ports", "sheets"],
        ["structural_load_checked", "drift_intake_distance_m", "noise_limit_dba"],
    )
    fid = short_id(floor["floor_id"], "楼层")
    ports = _normalize_riser_ports(floor["riser_ports"], fid)
    require(all(p["service"] != "CHW" for p in ports), "屋面冷却塔层严禁接入冷冻水 CHW 立管")
    require(any(p["service"] == "CW" for p in ports), "屋面冷却塔层必须声明冷却水 CW 接口")
    ts = num(floor["cw_supply_c"], "冷却塔出水温度", 15.0, 45.0)
    tr = num(floor["cw_return_c"], "冷却塔进水温度", 15.0, 50.0)
    require(tr > ts, "冷却塔进水温度必须高于出水温度")

    issues: list[str] = []
    if floor.get("structural_load_checked") is not True:
        issues.append("屋面冷却塔湿重结构荷载尚未经结构专业确认")
    if floor.get("drift_intake_distance_m") is None:
        issues.append("冷却塔距最近新风采风口/卫生间排风口距离未确认")

    return {
        "floor_id": fid,
        "kind": "roof_cooling_tower",
        "elevation_m": num(floor["elevation_m"], f"{fid} 标高", -50.0, 500.0, allow_zero=True),
        "status": "ok",
        "cw_supply_c": ts,
        "cw_return_c": tr,
        "design_cw_flow_m3h": num(floor["design_cw_flow_m3h"], "冷却水总流量 m³/h"),
        "equipment": _normalize_equipment(floor["equipment"], fid),
        "riser_ports": ports,
        "sheets": list(floor["sheets"]),
        "issues": issues,
        "notes": ["屋面冷却水系统仅连接冷却塔与冷机冷凝器，严格独立于冷冻水。"],
    }


def process_b1_smoke_control(floor: dict[str, Any]) -> dict[str, Any]:
    """Process B1 garage & plant-room smoke control.

    Requires explicit applicable code inputs & verified room uses/openings.
    STRICTLY FORBIDS inferring smoke zones from architectural fire-alarm schematics.
    """
    closed_keys(
        floor,
        ["floor_id", "kind", "elevation_m", "zones", "equipment", "sheets"],
        ["riser_ports", "inferred_from_fire_alarm_schematic"],
    )
    fid = short_id(floor["floor_id"], "楼层")
    require(
        floor.get("inferred_from_fire_alarm_schematic") is not True,
        "严禁从建筑消防/火灾自动报警示意图直接推定防烟分区或排烟风量",
    )

    zones_in = floor["zones"]
    require(isinstance(zones_in, list) and len(zones_in) >= 1, "防排烟专项至少需要一个显式防烟/防护分区")
    zone_out = []
    for z in zones_in:
        closed_keys(
            z,
            [
                "zone_id",
                "space_use",
                "area_m2",
                "clear_height_m",
                "code_basis",
                "source_type",
                "smoke_exhaust_m3h",
                "makeup_air_m3h",
                "damper_linkage",
            ],
            ["official_fire_review_approved", "natural_makeup_exemption"],
        )
        require(
            z["source_type"] != "architectural_fire_alarm_schematic",
            f"{z['zone_id']}: 严禁以建筑消防示意图替代正式防排烟分区依据",
        )
        require(
            z["source_type"] in ("explicit_code_calculation", "official_fire_design_basis"),
            f"{z['zone_id']}: 未知防排烟依据类型 {z['source_type']}",
        )
        short_id(z["zone_id"], "防烟分区号")
        require(isinstance(z["code_basis"], str) and len(z["code_basis"].strip()) >= 4, f"{z['zone_id']} 缺少适用规范条款 code_basis")
        area = num(z["area_m2"], f"{z['zone_id']} 面积 m²")
        ch = num(z["clear_height_m"], f"{z['zone_id']} 净高 m", 1.5, 30.0)
        ex = num(z["smoke_exhaust_m3h"], f"{z['zone_id']} 排烟量 m³/h")
        mk = num(z["makeup_air_m3h"], f"{z['zone_id']} 补风量 m³/h", 0.0, 1e6, allow_zero=True)
        # GB 51251-2017 §4.5.2: mechanical makeup air >= 50% of exhaust unless verified natural-makeup opening exemption
        ratio = round(mk / ex, 4)
        exemp = z.get("natural_makeup_exemption")
        exemp_valid = False
        if exemp is not None:
            closed_keys(exemp, ["basis_id", "opening_area_m2"])
            short_id(exemp["basis_id"], f"{z['zone_id']} 自然补风豁免依据")
            num(exemp["opening_area_m2"], f"{z['zone_id']} 自然补风有效开口面积 m²", 0.1, 1000.0)
            exemp_valid = True
        require(
            ratio + 1e-6 >= 0.5 or exemp_valid,
            f"{z['zone_id']}: 补风量/排烟量比例 ({ratio:.2%}) 小于 GB 51251-2017 §4.5.2 最低要求 50%，且未提供经核定的自然补风开口豁免依据",
        )
        zone_out.append(
            {
                "zone_id": z["zone_id"],
                "space_use": z["space_use"],
                "area_m2": area,
                "clear_height_m": ch,
                "code_basis": z["code_basis"],
                "smoke_exhaust_m3h": ex,
                "makeup_air_m3h": mk,
                "makeup_to_exhaust_ratio": ratio,
                "natural_makeup_exemption": exemp,
                "official_fire_review_approved": bool(z.get("official_fire_review_approved", False)),
            }
        )

    return {
        "floor_id": fid,
        "kind": "b1_smoke_control",
        "elevation_m": num(floor["elevation_m"], f"{fid} 标高", -50.0, 500.0, allow_zero=True),
        "status": "ok",
        "smoke_zones": zone_out,
        "equipment": _normalize_equipment(floor["equipment"], fid),
        "riser_ports": _normalize_riser_ports(floor.get("riser_ports", []), fid),
        "sheets": list(floor["sheets"]),
        "notes": ["防排烟专项按显式规范条款与机房用途核算；软件复核不替代消防设计审查或竣工验收。"],
    }


HANDLERS = {
    "standard_office": process_standard_office,
    "dining_split_1f": process_dining_split_1f,
    "b1_chiller_plant": process_b1_chiller_plant,
    "roof_cooling_tower": process_roof_cooling_tower,
    "b1_smoke_control": process_b1_smoke_control,
}
