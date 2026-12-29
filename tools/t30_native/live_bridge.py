"""Selected AutoCAD + Tangent HVAC COM/LISP/ARX execution bridge (strictly gated)."""

from __future__ import annotations

import contextlib
import cad_runtime
import cad_interfaces
import math
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from .guard import check_regular_file, is_transient_readonly_com_error, verify_host_identity
from .log_replay import SegmentedDbmodTracker, decode_dbmod
from .model import (
    ACAD_IMAGE,
    ALLOWED_READ_ROOTS,
    BASE,
    THVAC_PROFILE,
    check_safe_path,
    handle,
    require,
    sha256_file,
)

T30_USER_INI = None  # Resolve only after unambiguous selection. Never look in cwd.
ESSENTIAL_ARX = frozenset(cad_runtime.ARX)
COM_MUTEX_NAME = r"Local\CadWorkflowT30S1Lab"

class SideEffectOutcomeUnknownError(RuntimeError):
    """Raised when a COM side-effect call fails with uncertain execution outcome; never blind-retried."""


LICENSE_CATEGORIES = (
    "valid_official_trial",
    "valid_commercial",
    "valid_educational",
    "expired",
    "unlicensed",
    "unknown_unverified",
)
VALID_VERIFIED_LICENSE_STATUSES = frozenset(
    {
        "externally_confirmed_no_negative_caption",
        "valid_official_trial",
        "valid_commercial",
        "valid_educational",
    }
)
HARD_EXPIRED_CAPTION_MARKERS = (
    "expired",
    "试用已过期",
    "trial expired",
    "已过期",
    "read-only license",
    "read-only mode",
    "只读模式",
    "只读许可",
    "viewer mode",
    "查看器",
)
HARD_UNLICENSED_CAPTION_MARKERS = (
    "unlicensed",
    "not licensed",
    "未激活",
    "cracked",
    "pirated",
)
AMBIGUOUS_ZH_TRIAL_CAPTION_MARKERS = ("未注册版",)
UNLICENSED_CAPTION_MARKERS = (
    AMBIGUOUS_ZH_TRIAL_CAPTION_MARKERS
    + HARD_UNLICENSED_CAPTION_MARKERS
    + HARD_EXPIRED_CAPTION_MARKERS
)


def check_caption_negative_signals(caption: str | None) -> dict[str, Any]:
    """Classify AutoCAD caption markers cleanly into hard_expired / hard_unlicensed / ambiguous_zh_trial / none.
    NEVER proves valid licensing on its own; '未注册版' alone is ambiguous on zh-CN Autodesk official trials."""
    if not isinstance(caption, str) or not caption.strip():
        return {
            "negative_signal_detected": True,
            "hard_block_signal": True,
            "ambiguous_trial_signal": False,
            "signal_category": "invalid_caption",
            "signal_reason": "caption_missing_or_empty",
            "proves_valid_license": False,
        }
    low = caption.casefold()
    for marker in HARD_EXPIRED_CAPTION_MARKERS:
        if marker.casefold() in low:
            return {
                "negative_signal_detected": True,
                "hard_block_signal": True,
                "ambiguous_trial_signal": False,
                "signal_category": "hard_expired",
                "signal_reason": f"expired_caption_marker:{marker}",
                "proves_valid_license": False,
            }
    for marker in HARD_UNLICENSED_CAPTION_MARKERS:
        if marker.casefold() in low:
            return {
                "negative_signal_detected": True,
                "hard_block_signal": True,
                "ambiguous_trial_signal": False,
                "signal_category": "hard_unlicensed",
                "signal_reason": f"unlicensed_caption_marker:{marker}",
                "proves_valid_license": False,
            }
    if "autocad" not in low:
        return {
            "negative_signal_detected": True,
            "hard_block_signal": True,
            "ambiguous_trial_signal": False,
            "signal_category": "invalid_caption",
            "signal_reason": "caption_not_autocad",
            "proves_valid_license": False,
        }
    for marker in AMBIGUOUS_ZH_TRIAL_CAPTION_MARKERS:
        if marker.casefold() in low:
            return {
                "negative_signal_detected": True,
                "hard_block_signal": False,
                "ambiguous_trial_signal": True,
                "signal_category": "ambiguous_zh_trial",
                "signal_reason": f"unlicensed_caption_marker:{marker}",
                "proves_valid_license": False,
            }
    return {
        "negative_signal_detected": False,
        "hard_block_signal": False,
        "ambiguous_trial_signal": False,
        "signal_category": "none",
        "signal_reason": "no_negative_caption_signal_detected",
        "proves_valid_license": False,
    }


def _check_trial_evidence_path(raw_path: Any) -> str | None:
    if raw_path is None:
        return None
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("evidence_path 必须为非空字符串")
    p = check_safe_path(Path(raw_path), is_dir=False, allowed_roots=ALLOWED_READ_ROOTS)
    return str(p)


