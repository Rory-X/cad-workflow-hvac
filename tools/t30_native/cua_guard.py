"""Coordinator-only CUA desktop coordination contract for AutoCAD 2024 + Tangent T30."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .live_bridge import T30_USER_INI, read_t30_ini_presets
from .model import require


def check_t30_ini_presets(
    *,
    target_elevation_m: float = 3.0,
    check_sblg: bool = False,
    ini_path: Path = T30_USER_INI,
) -> dict[str, Any]:
    """Compare real ThvacUserData.ini presets against required T30 panel state."""
    presets = read_t30_ini_presets(ini_path)
    mismatches: list[str] = []
    cua_steps: list[str] = []

    if not presets.get("exists"):
        mismatches.append("ThvacUserData.ini missing")
    else:
        duct = presets["duct_layout"]
        if duct.get("管线类型") != "送风":
            mismatches.append(f"管线类型={duct.get('管线类型')} (expect 送风)")
            cua_steps.append("In T30 风管布置 panel, select 管线类型=送风")
        if duct.get("截面类型") != "矩形":
            mismatches.append(f"截面类型={duct.get('截面类型')} (expect 矩形)")
            cua_steps.append("In T30 风管布置 panel, select 截面类型=矩形")
        if duct.get("绘制特殊风管") != "0":
            mismatches.append(f"绘制特殊风管={duct.get('绘制特殊风管')} (expect 0)")
            cua_steps.append("Uncheck 绘制特殊风管 in T30 风管布置 panel")
        if duct.get("标高类型") != "1":
            mismatches.append(f"标高类型={duct.get('标高类型')} (expect 1/中心标高)")
            cua_steps.append("Set 标高类型=中心标高 in T30 风管布置 panel")
        elev = presets.get("elevation_m")
        if elev is None or abs(elev - target_elevation_m) > 1e-3:
            mismatches.append(f"标高={elev} m (expect {target_elevation_m} m)")
            cua_steps.append(f"Set 标高={target_elevation_m:.3f} m in T30 风管布置 panel")
        off = presets.get("horizontal_offset_mm")
        if off is None or abs(off) > 1e-6:
            mismatches.append(f"水平偏移={off} (expect 0)")
            cua_steps.append("Set 水平偏移=0 in T30 风管布置 panel")
        if check_sblg:
            sblg = presets.get("equipment_connect", {})
            if sblg.get("是否标注") not in (None, "0"):
                mismatches.append(f"设备连管_是否标注={sblg.get('是否标注')}")

    return {
        "matches": len(mismatches) == 0,
        "target_elevation_m": target_elevation_m,
        "mismatches": mismatches,
        "cua_adjustment_steps": cua_steps,
        "presets": presets,
    }


def build_cua_precheck_contract(
    window_id: int,
    *,
    target_elevation_m: float = 3.0,
    check_sblg: bool = False,
    ini_path: Path = T30_USER_INI,
) -> dict[str, Any]:
    """Build standard Coordinator-only `cua-driver_desktop` coordination contract."""
    require(type(window_id) is int and window_id > 0, "window_id 必须为正整数")
    ini_status = check_t30_ini_presets(
        target_elevation_m=target_elevation_m,
        check_sblg=check_sblg,
        ini_path=ini_path,
    )
    return {
        "contract_version": "1.0.0",
        "ownership": "coordinator_only",
        "driver": "cua-driver_desktop",
        "window_id": window_id,
        "session_policy": {
            "background_first": True,
            "mandatory_end_session": True,
            "never_touch_existing_user_docs": True,
            "never_blind_enter_or_dismiss_dialogs": True,
        },
        "precheck_steps": [
            {
                "id": "modal_dialog_check",
                "action": "Verify AutoCAD HWND IsWindowEnabled=true and capture background screenshot to confirm zero blocking modal dialogs.",
            },
            {
                "id": "t30_panel_preset_check",
                "action": "Verify T30 风管布置 (and SBLG when water connect enabled) panel matches ThvacUserData.ini requirements.",
                "ini_check": ini_status,
            },
        ],
        "unexpected_dialog_protocol": {
            "on_unexpected_dialog": [
                "capture_screenshot_to_evidence_dir",
                "abort_execution_immediately",
                "do_not_click_discard_or_blind_enter",
                "preserve_work_copy_and_journal",
                "end_cua_session",
            ],
        },
        "visual_assist_boundary": {
            "visual_assist_only": True,
            "never_substitutes_native_properties": True,
            "never_substitutes_xtxz_selection": True,
            "applicable_to": ["A1 1:150 PDF readability check", "CAD panel preset verification", "modal dialog detection"],
        },
    }


def validate_cua_session_report(report: dict[str, Any]) -> dict[str, Any]:
    """Validate a Coordinator CUA observation report before or after live execution."""
    require(isinstance(report, dict), "CUA 报告必须为对象")
    require(report.get("background_mode") is True, "CUA 会话必须采用 background 优先模式")
    require(report.get("session_ended") is True, "CUA 会话必须确认已调用 end_session 清理")
    require(report.get("unexpected_dialog") is False, "检测到未预期弹窗，必须中止并留存截图证据")
    require(report.get("presets_ok") is True, "T30 面板预设未满足要求")
    require(
        report.get("claimed_as_native_proof") is not True,
        "CUA 视觉辅助截图绝不能替代原生属性重开与 XTXZ 选集核验",
    )
    return {
        "cua_precheck_passed": True,
        "visual_assist_only": True,
        "window_id": report.get("window_id"),
    }
