"""Category 8: Return air / exhaust path conservation and opening velocity check."""

import math
from collections import defaultdict
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def calc_return_exhaust_path(data: dict[str, Any]) -> dict[str, Any]:
    """Verify room/zone/floor mass-flow balance and explicit return/transfer opening velocities.

    Strictly forbids assuming ceiling plenums or door undercuts as valid return paths without
    explicit route_id, net_area_m2, max_ms, and fire_separation_checked.
    """
    closed_keys(data, ["basis_id", "zones"], ["spaces", "transfers"])
    basis_id = short_id(data["basis_id"], "回风排风依据")
    zones_in = data["zones"]
    require(isinstance(zones_in, dict) and zones_in, "需要盘管/机组分区风量定义")

    zone_circ: dict[str, float] = {}
    for zid, q in zones_in.items():
        zone_circ[short_id(zid, "分区")] = num(q, f"{zid} 循环送风量")

    missing: list[str] = []
    issues: list[str] = []

    if data.get("spaces") is None or data.get("transfers") is None:
        missing.append("缺少空间回流/排风/泄压及转移路径清单 (spaces / transfers)，禁止默认吊顶或门缝可回风")
        return envelope(
            category="return_exhaust_path",
            status="pending_missing_data",
            formula="Supply + Fresh + Makeup + Transfer_in == Return + Exhaust + Relief + Transfer_out; v_open = Q / (3600 * A_net)",
            input_source={"basis_id": basis_id},
            units={"airflow": "m³/h", "area": "m²", "velocity": "m/s"},
            tolerance="风量守恒残差 <= 1e-4 m³/h",
            missing=missing,
            result={"zones": zone_circ, "spaces": {}, "floor_residual_m3h": None},
            scope="未提供显式回流路径与有效净面积时，标待补，不假定任意吊顶或门缝可作回风通道。",
        )

    spaces_in = data["spaces"]
    transfers_in = data["transfers"]
    require(isinstance(spaces_in, dict) and spaces_in, "spaces 须为非空字典")
    require(isinstance(transfers_in, list), "transfers 须为列表")

    inflow: dict[str, float] = defaultdict(float)
    outflow: dict[str, float] = defaultdict(float)
    openings: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _check_opening(label: str, item: dict[str, Any], flow: float) -> None:
        if flow <= 0:
            return
        if item.get("assumed_plenum_or_undercut"):
            raise ValueError(f"{label}: 严禁未经实测净面积与防火分隔核实而默认吊顶或门缝回风")
        rid = item.get("route_id")
        if rid is None:
            missing.append(f"{label}: 有风量 ({flow} m³/h) 但缺少 route_id")
            return
        short_id(rid, f"{label} 路径编号")
        if item.get("net_area_m2") is None or item.get("max_ms") is None:
            missing.append(f"{label} ({rid}): 缺少净面积 net_area_m2 或限速 max_ms")
            openings.append({"item": label, "route_id": rid, "velocity_ms": None, "ok": None})
            return
        if item.get("fire_separation_checked") is not True:
            missing.append(f"{label} ({rid}): 未确认防火分隔/风阀要求 (fire_separation_checked)")
        area = num(item["net_area_m2"], f"{label} 净面积 m²", 1e-4, 1000.0)
        vmax = num(item["max_ms"], f"{label} 限速 m/s", 0.05, 30.0)
        vel = flow / 3600.0 / area
        ok = vel <= vmax + 1e-6
        if not ok:
            issues.append(f"{label} ({rid}): 面风速 {round(vel, 3)} m/s 超过限值 {vmax} m/s")
        openings.append(
            {
                "item": label,
                "route_id": rid,
                "flow_m3h": flow,
                "net_area_m2": area,
                "velocity_ms": round(vel, 5),
                "max_ms": vmax,
                "ok": ok,
            }
        )

    for tr in transfers_in:
        closed_keys(
            tr,
            ["from", "to", "flow_m3h"],
            ["route_id", "net_area_m2", "max_ms", "fire_separation_checked", "assumed_plenum_or_undercut"],
        )
        a, b = short_id(tr["from"], "起点空间"), short_id(tr["to"], "终点空间")
        require(a in spaces_in and b in spaces_in and a != b, f"转移边端点无效: {a} -> {b}")
        require((a, b) not in seen_pairs and (b, a) not in seen_pairs, f"重复或对冲转移边: {a} <-> {b}")
        seen_pairs.add((a, b))
        q = num(tr["flow_m3h"], f"{a}->{b} 转移风量", 0.0, 1e6)
        outflow[a] += q
        inflow[b] += q
        _check_opening(f"{a}->{b}", tr, q)

    zone_return: dict[str, float] = defaultdict(float)
    space_results: dict[str, dict[str, Any]] = {}
    ext_in = 0.0
    ext_out = 0.0

    for sid, sp in spaces_in.items():
        closed_keys(
            sp,
            ["supply_m3h", "fresh_m3h", "makeup_m3h", "exhaust_m3h", "relief_m3h", "return_m3h"],
            ["return_zone", "route_id", "net_area_m2", "max_ms", "fire_separation_checked", "assumed_plenum_or_undercut"],
        )
        sup = num(sp["supply_m3h"], f"{sid} 循环送风", 0.0, 1e6, allow_zero=True)
        fr = num(sp["fresh_m3h"], f"{sid} 独立新风", 0.0, 1e6, allow_zero=True)
        mk = num(sp["makeup_m3h"], f"{sid} 补风", 0.0, 1e6, allow_zero=True)
        ex = num(sp["exhaust_m3h"], f"{sid} 排风", 0.0, 1e6, allow_zero=True)
        rel = num(sp["relief_m3h"], f"{sid} 泄压/正压风", 0.0, 1e6, allow_zero=True)
        ret = num(sp["return_m3h"], f"{sid} 回风", 0.0, 1e6, allow_zero=True)

        if ret > 0:
            rz = sp.get("return_zone")
            require(rz in zone_circ, f"{sid} 回风归属分区无效或缺失: {rz}")
            zone_return[rz] += ret
            _check_opening(f"{sid} 回风口", sp, ret)

        qin = inflow[sid]
        qout = outflow[sid]
        residual = (sup + fr + mk + qin) - (ret + ex + rel + qout)
        if abs(residual) > 1e-4:
            issues.append(f"{sid}: 风量进出不平衡 (残差 {round(residual, 4)} m³/h)")

        ext_in += fr + mk
        ext_out += ex + rel
        space_results[sid] = {
            "inflow_total_m3h": round(sup + fr + mk + qin, 4),
            "outflow_total_m3h": round(ret + ex + rel + qout, 4),
            "residual_m3h": round(residual, 5),
        }

    zone_balances: dict[str, dict[str, Any]] = {}
    for zid, q_circ in zone_circ.items():
        q_ret = zone_return.get(zid, 0.0)
        z_res = q_circ - q_ret
        if abs(z_res) > 1e-4:
            issues.append(f"分区 {zid}: 盘管送风 {q_circ} != 回风合计 {q_ret} m³/h")
        zone_balances[zid] = {
            "circulation_m3h": q_circ,
            "returned_m3h": round(q_ret, 4),
            "residual_m3h": round(z_res, 5),
        }

    floor_res = round(ext_in - ext_out, 5)
    if abs(floor_res) > 1e-4:
        issues.append(f"全层外风边界不平衡 (新风+补风 {ext_in} vs 排风+泄压 {ext_out}, 残差 {floor_res} m³/h)")

    status = "pending_missing_data" if missing else ("ok" if not issues else "failed_check")
    return envelope(
        category="return_exhaust_path",
        status=status,
        formula="Space_residual = (Supply + Fresh + Makeup + Transfer_in) - (Return + Exhaust + Relief + Transfer_out); v = Q / (3600 * A_net)",
        input_source={"basis_id": basis_id},
        units={"airflow": "m³/h", "area": "m²", "velocity": "m/s"},
        tolerance="房间/分区/楼层风量残差 <= 1e-4 m³/h",
        missing=missing,
        issues=issues,
        result={
            "spaces": space_results,
            "zones": zone_balances,
            "openings": openings,
            "floor_external_in_m3h": round(ext_in, 4),
            "floor_external_out_m3h": round(ext_out, 4),
            "floor_residual_m3h": floor_res,
        },
        scope="同时验证房间、机组与整层对外风量守恒及显式开口面风速；不默认吊顶或门缝通畅。",
    )