def assess_license_gate(
    caption: str | None,
    *,
    win_title: str | None = None,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate 6-state license gate:
    1) valid_official_trial (permitted ONLY for non_commercial_evaluation with full License Manager corroboration),
    2) valid_commercial, 3) valid_educational, 4) expired, 5) unlicensed, 6) unknown_unverified.
    Never modifies Autodesk licensing, never clears hard expired/unlicensed signals, and never accepts uncorroborated '未注册版'."""
    cap_res = check_caption_negative_signals(caption)
    if cap_res["hard_block_signal"]:
        cat = (
            "expired"
            if cap_res["signal_category"] == "hard_expired"
            else ("unlicensed" if cap_res["signal_category"] == "hard_unlicensed" else "unknown_unverified")
        )
        return {
            "license_category": cat,
            "license_status": "negative_signal_blocked",
            "license_verified": False,
            "negative_signal_detected": True,
            "hard_negative_signal": True,
            "ambiguous_trial_caption": False,
            "corroborated_official_trial": False,
            "commercial_deliverable_allowed": False,
            "evaluation_only": False,
            "educational_only": False,
            "license_reason": cap_res["signal_reason"],
            "license_basis": None,
            "license_declaration_summary": None,
        }

    win_res = None
    if win_title is not None and win_title.strip():
        win_res = check_caption_negative_signals(win_title)
        if win_res["hard_block_signal"]:
            cat = (
                "expired"
                if win_res["signal_category"] == "hard_expired"
                else ("unlicensed" if win_res["signal_category"] == "hard_unlicensed" else "unknown_unverified")
            )
            return {
                "license_category": cat,
                "license_status": "negative_signal_blocked",
                "license_verified": False,
                "negative_signal_detected": True,
                "hard_negative_signal": True,
                "ambiguous_trial_caption": False,
                "corroborated_official_trial": False,
                "commercial_deliverable_allowed": False,
                "evaluation_only": False,
                "educational_only": False,
                "license_reason": win_res["signal_reason"],
                "license_basis": None,
                "license_declaration_summary": None,
            }

    ambiguous_trial = bool(cap_res["ambiguous_trial_signal"] or (win_res and win_res["ambiguous_trial_signal"]))
    ambiguous_reason = cap_res["signal_reason"] if cap_res["ambiguous_trial_signal"] else (
        win_res["signal_reason"] if (win_res and win_res["ambiguous_trial_signal"]) else ""
    )

    decl_basis = ""
    if isinstance(license_declaration, dict) and isinstance(license_declaration.get("basis"), str):
        decl_basis = license_declaration["basis"].strip()
    basis_clean = decl_basis or (license_basis.strip() if isinstance(license_basis, str) else "")

    if license_declaration is not None:
        if not isinstance(license_declaration, dict):
            return {
                "license_category": "unknown_unverified",
                "license_status": "unknown_unverified",
                "license_verified": False,
                "negative_signal_detected": ambiguous_trial,
                "hard_negative_signal": False,
                "ambiguous_trial_caption": ambiguous_trial,
                "corroborated_official_trial": False,
                "license_reason": "invalid_license_declaration_type",
                "license_basis": None,
                "license_declaration_summary": None,
            }
        decl_type = license_declaration.get("declared_license_type")
        if decl_type not in ("valid_official_trial", "valid_commercial", "valid_educational", "expired", "unlicensed", "unknown_unverified"):
            return {
                "license_category": "unknown_unverified",
                "license_status": "unknown_unverified",
                "license_verified": False,
                "negative_signal_detected": ambiguous_trial,
                "hard_negative_signal": False,
                "ambiguous_trial_caption": ambiguous_trial,
                "corroborated_official_trial": False,
                "license_reason": f"unsupported_declared_license_type:{decl_type!r}",
                "license_basis": None,
                "license_declaration_summary": None,
            }
        if decl_type == "expired" or (
            isinstance(license_declaration.get("remaining_days"), (int, float))
            and not isinstance(license_declaration.get("remaining_days"), bool)
            and license_declaration["remaining_days"] <= 0
        ):
            return {
                "license_category": "expired",
                "license_status": "negative_signal_blocked",
                "license_verified": False,
                "negative_signal_detected": True,
                "hard_negative_signal": True,
                "ambiguous_trial_caption": ambiguous_trial,
                "corroborated_official_trial": False,
                "license_reason": "trial_or_license_expired",
                "license_basis": None,
                "license_declaration_summary": None,
            }
        if (
            decl_type == "unlicensed"
            or (
                "licensing_service_running" in license_declaration
                and license_declaration["licensing_service_running"] is not True
            )
        ):
            return {
                "license_category": "unlicensed",
                "license_status": "negative_signal_blocked",
                "license_verified": False,
                "negative_signal_detected": True,
                "hard_negative_signal": True,
                "ambiguous_trial_caption": ambiguous_trial,
                "corroborated_official_trial": False,
                "license_reason": "unlicensed_or_licensing_service_not_running",
                "license_basis": None,
                "license_declaration_summary": None,
            }
        if decl_type == "unknown_unverified":
            return {
                "license_category": "unknown_unverified",
                "license_status": "unknown_unverified",
                "license_verified": False,
                "negative_signal_detected": ambiguous_trial,
                "hard_negative_signal": False,
                "ambiguous_trial_caption": ambiguous_trial,
                "corroborated_official_trial": False,
                "license_reason": "declared_unknown_unverified",
                "license_basis": None,
                "license_declaration_summary": None,
            }
        if ambiguous_trial and decl_type in ("valid_commercial", "valid_educational"):
            return {
                "license_category": "unlicensed",
                "license_status": "negative_signal_blocked",
                "license_verified": False,
                "negative_signal_detected": True,
                "hard_negative_signal": True,
                "ambiguous_trial_caption": True,
                "corroborated_official_trial": False,
                "license_reason": f"{decl_type}_contradicts_ambiguous_未注册版_caption",
                "license_basis": None,
                "license_declaration_summary": None,
            }
        if decl_type == "valid_official_trial":
            purpose = license_declaration.get("purpose")
            lm_confirmed = license_declaration.get("license_manager_confirmed")
            lm_label = license_declaration.get("license_manager_label")
            rem_days = license_declaration.get("remaining_days")
            svc_ok = license_declaration.get("licensing_service_running")
            ev_path_raw = license_declaration.get("evidence_path")
            try:
                ev_path_checked = _check_trial_evidence_path(ev_path_raw)
            except Exception as exc:
                return {
                    "license_category": "unknown_unverified",
                    "license_status": "unknown_unverified",
                    "license_verified": False,
                    "negative_signal_detected": ambiguous_trial,
                    "hard_negative_signal": False,
                    "ambiguous_trial_caption": ambiguous_trial,
                    "corroborated_official_trial": False,
                    "license_reason": f"invalid_trial_evidence_path:{exc}",
                    "license_basis": None,
                    "license_declaration_summary": None,
                }
            trial_ok = (
                user_license_confirmed is True
                and len(basis_clean) >= 8
                and purpose == "non_commercial_evaluation"
                and lm_confirmed is True
                and isinstance(lm_label, str)
                and bool(lm_label.strip())
                and ("试用" in lm_label or "trial" in lm_label.casefold())
                and type(rem_days) is int
                and 1 <= rem_days <= 60
                and svc_ok is True
            )
            if not trial_ok:
                return {
                    "license_category": "unknown_unverified",
                    "license_status": "negative_signal_blocked" if ambiguous_trial else "unknown_unverified",
                    "license_verified": False,
                    "negative_signal_detected": ambiguous_trial,
                    "hard_negative_signal": False,
                    "ambiguous_trial_caption": ambiguous_trial,
                    "corroborated_official_trial": False,
                    "license_reason": "official_trial_requires_non_commercial_purpose_license_manager_and_positive_days",
                    "license_basis": None,
                    "license_declaration_summary": None,
                }
            summary = {
                "declared_license_type": "valid_official_trial",
                "purpose": purpose,
                "license_manager_label": lm_label.strip(),
                "remaining_days": rem_days,
                "licensing_service_running": True,
                "evidence_path": ev_path_checked,
            }
            return {
                "license_category": "valid_official_trial",
                "license_status": "valid_official_trial",
                "license_verified": True,
                "negative_signal_detected": False,
                "hard_negative_signal": False,
                "ambiguous_trial_caption": ambiguous_trial,
                "corroborated_official_trial": True,
                "commercial_deliverable_allowed": False,
                "evaluation_only": True,
                "educational_only": False,
                "license_reason": "official_trial_corroborated_by_autodesk_license_manager_and_user_for_non_commercial_evaluation",
                "license_basis": basis_clean,
                "license_declaration_summary": summary,
            }

        # Clean caption + declared valid_commercial or valid_educational
        if user_license_confirmed is True and len(basis_clean) >= 8:
            is_edu = decl_type == "valid_educational"
            return {
                "license_category": decl_type,
                "license_status": decl_type,
                "license_verified": True,
                "negative_signal_detected": False,
                "hard_negative_signal": False,
                "ambiguous_trial_caption": False,
                "corroborated_official_trial": False,
                "commercial_deliverable_allowed": not is_edu,
                "evaluation_only": is_edu,
                "educational_only": is_edu,
                "license_reason": f"external_{decl_type}_confirmation_recorded",
                "license_basis": basis_clean,
                "license_declaration_summary": {
                    "declared_license_type": decl_type,
                    "commercial_deliverable_allowed": not is_edu,
                    "evaluation_only": is_edu,
                    "educational_only": is_edu,
                },
            }
        return {
            "license_category": "unknown_unverified",
            "license_status": "unknown_unverified",
            "license_verified": False,
            "negative_signal_detected": False,
            "hard_negative_signal": False,
            "ambiguous_trial_caption": False,
            "corroborated_official_trial": False,
            "license_reason": "missing_user_license_confirmation_or_basis",
            "license_basis": None,
            "license_declaration_summary": None,
        }

    # Legacy path (no license_declaration): '未注册版' without official trial corroboration remains blocked; clean needs external basis
    if ambiguous_trial:
        return {
            "license_category": "unknown_unverified",
            "license_status": "negative_signal_blocked",
            "license_verified": False,
            "negative_signal_detected": True,
            "hard_negative_signal": False,
            "ambiguous_trial_caption": True,
            "corroborated_official_trial": False,
            "license_reason": ambiguous_reason,
            "license_basis": None,
            "license_declaration_summary": None,
        }
    if user_license_confirmed is True and len(basis_clean) >= 8:
        return {
            "license_category": "valid_commercial",
            "license_status": "externally_confirmed_no_negative_caption",
            "license_verified": True,
            "negative_signal_detected": False,
            "hard_negative_signal": False,
            "ambiguous_trial_caption": False,
            "corroborated_official_trial": False,
            "commercial_deliverable_allowed": True,
            "evaluation_only": False,
            "educational_only": False,
            "license_reason": "external_license_confirmation_recorded",
            "license_basis": basis_clean,
            "license_declaration_summary": None,
        }
    return {
        "license_category": "unknown_unverified",
        "license_status": "unknown_unverified",
        "license_verified": False,
        "negative_signal_detected": False,
        "hard_negative_signal": False,
        "ambiguous_trial_caption": False,
        "corroborated_official_trial": False,
        "commercial_deliverable_allowed": False,
        "evaluation_only": False,
        "educational_only": False,
        "license_reason": "caption_cannot_prove_valid_license_without_external_confirmation",
        "license_basis": None,
        "license_declaration_summary": None,
    }


def _mask_registry_user(raw: Any) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return ""
    if len(s) <= 4:
        return "*" * len(s)
    return s[:3] + ("*" * (len(s) - 5)) + s[-2:]


def probe_local_licensing_metadata() -> dict[str, Any]:
    """Read-only Windows inspection of Autodesk licensing services & Tangent THvac30V1 registry Mode (never leaks plaintext PII)."""
    if os.name != "nt":
        return {"supported": False}
    info: dict[str, Any] = {"supported": True, "autodesk_services": {}, "tangent_registry": {}}
    try:
        import psutil

        for svc_name in ("AdskLicensingService", "FlexNet Licensing Service 64", "AdskIdentityManager"):
            try:
                svc = psutil.win_service_get(svc_name).as_dict()
                info["autodesk_services"][svc_name] = svc.get("status")
            except Exception:
                info["autodesk_services"][svc_name] = "not_found"
    except Exception as exc:
        info["autodesk_services_error"] = type(exc).__name__

    try:
        import winreg

        generation = cad_runtime.select(True).hvac.generation
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Tangent\THvac\{generation}\License") as key:
            for val_name in ("Mode", "Server", "UserName"):
                try:
                    v, _t = winreg.QueryValueEx(key, val_name)
                    if val_name == "UserName":
                        info["tangent_registry"]["UserName_configured"] = bool(str(v).strip())
                        info["tangent_registry"]["UserName_masked"] = _mask_registry_user(v)
                    else:
                        info["tangent_registry"][val_name] = v
                except OSError:
                    pass
    except Exception as exc:
        info["tangent_registry_error"] = type(exc).__name__
    return info


def assess_runtime_dimensions(
    *,
    caption: str | None,
    documents_count: int,
    active_doc_read_only: bool | None,
    active_doc_name: str | None = None,
    profile: str = THVAC_PROFILE,
    selected_profile: str = THVAC_PROFILE,
    arx_count: int = 0,
    essentials_loaded: bool = False,
    license_gate: dict[str, Any] | None = None,
    source_dwg_protected: bool = True,
    runs_dir_writable: bool = True,
    authorization_scope: str = "read_only",
    local_licensing_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Explicitly separate the 5 orthogonal concepts:
    1) software_license_state, 2) document_open_mode, 3) filesystem_write_access,
    4) tangent_component_state, 5) user_task_authorization_scope."""
    lic = license_gate or assess_license_gate(caption)
    if documents_count == 0:
        doc_mode = "zero_document"
        doc_note = "当前无打开文档，满足 Stage 2a 零文档独占宿主要求。"
    elif active_doc_read_only is True:
        doc_mode = "read_only_opened"
        doc_note = "当前文档系主动以只读方式打开（ReadOnly=True），仅反映该文件的打开方式，不代表软件试用许可仅限只读。"
    else:
        doc_mode = "read_write_opened"
        doc_note = "当前文档以可写方式打开（非零文档独占会话）。"

    t_reg = (local_licensing_meta or {}).get("tangent_registry", {})
    return {
        "software_license_state": {
            "category": lic["license_category"],
            "status": lic["license_status"],
            "verified": lic["license_verified"],
            "corroborated_official_trial": lic.get("corroborated_official_trial", False),
            "hard_negative_signal": lic.get("hard_negative_signal", False),
            "ambiguous_trial_caption": lic.get("ambiguous_trial_caption", False),
            "reason": lic["license_reason"],
            "autodesk_services": (local_licensing_meta or {}).get("autodesk_services", {}),
        },
        "document_open_mode": {
            "mode": doc_mode,
            "documents_count": int(documents_count),
            "active_document_name": active_doc_name,
            "document_read_only_flag": active_doc_read_only,
            "independent_from_software_license": True,
            "note": doc_note,
        },
        "filesystem_write_access": {
            "runs_dir_writable": bool(runs_dir_writable),
            "source_dwg_readonly_protected": bool(source_dwg_protected),
            "ready_for_isolated_copy_writes": bool(runs_dir_writable),
        },
        "tangent_component_state": {
            "profile": profile,
            "arx_count": int(arx_count),
            "essentials_loaded": bool(essentials_loaded),
            "registry_license_mode": t_reg.get("Mode"),
            "registry_user_configured": bool(t_reg.get("UserName_configured", False)),
            "registry_user_masked": t_reg.get("UserName_masked"),
            "operational": bool(essentials_loaded and profile == selected_profile),
        },
        "user_task_authorization_scope": {
            "scope": authorization_scope,
            "write_authorized_now": authorization_scope in ("single_job_execute_approved",),
        },
    }

COM_PROPS = {
    "fields.R2": "Hvac_R2",
    "fields.R3": "Hvac_R3",
    "fields.R5": "Hvac_R5",
    "fields.R6": "Hvac_R6",
    "fields.R7": "Hvac_R7",
    "fields.R8": "Hvac_R8",
    "fields.R9": "Hvac_R9",
    "fields.R10": "Hvac_R10",
    "fields.R27": "Hvac_R27",
    "fields.R28": "Hvac_R28",
    "fields.S5": "Hvac_S5",
    "geometry.START": "Hvac_Start",
    "geometry.END": "Hvac_End",
    "geometry.PT0": "Hvac_Pt0",
    "geometry.PT2": "Hvac_Pt2",
    "geometry.PT3": "Hvac_Pt3",
    "text": "TextString",
}


def read_t30_ini_presets(ini_path: Path | None = T30_USER_INI) -> dict[str, Any]:
    """Read Tangent T30 ThvacUserData.ini presets without mutating anything."""
    if ini_path is None:
        try:
            ini_path = cad_runtime.select(True).ini
        except RuntimeError:
            return {"exists": False, "duct_layout": {}, "equipment_connect": {}}
    if not ini_path.is_file():
        return {"exists": False, "duct_layout": {}, "equipment_connect": {}}
    text = ini_path.read_text(encoding="gbk", errors="replace")
    duct_opts = dict(re.findall(r"^\[风管布置_([^\]]+)\]=(.+)$", text, flags=re.M))
    sblg_opts = dict(re.findall(r"^\[设备连管_([^\]]+)\]=(.+)$", text, flags=re.M))
    try:
        elev = float(duct_opts.get("标高", "nan"))
    except ValueError:
        elev = float("nan")
    try:
        offset = float(duct_opts.get("水平偏移", "nan"))
    except ValueError:
        offset = float("nan")
    supply_rect_ok = (
        duct_opts.get("管线类型") == "送风"
        and duct_opts.get("截面类型") == "矩形"
        and duct_opts.get("绘制特殊风管") == "0"
        and duct_opts.get("标高类型") == "1"
        and math.isfinite(offset)
        and abs(offset) < 1e-6
    )
    return {
        "exists": True,
        "path": str(ini_path),
        "duct_layout": duct_opts,
        "equipment_connect": sblg_opts,
        "elevation_m": elev if math.isfinite(elev) else None,
        "horizontal_offset_mm": offset if math.isfinite(offset) else None,
        "supply_rect_zero_offset": supply_rect_ok,
    }


def _is_rpc_call_rejected(exc: BaseException, host_obj: Any = None) -> bool:
    """True only for transient read-only COM errors (RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER, or win32com dynamic proxy AttributeError)."""
    return is_transient_readonly_com_error(exc, host_obj=host_obj)


