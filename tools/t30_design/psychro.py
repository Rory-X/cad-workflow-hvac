"""Category 2: Airflow & Psychrometrics using python-hvac (HumidAir) + PsychroLib SI + CoolProp."""

import math
import warnings
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def _state_from_db_rh(db_c: float, rh_pct: float, p_pa: float) -> dict[str, float]:
    import psychrolib as psy
    from hvac import Quantity as Q
    from hvac.fluids import HumidAir

    psy.SetUnitSystem(psy.SI)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="CoolProp could not solve for quantity.*sigma.*")
        ha = HumidAir(Tdb=Q(db_c, "degC"), RH=Q(rh_pct, "pct"), P=Q(p_pa, "Pa"))
        w_hvac = float(ha.W.to("kg/kg").m)
        h_hvac = float(ha.h.to("kJ/kg").m)
        v_hvac = float(ha.v.to("m**3/kg").m)
        tdp_hvac = float(ha.Tdp.to("degC").m)
        twb_hvac = float(ha.Twb.to("degC").m)

    w_psy = psy.GetHumRatioFromRelHum(db_c, rh_pct / 100.0, p_pa)
    h_psy = psy.GetMoistAirEnthalpy(db_c, w_psy) / 1000.0
    v_psy = psy.GetMoistAirVolume(db_c, w_psy, p_pa)
    tdp_psy = psy.GetTDewPointFromHumRatio(db_c, w_psy, p_pa)

    return {
        "dry_bulb_c": round(db_c, 4),
        "rh_pct": round(rh_pct, 4),
        "wet_bulb_c": round(twb_hvac, 4),
        "humidity_ratio_kg_kg": round(w_hvac, 7),
        "enthalpy_kj_kg": round(h_hvac, 4),
        "specific_volume_m3_kgda": round(v_hvac, 6),
        "dewpoint_c": round(tdp_hvac, 4),
        "psychrolib_cross_check": {
            "w_diff": round(abs(w_hvac - w_psy), 8),
            "h_diff_kj_kg": round(abs(h_hvac - h_psy), 5),
            "v_diff_m3_kg": round(abs(v_hvac - v_psy), 7),
            "tdp_diff_c": round(abs(tdp_hvac - tdp_psy), 5),
        },
    }


def _state_from_db_wb(db_c: float, wb_c: float, p_pa: float) -> dict[str, float]:
    import psychrolib as psy
    from hvac import Quantity as Q
    from hvac.fluids import HumidAir

    require(wb_c <= db_c, "湿球温度不能高于干球温度")
    psy.SetUnitSystem(psy.SI)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="CoolProp could not solve for quantity.*sigma.*")
        ha = HumidAir(Tdb=Q(db_c, "degC"), Twb=Q(wb_c, "degC"), P=Q(p_pa, "Pa"))
        w_hvac = float(ha.W.to("kg/kg").m)
        h_hvac = float(ha.h.to("kJ/kg").m)
        v_hvac = float(ha.v.to("m**3/kg").m)
        tdp_hvac = float(ha.Tdp.to("degC").m)
        rh_hvac = float(ha.RH.to("pct").m)

    w_psy = psy.GetHumRatioFromTWetBulb(db_c, wb_c, p_pa)
    h_psy = psy.GetMoistAirEnthalpy(db_c, w_psy) / 1000.0
    v_psy = psy.GetMoistAirVolume(db_c, w_psy, p_pa)
    tdp_psy = psy.GetTDewPointFromHumRatio(db_c, w_psy, p_pa)

    return {
        "dry_bulb_c": round(db_c, 4),
        "rh_pct": round(rh_hvac, 4),
        "wet_bulb_c": round(wb_c, 4),
        "humidity_ratio_kg_kg": round(w_hvac, 7),
        "enthalpy_kj_kg": round(h_hvac, 4),
        "specific_volume_m3_kgda": round(v_hvac, 6),
        "dewpoint_c": round(tdp_hvac, 4),
        "psychrolib_cross_check": {
            "w_diff": round(abs(w_hvac - w_psy), 8),
            "h_diff_kj_kg": round(abs(h_hvac - h_psy), 5),
            "v_diff_m3_kg": round(abs(v_hvac - v_psy), 7),
            "tdp_diff_c": round(abs(tdp_hvac - tdp_psy), 5),
        },
    }


