"""Category 7: Chilled water flow rate and closed-loop hydraulic balance.

Strictly separates chilled water (CHW) and condenser water (CW), and NEVER infers actual bore from DN.
"""

import math
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def _water_props(temp_c: float, pressure_pa: float) -> tuple[float, float]:
    from CoolProp.CoolProp import PropsSI

    t_k = num(temp_c, "水温 °C", 0.1, 60.0) + 273.15
    p = num(pressure_pa, "工作压力 Pa", 80000.0, 3000000.0)
    rho = PropsSI("Dmass", "T", t_k, "P", p, "Water")
    mu = PropsSI("VISCOSITY", "T", t_k, "P", p, "Water")
    require(math.isfinite(rho) and math.isfinite(mu) and 950.0 < rho < 1050.0, "液态水物性未核实")
    return float(rho), float(mu)


def _colebrook_darcy(re_val: float, rel_rough: float) -> tuple[float | None, str]:
    if re_val < 2300.0:
        return 64.0 / re_val, "laminar"
    if re_val < 4000.0:
        return None, "transition_unresolved"
    inv = 7.0
    for _ in range(60):
        nxt = -2.0 * math.log10(rel_rough / 3.7 + 2.51 * inv / re_val)
        if abs(nxt - inv) < 1e-11:
            return 1.0 / (nxt * nxt), "turbulent_colebrook"
        inv = nxt
    raise ValueError("Colebrook 未收敛")