def wait_read(
    fn: Callable[[], Any],
    timeout_s: float = 15.0,
    *,
    verify_identity: Callable[[], None] | None = None,
    host_obj: Any = None,
) -> Any:
    """Retry ONLY transient read-only COM errors with optional doc-identity re-verification; never replay writes."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return fn()
        except Exception as exc:
            if not is_transient_readonly_com_error(exc, host_obj=host_obj) or time.monotonic() >= deadline:
                raise
            if verify_identity is not None:
                verify_identity()
            time.sleep(0.25)
            if verify_identity is not None:
                verify_identity()


def wait_idle(app: Any, timeout_s: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        rem = max(0.5, deadline - time.monotonic())
        if wait_read(lambda: bool(app.GetAcadState().IsQuiescent), min(rem, 15.0), host_obj=app):
            return
        time.sleep(0.2)
    raise TimeoutError("CAD 未在限定时间内返回空闲状态，停止且不重发命令")


def _enum_loaded_t30_arx(pid: int, directory: Path) -> set[str]:
    import win32api
    import win32process

    hproc = win32api.OpenProcess(0x410, False, pid)
    try:
        files: set[Path] = set()
        for mod in win32process.EnumProcessModules(hproc):
            files.add(Path(win32process.GetModuleFileNameEx(hproc, mod)))
        require(all(p.parent == directory for p in files if p.name.lower() in ESSENTIAL_ARX)
                and all(p == directory / f"tch10_PipeBaseCom{directory.name[3:5]}.dll"
                        for p in files if re.fullmatch(r"tch\d+_pipebasecom\d+\.dll", p.name, re.I)),
                "宿主已混载其他版本天正模块")
        return {p.name.lower() for p in files if p.parent == directory and p.suffix.lower() == ".arx"}
    finally:
        win32api.CloseHandle(hproc)


def connect_live_t30(
    app_override: Any = None,
    *,
    verify_arx: bool = True,
    require_licensed: bool = True,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    provider: Any = None,
    ini_path: Path | None = T30_USER_INI,
) -> tuple[Any, dict[str, Any]]:
    """Bind to the selected running AutoCAD + HVAC profile (fail-closed on hard negative signals, uncorroborated trial, & elevation)."""
    win_title: str | None = None
    choice = None
    if app_override is None:
        require(provider is None, "实机禁止替换宿主身份提供方")
        from cad_probe import find_core
        choice = cad_runtime.select(True)
        require(find_core() == choice.console, "签名或安装路径不一致")
        cad_interfaces.inspect(choice)
        ini_path = choice.ini
        import pythoncom
        import win32com.client.dynamic as dyn
        import win32gui
        import win32process

        ptr = pythoncom.GetActiveObject(choice.adapter.progid).QueryInterface(pythoncom.IID_IDispatch)
        app = dyn.Dispatch(ptr)
        hwnd = int(wait_read(lambda: app.HWND, 5.0))
        pid = int(win32process.GetWindowThreadProcessId(hwnd)[1])
        window_enabled = bool(win32gui.IsWindowEnabled(hwnd))
        win_title = str(win32gui.GetWindowText(hwnd))
    else:
        app = app_override
        hwnd = int(wait_read(lambda: app.HWND, 5.0))
        pid = int(getattr(app, "mock_pid", 99001))
        window_enabled = bool(getattr(app, "window_enabled", True))

    # Dual-snapshot host identity check (fail-closed elevation & exe check)
    # allow_live_pid=True ONLY here for read-only connection metadata; write gates block -1!
    identity = verify_host_identity(pid, provider=provider, allow_live_pid=True)

    acad_ver = str(wait_read(lambda: app.Version, 5.0))
    full_name = str(wait_read(lambda: app.FullName, 5.0))
    profile = str(wait_read(lambda: app.Preferences.Profiles.ActiveProfile, 5.0))
    is_quiescent = bool(wait_read(lambda: app.GetAcadState().IsQuiescent, 5.0))
    doc_count = int(wait_read(lambda: app.Documents.Count, 5.0))
    try:
        caption = str(wait_read(lambda: app.Caption, 5.0))
    except Exception:
        caption = ""

    lic = assess_license_gate(
        caption,
        win_title=win_title,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
    )

    if require_licensed and not lic["license_verified"]:
        raise PermissionError(
            f"AutoCAD 许可门控阻塞（{lic['license_category']} / {lic['license_status']}: {lic['license_reason']}），"
            f"拒绝写入连接: caption={caption!r}"
        )
    if require_licensed and app_override is None and os.name == "nt":
        real_lic = probe_local_licensing_metadata()
        adsk_svc = real_lic.get("autodesk_services", {}).get("AdskLicensingService")
        if adsk_svc != "running":
            raise PermissionError(
                f"实机 Autodesk Licensing Service 未运行（status={adsk_svc!r}），拒绝写入连接"
            )

    release = choice.host.release if choice else "24.3"
    expected_image = choice.acad if choice else ACAD_IMAGE
    expected_profile = choice.profile if choice else THVAC_PROFILE
    require(re.match(re.escape(release) + r"(?:\D|$)", acad_ver) and Path(full_name) == expected_image,
            "实际宿主与选定 AutoCAD 安装不符")
    require(profile == expected_profile, "当前 CAD 配置与选定专业组合不符")
    if choice:
        require(verify_arx, "实机连接必须验证天正模块")
        require(int(app.LocaleID) == int(choice.host.product.split(":")[-1], 16),
                "COM 语言与选定产品不符")

    if verify_arx:
        if app_override is None:
            loaded_arx = _enum_loaded_t30_arx(pid, choice.modules)
        else:
            loaded_arx = {m.lower() for m in getattr(app, "loaded_arx", ESSENTIAL_ARX)}
        missing_arx = sorted(ESSENTIAL_ARX - loaded_arx)
        require(not missing_arx, f"天正核心 ARX 未就绪: {missing_arx}")
        arx_count = len(loaded_arx)
        essentials_loaded = True
    else:
        arx_count = 0
        essentials_loaded = False

    presets = read_t30_ini_presets(ini_path)
    info = {
        "connected": True,
        "runtime": choice.summary() if choice else None,
        "runtime_id": choice.fingerprint() if choice else None,
        "pid": identity["pid"],
        "host_started": identity["host_started"],
        "hwnd": hwnd,
        "caption": caption,
        "license_category": lic["license_category"],
        "license_status": lic["license_status"],
        "license_verified": lic["license_verified"],
        "negative_signal_detected": lic["negative_signal_detected"],
        "hard_negative_signal": lic["hard_negative_signal"],
        "ambiguous_trial_caption": lic["ambiguous_trial_caption"],
        "corroborated_official_trial": lic["corroborated_official_trial"],
        "commercial_deliverable_allowed": lic.get("commercial_deliverable_allowed", False),
        "evaluation_only": lic.get("evaluation_only", False),
        "educational_only": lic.get("educational_only", False),
        "license_reason": lic["license_reason"],
        "license_basis": lic["license_basis"],
        "license_declaration_summary": lic["license_declaration_summary"],
        "acad_version": acad_ver,
        "full_name": full_name,
        "profile": profile,
        "arx_count": arx_count,
        "essentials_loaded": essentials_loaded,
        "elevated": False,
        "is_quiescent": is_quiescent,
        "window_enabled": window_enabled,
        "documents": doc_count,
        "presets": presets,
    }
    return app, info


def probe_live_t30(
    app_override: Any = None,
    *,
    verify_arx: bool = True,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    provider: Any = None,
    ini_path: Path | None = T30_USER_INI,
) -> dict[str, Any]:
    """Strictly read-only probe of the selected CAD/HVAC runtime. NEVER opens/closes/modifies any document or treats caption alone as license proof."""
    app, info = connect_live_t30(
        app_override=app_override,
        verify_arx=verify_arx,
        require_licensed=False,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        provider=provider,
        ini_path=ini_path,
    )
    active_doc_meta = None
    active_doc_ro: bool | None = None
    active_doc_name: str | None = None
    if info["documents"] > 0:
        try:
            d = wait_read(lambda: app.ActiveDocument, 5.0)
            active_doc_ro = bool(wait_read(lambda: d.ReadOnly, 5.0))
            active_doc_name = str(wait_read(lambda: d.Name, 5.0))
            active_doc_meta = {
                "name": active_doc_name,
                "read_only": active_doc_ro,
                "saved": bool(wait_read(lambda: d.Saved, 5.0)),
                "cmdnames": str(wait_read(lambda: d.GetVariable("CMDNAMES"), 5.0)),
            }
        except Exception:
            active_doc_meta = {"unavailable": True}

    ready_zero_doc = (
        info["documents"] == 0
        and info["is_quiescent"]
        and info["window_enabled"]
        and info["essentials_loaded"]
        and info["elevated"] is False
        and info["license_verified"] is True
        and info["negative_signal_detected"] is False
    )
    local_meta = probe_local_licensing_metadata() if app_override is None else {}
    dimensions = assess_runtime_dimensions(
        caption=info["caption"],
        documents_count=info["documents"],
        active_doc_read_only=active_doc_ro,
        active_doc_name=active_doc_name,
        profile=info["profile"],
        selected_profile=(info.get("runtime") or {}).get("profile", THVAC_PROFILE),
        arx_count=info["arx_count"],
        essentials_loaded=info["essentials_loaded"],
        license_gate={
            "license_category": info["license_category"],
            "license_status": info["license_status"],
            "license_verified": info["license_verified"],
            "corroborated_official_trial": info["corroborated_official_trial"],
            "hard_negative_signal": info["hard_negative_signal"],
            "ambiguous_trial_caption": info["ambiguous_trial_caption"],
            "license_reason": info["license_reason"],
        },
        local_licensing_meta=local_meta,
    )
    return {
        **info,
        "active_document": active_doc_meta,
        "runtime_dimensions": dimensions,
        "can_write": False,
        "session_preconditions_met": ready_zero_doc,
        "ready_for_zero_doc_write": ready_zero_doc and (app_override is not None or (
            info["runtime"]["generation"] == "30V1" and info["runtime"]["release"] == "24.3"
            and info["runtime"]["language"] == "zh-CN" and info["profile"] == THVAC_PROFILE)),
        "native_write_verified": False,
        "scope": "只读探测 选定 AutoCAD + 天正暖通宿主身份、六态许可兼容性、五维运行状态、ARX、INI 预设与文档数，不触碰任何已开图纸。",
    }


@contextlib.contextmanager
def acquire_live_com_mutex(app_override: Any = None):
    """Acquire shared local CAD mutex on Windows with guaranteed handle cleanup (no-op for mock COM)."""
    if app_override is not None:
        yield
        return
    import win32api
    import win32event

    mu = win32event.CreateMutex(None, False, COM_MUTEX_NAME)
    acquired = False
    try:
        rc = win32event.WaitForSingleObject(mu, 0)
        # WAIT_OBJECT_0 (0) or WAIT_ABANDONED (0x80) both grant ownership
        if rc not in (0, 0x80):
            raise RuntimeError("另一 CAD 任务已占用独占互斥锁")
        acquired = True
        yield
    finally:
        if acquired:
            try:
                win32event.ReleaseMutex(mu)
            except Exception:
                pass
        win32api.CloseHandle(mu)


def guard_active_doc(
    app: Any,
    doc: Any,
    work_path: Path,
    pid: int,
    host_started: int,
    read_only: bool,
    *,
    provider: Any = None,
    allow_live_pid: bool = False,
) -> None:
    """Verify active document, WCS/mm/ModelSpace, single doc, non-reparse file, and dual-snapshot PID."""
    verify_host_identity(pid, expected_started=host_started, provider=provider, allow_live_pid=allow_live_pid)
    check_regular_file(work_path)
    is_quiescent = wait_read(lambda: bool(app.GetAcadState().IsQuiescent), 20.0, host_obj=app)
    require(is_quiescent, "CAD 正忙")
    doc_count = wait_read(lambda: int(app.Documents.Count), 20.0, host_obj=app)
    require(doc_count == 1, f"活动文档数异常: {doc_count}")
    doc_full = wait_read(lambda: Path(doc.FullName), 20.0, host_obj=doc)
    act_full = wait_read(lambda: Path(app.ActiveDocument.FullName), 20.0, host_obj=app)
    require(doc_full == work_path and act_full == work_path, "活动文档不是本次隔离工作副本")
    ro_flag = wait_read(lambda: bool(doc.ReadOnly), 20.0, host_obj=doc)
    require(ro_flag == read_only, f"文档只读状态不符: 期望 {read_only}")
    vars_ok = wait_read(
        lambda: (
            str(doc.GetVariable("CPROFILE")) == (THVAC_PROFILE if provider else cad_runtime.select(True).profile)
            and not str(doc.GetVariable("CMDNAMES"))
            and int(doc.GetVariable("CMDACTIVE")) == 0
            and int(doc.GetVariable("INSUNITS")) == 4
            and int(doc.GetVariable("TILEMODE")) == 1
            and int(doc.GetVariable("WORLDUCS")) == 1
            and tuple(doc.GetVariable("UCSORG")) == (0, 0, 0)
            and tuple(doc.GetVariable("UCSXDIR")) == (1, 0, 0)
            and tuple(doc.GetVariable("UCSYDIR")) == (0, 1, 0)
        ),
        20.0,
        host_obj=doc,
    )
    require(vars_ok, "文档空间、单位、坐标系或命令状态不符合 WCS 毫米模型空间要求")


def open_isolated_copy(
    app: Any,
    work_path: Path,
    expected_sha256: str,
    pid: int,
    host_started: int,
    *,
    read_only: bool = False,
    provider: Any = None,
    open_settle_s: float = 0.0,
    allow_live_pid: bool = False,
) -> tuple[Any, Callable[[], None], int]:
    """Open an isolated work.dwg strictly from a zero-document quiescent T30 session."""
    verify_host_identity(pid, expected_started=host_started, provider=provider, allow_live_pid=allow_live_pid)
    check_regular_file(work_path)
    doc_cnt_before = wait_read(lambda: int(app.Documents.Count), 6.0, host_obj=app)
    require(doc_cnt_before == 0, "打开隔离副本前宿主必须为零文档")
    quiescent_before = wait_read(lambda: bool(app.GetAcadState().IsQuiescent), 6.0, host_obj=app)
    require(quiescent_before, "宿主非空闲")
    require(sha256_file(work_path) == expected_sha256, "打开前工作副本磁盘指纹不符")

    try:
        app.Documents.Open(str(work_path), bool(read_only))
    except Exception as exc:
        if type(exc).__name__ in ("com_error", "AttributeError", "TimeoutError"):
            raise SideEffectOutcomeUnknownError(
                f"Documents.Open 调用结果未知，严禁盲目重发: {type(exc).__name__}: {exc}"
            ) from exc
        raise
    if open_settle_s > 0:
        time.sleep(open_settle_s)
    wait_idle(app, timeout_s=30.0)
    doc = wait_read(lambda: app.ActiveDocument, 20.0, host_obj=app)
    wait_idle(app, timeout_s=30.0)

    def stable() -> None:
        guard_active_doc(
            app, doc, work_path, pid, host_started, read_only, provider=provider, allow_live_pid=allow_live_pid
        )

    stable()
    dbmod = wait_read(lambda: int(doc.GetVariable("DBMOD")), 20.0, host_obj=doc)
    require(dbmod in (0, 4), f"工作副本载入即出现未预期修改 (DBMOD={dbmod})")
    return doc, stable, dbmod


def save_and_confirm(
    app: Any,
    doc: Any,
    work_path: Path,
    baseline_sha256: str,
    stable: Callable[[], None],
) -> str:
    """Confirm DBMOD dirty, save once, verify Saved=True, DBMOD=0, and disk SHA changed."""
    stable()
    require(sha256_file(work_path) == baseline_sha256, "保存前磁盘副本被外部修改")
    db_before_save = wait_read(lambda: int(doc.GetVariable("DBMOD")), 6.0)
    require(db_before_save & 1, "保存前数据库无实际写入改动")
    try:
        doc.Save()
    except Exception as exc:
        if type(exc).__name__ in ("com_error", "AttributeError", "TimeoutError"):
            raise SideEffectOutcomeUnknownError(
                f"doc.Save 调用结果未知，严禁盲目重发: {type(exc).__name__}: {exc}"
            ) from exc
        raise
    wait_idle(app)
    stable()
    new_sha = sha256_file(work_path)
    saved_ok = wait_read(lambda: bool(doc.Saved) and int(doc.GetVariable("DBMOD")) == 0, 6.0)
    require(saved_ok, "保存后 Saved/DBMOD 状态未确认")
    require(new_sha != baseline_sha256, "保存后磁盘文件指纹未变化")
    return new_sha


def close_verified(
    app: Any,
    doc: Any,
    work_path: Path,
    expected_sha256: str,
    stable: Callable[[], None],
    *,
    read_only: bool = False,
    initial_dbmod: int = 0,
    dbmod_ledger: SegmentedDbmodTracker | None = None,
) -> None:
    """Close verified document without blind saving and assert zero-doc return, segmented DBMOD attribution & intact disk SHA."""
    stable()
    disk_sha = sha256_file(work_path)
    require(disk_sha == expected_sha256, "关闭前磁盘文件指纹变化")
    db = wait_read(lambda: int(doc.GetVariable("DBMOD")), 6.0)
    if read_only:
        if dbmod_ledger is not None:
            doc_full = str(wait_read(lambda: doc.FullName, 6.0))
            cmd_names = str(wait_read(lambda: doc.GetVariable("CMDNAMES"), 6.0))
            cmd_active = int(wait_read(lambda: doc.GetVariable("CMDACTIVE"), 6.0))
            dbmod_ledger.verify_final(
                db,
                disk_sha_final=disk_sha,
                doc_fullname=doc_full,
                read_only=True,
                cmdnames=cmd_names,
                cmdactive=cmd_active,
            )
        else:
            decoded = decode_dbmod(db)
            if decoded["has_persistent_mutation_bits"]:
                raise ValueError(
                    f"只读重开期间发生禁止的持久/符号/字段修改 (DBMOD={db}, bits={decoded['names']})"
                )
            require(initial_dbmod in (0, 4), f"无效的只读初始 DBMOD={initial_dbmod}")
            require(
                db in (0, initial_dbmod),
                f"只读重开期间发生未归因 DBMOD 变化 (DBMOD={db}, initial={initial_dbmod}, bits={decoded['names']})",
            )
    else:
        saved_flag = wait_read(lambda: bool(doc.Saved), 6.0)
        require(saved_flag and db == 0, "关闭前出现未保存编辑")
    try:
        doc.Close(False)
    except Exception as exc:
        if type(exc).__name__ in ("com_error", "AttributeError", "TimeoutError"):
            raise SideEffectOutcomeUnknownError(
                f"doc.Close 调用结果未知，严禁盲目重发: {type(exc).__name__}: {exc}"
            ) from exc
        raise
    wait_idle(app)
    doc_cnt_after = wait_read(lambda: int(app.Documents.Count), 6.0)
    require(doc_cnt_after == 0, "关闭后未能回到零文档状态")
    require(sha256_file(work_path) == expected_sha256, "关闭后磁盘文件发生变化")


def reopen_readonly(
    app: Any,
    work_path: Path,
    saved_sha256: str,
    pid: int,
    host_started: int,
    *,
    provider: Any = None,
    open_settle_s: float = 0.0,
    allow_live_pid: bool = False,
) -> tuple[Any, Callable[[], None], int]:
    """Independently reopen saved work copy strictly read-only."""
    return open_isolated_copy(
        app,
        work_path,
        saved_sha256,
        pid,
        host_started,
        read_only=True,
        provider=provider,
        open_settle_s=open_settle_s,
        allow_live_pid=allow_live_pid,
    )


LISP_HIGH_PRECISION_FMT = (
    "(defun _fv (x / c) "
    "(cond ((= (type x) 'REAL) (princ (rtos x 2 6) f)) "
    "((= (type x) 'LIST) (princ \"(\" f) (setq c x) "
    "(while c (_fv (car c)) (if (cdr c) (princ \" \" f)) (setq c (cdr c))) "
    "(princ \")\" f)) "
    "(T (prin1 x f))))"
)

_SCI_FLOAT_RE = re.compile(r"\b[-+]?\d+(?:\.\d+)?[eE][-+]?\d+\b")


def assert_no_low_precision_floats(raw_text: str, label: str = "live_scan") -> None:
    """Fail closed if a live LISP scan ever emits scientific-notation truncated unquoted numeric coordinates."""
    for line in raw_text.splitlines():
        s = line.strip()
        if not s.startswith("("):
            continue
        unquoted = re.sub(r'"(?:\\.|[^"\\])*"', '""', s)
        m = _SCI_FLOAT_RE.search(unquoted)
        if m:
            raise ValueError(f"{label} 检测到科学计数法低精度浮点输出 ({m.group(0)}): {s[:120]}")


def build_guarded_lisp(work_path: Path, out_file: Path, body: str) -> str:
    """Build DWGNAME/DWGPREFIX/CPROFILE/INSUNITS/TILEMODE/WORLDUCS guarded LISP writing DONE sentinel."""
    require(not any(ch in body for ch in "\r\n"), "LISP 指令体不允许包含换行符")
    folder = work_path.parent.as_posix().rstrip("/") + "/"
    dest = out_file.as_posix()
    cond = (
        f'(and (= (strcase (getvar "DWGNAME")) "{work_path.name.upper()}") '
        f'(= (strcase (vl-string-translate "\\\\" "/" (getvar "DWGPREFIX"))) "{folder.upper()}") '
        f'(= (getvar "CPROFILE") "{THVAC_PROFILE}") (= (getvar "INSUNITS") 4) '
        f'(= (getvar "TILEMODE") 1) (= (getvar "WORLDUCS") 1) '
        f'(not (findfile "{dest}")))'
    )
    expr = (
        f"(if {cond} "
        "((lambda (f / e s k i d ob u ls lo hi z a b p q req rigid ok groups n h _fv c gx gy at) "
        f'(if f (progn (vl-load-com) {body} (princ "\\nDONE" f) (close f))) (princ)) '
        f'(open "{dest}" "w")))'
    )
    require(len(expr) < 1950, f"受护 LISP 长度超限: {len(expr)}")
    require(expr.count("(") == expr.count(")"), "受护 LISP 括号不匹配")
    return expr + "\r"


def post_guarded_lisp(
    app: Any,
    doc: Any,
    work_path: Path,
    tag: str,
    body: str,
    *,
    read_only: bool = False,
    timeout_s: float = 32.0,
    stable: Callable[[], None] | None = None,
    is_side_effect: bool = True,
) -> str:
    """Post a guarded LISP expression once and wait for DONE sentinel. Never retries side effects or timeouts."""
    require(bool(re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tag)), f"非法 LISP 标记名: {tag}")
    out_file = work_path.parent / f"{tag}.txt"
    require(not os.path.lexists(out_file), f"输出回执文件已存在，禁止覆盖/重发: {out_file.name}")
    expr = build_guarded_lisp(work_path, out_file, body)
    wait_idle(app, 15.0)
    if stable is not None:
        stable()
    ro_flag = bool(wait_read(lambda: doc.ReadOnly, 6.0))
    require(ro_flag == read_only, "LISP 投递文档只读标志不符")
    if is_side_effect:
        try:
            doc.PostCommand(expr)
        except Exception as exc:
            if type(exc).__name__ in ("com_error", "AttributeError", "TimeoutError"):
                raise SideEffectOutcomeUnknownError(
                    f"PostCommand({tag}) 副作用投递结果未知，严禁盲重发: {type(exc).__name__}: {exc}"
                ) from exc
            raise
    else:
        post_deadline = time.monotonic() + 10.0
        while True:
            try:
                doc.PostCommand(expr)
                break
            except Exception as exc:
                if not is_transient_readonly_com_error(exc, host_obj=doc) or time.monotonic() >= post_deadline:
                    raise
                if os.path.lexists(out_file):
                    raise
                if str(wait_read(lambda: doc.GetVariable("CMDNAMES"), 4.0)) != "":
                    raise
                time.sleep(0.25)
                wait_idle(app, 10.0)

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if out_file.is_file() and out_file.stat().st_size > 0:
                raw = out_file.read_bytes()
                if raw.rstrip().endswith(b"DONE"):
                    break
        except PermissionError:
            pass
        time.sleep(0.05)
    else:
        raise TimeoutError(f"受护 LISP ({tag}) 超时未收到 DONE 哨兵，保留现场且绝不补发")

    wait_idle(app)
    if stable is not None:
        stable()
    raw_bytes = out_file.read_bytes()
    for enc in ("utf-8", "gbk", "latin1"):
        try:
            return raw_bytes.decode(enc).replace("\r", "").strip()
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin1").replace("\r", "").strip()


def parse_air_scan(raw_text: str) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str, str]]]:
    """Parse LISP air scan output into handle dict + resolved bidirectional IdCNT1..4 links (FCU IdCNT2/3 water ports validated against TCH_PIPE)."""
    items: dict[str, dict[str, Any]] = {}
    id_map: dict[int, str] = {}
    water_pipe_id_map: dict[int, str] = {}
    broken: list[tuple[str, str, str]] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line.startswith('("'):
            continue
        m = re.match(r'^\("([A-F0-9]+)" "([^"]+)" "([^"]+)" "([A-Fa-f0-9]+)"', line)
        if not m:
            continue
        h, cls, layer, uid_hex = m.groups()
        require(cls != "ACAD_PROXY_ENTITY", f"发现代理对象 ACAD_PROXY_ENTITY: {h}")
        low32 = int(uid_hex, 16) & 0xFFFFFFFF
        require(low32 not in id_map and low32 not in water_pipe_id_map, f"对象低 32 位 ID 冲突: {low32}")
        if cls == "TCH_PIPE":
            water_pipe_id_map[low32] = h
            continue
        id_map[low32] = h
        rec: dict[str, Any] = {"handle": h, "dxf_class": cls, "layer": layer, "links": {}}
        for key, raw in re.findall(r'\(HVAC_([A-Z0-9]+) (\([^()]+\)|"[^"]*"|[^() ]+)\)', line):
            if key.startswith("IDCNT"):
                rec["links"][key[-1]] = int(float(raw)) & 0xFFFFFFFF
            elif raw.startswith("("):
                rec[key] = [float(x) for x in raw[1:-1].split()]
            elif raw.startswith('"'):
                rec[key] = raw.strip('"')
            else:
                rec[key] = float(raw)
        items[h] = rec

    water_pipe_handles = set(water_pipe_id_map.values())
    for h, rec in items.items():
        rt = rec.get("RUNTIME")
        is_fcu = (
            rec.get("dxf_class") == "TCH_DBHEQUIPMENT"
            and rt is not None
            and int(round(float(rt))) == 8
        )
        for slot, raw_id in list(rec["links"].items()):
            if raw_id in id_map:
                rec["links"][slot] = id_map[raw_id]
            elif is_fcu and slot in ("2", "3") and raw_id in water_pipe_id_map:
                rec["links"][slot] = water_pipe_id_map[raw_id]
            else:
                rec["links"][slot] = "?"
    for h, rec in items.items():
        rt = rec.get("RUNTIME")
        is_fcu = (
            rec.get("dxf_class") == "TCH_DBHEQUIPMENT"
            and rt is not None
            and int(round(float(rt))) == 8
        )
        for slot, peer in rec["links"].items():
            if is_fcu and slot in ("2", "3") and peer in water_pipe_handles:
                continue
            if peer not in items or h not in items[peer]["links"].values():
                broken.append((h, slot, peer))
    return items, broken


def parse_water_scan(raw_text: str) -> dict[str, dict[str, Any]]:
    """Parse LISP water scan output for TCH_PIPE & TCH_PIPEFITTING."""
    net: dict[str, dict[str, Any]] = {}
    for line in raw_text.splitlines():
        line = line.strip()
        if not line.startswith('("'):
            continue
        m = re.match(r'^\("([A-F0-9]+)" "([^"]+)" "([^"]+)" \(([^)]+)\) \(([^)]+)\)', line)
        if not m:
            continue
        h, cls, layer, lo_s, hi_s = m.groups()
        require(cls in ("TCH_PIPE", "TCH_PIPEFITTING"), f"非原生水管/管件类型: {cls} ({h})")
        rec: dict[str, Any] = {
            "handle": h,
            "dxf_class": cls,
            "layer": layer,
            "lo": [float(x) for x in lo_s.split()],
            "hi": [float(x) for x in hi_s.split()],
        }
        for key, val in re.findall(r'\(([A-Z]+) ("[^"]*"|[-+0-9.eE]+)\)', line):
            rec[key] = val[1:-1] if val.startswith('"') else float(val)
        net[h] = rec
    return net


def scan_native_air(
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    read_only: bool = False,
    tag: str = "scan-air",
    stable: Callable[[], None] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str, str]]]:
    """Scan native TCH air objects + bidirectional IdCNT1..4 references via fixed-decimal high-precision guarded LISP."""
    body = (
        f"{LISP_HIGH_PRECISION_FMT} "
        '(setq s (ssget "_X" \'((0 . "TCH_DBHVACDUCT,TCH_DBHFITTING,TCH_DBHEQUIPMENT,TCH_PIPE,ACAD_PROXY_ENTITY")(410 . "Model"))) '
        'i 0 u (vla-get-utility (vla-get-activedocument (vlax-get-acad-object)))) '
        "(if s (repeat (sslength s) "
        '(setq e (ssname s i) i (1+ i) d (entget e) ob (vlax-ename->vla-object e) '
        "ls (list (cdr (assoc 5 d)) (cdr (assoc 0 d)) (cdr (assoc 8 d)) (vlax-invoke-method u 'GetObjectIdString ob :vlax-true))) "
        "(foreach k '(Hvac_Runtime Hvac_Start Hvac_End Hvac_Pt0 Hvac_Pt1 Hvac_Pt2 Hvac_Pt3 "
        "Hvac_R2 Hvac_R3 Hvac_R5 Hvac_R6 Hvac_R7 Hvac_R8 Hvac_R9 Hvac_R10 Hvac_R27 Hvac_R28 "
        "Hvac_IdCNT1 Hvac_IdCNT2 Hvac_IdCNT3 Hvac_IdCNT4 Hvac_S3 Hvac_S4 Hvac_S5 Hvac_S18) "
        "(if (vlax-property-available-p ob k) (progn (setq a (vl-catch-all-apply 'vlax-get (list ob k))) "
        '(if (and (not (vl-catch-all-error-p a)) a (/= a 0) (/= a "")) (setq ls (append ls (list (list k a)))))))) '
        '(princ "\\n" f) (_fv ls)))'
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=read_only, stable=stable, is_side_effect=False)
    assert_no_low_precision_floats(raw, "scan_native_air")
    return parse_air_scan(raw)


def scan_native_water(
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    read_only: bool = False,
    tag: str = "scan-water",
    stable: Callable[[], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Scan native TCH_PIPE & TCH_PIPEFITTING objects via fixed-decimal high-precision guarded LISP."""
    body = (
        f"{LISP_HIGH_PRECISION_FMT} "
        '(setq s (ssget "_X" \'((0 . "TCH_PIPE*,ACAD_PROXY_ENTITY")(410 . "Model")))) '
        "(if s (progn (setq i 0) (repeat (sslength s) "
        "(setq e (ssname s i) i (1+ i) d (entget e) ob (vlax-ename->vla-object e) "
        "ls (list (cdr (assoc 5 d)) (cdr (assoc 0 d)) (cdr (assoc 8 d)))) "
        "(vla-getboundingbox ob 'lo 'hi) "
        "(setq ls (append ls (list (vlax-safearray->list lo) (vlax-safearray->list hi)))) "
        "(foreach k '(FittingType INumber SysType SElevation EElevation DNDiameter FlowDir Length Gradient ModelType) "
        "(if (vlax-property-available-p ob k) (progn (setq a (vl-catch-all-apply 'vlax-get (list ob k))) "
        "(if (not (vl-catch-all-error-p a)) (setq ls (append ls (list (list k a)))))))) "
        '(princ "\\n" f) (_fv ls))))'
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=read_only, stable=stable, is_side_effect=False)
    assert_no_low_precision_floats(raw, "scan_native_water")
    return parse_water_scan(raw)


