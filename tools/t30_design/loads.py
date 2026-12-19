"""Category 1: Traceable 24h hourly cooling load, FAU split, split-AC exclusion, plant & rejection."""

import math
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def _q24(values: Any, label: str) -> list[float]:
    require(isinstance(values, list) and len(values) == 24, f"{label} 须为同一设计日 00-23 时 24 个数值")
    return [num(v, f"{label} 逐时冷量", 0.0, 1e6, allow_zero=True) for v in values]


def _series_sum(curves: list[list[float]]) -> list[float]:
    return [round(math.fsum(vals), 6) for vals in zip(*curves, strict=True)]


def _peak_info(curve: list[float] | None) -> dict[str, Any] | None:
    if curve is None:
        return None
    mx = max(curve)
    return {
        "peak_kw": round(mx, 6),
        "peak_hours": [h for h, v in enumerate(curve) if abs(v - mx) <= 1e-6],
        "hourly_kw": [round(v, 6) for v in curve],
    }


def calc_hourly_cooling_load(data: dict[str, Any]) -> dict[str, Any]:
    """Compute traceable 24h cooling load across central FCU/AHU, dedicated FAU, split-AC, and plant/tower.

    Handles:
    - Same-room dual terminals (room load counted once; terminal airflows verified against room airflow).
    - Dedicated FAU load split (`central_net`, `central_coil`, `offplant`, `no_oa`).
    - 1F dining split-AC exclusion from central chiller load while retaining central FAU OA if applicable.
    - Coincident hourly peak vs non-coincident sum of room/zone peaks (distinct peak hours preserved).
    - Chiller load & cooling tower heat rejection (`chiller + rejection_add_kw`).
    - Strictly forbids `floor_peak * floor_count` shortcuts.
    """
    closed_keys(
        data,
        ["basis_id", "day_id", "rooms"],
        [
            "additional_cooling_kw",
            "rejection_add_kw",
            "floor_peak_multiplier_attempt",
            "chilled_water_dt_k",
            "condenser_water_dt_k",
        ],
    )
    basis_id = short_id(data["basis_id"], "负荷计算依据")
    day_id = short_id(data["day_id"], "设计日编号")

    # Strictly forbid floor-peak * floor-count shortcut.
    require(
        "floor_peak_multiplier_attempt" not in data,
        "严禁使用单层峰值乘以楼层数估算整栋逐时冷负荷",
    )

    rooms_in = data["rooms"]
    require(isinstance(rooms_in, list) and len(rooms_in) >= 1, "至少需要一个房间或负荷单元")

    seen_rooms: set[str] = set()
    central_room_curves: list[list[float]] = []
    central_fau_curves: list[list[float]] = []
    split_ac_curves: list[list[float]] = []
    room_summaries: list[dict[str, Any]] = []
    missing: list[str] = []
    issues: list[str] = []

    for r in rooms_in:
        closed_keys(
            r,
            ["room_id", "system_type", "fresh_mode"],
            [
                "hourly_kw",
                "terminals",
                "room_flow_m3h",
                "net_oa_kw",
                "oa_coil_kw",
                "room_credit_kw",
                "source_id",
            ],
        )
        rid = short_id(r["room_id"], "房号")
        key = rid.casefold()
        require(key not in seen_rooms, f"房间负荷重复计入：{rid}")
        seen_rooms.add(key)

        sys_type = r["system_type"]
        fresh_mode = r["fresh_mode"]
        require(sys_type in ("central", "split_ac"), f"未知系统类型：{sys_type}")
        require(
            fresh_mode in ("central_net", "central_coil", "offplant", "no_oa"),
            f"未知新风处理边界：{fresh_mode}",
        )

        # Check same-room dual/multi terminals: room load is NOT multiplied by terminal count.
        terminals = r.get("terminals")
        terminal_count = 1
        if terminals is not None:
            require(isinstance(terminals, list) and len(terminals) >= 1, f"{rid} 末端列表为空")
            terminal_count = len(terminals)
            t_flows = [num(t.get("flow_m3h"), f"{rid} 末端风量") for t in terminals]
            if r.get("room_flow_m3h") is not None:
                rf = num(r["room_flow_m3h"], f"{rid} 房间总风量")
                require(
                    abs(math.fsum(t_flows) - rf) <= 1e-4,
                    f"{rid} 多风口风量之和 ({math.fsum(t_flows)}) 与房间风量 ({rf}) 不一致",
                )

        if r.get("hourly_kw") is None:
            missing.append(f"{rid}: 缺少24小时逐时房间冷负荷")
            continue

        room_q = _q24(r["hourly_kw"], rid)
        eff_room_q = list(room_q)
        fau_q: list[float] | None = None

        if fresh_mode == "central_net":
            if r.get("net_oa_kw") is None:
                missing.append(f"{rid}: central_net 缺少 net_oa_kw")
                continue
            fau_q = _q24(r["net_oa_kw"], f"{rid}-FAU")
        elif fresh_mode == "central_coil":
            if r.get("oa_coil_kw") is None or r.get("room_credit_kw") is None:
                missing.append(f"{rid}: central_coil 缺少 oa_coil_kw 或 room_credit_kw")
                continue
            fau_q = _q24(r["oa_coil_kw"], f"{rid}-FAU-coil")
            credit = _q24(r["room_credit_kw"], f"{rid}-credit")
            for hr, (rq, fq, cq) in enumerate(zip(room_q, fau_q, credit, strict=True)):
                require(
                    cq <= min(rq, fq) + 1e-6,
                    f"{rid} 第 {hr} 时新风抵扣 ({cq}) 超过房间 ({rq}) 或新风机盘管 ({fq}) 负荷",
                )
            eff_room_q = [round(max(0.0, rq - cq), 6) for rq, cq in zip(room_q, credit, strict=True)]
        elif fresh_mode == "no_oa":
            if r.get("source_id") is None:
                missing.append(f"{rid}: no_oa 须提供 source_id 证明确实无独立新风")
                continue

        if sys_type == "central":
            central_room_curves.append(eff_room_q)
        else:
            split_ac_curves.append(eff_room_q)

        if fau_q is not None:
            central_fau_curves.append(fau_q)

        room_peak = max(eff_room_q)
        room_summaries.append(
            {
                "room_id": rid,
                "system_type": sys_type,
                "fresh_mode": fresh_mode,
                "terminal_count": terminal_count,
                "load_counted_once": True,
                "effective_room_peak_kw": round(room_peak, 6),
                "effective_room_peak_hours": [
                    h for h, v in enumerate(eff_room_q) if abs(v - room_peak) <= 1e-6
                ],
                "fau_peak_kw": round(max(fau_q), 6) if fau_q is not None else 0.0,
            }
        )

    if missing:
        return envelope(
            category="hourly_cooling_load",
            status="pending_missing_data",
            formula="Q_central(t) = sum(Q_room_eff(t)) + sum(Q_fau(t)); Q_chiller(t) = Q_central(t) + Q_add(t); Q_tower(t) = Q_chiller(t) + Q_rej_add(t)",
            input_source={"basis_id": basis_id, "day_id": day_id},
            units={"load": "kW", "hour": "0..23"},
            tolerance="逐时叠加绝对容差 <= 1e-5 kW",
            missing=missing,
            issues=issues,
            result={
                "central_plant_peak": None,
                "split_ac_peak": None,
                "chiller_load_peak": None,
                "cooling_tower_rejection_peak": None,
                "rooms": room_summaries,
            },
            scope="缺房间或新风逐时负荷输入时拒绝补零，标记待补。",
        )

    central_terminal_curve = _series_sum(central_room_curves) if central_room_curves else [0.0] * 24
    central_fau_curve = _series_sum(central_fau_curves) if central_fau_curves else [0.0] * 24
    central_total_curve = _series_sum([central_terminal_curve, central_fau_curve])
    split_total_curve = _series_sum(split_ac_curves) if split_ac_curves else [0.0] * 24
    whole_building_curve = _series_sum([central_total_curve, split_total_curve])

    noncoincident_central_sum = round(
        sum(max(c) for c in central_room_curves) + sum(max(c) for c in central_fau_curves), 6
    )

    add_cool = data.get("additional_cooling_kw")
    rej_add = data.get("rejection_add_kw")
    chiller_curve = None
    tower_curve = None

    if add_cool is None:
        missing.append("缺少冷源侧附加冷量/损失序列 additional_cooling_kw，不将末端合计当作冷机负荷")
    else:
        add_q = _q24(add_cool, "additional_cooling_kw")
        chiller_curve = _series_sum([central_total_curve, add_q])

    if rej_add is None or chiller_curve is None:
        missing.append("缺少压缩机/水泵等散热附加序列 rejection_add_kw 或冷机逐时负荷，不报冷却塔散热量")
    else:
        rej_q = _q24(rej_add, "rejection_add_kw")
        tower_curve = _series_sum([chiller_curve, rej_q])

    status = "pending_missing_data" if missing else "ok"

    return envelope(
        category="hourly_cooling_load",
        status=status,
        formula="Q_central(t) = sum(Q_room_eff(t)) + sum(Q_fau(t)); Q_split(t) excluded from central; Q_chiller(t) = Q_central(t) + Q_add(t); Q_tower(t) = Q_chiller(t) + Q_rej_add(t)",
        input_source={"basis_id": basis_id, "day_id": day_id},
        units={"load": "kW", "hour": "0..23"},
        tolerance="逐时叠加绝对容差 <= 1e-5 kW",
        missing=missing,
        issues=issues,
        result={
            "central_terminals": _peak_info(central_terminal_curve),
            "central_fau": _peak_info(central_fau_curve),
            "central_plant": _peak_info(central_total_curve),
            "split_ac_excluded": _peak_info(split_total_curve),
            "whole_building_coincident": _peak_info(whole_building_curve),
            "noncoincident_central_sum_kw": noncoincident_central_sum,
            "diversity_ratio_central": (
                round(max(central_total_curve) / noncoincident_central_sum, 6)
                if noncoincident_central_sum > 0
                else None
            ),
            "chiller_load": _peak_info(chiller_curve),
            "cooling_tower_rejection": _peak_info(tower_curve),
            "rooms": room_summaries,
        },
        scope="同日逐时叠加；分体机负荷单列不入冷站；同室多风口负荷只计一次；未给冷源/散热附加序列时不推冷机或塔容量。",
    )