def _resolve_state(spec: dict[str, Any] | None, p_pa: float, name: str, missing: list[str]) -> dict[str, float] | None:
    if spec is None:
        missing.append(f"缺少 {name} 空气状态参数")
        return None
    closed_keys(spec, ["dry_bulb_c"], ["rh_pct", "wet_bulb_c"])
    t = num(spec["dry_bulb_c"], f"{name} 干球温度", -30.0, 60.0, allow_zero=True)
    has_rh = spec.get("rh_pct") is not None
    has_wb = spec.get("wet_bulb_c") is not None
    require(not (has_rh and has_wb), f"{name} 不可同时指定 rh_pct 与 wet_bulb_c（过约束湿度状态）")
    if has_rh:
        rh = num(spec["rh_pct"], f"{name} 相对湿度", 0.0, 100.0, allow_zero=False)
        return _state_from_db_rh(t, rh, p_pa)
    if has_wb:
        wb = num(spec["wet_bulb_c"], f"{name} 湿球温度", -30.0, 60.0, allow_zero=True)
        return _state_from_db_wb(t, wb, p_pa)
    missing.append(f"{name} 缺少第二独立状态参数 (rh_pct 或 wet_bulb_c)")
    return None


def calc_airflow_psychrometrics(data: dict[str, Any]) -> dict[str, Any]:
    """Compute moist air states, enthalpy cooling capacity, sensible airflow screening, and dewpoint margin."""
    closed_keys(
        data,
        ["basis_id"],
        [
            "pressure_pa",
            "entering_state",
            "leaving_state",
            "room_state",
            "airflow_m3h",
            "sensible_load_kw",
            "latent_load_kw",
            "supply_temp_c",
        ],
    )
    basis_id = short_id(data["basis_id"], "热湿状态依据")
    missing: list[str] = []
    issues: list[str] = []

    if data.get("pressure_pa") is None:
        missing.append("缺少当地大气绝对压力 pressure_pa (Pa)")
        return envelope(
            category="airflow_psychrometrics",
            status="pending_missing_data",
            formula="Q_total = m_da * (h_in - h_out); V_sens = 3600 * v * Q_sens / ((1.006 + 1.86*W) * (T_room - T_supply))",
            input_source={"basis_id": basis_id},
            units={"airflow": "m³/h", "enthalpy": "kJ/kg_da", "load": "kW", "temp": "°C"},
            tolerance="python-hvac vs PsychroLib SI 焓差 <= 0.1 kJ/kg, 露点 <= 0.1 °C",
            missing=missing,
            result={"entering": None, "leaving": None, "room": None},
            scope="缺大气压或独立湿度参数时不得补填默认气象值。",
        )

    p_pa = num(data["pressure_pa"], "绝对大气压", 50000.0, 120000.0)
    entering = _resolve_state(data.get("entering_state"), p_pa, "entering_state", missing)
    leaving = _resolve_state(data.get("leaving_state"), p_pa, "leaving_state", missing)
    room = _resolve_state(data.get("room_state"), p_pa, "room_state", missing) if "room_state" in data else None

    airflow_m3h = num(data["airflow_m3h"], "风量", 0.0, 1e6) if data.get("airflow_m3h") is not None else None
    sens_kw = num(data["sensible_load_kw"], "室内显热", 0.0, 1e6, allow_zero=True) if data.get("sensible_load_kw") is not None else None
    lat_kw = num(data["latent_load_kw"], "室内潜热", 0.0, 1e6, allow_zero=True) if data.get("latent_load_kw") is not None else None

    mass_flow_kgda_s = None
    total_cooling_kw = None
    sensible_cooling_kw = None
    latent_cooling_kw = None
    sensible_required_m3h = None
    condensation_margin_c = None

    if entering and leaving and airflow_m3h is not None:
        # Exact enthalpy decomposition at constant leaving humidity ratio W_out:
        # Q_total = m_da * (h_in - h_out) = Q_sens + Q_lat identically.
        from hvac import Quantity as Q
        from hvac.fluids import HumidAir

        mass_flow_kgda_s = airflow_m3h / (3600.0 * entering["specific_volume_m3_kgda"])
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="CoolProp could not solve for quantity.*sigma.*")
            ha_mid = HumidAir(
                Tdb=Q(entering["dry_bulb_c"], "degC"),
                W=Q(leaving["humidity_ratio_kg_kg"], "kg/kg"),
                P=Q(p_pa, "Pa"),
            )
            h_mid = float(ha_mid.h.to("kJ/kg").m)
        dh = entering["enthalpy_kj_kg"] - leaving["enthalpy_kj_kg"]
        dh_sens = h_mid - leaving["enthalpy_kj_kg"]
        dh_lat = entering["enthalpy_kj_kg"] - h_mid
        total_cooling_kw = round(mass_flow_kgda_s * dh, 4)
        sensible_cooling_kw = round(mass_flow_kgda_s * dh_sens, 4)
        latent_cooling_kw = round(mass_flow_kgda_s * dh_lat, 4)
        if dh < 0:
            issues.append("处理后焓值高于进风焓值，非夏季降温除湿工况")

    if room is not None and sens_kw is not None:
        t_sup = data.get("supply_temp_c")
        if t_sup is None and leaving is not None:
            t_sup = leaving["dry_bulb_c"]
        if t_sup is None:
            missing.append("缺少送风干球温度 supply_temp_c")
        else:
            t_sup_val = num(t_sup, "送风干球温度", -10.0, 50.0, allow_zero=True)
            require(t_sup_val < room["dry_bulb_c"], "送风温度必须低于室内温度")
            cp_room = 1.006 + 1.86 * room["humidity_ratio_kg_kg"]
            # V (m3/h) = 3600 * v_room * Q_sens / (cp_moist * (T_room - T_sup))
            sensible_required_m3h = round(
                3600.0 * room["specific_volume_m3_kgda"] * sens_kw / (cp_room * (room["dry_bulb_c"] - t_sup_val)),
                3,
            )
            condensation_margin_c = round(t_sup_val - room["dewpoint_c"], 3)
            if condensation_margin_c < 0:
                issues.append(f"送风温度 ({t_sup_val}°C) 低于室内露点 ({room['dewpoint_c']}°C)，风口/风管外表面需防结露措施")

    if airflow_m3h is None:
        missing.append("缺少运行风量 airflow_m3h")

    status = "pending_missing_data" if missing else "ok"
    return envelope(
        category="airflow_psychrometrics",
        status=status,
        formula="m_da = V/(3600*v); Q_tot = m_da*(h_in - h_out); Q_sens = m_da*(h(T_in,W_out) - h_out); Q_lat = m_da*(h_in - h(T_in,W_out))",
        input_source={"basis_id": basis_id, "engines": ["python-hvac HumidAir", "PsychroLib SI", "CoolProp"]},
        units={
            "airflow": "m³/h",
            "mass_flow": "kg_da/s",
            "enthalpy": "kJ/kg_da",
            "humidity_ratio": "kg/kg_da",
            "load": "kW",
            "temp": "°C",
        },
        tolerance="python-hvac vs PsychroLib 焓差 <= 0.1 kJ/kg, 露点 <= 0.1 °C",
        missing=missing,
        issues=issues,
        result={
            "pressure_pa": p_pa,
            "entering": entering,
            "leaving": leaving,
            "room": room,
            "airflow_m3h": airflow_m3h,
            "dry_air_mass_flow_kg_s": round(mass_flow_kgda_s, 6) if mass_flow_kgda_s is not None else None,
            "enthalpy_total_cooling_kw": total_cooling_kw,
            "sensible_cooling_kw": sensible_cooling_kw,
            "latent_cooling_kw": latent_cooling_kw,
            "sensible_required_airflow_m3h": sensible_required_m3h,
            "room_sensible_input_kw": sens_kw,
            "room_latent_input_kw": lat_kw,
            "supply_minus_room_dewpoint_c": condensation_margin_c,
        },
        scope="python-hvac + PsychroLib SI + CoolProp 湿空气热湿复算；不作为示例项目气象默认取值依据。",
    )