def _point_in_window_2d(
    pt: list[float] | tuple[float, ...],
    window_lo: list[float] | tuple[float, float] | None,
    window_hi: list[float] | tuple[float, float] | None,
    *,
    margin_mm: float = 0.0,
) -> bool:
    if window_lo is None or window_hi is None:
        return True
    x, y = float(pt[0]), float(pt[1])
    x_min, x_max = min(float(window_lo[0]), float(window_hi[0])) - margin_mm, max(float(window_lo[0]), float(window_hi[0])) + margin_mm
    y_min, y_max = min(float(window_lo[1]), float(window_hi[1])) - margin_mm, max(float(window_lo[1]), float(window_hi[1])) + margin_mm
    return x_min <= x <= x_max and y_min <= y <= y_max


def _segment_overlaps_window_2d(
    p0: list[float],
    p1: list[float],
    window_lo: list[float] | tuple[float, float] | None,
    window_hi: list[float] | tuple[float, float] | None,
) -> bool:
    if window_lo is None or window_hi is None:
        return True
    x_lo, x_hi = min(float(window_lo[0]), float(window_hi[0])), max(float(window_lo[0]), float(window_hi[0]))
    y_lo, y_hi = min(float(window_lo[1]), float(window_hi[1])), max(float(window_lo[1]), float(window_hi[1]))
    sx0, sx1 = min(p0[0], p1[0]), max(p0[0], p1[0])
    sy0, sy1 = min(p0[1], p1[1]), max(p0[1], p1[1])
    return not (sx1 < x_lo or sx0 > x_hi or sy1 < y_lo or sy0 > y_hi)


