"""G10 batch orchestrator with per-floor failure isolation and honest SampleProject completeness reporting."""

from copy import deepcopy
import math
from typing import Any

from eng import require
from t30_design.common import closed_keys, fingerprint, short_id
from . import VERSION
from .floors import HANDLERS
from .reconcile import (
    build_sheet_index_and_diagrams,
    deduplicate_equipment_schedule,
    reconcile_risers,
)


def run_batch_building(payload: dict[str, Any]) -> dict[str, Any]:
    """Process heterogeneous building floors with strict per-floor failure isolation.

    Returns same-version calc book summary, cross-floor riser reconciliation, deduplicated equipment
    schedule, sheet index/diagrams, isolated floor failures, AND an explicit separation report
    between 'software batch regression pass' vs 'SampleProject real design completeness'.
    """
    closed_keys(
        payload,
        ["project_id", "calc_book_version", "floors"],
        ["SampleProject_unresolved_checklist", "strict_all_floors"],
    )
    project_id = short_id(payload["project_id"], "项目编号")
    book_ver = short_id(payload["calc_book_version"], "计算书版本")
    floors_in = payload["floors"]
    require(isinstance(floors_in, list) and len(floors_in) >= 1, "至少需要一个楼层输入")

    seen_floors: set[str] = set()
    succeeded: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    for raw_floor in floors_in:
        # Deep-copy each floor before execution so one floor failing cannot mutate or corrupt others.
        floor_copy = deepcopy(raw_floor)
        fid = str(floor_copy.get("floor_id", "<unknown>")) if isinstance(floor_copy, dict) else "<invalid>"
        try:
            require(isinstance(floor_copy, dict), "楼层条目须为对象")
            fid = short_id(floor_copy.get("floor_id"), "楼层编号")
            require(fid not in seen_floors, f"楼层重复：{fid}")
            seen_floors.add(fid)
            kind = floor_copy.get("kind")
            require(kind in HANDLERS, f"未知异构楼层类型：{kind}")
            res = HANDLERS[kind](floor_copy)
            succeeded.append(res)
        except Exception as exc:
            failed.append(
                {
                    "floor_id": fid,
                    "status": "failed_isolated",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    if payload.get("strict_all_floors") is True and failed:
        require(False, f"严格全楼模式失败：{failed[0]['floor_id']} -> {failed[0]['error']}")

    # Aggregate 24h coincident cooling across succeeded floors (never floor_peak * floor_count)
    central_curves = [fr["central_hourly_kw"] for fr in succeeded if "central_hourly_kw" in fr]
    split_curves = [fr["split_hourly_kw"] for fr in succeeded if "split_hourly_kw" in fr]
    add_curves = [fr["additional_cooling_kw"] for fr in succeeded if "additional_cooling_kw" in fr]
    rej_curves = [fr["rejection_add_kw"] for fr in succeeded if "rejection_add_kw" in fr]

    central_24 = [round(math.fsum(x), 6) for x in zip(*central_curves)] if central_curves else [0.0] * 24
    split_24 = [round(math.fsum(x), 6) for x in zip(*split_curves)] if split_curves else [0.0] * 24
    chiller_24 = (
        [round(a + b, 6) for a, b in zip(central_24, *(add_curves[:1]))]
        if central_curves and add_curves
        else None
    )
    if central_curves and len(add_curves) > 1:
        add_sum = [math.fsum(x) for x in zip(*add_curves)]
        chiller_24 = [round(a + b, 6) for a, b in zip(central_24, add_sum)]

    tower_24 = None
    if chiller_24 is not None and rej_curves:
        rej_sum = [math.fsum(x) for x in zip(*rej_curves)]
        tower_24 = [round(a + b, 6) for a, b in zip(chiller_24, rej_sum)]

    riser_summary = reconcile_risers(succeeded)
    equip_schedule = deduplicate_equipment_schedule(succeeded)
    sheet_pkg = build_sheet_index_and_diagrams(succeeded, riser_summary)

    calc_book = {
        "calc_book_version": book_ver,
        "central_coincident_peak_kw": round(max(central_24), 6) if central_curves else None,
        "central_peak_hours": [h for h, v in enumerate(central_24) if abs(v - max(central_24)) <= 1e-6]
        if central_curves
        else [],
        "split_ac_peak_kw": round(max(split_24), 6) if split_curves else None,
        "chiller_peak_kw": round(max(chiller_24), 6) if chiller_24 is not None else None,
        "cooling_tower_rejection_peak_kw": round(max(tower_24), 6) if tower_24 is not None else None,
        "floors_included": [fr["floor_id"] for fr in succeeded],
        "floors_failed_isolated": [f["floor_id"] for f in failed],
    }

    # Explicit separation between software regression capability and real engineering design completeness
    default_unresolved = [
        "缺各厂家 FCU/FAU/AHU/冷机/水泵/冷却塔同工况性能曲线与噪声实测数据（H10 仅借用 FP-204 样件几何）",
        "5F 05/14 拟改设备房及各层净空、建筑结构梁高、吊顶、隔声与排水条件未经建筑/结构专业正式核定",
        "H10 五层 W1 共控冲突、W1/W2/E1 喉口超 5 m/s 短接风险及 6 段水管 FLOWDIR 争议待实核",
        "B1 地下车库及机房用途、开口、防烟分区与防排烟控制逻辑未经正式消防审查",
        "N-5F-A-01 / N-5F-W-01 及其他楼层天正原生分图 DWG 尚未全部生成并独立重开核验",
    ]
    user_checklist = payload.get("SampleProject_unresolved_checklist")
    unresolved_checklist = list(user_checklist) if user_checklist is not None else default_unresolved
    floor_issues = [f"{fr['floor_id']}: {iss}" for fr in succeeded for iss in fr.get("issues", [])]
    for fiss in floor_issues:
        if fiss not in unresolved_checklist:
            unresolved_checklist.append(fiss)
    if equip_schedule["unverified_curve_tags"]:
        unresolved_checklist.append(
            f"设备表中仍有 {len(equip_schedule['unverified_curve_tags'])} 台设备缺少厂家实测曲线验证"
        )
    if failed:
        unresolved_checklist.append(f"存在 {len(failed)} 个失败隔离楼层尚未通过校验")

    software_status = "PASS" if (succeeded and not failed and riser_summary["all_reconciled"] and not sheet_pkg["issues"]) else (
        "PARTIAL_WITH_ISOLATED_FLOOR_FAILURES" if (succeeded and failed) else "NEEDS_REVIEW"
    )

    separation_report = {
        "software_batch_regression": {
            "status": software_status,
            "floors_attempted": len(floors_in),
            "floors_succeeded": len(succeeded),
            "floors_failed_isolated": len(failed),
            "riser_reconciled": riser_summary["all_reconciled"],
            "equipment_deduplicated": True,
            "floor_issues": floor_issues,
            "note": "软件批处理回归仅证明程序异构楼层解析、失败隔离、立管对账、去重汇总及成套索引能力。",
        },
        "SampleProject_real_design_completeness": {
            "status": "INCOMPLETE_PENDING_INPUTS",
            "graduation_design_complete": False,
            "fire_review_passed": False,
            "construction_ready": False,
            "floor_issues": floor_issues,
            "unresolved_input_checklist": unresolved_checklist,
            "note": "本输出绝不宣称已完成全楼毕业设计、已通过消防审查或可用于施工签审。",
        },
    }

    out = {
        "version": VERSION,
        "project_id": project_id,
        "calc_book_version": book_ver,
        "floor_results": succeeded,
        "isolated_failures": failed,
        "calc_book_summary": calc_book,
        "riser_reconciliation": riser_summary,
        "equipment_schedule": equip_schedule,
        "sheet_package": sheet_pkg,
        "separation_report": separation_report,
        "can_write": False,
        "engineering_clearance": False,
    }
    out["package_sha256"] = fingerprint(out)
    return out
