"""Hydraulic-diameter Darcy-Weisbach screening. Actual bore is never inferred from DN."""

import math
import re
from functools import lru_cache
from eng import require
from hvac_stage.store import number, short_id, closed


@lru_cache(maxsize=24)
def fluid(kind, temp, pressure):
    from CoolProp.CoolProp import PropsSI

    require(kind in ("Air", "Water"), "只支持干空气和液态水")
    t = number(temp, "物性温度", -30 if kind == "Air" else 0.1, 55) + 273.15
    p = number(
        pressure, "绝对压力", 40000 if kind == "Air" else 80000, 120000 if kind == "Air" else 3000000
    )
    rho = PropsSI("Dmass", "T", t, "P", p, kind)
    mu = PropsSI("VISCOSITY", "T", t, "P", p, kind)
    require(
        math.isfinite(rho)
        and math.isfinite(mu)
        and 0 < mu < 1
        and (0 < rho < 3 if kind == "Air" else 950 < rho < 1050),
        "物性未核实",
    )
    return rho, mu


def friction(reynolds, epsilon, circular):
    require(reynolds > 0 and 0 <= epsilon <= 0.05, "无效雷诺数或粗糙度超出模型")
    if reynolds < 2300:
        return (64 / reynolds, "round_laminar") if circular else (None, "rectangular_laminar_unresolved")
    if reynolds < 4000:
        return None, "transition_unresolved"
    inv = 7.0
    for i in range(60):
        updated = -2 * math.log10(epsilon / 3.7 + 2.51 * inv / reynolds)
        if abs(inv - updated) < 1e-11:
            return 1 / updated**2, "turbulent_colebrook"
        inv = updated
    raise ValueError("Colebrook 未收敛")


def straight(flow_m3h, length_m, size_mm, props, roughness_mm):
    rho, mu = props
    number(flow_m3h, "体积流量")
    number(length_m, "直段长度", 0, 50000)
    number(roughness_mm, "绝对粗糙度 mm", 0, 10, True)
    require(type(size_mm) in (list, tuple) and len(size_mm) in (1, 2), "缺少截面")
    dims = [number(v, "内尺寸", 0, 10000) / 1000 for v in size_mm]
    round_pipe = len(dims) == 1
    if round_pipe:
        d = dims[0]
        area = math.pi * d * d / 4
    else:
        w, h = dims
        area = w * h
        d = 2 * area / (w + h)
    vel = flow_m3h / 3600 / area
    reynolds = rho * vel * d / mu
    require(
        math.isfinite(vel) and vel <= (30 if round_pipe else 75), "速度超出试算能力，复核流量与内尺寸"
    )
    factor, method = friction(reynolds, roughness_mm / 1000 / d, round_pipe)
    grad = None if factor is None else factor * rho * vel * vel / (2 * d)
    return dict(
        d_h_mm=round(d * 1000, 6),
        velocity_ms=round(vel, 7),
        reynolds=round(reynolds, 2),
        darcy_f=round(factor, 10) if factor is not None else None,
        method=method,
        friction_pa_m=round(grad, 7) if grad is not None else None,
        straight_pa=round(grad * length_m, 7) if grad is not None else None,
    )


def model(inputs, kind):
    require(kind in ("Air", "Water"), "未知介质")
    if inputs is None:
        return None
    closed(
        inputs,
        ["basis_id", "temperature_c", "pressure_pa", "roughness_mm"],
        ["inner_mm", "limit_ms", "limit_pa_m"] if kind == "Water" else ["rh_pct"],
    )
    short_id(inputs["basis_id"], "来源编号")
    number(inputs["roughness_mm"], "粗糙度", 0, 5, True)
    for k, cap in [("limit_ms", 10), ("limit_pa_m", 10000), ("rh_pct", 100)]:
        if k in inputs:
            number(inputs[k], k, 0, cap)
    t = inputs["temperature_c"]
    p = inputs["pressure_pa"]
    number(t, "温度", -31, 55)
    number(p, "气压", 0, 3e6)
    props = fluid(kind, t, p)
    out = dict(**inputs, medium=kind, density_kg_m3=props[0], dynamic_viscosity_pa_s=props[1])
    if kind == "Water":
        ids = inputs.get("inner_mm", {})
        require(type(ids) is dict and len(ids) <= 60, "按公称标签传入内径表")
        for name, d in ids.items():
            require(isinstance(name, str) and re.fullmatch("DN[1-9][0-9]{0,3}", name), "未知公称标签")
            number(d, "内径 mm", 1, 6000)
        require(len(set(ids.values())) == len(ids), "内径表有重复值")
    elif "rh_pct" in inputs:
        import psychrolib as psy

        psy.SetUnitSystem(psy.SI)
        out["air_dewpoint_c"] = round(psy.GetTDewPointFromRelHum(t, inputs["rh_pct"] / 100), 4)
    return out