def parse_grid_scan(
    raw_text: str,
    *,
    plot_window_lo: list[float] | tuple[float, float] | None = None,
    plot_window_hi: list[float] | tuple[float, float] | None = None,
    min_line_len_mm: float = 15000.0,
    axis_align_tol_mm: float = 5.0,
    bubble_margin_mm: float = 8000.0,
) -> list[dict[str, Any]]:
    """Parse in-window architectural grid lines (GLINE), axis bubble inserts (GBLK), GTXT, and legacy grid markers.
    Derives orthogonal intersections purely from verified in-window geometry + bubble attributes (NEVER fabricates labels)."""
    legacy_grids: list[dict[str, Any]] = []
    g_lines: list[dict[str, Any]] = []
    g_bubbles: list[dict[str, Any]] = []
    g_texts: list[dict[str, Any]] = []

    for line in raw_text.splitlines():
        s = line.strip()
        if not s.startswith("("):
            continue
        m_line = re.match(
            r'^\("GLINE"\s+"([A-F0-9]+)"\s+"([^"]*)"\s+\(([^)]+)\)\s+\(([^)]+)\)\)$',
            s,
        )
        if m_line:
            h, layer, p0_s, p1_s = m_line.groups()
            p0 = [float(x) for x in p0_s.split()]
            p1 = [float(x) for x in p1_s.split()]
            if len(p0) == 2:
                p0.append(0.0)
            if len(p1) == 2:
                p1.append(0.0)
            if _segment_overlaps_window_2d(p0, p1, plot_window_lo, plot_window_hi):
                g_lines.append({"handle": h.upper(), "layer": layer, "start": p0[:3], "end": p1[:3]})
            continue

        m_blk = re.match(
            r'^\("GBLK"\s+"([A-F0-9]+)"\s+"([^"]*)"\s+"([^"]*)"\s+"((?:\\.|[^"\\])*)"\s+\(([^)]+)\)\)$',
            s,
        )
        if m_blk:
            h, layer, blk_name, label, pt_s = m_blk.groups()
            coords = [float(x) for x in pt_s.split()]
            if len(coords) == 2:
                coords.append(0.0)
            lbl = label.replace('\\"', '"').replace("\\\\", "\\").strip()
            if lbl and _point_in_window_2d(coords, plot_window_lo, plot_window_hi):
                g_bubbles.append(
                    {
                        "handle": h.upper(),
                        "layer": layer,
                        "block": blk_name,
                        "label": lbl,
                        "pt": coords[:3],
                    }
                )
            continue

        m_txt = re.match(
            r'^\("GTXT"\s+"([A-F0-9]+)"\s+"([^"]*)"\s+"((?:\\.|[^"\\])*)"\s+\(([^)]+)\)\)$',
            s,
        )
        if m_txt:
            h, layer, txt, pt_s = m_txt.groups()
            coords = [float(x) for x in pt_s.split()]
            if len(coords) == 2:
                coords.append(0.0)
            val = txt.replace('\\"', '"').replace("\\\\", "\\").strip()
            if val and _point_in_window_2d(coords, plot_window_lo, plot_window_hi):
                g_texts.append({"handle": h.upper(), "layer": layer, "text": val, "pt": coords[:3]})
            continue

        m_leg = re.match(r'^\("([A-F0-9]+)"\s+"([^"]+)"\s+\(([^)]+)\)\)$', s)
        if m_leg:
            h, gid, pt_s = m_leg.groups()
            coords = [float(x) for x in pt_s.split()]
            if len(coords) == 2:
                coords.append(0.0)
            if len(coords) == 3 and _point_in_window_2d(coords, plot_window_lo, plot_window_hi):
                legacy_grids.append({"handle": h.upper(), "id": gid, "point_mm": coords, "source": "legacy_grid_text"})

    if g_lines and g_bubbles:
        v_lines: list[dict[str, Any]] = []
        h_lines: list[dict[str, Any]] = []
        for ln in g_lines:
            p0, p1 = ln["start"], ln["end"]
            dx = abs(p1[0] - p0[0])
            dy = abs(p1[1] - p0[1])
            if dx <= axis_align_tol_mm and dy >= min_line_len_mm:
                x_mid = 0.5 * (p0[0] + p1[0])
                y_lo, y_hi = min(p0[1], p1[1]), max(p0[1], p1[1])
                matched_b = [
                    b
                    for b in g_bubbles
                    if abs(b["pt"][0] - x_mid) <= axis_align_tol_mm
                    and (y_lo - bubble_margin_mm) <= b["pt"][1] <= (y_hi + bubble_margin_mm)
                ]
                labels = {b["label"] for b in matched_b}
                if len(labels) == 1:
                    v_lines.append({**ln, "label": next(iter(labels)), "bubbles": [b["handle"] for b in matched_b]})
            elif dy <= axis_align_tol_mm and dx >= min_line_len_mm:
                y_mid = 0.5 * (p0[1] + p1[1])
                x_lo, x_hi = min(p0[0], p1[0]), max(p0[0], p1[0])
                matched_b = [
                    b
                    for b in g_bubbles
                    if abs(b["pt"][1] - y_mid) <= axis_align_tol_mm
                    and (x_lo - bubble_margin_mm) <= b["pt"][0] <= (x_hi + bubble_margin_mm)
                ]
                labels = {b["label"] for b in matched_b}
                if len(labels) == 1:
                    h_lines.append({**ln, "label": next(iter(labels)), "bubbles": [b["handle"] for b in matched_b]})

        intersections: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for vl in sorted(v_lines, key=lambda r: r["handle"]):
            px0, py0 = vl["start"][0], vl["start"][1]
            rx, ry = vl["end"][0] - px0, vl["end"][1] - py0
            for hl in sorted(h_lines, key=lambda r: r["handle"]):
                qx0, qy0 = hl["start"][0], hl["start"][1]
                tx, ty = hl["end"][0] - qx0, hl["end"][1] - qy0
                denom = rx * ty - ry * tx
                if abs(denom) < 1e-6:
                    continue
                vx, vy = qx0 - px0, qy0 - py0
                a1 = (vx * ty - vy * tx) / denom
                a2 = (vx * ry - vy * rx) / denom
                if not (-1e-6 <= a1 <= 1.0 + 1e-6 and -1e-6 <= a2 <= 1.0 + 1e-6):
                    continue
                pt = [round(px0 + a1 * rx, 4), round(py0 + a1 * ry, 4), 0.0]
                if not _point_in_window_2d(pt, plot_window_lo, plot_window_hi):
                    continue
                gid = f"{vl['label']}/{hl['label']}"
                if gid in seen_ids:
                    continue
                seen_ids.add(gid)
                intersections.append(
                    {
                        "id": gid,
                        "point_mm": pt,
                        "source": "in_window_grid_line_block_intersection",
                        "v_line_handle": vl["handle"],
                        "h_line_handle": hl["handle"],
                        "v_bubbles": sorted(vl["bubbles"]),
                        "h_bubbles": sorted(hl["bubbles"]),
                    }
                )
        if intersections:
            return intersections

    if g_texts:
        return [
            {"handle": t["handle"], "id": t["text"], "point_mm": t["pt"], "source": "in_window_grid_text"}
            for t in g_texts
        ]
    return legacy_grids


