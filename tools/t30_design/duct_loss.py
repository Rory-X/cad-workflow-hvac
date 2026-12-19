"""Category 3: Full-path duct straight friction (python-hvac) + directed fitting local resistance."""

import math
import warnings
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def _straight_duct_loss(
    flow_m3h: float,
    width_mm: float,
    height_mm: float,
    length_m: float,
    roughness_mm: float,
    temp_c: float,
    pressure_pa: float,
) -> dict[str, float]:
    from hvac import Quantity as Q
    from hvac.fluids import Fluid
    from hvac.fluid_flow.conduit import Duct, Rectangular

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="CoolProp could not solve for quantity.*sigma.*")
        air = Fluid("Air")(T=Q(temp_c, "degC"), P=Q(pressure_pa, "Pa"))
        rho = float(air.rho.to("kg/m**3").m)
        sec = Rectangular.create(height=Q(height_mm, "mm"), width=Q(width_mm, "mm"))
        d = Duct.create(
            length=Q(length_m, "m"),
            wall_roughness=Q(roughness_mm, "mm"),
            fluid=air,
            cross_section=sec,
            volume_flow_rate=Q(flow_m3h, "m**3/hr"),
        )
        dp = float(d.pressure_drop.to("Pa").m)
        vel = float(d.velocity.to("m/s").m)

    vp = 0.5 * rho * vel * vel
    return {
        "velocity_ms": round(vel, 5),
        "density_kg_m3": round(rho, 6),
        "velocity_pressure_pa": round(vp, 4),
        "straight_pa": round(dp, 4),
        "friction_pa_m": round(dp / length_m, 4) if length_m > 0 else 0.0,
    }