def calc_hydronic_flow_balance(data: dict[str, Any]) -> dict[str, Any]:
    """Compute CHW flow V = 3600*Q/(rho*cp*dT), segment Darcy-Weisbach loss, and branch hydraulic balance."""
    closed_keys(
        data,
        ["basis_id", "loop_type", "water", "segments", "circuits"],
        ["coolant", "available_head_pa", "imbalance_limit_pct"],
    )
    basis_id = short_id(data["basis_id"], "水力依据")
    loop_type = data["loop_type"]
    require(loop_type in ("CHW", "CW"), "水系统类型必须明确为 CHW(冷冻水) 或 CW(冷却水)")

    w_cfg = closed_keys(data["water"], ["temperature_c", "pressure_pa", "roughness_mm"], ["limit_ms", "limit_pa_m"])
    temp_c = num(w_cfg["temperature_c"], "水侧温度", 0.1, 55.0)
    if loop_type == "CHW":
        require(temp_c <= 20.0, f"冷冻水 (CHW) 温度 ({temp_c}°C) 超过合理上限 20°C，疑似混入冷却水工况")
    else:
        require(temp_c >= 15.0, f"冷却水 (CW) 温度 ({temp_c}°C) 低于合理下限 15°C，疑似混入冷冻水工况")
    p_pa = num(w_cfg["pressure_pa"], "绝对压力", 80000.0, 3000000.0)
    rough_mm = num(w_cfg["roughness_mm"], "管壁粗糙度 mm", 0.0, 5.0, allow_zero=True)
    rho, mu = _water_props(temp_c, p_pa)

    coolant = data.get("coolant")
    missing: list[str] = []
    issues: list[str] = []
    flow_factor = None
    if coolant is None:
        missing.append("缺少介质热容与温差参数 coolant (specific_heat_kj_kgk, delta_k)")
    else:
        c_cfg = closed_keys(coolant, ["density_kg_m3", "specific_heat_kj_kgk", "delta_k"])
        c_rho = num(c_cfg["density_kg_m3"], "换算密度", 900.0, 1100.0)
        c_cp = num(c_cfg["specific_heat_kj_kgk"], "比热容", 3.5, 4.5)
        c_dt = num(c_cfg["delta_k"], "供回水温差 K", 0.5, 25.0)
        flow_factor = 3600.0 / (c_rho * c_cp * c_dt)

    segs_in = data["segments"]
    circuits_in = data["circuits"]
    require(isinstance(segs_in, dict) and segs_in, "需要水管段集合")
    require(isinstance(circuits_in, list) and len(circuits_in) >= 1, "至少需要一条水力环路")

    v_lim = num(w_cfg["limit_ms"], "水速上限", 0.1, 10.0) if w_cfg.get("limit_ms") is not None else None
    g_lim = num(w_cfg["limit_pa_m"], "比摩阻上限", 1.0, 5000.0) if w_cfg.get("limit_pa_m") is not None else None

    seg_out: dict[str, dict[str, Any]] = {}
    for sid, seg in segs_in.items():
        closed_keys(seg, ["loop_type", "dn_label", "length_m"], ["inner_mm", "flow_m3h", "cooling_kw"])
        require(
            seg["loop_type"] == loop_type,
            f"严禁混用冷冻水与冷却水系统：{sid} 为 {seg['loop_type']}，当前环路为 {loop_type}",
        )
        length_m = num(seg["length_m"], f"{sid} 管长", 0.0, 50000.0)
        q_m3h = seg.get("flow_m3h")
        if q_m3h is not None and seg.get("cooling_kw") is not None and flow_factor is not None:
            q_from_kw = num(seg["cooling_kw"], f"{sid} 冷量 kW", 0.0, 1e6, allow_zero=True) * flow_factor
            q_given = num(q_m3h, f"{sid} 流量 m³/h")
            require(
                abs(q_given - q_from_kw) <= max(1e-3, 0.01 * q_given),
                f"{sid}: 给定流量 ({q_given} m³/h) 与冷量折算流量 ({round(q_from_kw, 4)} m³/h) 矛盾",
            )
        elif q_m3h is None and seg.get("cooling_kw") is not None and flow_factor is not None:
            q_m3h = num(seg["cooling_kw"], f"{sid} 冷量 kW", 0.0, 1e6, allow_zero=True) * flow_factor
        if q_m3h is None:
            missing.append(f"{sid}: 缺少流量 flow_m3h 或冷量+温差参数")
            seg_out[sid] = {"dn_label": seg["dn_label"], "straight_pa": None}
            continue
        q_val = num(q_m3h, f"{sid} 流量 m³/h")

        if seg.get("inner_mm") is None:
            missing.append(f"{sid} ({seg['dn_label']}): 缺少实际内径 inner_mm，严禁以公称 DN 代替内径")
            seg_out[sid] = {"dn_label": seg["dn_label"], "flow_m3h": round(q_val, 5), "straight_pa": None}
            continue

        inner_mm = num(seg["inner_mm"], f"{sid} 实际内径 mm", 1.0, 6000.0)
        d_m = inner_mm / 1000.0
        area = math.pi * d_m * d_m / 4.0
        vel = q_val / 3600.0 / area
        re_val = rho * vel * d_m / mu
        f_darcy, method = _colebrook_darcy(re_val, rough_mm / 1000.0 / d_m)
        if f_darcy is None:
            missing.append(f"{sid}: 雷诺数 {round(re_val, 1)} 处于过渡区 ({method})")
            seg_out[sid] = {"dn_label": seg["dn_label"], "flow_m3h": round(q_val, 5), "inner_mm": inner_mm, "velocity_ms": round(vel, 5), "straight_pa": None}
            continue

        grad = f_darcy * rho * vel * vel / (2.0 * d_m)
        dp_straight = grad * length_m
        if v_lim is not None and vel > v_lim:
            issues.append(f"{sid}: 流速 {round(vel, 3)} m/s 超过限值 {v_lim} m/s")
        if g_lim is not None and grad > g_lim:
            issues.append(f"{sid}: 比摩阻 {round(grad, 2)} Pa/m 超过限值 {g_lim} Pa/m")

        seg_out[sid] = {
            "dn_label": seg["dn_label"],
            "inner_mm": inner_mm,
            "flow_m3h": round(q_val, 5),
            "velocity_ms": round(vel, 5),
            "reynolds": round(re_val, 1),
            "darcy_f": round(f_darcy, 7),
            "friction_pa_m": round(grad, 4),
            "straight_pa": round(dp_straight, 4),
            "method": method,
        }

    circuit_out: list[dict[str, Any]] = []
    complete_dps: list[float] = []
    for c in circuits_in:
        closed_keys(c, ["circuit_id", "segments"], ["fittings_pa", "coil_pa", "valves_pa", "cooling_kw"])
        cid = short_id(c["circuit_id"], "环路编号")
        c_segs = c["segments"]
        require(len(c_segs) == len(set(c_segs)) and len(c_segs) >= 1, f"{cid} 管段列表无效")
        for s in c_segs:
            require(s in seg_out, f"{cid} 引用未知管段 {s}")

        straight_vals = [seg_out[s]["straight_pa"] for s in c_segs]
        c_missing = any(v is None for v in straight_vals)
        extras: dict[str, float | None] = {}
        for ek in ("fittings_pa", "coil_pa", "valves_pa"):
            if c.get(ek) is None:
                missing.append(f"环路 {cid}: 缺少 {ek}")
                extras[ek] = None
                c_missing = True
            else:
                extras[ek] = num(c[ek], f"{cid} {ek}", 0.0, 1e6, allow_zero=True)

        calc_q = None
        if c.get("cooling_kw") is not None and flow_factor is not None:
            calc_q = round(num(c["cooling_kw"], f"{cid} 冷量", 0.0, 1e6) * flow_factor, 5)
            seg_flows = [seg_out[s].get("flow_m3h") for s in c_segs]
            if all(v is not None for v in seg_flows):
                min_seg_q = min(seg_flows)
                tol = max(1e-3, 0.01 * calc_q)
                require(
                    abs(min_seg_q - calc_q) <= tol,
                    f"环路 {cid}: 冷量折算支路流量 ({calc_q} m³/h) 与环路最末支管流量 ({min_seg_q} m³/h) 不一致",
                )

        total_dp = (
            round(
                math.fsum(v for v in straight_vals if v is not None)
                + math.fsum(v for v in extras.values() if v is not None),
                4,
            )
            if not c_missing
            else None
        )
        if total_dp is not None:
            complete_dps.append(total_dp)

        circuit_out.append(
            {
                "circuit_id": cid,
                "calculated_flow_m3h": calc_q,
                "straight_pa": round(math.fsum(v for v in straight_vals if v is not None), 4)
                if not any(v is None for v in straight_vals)
                else None,
                "extras_pa": extras,
                "total_circuit_pa": total_dp,
                "complete": not c_missing,
            }
        )

    worst_dp = max(complete_dps) if len(complete_dps) == len(circuits_in) else None
    best_dp = min(complete_dps) if len(complete_dps) == len(circuits_in) else None
    imbalance_pct = None
    balance_ok = None
    limit_pct = num(data.get("imbalance_limit_pct", 15.0), "不平衡率限值 %", 0.1, 100.0)

    if worst_dp is not None and best_dp is not None and worst_dp > 0:
        imbalance_pct = round((worst_dp - best_dp) / worst_dp * 100.0, 3)
        balance_ok = imbalance_pct <= limit_pct + 1e-6
        for row in circuit_out:
            row["balancing_throttle_pa"] = round(worst_dp - row["total_circuit_pa"], 4)
        if not balance_ok:
            issues.append(f"并联环路自然不平衡率 {imbalance_pct}% > 限值 {limit_pct}%，需设静态/动态平衡阀节流")

    head_margin_pa = None
    if data.get("available_head_pa") is not None and worst_dp is not None:
        avail_head = num(data["available_head_pa"], "可用循环压差 Pa")
        head_margin_pa = round(avail_head - worst_dp, 4)
        if head_margin_pa < 0:
            issues.append(f"水泵可用压差 ({avail_head} Pa) 低于最不利环路阻力 ({worst_dp} Pa)")

    status = "pending_missing_data" if missing else ("ok" if not issues else "needs_balancing_or_review")
    return envelope(
        category="hydronic_flow_balance",
        status=status,
        formula="V = 3600*Q/(rho*cp*dT); ΔP_straight = f*(L/D)*(ρv²/2); Imbalance% = (ΔP_max - ΔP_min)/ΔP_max * 100",
        input_source={"basis_id": basis_id, "loop_type": loop_type, "fluid": "CoolProp Water"},
        units={"flow": "m³/h", "pressure": "Pa", "velocity": "m/s", "imbalance": "%"},
        tolerance=f"Darcy-Colebrook <= 1e-11; 水力不平衡率限值 <= {limit_pct}%",
        missing=missing,
        issues=issues,
        result={
            "loop_type": loop_type,
            "water_density_kg_m3": round(rho, 4),
            "water_viscosity_pa_s": mu,
            "segments": seg_out,
            "circuits": circuit_out,
            "worst_circuit_pa": worst_dp,
            "best_circuit_pa": best_dp,
            "imbalance_pct": imbalance_pct,
            "balance_within_limit": balance_ok,
            "head_margin_pa": head_margin_pa,
        },
        scope="闭式水路按实际内径计算比摩阻与环路阻力；冷源与冷却水分开；缺内径或阀件/盘管阻力不填零。",
    )