def evaluate(cfg, q, length_m, dim):
    return straight(
        q, length_m, dim, (cfg["density_kg_m3"], cfg["dynamic_viscosity_pa_s"]), cfg["roughness_mm"]
    )


def screen_pipe(cfg, q, length_m, label):
    if cfg is None or q is None:
        return dict(status="flow_missing" if q is None else "conditions_missing", straight_pa=None)
    table = cfg.get("inner_mm", {})
    vlimit = cfg.get("limit_ms")
    flimit = cfg.get("limit_pa_m")
    d = table.get(label)
    r = dict(status="bore_missing", inner_mm=d, straight_pa=None, comparison_issues=[], candidate=None)
    if vlimit:
        r["min_id_by_velocity_mm"] = round(math.sqrt(q / 3600 * 4 / (math.pi * vlimit)) * 1000, 4)
    if d is not None:
        val = evaluate(cfg, q, length_m, [d])
        r.update(val)
        r["status"] = "velocity_and_friction" if val["straight_pa"] is not None else "friction_missing"
        if vlimit and val["velocity_ms"] > vlimit:
            r["comparison_issues"].append("超过给定速度")
        if flimit and val["friction_pa_m"] is not None and val["friction_pa_m"] > flimit:
            r["comparison_issues"].append("超过给定比摩阻")
    if vlimit is not None and flimit is not None:
        for dn, inner in sorted(table.items(), key=lambda it: it[1]):
            if q / 3600 > vlimit * math.pi * (inner / 1000) ** 2 / 4:
                continue
            test = evaluate(cfg, q, length_m, [inner])
            g = test["friction_pa_m"]
            if g is not None and g <= flimit:
                r["candidate"] = dict(
                    dn_label=dn, inner_mm=inner, velocity_ms=test["velocity_ms"], friction_pa_m=g
                )
                break
        if not r["candidate"]:
            r["comparison_issues"].append("没有已确认满足两个筛查限值的候选")
    return r


def total(values):
    return round(math.fsum(values), 6) if values and all(v is not None for v in values) else None


def pressure(circuits, keys, flow, budget, complete):
    """The maximum of parallel paths, never the sum. No margin from partial losses."""
    available = None
    if budget is not None:
        closed(budget, ["basis_id", "operating_m3h", "available_pa"])
        short_id(budget["basis_id"], "可用压差依据")
        rate = number(budget["operating_m3h"], "运行流量")
        require(flow is not None and abs(rate - flow) < 1e-5, "可用压差必须对应同一流量")
        available = number(budget["available_pa"], "可用压力 Pa")

    def maxes(k):
        vals = [circuits[t][k] for t in keys]
        return max(vals) if vals and all(v is not None for v in vals) else None

    subtotal = maxes("straight_pa")
    known = max(
        (circuits[t]["known_loss_pa"] for t in keys if circuits[t]["known_loss_pa"] is not None),
        default=None,
    )
    worst = maxes("full_pa") if complete else None
    margin = round(available - worst, 5) if worst is not None and available is not None else None
    for t in keys:
        circuits[t]["balance_target_pa"] = (
            round(worst - circuits[t]["full_pa"], 5) if worst is not None else None
        )
    return dict(
        straight_only_max_pa=subtotal,
        largest_known_partial_pa=known,
        available_pa=available,
        full_max_pa=worst,
        critical=[t for t in keys if circuits[t]["full_pa"] == worst] if worst is not None else None,
        margin_pa=margin,
        already_insufficient=(known > available if worst is not None or known > available else None)
        if available is not None and known is not None
        else None,
        scope="并联取最大完整路径，只有同工况可用压差齐备才有裕量。平衡差不是阀门选型。",
    )