def calc_duct_full_path_loss(data: dict[str, Any]) -> dict[str, Any]:
    """Compute complete worst-case duct path pressure drop without double-counting shared segments.

    Each path specifies ordered segment_ids, fitting_ids, and terminal_pa/return_path_pa/misc_pa.
    Shared segments/fittings are counted ONCE per path and parallel paths take MAX (not SUM).
    Missing straight roughness/dims or missing fitting/terminal loss marks status pending (NEVER 0).
    """
    closed_keys(data, ["basis_id", "air", "segments", "fittings", "paths"])
    basis_id = short_id(data["basis_id"], "风路阻力依据")
    air_cfg = closed_keys(data["air"], ["temperature_c", "pressure_pa", "roughness_mm"])
    temp_c = num(air_cfg["temperature_c"], "空气温度", -30.0, 60.0, allow_zero=True)
    pressure_pa = num(air_cfg["pressure_pa"], "绝对大气压", 50000.0, 120000.0)
    roughness_mm = num(air_cfg["roughness_mm"], "风管粗糙度", 0.0, 5.0, allow_zero=True)

    segs_in = data["segments"]
    fits_in = data["fittings"]
    paths_in = data["paths"]
    require(isinstance(segs_in, dict) and segs_in, "需要直风管段字典")
    require(isinstance(fits_in, dict), "需要管件字典")
    require(isinstance(paths_in, list) and len(paths_in) >= 1, "至少需要一条完整送风路径")

    missing: list[str] = []
    issues: list[str] = []
    seg_results: dict[str, dict[str, Any]] = {}

    for sid, seg in segs_in.items():
        closed_keys(seg, ["flow_m3h", "width_mm", "height_mm", "length_m"], ["role", "limit_ms"])
        q = num(seg["flow_m3h"], f"{sid} 风量", 0.0, 1e6)
        w = num(seg["width_mm"], f"{sid} 宽度", 10.0, 10000.0)
        h = num(seg["height_mm"], f"{sid} 高度", 10.0, 10000.0)
        L = num(seg["length_m"], f"{sid} 长度", 0.0, 10000.0)
        res = _straight_duct_loss(q, w, h, L, roughness_mm, temp_c, pressure_pa)
        limit_ms = seg.get("limit_ms")
        exceeds = False
        if limit_ms is not None:
            lim = num(limit_ms, f"{sid} 限速", 0.0, 50.0)
            exceeds = res["velocity_ms"] > lim
            if exceeds:
                issues.append(f"{sid}: 风速 {res['velocity_ms']} m/s 超过限值 {lim} m/s")
        seg_results[sid] = {
            "flow_m3h": q,
            "width_mm": w,
            "height_mm": h,
            "length_m": L,
            "exceeds_velocity": exceeds,
            **res,
        }

    fit_losses: dict[str, float | None] = {}
    for fid, fit in fits_in.items():
        require(isinstance(fit, dict), f"管件 {fid} 须为对象")
        if fit.get("missing") or (fit.get("pa") is None and fit.get("coefficient") is None):
            fit_losses[fid] = None
            missing.append(f"管件 {fid}: 缺少局部阻力系数或实测压降 Pa")
            continue
        if "pa" in fit and fit["pa"] is not None:
            closed_keys(fit, ["source_id", "pa"])
            short_id(fit["source_id"], f"{fid} 来源")
            fit_losses[fid] = round(num(fit["pa"], f"{fid} 压降", 0.0, 1e5, allow_zero=True), 4)
        else:
            closed_keys(fit, ["source_id", "coefficient", "ref_flow_m3h", "ref_width_mm", "ref_height_mm"])
            short_id(fit["source_id"], f"{fid} 来源")
            k = num(fit["coefficient"], f"{fid} 局部阻力系数", 0.0, 100.0, allow_zero=True)
            fq = num(fit["ref_flow_m3h"], f"{fid} 参考端面风量", 0.0, 1e6)
            fw = num(fit["ref_width_mm"], f"{fid} 参考宽", 10.0, 10000.0)
            fh = num(fit["ref_height_mm"], f"{fid} 参考高", 10.0, 10000.0)
            # Get air density at operating conditions
            v_face = fq * 1e6 / 3600.0 / (fw * fh)
            # Use first segment density (same air condition)
            rho = next(iter(seg_results.values()))["density_kg_m3"]
            vp = 0.5 * rho * v_face * v_face
            fit_losses[fid] = round(k * vp, 4)

    path_results: list[dict[str, Any]] = []
    complete_losses: list[float] = []

    for p in paths_in:
        closed_keys(
            p,
            ["path_id", "segments", "fittings"],
            ["terminal_pa", "return_path_pa", "misc_external_pa"],
        )
        pid = short_id(p["path_id"], "路径编号")
        p_segs = p["segments"]
        p_fits = p["fittings"]
        require(len(p_segs) == len(set(p_segs)), f"路径 {pid} 存在重复直管段")
        require(len(p_fits) == len(set(p_fits)), f"路径 {pid} 存在重复管件")
        for s in p_segs:
            require(s in seg_results, f"路径 {pid} 引用未知直管 {s}")
        for f in p_fits:
            require(f in fit_losses, f"路径 {pid} 引用未知管件 {f}")

        straight_sum = math.fsum(seg_results[s]["straight_pa"] for s in p_segs)
        fit_vals = [fit_losses[f] for f in p_fits]
        path_missing = False
        if any(v is None for v in fit_vals):
            path_missing = True
        fit_sum = math.fsum(v for v in fit_vals if v is not None) if not path_missing else None

        extras: dict[str, float | None] = {}
        for ek in ("terminal_pa", "return_path_pa", "misc_external_pa"):
            if p.get(ek) is None:
                missing.append(f"路径 {pid}: 缺少 {ek}")
                extras[ek] = None
                path_missing = True
            else:
                extras[ek] = num(p[ek], f"{pid} {ek}", 0.0, 1e5, allow_zero=True)

        known_total = round(
            straight_sum
            + (fit_sum if fit_sum is not None else math.fsum(v for v in fit_vals if v is not None))
            + math.fsum(v for v in extras.values() if v is not None),
            4,
        )
        full_loss = (
            round(straight_sum + fit_sum + math.fsum(extras.values()), 4)
            if not path_missing and fit_sum is not None
            else None
        )
        if full_loss is not None:
            complete_losses.append(full_loss)

        path_results.append(
            {
                "path_id": pid,
                "straight_pa": round(straight_sum, 4),
                "fittings_pa": round(fit_sum, 4) if fit_sum is not None else None,
                "extras_pa": extras,
                "known_partial_pa": known_total,
                "full_path_pa": full_loss,
                "complete": not path_missing,
            }
        )

    worst_case_pa = max(complete_losses) if len(complete_losses) == len(paths_in) else None
    worst_path_id = (
        max(path_results, key=lambda x: x["full_path_pa"])["path_id"]
        if worst_case_pa is not None
        else None
    )

    return envelope(
        category="duct_full_path_loss",
        status="pending_missing_data" if missing else "ok",
        formula="ΔP_path = ΣΔP_straight(Darcy-Weisbach) + ΣΔP_fitting(K*ρv²/2 or Pa) + ΔP_terminal + ΔP_return + ΔP_misc; ΔP_worst = max(ΔP_path)",
        input_source={"basis_id": basis_id, "engine": "python-hvac Duct + CoolProp Air"},
        units={"pressure": "Pa", "velocity": "m/s", "length": "m", "dim": "mm"},
        tolerance="python-hvac vs Colebrook-White 沿程压降偏差 <= 0.5%",
        missing=missing,
        issues=issues,
        result={
            "segments": seg_results,
            "fitting_losses_pa": fit_losses,
            "paths": path_results,
            "worst_path_id": worst_path_id,
            "worst_complete_loss_pa": worst_case_pa,
        },
        scope="各路径共用段在所属路径各计一次，并联路径取最大值而非求和；缺任何局部件或末端阻力时不填零、不出完整最不利阻力。",
    )