def scan_native_grids(
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    read_only: bool = False,
    tag: str = "scan-grids",
    stable: Callable[[], None] | None = None,
    plot_window_lo: list[float] | tuple[float, float] | None = None,
    plot_window_hi: list[float] | tuple[float, float] | None = None,
) -> list[dict[str, Any]]:
    """Scan in-window architectural grid lines (DOTE/AXIS) & _AXISO attribute blocks via fixed-decimal high-precision guarded LISP."""
    body_lines = (
        f"{LISP_HIGH_PRECISION_FMT} "
        '(setq s (ssget "_X" \'((0 . "LINE")(8 . "DOTE,*AXIS*,*GRID*,*轴*")(410 . "Model")))) '
        "(if s (progn (setq i 0) (repeat (sslength s) "
        "(setq e (ssname s i) i (1+ i) d (entget e) p (cdr (assoc 10 d)) q (cdr (assoc 11 d))) "
        "(if (>= (distance p q) 15000.0) "
        '(progn (princ "\\n" f) (_fv (list "GLINE" (cdr (assoc 5 d)) (cdr (assoc 8 d)) p q)))))))'
    )
    body_blocks = (
        f"{LISP_HIGH_PRECISION_FMT} "
        '(setq s (ssget "_X" \'((0 . "INSERT,TEXT,MTEXT")(8 . "ARCH-底图,*AXIS*,*GRID*,*轴*")(410 . "Model")))) '
        "(if s (progn (setq i 0) (repeat (sslength s) "
        '(setq e (ssname s i) i (1+ i) d (entget e) gx (cdr (assoc 0 d)) gy (cdr (assoc 10 d))) '
        '(if (= gx "INSERT") '
        '(if (= (cdr (assoc 66 d)) 1) '
        '(progn (setq k (entnext e)) '
        '(while (and k (/= (cdr (assoc 0 (setq at (entget k)))) "SEQEND")) '
        '(if (and (= (cdr (assoc 0 at)) "ATTRIB") (/= (cdr (assoc 1 at)) "")) '
        '(progn (princ "\\n" f) (_fv (list "GBLK" (cdr (assoc 5 d)) (cdr (assoc 8 d)) (cdr (assoc 2 d)) (cdr (assoc 1 at)) gy)))) '
        "(setq k (entnext k))))) "
        '(progn (princ "\\n" f) (_fv (list "GTXT" (cdr (assoc 5 d)) (cdr (assoc 8 d)) (cdr (assoc 1 d)) gy)))))))'
    )
    raw_lines = post_guarded_lisp(app, doc, work_path, f"{tag}-lines", body_lines, read_only=read_only, stable=stable, is_side_effect=False)
    assert_no_low_precision_floats(raw_lines, "scan_native_grids:lines")
    raw_blocks = post_guarded_lisp(app, doc, work_path, f"{tag}-blocks", body_blocks, read_only=read_only, stable=stable, is_side_effect=False)
    assert_no_low_precision_floats(raw_blocks, "scan_native_grids:blocks")
    return parse_grid_scan(
        raw_lines + "\n" + raw_blocks,
        plot_window_lo=plot_window_lo,
        plot_window_hi=plot_window_hi,
    )


def parse_inert_reset_scan(raw_text: str, exclude_handles: set[str] | None = None) -> str:
    """Parse inert non-TCH_* entity scan and select a verified live handle absent from exclude_handles."""
    excl = {handle(x) for x in (exclude_handles or set())}
    for line in raw_text.splitlines():
        line = line.strip()
        m = re.match(r'^\("INERT"\s+"([A-F0-9]+)"\s+"([^"]+)"\s+"([^"]*)"\)', line)
        if not m:
            continue
        h_raw, dxf_cls, _layer = m.groups()
        cls_u = dxf_cls.upper()
        if cls_u.startswith("TCH_") or cls_u == "ACAD_PROXY_ENTITY":
            continue
        h_norm = handle(h_raw)
        if h_norm not in excl:
            return h_norm
    raise ValueError("重开图纸中未找到可用的非 TCH_* 惰性复位实体句柄（严禁复用旧图失效句柄）")


def scan_inert_reset_handle(
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    read_only: bool = True,
    tag: str = "scan-inert-reset",
    stable: Callable[[], None] | None = None,
    exclude_handles: set[str] | None = None,
) -> str:
    """Dynamically locate a live non-TCH_* inert ModelSpace handle in the active reopened DWG for XTXZ selection reset."""
    body = (
        '(setq s (ssget "_X" \'((0 . "LINE,LWPOLYLINE,CIRCLE,ARC,TEXT,MTEXT")(410 . "Model")))) '
        "(if s (progn (setq i 0 n (min 24 (sslength s))) (repeat n "
        "(setq e (ssname s i) i (1+ i) d (entget e)) "
        '(print (list "INERT" (cdr (assoc 5 d)) (cdr (assoc 0 d)) (cdr (assoc 8 d))) f))))'
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=read_only, stable=stable, is_side_effect=False)
    return parse_inert_reset_scan(raw, exclude_handles=exclude_handles)


def parse_ordinary_text_scan(raw_text: str) -> dict[str, dict[str, Any]]:
    """Parse guarded ModelSpace ordinary TEXT/MTEXT scan into handle -> {dxf_class, layer, text, PT0[, PT1, h_align, v_align]}."""
    texts: dict[str, dict[str, Any]] = {}
    pat = re.compile(
        r'^\("TXT"\s+"([A-F0-9]+)"\s+"([^"]+)"\s+"([^"]*)"\s+"((?:\\.|[^"\\])*)"\s+\(([^)]+)\)'
        r'(?:\s+\(([^)]+)\)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?))?\)'
    )
    for line in raw_text.splitlines():
        line = line.strip()
        m = pat.match(line)
        if not m:
            continue
        h_raw, dxf_cls, layer, txt, pt_s, pt1_s, ha_s, va_s = m.groups()
        coords = [float(x) for x in pt_s.split()]
        if len(coords) == 2:
            coords.append(0.0)
        rec: dict[str, Any] = {
            "dxf_class": dxf_cls,
            "layer": layer,
            "text": txt.replace('\\"', '"').replace("\\\\", "\\"),
            "PT0": coords[:3],
        }
        if pt1_s is not None and ha_s is not None and va_s is not None:
            pt1_coords = [float(x) for x in pt1_s.split()]
            if len(pt1_coords) == 2:
                pt1_coords.append(0.0)
            rec["PT1"] = pt1_coords[:3]
            rec["h_align"] = int(round(float(ha_s)))
            rec["v_align"] = int(round(float(va_s)))
        texts[handle(h_raw)] = rec
    return texts


def scan_ordinary_texts(
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    read_only: bool = False,
    tag: str = "scan-texts",
    layer_pattern: str = "H01-*,H10-*,*风量*,*标注*,*表格*,*文字*",
    stable: Callable[[], None] | None = None,
) -> dict[str, dict[str, Any]]:
    """Scan ModelSpace ordinary TEXT/MTEXT entities via fixed-decimal high-precision guarded LISP."""
    require(not any(c in layer_pattern for c in '"\r\n\\()'), "非法图层过滤模式")
    body = (
        f"{LISP_HIGH_PRECISION_FMT} "
        f'(setq s (ssget "_X" \'((0 . "TEXT,MTEXT")(8 . "{layer_pattern}")(410 . "Model")))) '
        "(if s (progn (setq i 0) (repeat (sslength s) "
        "(setq e (ssname s i) i (1+ i) d (entget e)) "
        '(princ "\\n" f) (_fv (list "TXT" (cdr (assoc 5 d)) (cdr (assoc 0 d)) (cdr (assoc 8 d)) (cdr (assoc 1 d)) (cdr (assoc 10 d)) '
        "(if (assoc 11 d) (cdr (assoc 11 d)) (cdr (assoc 10 d))) (if (assoc 72 d) (cdr (assoc 72 d)) 0) (if (assoc 73 d) (cdr (assoc 73 d)) 0))))))"
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=read_only, stable=stable, is_side_effect=False)
    assert_no_low_precision_floats(raw, "scan_ordinary_texts")
    return parse_ordinary_text_scan(raw)


def run_rcov(
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    tag: str = "rcov",
    stable: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Run Tangent RCOV (更新关系) on all native TCH_* modelspace objects and assert completion."""
    body = (
        '(setq s (ssget "_X" \'((0 . "TCH_*")(410 . "Model")))) '
        '(if s (progn (command "RCOV" s "") (print (list "RCOV" (sslength s) (getvar "CMDNAMES")) f)) '
        '(print (list "RCOV" 0 (getvar "CMDNAMES")) f))'
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=False, stable=stable)
    m = re.search(r'\("RCOV"\s+(\d+)\s+"([^"]*)"\)', raw)
    require(m is not None, f"RCOV 未返回结构化完成回执: {raw[:120]}")
    count = int(m.group(1))
    cmdnames = m.group(2)
    require(count > 0, "RCOV 未选中任何天正原生对象 (TCH_*)")
    require(cmdnames == "", f"RCOV 执行后仍停留于未退出命令状态: {cmdnames}")
    return {"rcov_count": count, "cmdnames": cmdnames}


def _parse_xtxz_output(
    raw: str,
    reset_handle: str,
    discipline: str,
    *,
    expected_handles: list[str] | set[str] | None = None,
    required_handles: list[str] | set[str] | None = None,
    previous_handles: list[str] | set[str] | None = None,
    reject_unchanged_selection: bool = False,
    expected_viewctr: list[float] | tuple[float, float] | None = None,
    viewctr_tol_mm: float = 500.0,
    require_telemetry: bool = False,
) -> list[str]:
    rh = handle(reset_handle)
    text = raw.strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    require(bool(lines) and lines[-1].endswith("DONE"), f"天正 {discipline} 系统选集缺少 DONE 哨兵: {text[:140]}")

    zoom_seen = False
    seedhit_seen = False
    cmd_seen = False
    sel_lines: list[str] = []
    for ln in lines:
        m_zoom = re.fullmatch(r'\("ZOOM"\s+\(([^)]+)\)\s+(\d+)\s+(\d+)\)', ln)
        if m_zoom:
            zoom_seen = True
            vc = [float(x) for x in m_zoom.group(1).split()]
            tile = int(m_zoom.group(2))
            worlducs = int(m_zoom.group(3))
            require(tile == 1 and worlducs == 1, f"XTXZ ZOOM 后空间或坐标系异常 (TILEMODE={tile}, WORLDUCS={worlducs})")
            if expected_viewctr is not None and len(vc) >= 2:
                dist_vc = math.hypot(vc[0] - float(expected_viewctr[0]), vc[1] - float(expected_viewctr[1]))
                require(
                    dist_vc <= viewctr_tol_mm,
                    f"XTXZ ZOOM 后 VIEWCTR ({vc[:2]}) 偏离种子中心 ({expected_viewctr[:2]}) 达 {dist_vc:.2f} mm",
                )
            continue
        m_seed = re.fullmatch(r'\("SEEDHIT"((?:\s+\d+)+)\)', ln)
        if m_seed:
            seedhit_seen = True
            hits = [int(x) for x in m_seed.group(1).split()]
            require(all(h_cnt > 0 for h_cnt in hits), f"XTXZ 种子点探测未命中任何原生对象 (SEEDHIT={hits}，seed-miss)")
            continue
        m_cmd = re.fullmatch(r'\("XTXZCMD"\s+"([^"]*)"\s+(\d+)\)', ln)
        if m_cmd:
            cmd_seen = True
            c_names = m_cmd.group(1)
            c_active = int(m_cmd.group(2))
            require(c_names == "" and c_active == 0, f"XTXZ 执行后未回到空闲命令状态 (CMDNAMES={c_names!r}, CMDACTIVE={c_active})")
            continue
        sel_lines.append(ln)

    if require_telemetry:
        require(zoom_seen and seedhit_seen and cmd_seen, f"XTXZ 缺少完整 ZOOM/SEEDHIT/XTXZCMD 遥测回执 (zoom={zoom_seen}, seed={seedhit_seen}, cmd={cmd_seen})")

    sel_text = " ".join(sel_lines)
    grp = r'\((?:"[A-F0-9]{1,16}"\s*)+\)'
    m = re.fullmatch(rf"{rh}\s+({grp})(?:\s+DONE)?", sel_text)
    require(m is not None, f"天正 {discipline} 系统选集未确认复位或格式异常: {text[:140]}")
    raw_ids = re.findall(r'"([A-F0-9]{1,16})"', m.group(1))
    require(len(raw_ids) == len(set(raw_ids)), f"天正 {discipline} 系统选集包含重复句柄")
    ids = sorted(raw_ids)
    require(bool(ids), f"天正 {discipline} 系统选集为空")
    require(rh not in ids, f"天正 {discipline} 系统选集残留复位句柄 {rh}，选集未真正切换")
    if previous_handles is not None and reject_unchanged_selection:
        prev = sorted(handle(h) for h in previous_handles)
        require(ids != prev, f"天正 {discipline} 系统选集与上一次完全相同（疑似未切换的陈旧选集）")
    if expected_handles is not None:
        want = sorted(handle(h) for h in expected_handles)
        require(ids == want, f"天正 {discipline} 系统选集成员与预期不符: 实测 {len(ids)} 项 != 预期 {len(want)} 项")
    if required_handles is not None:
        missing = sorted({handle(h) for h in required_handles} - set(ids))
        require(not missing, f"天正 {discipline} 系统选集缺少必选成员: {missing}")
    return ids


def _pre_xtxz_doc_guard(
    app: Any,
    doc: Any,
    work_path: Path,
    read_only: bool,
    stable: Callable[[], None] | None,
    *,
    allow_readonly_prior_bit1: bool = False,
) -> None:
    if stable is not None:
        stable()
    act_full = str(wait_read(lambda: app.ActiveDocument.FullName, 6.0))
    doc_full = str(wait_read(lambda: doc.FullName, 6.0))
    require(
        Path(act_full).resolve(strict=False) == Path(doc_full).resolve(strict=False)
        and Path(doc_full).resolve(strict=False) == Path(work_path).resolve(strict=False),
        f"XTXZ 前活动文档失焦或不匹配: active={act_full!r}, doc={doc_full!r}, work={work_path}",
    )
    pre_db = int(wait_read(lambda: doc.GetVariable("DBMOD"), 6.0))
    decoded = decode_dbmod(pre_db)
    if read_only:
        if allow_readonly_prior_bit1:
            require(
                not (pre_db & (2 | 32)),
                f"只读 XTXZ 前文档存在禁止符号表/字段修改位 (DBMOD={pre_db})",
            )
        else:
            require(not decoded["has_persistent_mutation_bits"], f"只读 XTXZ 前文档存在禁止修改位 (DBMOD={pre_db})")
    else:
        require(pre_db == 0, f"XTXZ 前文档存在未保存 DBMOD={pre_db}，拒绝执行")
    cmd_names = str(wait_read(lambda: doc.GetVariable("CMDNAMES"), 6.0))
    cmd_active = int(wait_read(lambda: doc.GetVariable("CMDACTIVE"), 6.0))
    tile = int(wait_read(lambda: doc.GetVariable("TILEMODE"), 6.0))
    wucs = int(wait_read(lambda: doc.GetVariable("WORLDUCS"), 6.0))
    require(cmd_names == "" and cmd_active == 0, f"XTXZ 前宿主存在活动命令 ({cmd_names!r}, {cmd_active})")
    require(tile == 1 and wucs == 1, f"XTXZ 前文档非 WCS 模型空间 (TILEMODE={tile}, WORLDUCS={wucs})")


def _post_xtxz_doc_guard(
    doc: Any,
    expected_xy: tuple[float, float],
    viewctr_tol_mm: float,
) -> None:
    cmd_names = str(wait_read(lambda: doc.GetVariable("CMDNAMES"), 6.0))
    cmd_active = int(wait_read(lambda: doc.GetVariable("CMDACTIVE"), 6.0))
    require(cmd_names == "" and cmd_active == 0, f"XTXZ 执行后仍残留活动命令 (CMDNAMES={cmd_names!r}, CMDACTIVE={cmd_active})")
    tile = int(wait_read(lambda: doc.GetVariable("TILEMODE"), 6.0))
    wucs = int(wait_read(lambda: doc.GetVariable("WORLDUCS"), 6.0))
    require(tile == 1 and wucs == 1, f"XTXZ 后文档空间或坐标系异常 (TILEMODE={tile}, WORLDUCS={wucs})")
    try:
        vc = wait_read(lambda: doc.GetVariable("VIEWCTR"), 4.0)
    except KeyError:
        vc = None
    if isinstance(vc, (list, tuple)) and len(vc) >= 2:
        dist_vc = math.hypot(float(vc[0]) - expected_xy[0], float(vc[1]) - expected_xy[1])
        require(
            dist_vc <= viewctr_tol_mm,
            f"XTXZ 后 VIEWCTR ({vc[:2]}) 偏离 ZOOM 目标 ({expected_xy}) 达 {dist_vc:.2f} mm",
        )


def run_xtxz_air(
    app: Any,
    doc: Any,
    work_path: Path,
    seed_xyz: list[float] | tuple[float, float, float],
    reset_handle: str,
    *,
    read_only: bool = True,
    tag: str = "xtxz-air",
    stable: Callable[[], None] | None = None,
    expected_handles: list[str] | set[str] | None = None,
    required_handles: list[str] | set[str] | None = None,
    previous_handles: list[str] | set[str] | None = None,
    reject_unchanged_selection: bool = False,
    viewctr_tol_mm: float = 500.0,
    require_telemetry: bool = False,
) -> dict[str, Any]:
    """Run Tangent XTXZ air system selection after resetting prior selection and verify reset_handle, ZOOM/VIEWCTR, SEEDHIT, and CMDNAMES."""
    rh = handle(reset_handle)
    sx, sy, sz = (float(seed_xyz[0]), float(seed_xyz[1]), float(seed_xyz[2]))
    _pre_xtxz_doc_guard(app, doc, work_path, read_only, stable)
    body = (
        f'(sssetfirst nil nil) (command "_.SELECT" (handent "{rh}") "") (setq z (ssget "_P")) '
        f'(if (and z (= (sslength z) 1) (eq (ssname z 0) (handent "{rh}"))) (progn '
        f'(princ "{rh} " f) (command "_.ZOOM" "_C" \'({sx} {sy} 0.0) 8000.0) '
        '(setq b (getvar "VIEWCTR")) '
        f'(setq c (ssget "_C" \'({sx - 150.0} {sy - 150.0}) \'({sx + 150.0} {sy + 150.0}) \'((0 . "TCH_DBH*,TCH_PIPE*")(410 . "Model")))) '
        f'(command "XTXZ" "F" "_non" \'({sx} {sy} {sz})) '
        '(if (and (= (getvar "CMDNAMES") "XTXZ") (/= (logand 1 (getvar "CMDACTIVE")) 0)) (command)) '
        '(setq z (ssget "_P") a nil i 0) '
        "(if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) "
        '(prin1 a f) (princ "\\n" f) '
        '(prin1 (list "ZOOM" b (getvar "TILEMODE") (getvar "WORLDUCS")) f) (princ "\\n" f) '
        '(prin1 (list "SEEDHIT" (if c (sslength c) 0)) f) (princ "\\n" f) '
        '(prin1 (list "XTXZCMD" (getvar "CMDNAMES") (getvar "CMDACTIVE")) f) '
        "(sssetfirst nil nil)))"
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=read_only, stable=stable, is_side_effect=True)
    _post_xtxz_doc_guard(doc, (sx, sy), viewctr_tol_mm)
    prompt = str(wait_read(lambda: doc.GetVariable("LASTPROMPT"), 10.0)).strip()
    require("所选系统无连接错误。" in prompt, f"天正风系统选集返回异常提示: {prompt}")
    ids = _parse_xtxz_output(
        raw,
        rh,
        "air",
        expected_handles=expected_handles,
        required_handles=required_handles,
        previous_handles=previous_handles,
        reject_unchanged_selection=reject_unchanged_selection,
        expected_viewctr=(sx, sy),
        viewctr_tol_mm=viewctr_tol_mm,
        require_telemetry=require_telemetry,
    )
    return {"discipline": "air", "selected": ids, "count": len(ids), "prompt": prompt, "reset_handle": rh}


def run_xtxz_water(
    app: Any,
    doc: Any,
    work_path: Path,
    supply_xyz: list[float] | tuple[float, float, float],
    return_xyz: list[float] | tuple[float, float, float],
    reset_handle: str,
    *,
    read_only: bool = True,
    tag: str = "xtxz-water",
    stable: Callable[[], None] | None = None,
    expected_handles: list[str] | set[str] | None = None,
    required_handles: list[str] | set[str] | None = None,
    previous_handles: list[str] | set[str] | None = None,
    reject_unchanged_selection: bool = False,
    viewctr_tol_mm: float = 500.0,
    require_telemetry: bool = False,
    allow_readonly_prior_bit1: bool = False,
) -> dict[str, Any]:
    """Run Tangent XTXZ water system selection (supply + return) after resetting prior selection and verify reset_handle, ZOOM/VIEWCTR, SEEDHIT, and CMDNAMES."""
    rh = handle(reset_handle)
    x1, y1, z1 = (float(supply_xyz[0]), float(supply_xyz[1]), float(supply_xyz[2]))
    x2, y2, z2 = (float(return_xyz[0]), float(return_xyz[1]), float(return_xyz[2]))
    cx, cy = round((x1 + x2) / 2.0, 4), round((y1 + y2) / 2.0, 4)
    _pre_xtxz_doc_guard(app, doc, work_path, read_only, stable, allow_readonly_prior_bit1=allow_readonly_prior_bit1)
    body = (
        f'(sssetfirst nil nil) (command "_.SELECT" (handent "{rh}") "") (setq z (ssget "_P")) '
        f'(if (and z (= (sslength z) 1) (eq (ssname z 0) (handent "{rh}"))) (progn '
        f'(princ "{rh} " f) (command "_.ZOOM" "_C" \'({cx} {cy} 0.0) 8000.0) '
        '(setq b (getvar "VIEWCTR")) '
        f'(setq c (ssget "_C" \'({x1 - 150.0} {y1 - 150.0}) \'({x1 + 150.0} {y1 + 150.0}) \'((0 . "TCH_PIPE*,TCH_DBH*")(410 . "Model")))) '
        f'(setq q (ssget "_C" \'({x2 - 150.0} {y2 - 150.0}) \'({x2 + 150.0} {y2 + 150.0}) \'((0 . "TCH_PIPE*,TCH_DBH*")(410 . "Model")))) '
        f'(command "XTXZ" "S" "S" "_non" \'({x1} {y1} {z1}) "_non" \'({x2} {y2} {z2})) '
        '(if (and (= (getvar "CMDNAMES") "XTXZ") (/= (logand 1 (getvar "CMDACTIVE")) 0)) (command)) '
        '(setq z (ssget "_P") a nil i 0) '
        "(if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) "
        '(prin1 a f) (princ "\\n" f) '
        '(prin1 (list "ZOOM" b (getvar "TILEMODE") (getvar "WORLDUCS")) f) (princ "\\n" f) '
        '(prin1 (list "SEEDHIT" (if c (sslength c) 0) (if q (sslength q) 0)) f) (princ "\\n" f) '
        '(prin1 (list "XTXZCMD" (getvar "CMDNAMES") (getvar "CMDACTIVE")) f) '
        "(sssetfirst nil nil)))"
    )
    raw = post_guarded_lisp(app, doc, work_path, tag, body, read_only=read_only, stable=stable, is_side_effect=True)
    _post_xtxz_doc_guard(doc, (cx, cy), viewctr_tol_mm)
    prompt = str(wait_read(lambda: doc.GetVariable("LASTPROMPT"), 10.0)).strip()
    require("所选系统无连接错误。" in prompt, f"天正水系统选集返回异常提示: {prompt}")
    ids = _parse_xtxz_output(
        raw,
        rh,
        "water",
        expected_handles=expected_handles,
        required_handles=required_handles,
        previous_handles=previous_handles,
        reject_unchanged_selection=reject_unchanged_selection,
        expected_viewctr=(cx, cy),
        viewctr_tol_mm=viewctr_tol_mm,
        require_telemetry=require_telemetry,
    )
    return {"discipline": "water", "selected": ids, "count": len(ids), "prompt": prompt, "reset_handle": rh}


def plot_a1_pdf(
    app: Any,
    doc: Any,
    work_path: Path,
    out_pdf: Path,
    window_lo: list[float] | tuple[float, float],
    window_hi: list[float] | tuple[float, float],
    *,
    paper_name: str = "ISO full bleed A1 (841.00 x 594.00 毫米)",
    plot_style: str = "monochrome.ctb",
    tag: str = "plot-a1",
    stable: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Plot a single-page A1 landscape 1:150 PDF from an authorized zh-CN AutoCAD 2024 session."""
    require(not os.path.lexists(out_pdf), f"目标 PDF 已存在，禁止覆盖: {out_pdf.name}")
    require(not any(c in paper_name for c in '"\r\n\\') and not any(c in plot_style for c in '"\r\n\\'), "打印纸张或样式名非法")
    pdf_posix = out_pdf.as_posix()
    x1, y1 = float(window_lo[0]), float(window_lo[1])
    x2, y2 = float(window_hi[0]), float(window_hi[1])
    # Uses international _ prefixes & "" current Model layout matching verified zh-CN AutoCAD 2024 (tools/sheet.py:73)
    body = (
        '(command "_.-PLOT" "_Y" "" "DWG To PDF.pc3" '
        f'"{paper_name}" "_M" "_L" "_N" "_W" '
        f'\'({x1} {y1}) \'({x2} {y2}) "1=150" "_C" "_Y" "{plot_style}" "_Y" "_A" "{pdf_posix}" "_N" "_Y") '
        '(print (list "PLOTTED" (getvar "CMDNAMES")) f)'
    )
    ro_flag = bool(wait_read(lambda: doc.ReadOnly, 4.0))
    post_guarded_lisp(app, doc, work_path, tag, body, read_only=ro_flag, timeout_s=45.0, stable=stable)
    require(out_pdf.is_file() and out_pdf.stat().st_size > 0, f"A1 PDF 未成功输出: {out_pdf}")
    return {"pdf_path": str(out_pdf), "sha256": sha256_file(out_pdf), "paper_name": paper_name}


def order_com_property_queue(edits: list[dict[str, Any]], before_objects: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Dependency-order COM property writes: sections before geometry, flange leading face first, derived R28 last."""
    kind_rank = {"reducer": 0, "tee": 1, "elbow": 2, "flange": 3, "duct": 4, "fcu": 5, "terminal": 6, "text": 7}

    def priority(item: dict[str, Any]) -> tuple[int, str, int, str]:
        h = handle(item["handle"])
        field = item["field"]
        ref = before_objects.get(h, {})
        kind = ref.get("kind", "text")
        order = 0 if field.startswith("fields.") else 1
        if field == "fields.R28":
            order = 3
        if kind == "flange" and field.startswith("geometry."):
            geom = ref.get("geometry", {})
            p0 = geom.get("PT0")
            p2 = geom.get("PT2")
            if p0 and p2:
                axis = [p2[i] - p0[i] for i in range(3)]
                shift = [item["after"][i] - item["before"][i] for i in range(3)]
                along = sum(axis[i] * shift[i] for i in range(3))
                if abs(along) > 1e-6:
                    # Move the leading face first so a 0.2 mm flange axis can never invert temporarily!
                    order = 1 if (field == "geometry.PT2") == (along > 0) else 2
        return (kind_rank.get(kind, 9), h, order, field)

    return sorted(edits, key=priority)


def _normalize_com_val(val: Any) -> Any:
    if isinstance(val, (tuple, list)):
        return [round(float(x), 6) for x in val]
    if isinstance(val, float):
        require(math.isfinite(val), "非有限 COM 返回值")
        return round(val, 6)
    return val


def _com_values_equal(field: str, a: Any, b: Any) -> bool:
    if field.startswith("geometry."):
        return isinstance(a, list) and isinstance(b, list) and len(a) == len(b) == 3 and math.dist(a, b) <= 0.002
    if field == "fields.R28":
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(float(a) - float(b)) <= 0.002
    return a == b


def _wrap_com_value(field: str, value: Any, *, use_win32_variant: bool = True) -> Any:
    if field.startswith("geometry."):
        coords = tuple(float(x) for x in value)
        if use_win32_variant:
            import pythoncom
            from win32com.client import VARIANT

            return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, coords)
        return list(coords)
    if field == "text" or field == "fields.S5":
        return str(value)
    return float(value)


def apply_com_property_queue(
    doc: Any,
    edits: list[dict[str, Any]],
    before_objects: dict[str, dict[str, Any]],
    stable: Callable[[], None],
    idle: Callable[[], None],
    *,
    log: Callable[..., None] | None = None,
    use_win32_variant: bool = True,
) -> list[dict[str, Any]]:
    """Apply dependency-ordered COM property setters with immediate readback and zero blind retries."""
    ordered = order_com_property_queue(edits, before_objects)
    trace: list[dict[str, Any]] = []
    touched_handles: list[str] = []
    seen_touched: set[str] = set()
    for item in ordered:
        h = handle(item["handle"])
        field = item["field"]
        require(field in COM_PROPS, f"未授权的 COM 属性写入字段: {field}")
        prop = COM_PROPS[field]
        stable()
        obj = wait_read(lambda: doc.HandleToObject(h), 10.0)
        obj_handle = wait_read(lambda: str(obj.Handle).upper(), 10.0)
        require(obj_handle == h, f"COM 对象句柄不匹配: {h}")
        prior = wait_read(lambda: _normalize_com_val(getattr(obj, prop)), 10.0)
        if _com_values_equal(field, prior, item["after"]):
            rec = {"handle": h, "field": field, "action": "already_target", "value": prior}
            trace.append(rec)
            if log:
                log("already_target", handle=h, field=field)
            continue
        require(
            _com_values_equal(field, prior, item["before"]),
            f"写前实测值与基线不符 ({h}.{field}: {prior} != {item['before']})",
        )
        com_val = _wrap_com_value(field, item["after"], use_win32_variant=use_win32_variant)
        stable()
        if log:
            log("put", handle=h, field=field)
        setattr(obj, prop, com_val)
        if h not in seen_touched:
            seen_touched.add(h)
            touched_handles.append(h)
        # Never retry a setter after invoking it: wait idle, check guard, verify readback once.
        idle()
        stable()
        readback = wait_read(lambda: _normalize_com_val(getattr(obj, prop)), 10.0)
        require(
            _com_values_equal(field, readback, item["after"]),
            f"COM 写后即时回读不符，停止且不重试 ({h}.{field}: {readback} != {item['after']})",
        )
        rec = {"handle": h, "field": field, "action": "put", "before": prior, "after": readback}
        trace.append(rec)
        if log:
            log("read_after_put", handle=h, field=field, value=readback)

    for h in touched_handles:
        idle()
        stable()
        obj = wait_read(lambda: doc.HandleToObject(h), 10.0)
        upd = getattr(obj, "Update", None)
        if callable(upd):
            upd_deadline = time.monotonic() + 10.0
            while True:
                try:
                    upd()
                    break
                except Exception as exc:
                    if not is_transient_readonly_com_error(exc, host_obj=obj) or time.monotonic() >= upd_deadline:
                        raise
                    time.sleep(0.15)
                    idle()
                    stable()
                    obj = wait_read(lambda: doc.HandleToObject(h), 10.0)
                    upd = getattr(obj, "Update", None)
                    if not callable(upd):
                        break
            idle()
            stable()
            if log:
                log("update", handle=h)
    return trace
