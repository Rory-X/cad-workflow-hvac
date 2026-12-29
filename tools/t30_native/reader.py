# ruff: noqa: E402
"""Isolated read-only CLI & FastMCP stdio companion for t30_native (pinned, fail-closed, no CAD writes)."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
from typing import Any

HERE = Path(__file__).resolve()
BASE = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[2]))
PYTHON = Path(os.environ.get("CAD_WORKFLOW_PYTHON", str(BASE / "venv/Scripts/python.exe")))
RELEASE = BASE / "validation/releases/flow-1_18-20261214/installed.json"
RELEASE_PIN = "04f2d12ca5f345b5aad041973bbeef8b73091e72b49e5bd678f247eddb9c9e4e"

PINS: dict[str, str] = {
    "__init__.py": "65975c3997640ee7869e06a4b19a2200519ef727d80e3a6409a7ecf77572d764",
    "cua_guard.py": "71219070354342e83c440584c73dc24b4c5af395910aeae429bac0a142aa46c6",
    "executor.py": "94f5a67b6b50b7cbcbf31565554912b95cf134db3c9cca610f36330bb43dd5af",
    "generator.py": "b0896ce35d8887c0bba63a06bd133663e6dc16499f5e1bd040a58a36ce1fd115",
    "guard.py": "a31f691f2776f530fad37c5306007fc0849d29e47af6db3dd33af715e7684e7d",
    "intent_registry.py": "cbc09751fbe9c5e60ea14f6acd4a2fafa1199b795cd1a5a6a8a3795b45c620a3",
    "ledger.py": "2da04e43bed08f54762d84529c943230b8dc83e9495934fa1281221fd1e2d8ec",
    "live_bridge.py": "ffbf20e5da7861f8ac659f6f2958a68acc11024f77bf01d77a30c2943067f419",
    "live_reader.py": "6aea330d52a9d173acbb8aa98c7d00942a3717a1873988c0ad47a86523b1d06a",
    "log_replay.py": "059b2d2765688dc9cbefd0bc0e3241a427521d2a2e10fbe9f258dd928292166f",
    "model.py": "6d791edfef5f7539154f8f931729ef2e0a4e9baac7968756943eecdc409fcb7c",
    "modifier.py": "6220f7c2b86295d28c3578b4dbd2e59c932db2e857ae7e1f43e13fe71bf0aed5",
    "reconnect.py": "5469f76077428278aa78315be03dca5d49671c9ddcb504e20fad50eb97164ef7",
    "split_sheets.py": "7fd1600b660275e3a5e384d8abe1f7a693729b157d3de4c505295d32715f8e8a",
}


RUNTIME_PINS = {
    "cad_runtime.py": "b57858020bd9486cc18f0f4bb63ca5e059c9ceaeae5fe307ebcccf63ced05d94",
    "cad_interfaces.py": "f865d517576719ef4bd2dc4625076bb940caab79d73c8a15f9ac0893bc9fecee",
    "cad_probe.py": "9b76208da8b0e546383bddfadbb554a027c0951801b260e3dea41bd31b389f1a",
    "workspace_auth.py": "a3c4c6aab9474b8616cc06afe44f7b12c78328541e31ee3f590b5c95fe811377",
    "t30_checkpoint/declarations.ps1": "6cc928d8147a1ed9ad681bb3b772ab8f434ccb319011145b2b2d61ac48a2f0f9",
    "native_acceptance.py": "2c7b630ac8325218bea6c71c6d0b0a808be14e51905719c9a90b0896913f39cd",
    "dwg_delivery.py": "7239376b7b7fb7532f9dbdbd58ea8427b618c258e35587a87a4d5a6845e9218f",
    "dwg_inventory.ps1": "c896feae8cd6db13e93bc4849be948bace93609fd0b846509e3c7672a1c6149f",
    "t30_labels/links.py": "cff9f5c6e2fafc5e26d903e9ab1615445b3fb7910c13cd815fe23b2f522b8c8d",
}


def _no_dup_pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(items)
    if len(items) != len(out):
        raise ValueError("JSON 存在重复键")
    return out


def _check_pinned_file(path: Path, expected_sha: str) -> None:
    if not (
        path.is_file()
        and path.resolve() == path
        and path.stat().st_nlink == 1
        and not any(a.lstat().st_file_attributes & 1024 for a in (path, *path.parents))
        and hashlib.sha256(path.read_bytes()).hexdigest() == expected_sha
    ):
        raise ValueError("组件文件完整性校验失败：" + path.name)


def require_runtime() -> None:
    if (
        not sys.flags.isolated
        or not sys.dont_write_bytecode
        or sys.flags.optimize
        or not sys.flags.utf8_mode
        or Path(sys.executable) != PYTHON
    ):
        raise ValueError("必须使用 CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8")
    _check_pinned_file(RELEASE, RELEASE_PIN)
    siblings = {p.name for p in HERE.parent.iterdir()}
    expected_names = set(PINS) | {"reader.py"}
    if siblings != expected_names:
        raise ValueError(f"组件目录文件集合异常（含未登记文件或 __pycache__）: {sorted(siblings ^ expected_names)}")
    for fname, digest in RUNTIME_PINS.items():
        _check_pinned_file(BASE / "tools" / fname, digest)
    for fname, digest in PINS.items():
        _check_pinned_file(HERE.parent / fname, digest)


# Enforce -I -B -X utf8 and file pins BEFORE importing any t30_native submodules so rejected calls never write __pycache__.
if __name__ == "__main__":
    try:
        require_runtime()
    except Exception as exc:
        print(
            json.dumps(
                {
                    "failed": True,
                    "can_write": False,
                    "reason": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        sys.exit(2)

if str(BASE / "tools") not in sys.path:
    sys.path.insert(0, str(BASE / "tools"))

from t30_native import VERSION
from t30_native.cua_guard import build_cua_precheck_contract
from t30_native.generator import compile_network
from t30_native.ledger import diagnose_job
from t30_native.live_bridge import probe_live_t30, read_t30_ini_presets
from t30_native.live_reader import (
    inspect_active_document_state,
    read_active_handles,
    scan_active_hvac_summary,
)
from t30_native.model import ALLOWED_READ_ROOTS, check_safe_path, load_sim_dwg, require
from t30_native.modifier import classify_modification_audit, reaudit_h13
from t30_native.reconnect import plan_fcu_reconnect, plan_gap_repair, plan_splice_merge
from t30_native.split_sheets import audit_split_sheets


def _require_allowed_file(raw_path: str) -> Path:
    return check_safe_path(Path(raw_path), is_dir=False, allowed_roots=ALLOWED_READ_ROOTS)


def _require_allowed_dir(raw_path: str) -> Path:
    return check_safe_path(Path(raw_path), is_dir=True, allowed_roots=ALLOWED_READ_ROOTS)


def t30_native_capabilities() -> dict[str, Any]:
    """返回 t30_native 只读能力清单、三模架构范围（模拟/Mock/实机）与真机执行前置门槛。"""
    return {
        "version": VERSION,
        "can_write": False,
        "execution_modes": ["simulated_host", "mock_com_test", "real_live_t30_com"],
        "live_cad_execution_blocked": True,
        "block_reason": (
            "real CAD write execution requires explicit Phase 1 staging approval, independent external license "
            "confirmation (caption check detects negative signals only), fresh zero-doc THvac30V1 PID (not locked PID -1), "
            "and separate Phase 2 execution confirmation against the frozen staged job_dir"
        ),
        "capabilities": ["G03", "G04", "G05", "G06", "G08"],
        "read_only_tools": [fn.__name__ for fn in READ_TOOLS],
    }


def t30_native_probe_live_t30(
    allow_com_attach: bool = False,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """只读探测选定 AutoCAD + 天正暖通 宿主、六态许可兼容性与五维状态（默认不附着活动 COM 进程；需显式传 allow_com_attach=True）。"""
    if allow_com_attach is not True:
        return {
            "attached": False,
            "connected": False,
            "can_write": False,
            "license_category": "unknown_unverified",
            "license_status": "unknown_unverified",
            "license_verified": False,
            "negative_signal_detected": False,
            "ready_for_zero_doc_write": False,
            "com_attach_gated": True,
            "presets": read_t30_ini_presets(),
            "reason": "离线伴随服务默认不附着活动 COM 进程；如需只读探测运行中的 AutoCAD，请显式传 allow_com_attach=True。",
        }
    return {
        "attached": True,
        "com_attach_gated": False,
        **probe_live_t30(
            user_license_confirmed=user_license_confirmed,
            license_basis=license_basis,
            license_declaration=license_declaration,
        ),
    }


def t30_native_active_doc_status(
    allow_com_attach: bool = False,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """只读检查活动 CAD 文档状态、打开模式、单位/图层汇总与五维许可状态（默认不附着 COM，且全过程 DBMOD 零变化）。"""
    if allow_com_attach is not True:
        return {
            "attached": False,
            "connected": False,
            "can_write": False,
            "com_attach_gated": True,
            "reason": "离线伴随服务默认不附着活动 COM 进程；如需只读读取当前打开图纸状态，请显式传 allow_com_attach=True。",
        }
    return {
        "attached": True,
        "com_attach_gated": False,
        **inspect_active_document_state(
            user_license_confirmed=user_license_confirmed,
            license_basis=license_basis,
            license_declaration=license_declaration,
        ),
    }


def t30_native_read_active_handles(
    handles: list[str],
    allow_com_attach: bool = False,
) -> dict[str, Any]:
    """按句柄批量只读读取活动图纸中的天正风/水/文字真实 COM 属性与几何（单次最多 64 个，默认不附着 COM）。"""
    if allow_com_attach is not True:
        return {
            "attached": False,
            "connected": False,
            "can_write": False,
            "com_attach_gated": True,
            "requested_count": len(handles) if isinstance(handles, list) else 0,
            "reason": "离线伴随服务默认不附着活动 COM 进程；如需只读读取活动图纸句柄，请显式传 allow_com_attach=True。",
        }
    return {
        "attached": True,
        "com_attach_gated": False,
        **read_active_handles(handles),
    }


def t30_native_scan_active_hvac(
    allow_com_attach: bool = False,
    max_entities: int = 100_000,
) -> dict[str, Any]:
    """只读 O(N) 遍历活动图纸 ModelSpace 天正风/水原生对象计数、端口闭环与风口垂直挂接汇总（默认不附着 COM，零写入）。"""
    if allow_com_attach is not True:
        return {
            "attached": False,
            "connected": False,
            "can_write": False,
            "com_attach_gated": True,
            "max_entities": max_entities,
            "reason": "离线伴随服务默认不附着活动 COM 进程；如需全量只读普查活动图纸，请显式传 allow_com_attach=True。",
        }
    return {
        "attached": True,
        "com_attach_gated": False,
        **scan_active_hvac_summary(max_entities=max_entities),
    }


def t30_native_cua_precheck(
    window_id: int,
    target_elevation_m: float = 3.0,
    check_sblg: bool = False,
) -> dict[str, Any]:
    """只读生成 Coordinator 专用 CUA 桌面协同预检契约（background 优先 + end_session 清理 + INI 面板核对）。"""
    return {
        "can_write": False,
        **build_cua_precheck_contract(
            window_id,
            target_elevation_m=target_elevation_m,
            check_sblg=check_sblg,
        ),
    }


def t30_native_compile_plan(spec: dict[str, Any]) -> dict[str, Any]:
    """只读编译结构化暖通 JSON 为天正原生对象网络预案（不写盘、不连 CAD）。"""
    compiled = compile_network(spec)
    return {
        "can_write": False,
        "compiled_sha256": compiled["compiled_sha256"],
        "metadata": compiled["metadata"],
        "object_count": len(compiled["objects"]),
        "objects": compiled["objects"],
    }


def t30_native_reaudit_h13() -> dict[str, Any]:
    """只读重查 H13 四份归档成果（3 份自动 + 1 份界面恢复；h13-04 4 项风量与 3 条未改普通文字）。"""
    return {"can_write": False, **reaudit_h13()}


def t30_native_audit_delta(
    expected_changes: list[dict[str, Any]],
    before_fields: dict[str, dict[str, Any]],
    after_fields: dict[str, dict[str, Any]],
    expected_version: str = "AC1032",
    actual_version: str = "AC1032",
    plain_texts_after: dict[str, str] | None = None,
    expected_texts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """只读比对改图前后字段差异，识别同总量不同分配、漏改、多改、错版与旧标注。"""
    res = classify_modification_audit(
        expected_changes,
        before_fields,
        after_fields,
        expected_version=expected_version,
        actual_version=actual_version,
        plain_texts_after=plain_texts_after,
        expected_texts=expected_texts,
    )
    return {"can_write": False, **res}


def t30_native_plan_reconnect(
    dwg_path: str,
    fcu_handle: str,
    dx_mm: float,
    dy_mm: float,
    fixed_handles: list[str] | None = None,
    obstacles: list[dict[str, Any]] | None = None,
    min_straight_mm: float = 100.0,
    clearance_mm: float = 50.0,
) -> dict[str, Any]:
    """只读推演盘管沿轴或非同轴避障三端重接（送风 + 冷冻供水 + 冷冻回水），仅允许白名单路径且不写盘。"""
    payload, _ = load_sim_dwg(_require_allowed_file(dwg_path), allowed_roots=ALLOWED_READ_ROOTS)
    plan = plan_fcu_reconnect(
        payload,
        fcu_handle,
        dx_mm,
        dy_mm,
        fixed_handles=fixed_handles,
        obstacles=obstacles,
        min_straight_mm=min_straight_mm,
        clearance_mm=clearance_mm,
    )
    return {"can_write": False, **{k: v for k, v in plan.items() if k != "projected_objects"}}


def t30_native_plan_splice(dwg_path: str, reducer_handle: str) -> dict[str, Any]:
    """只读推演同轴等截面直风管合并与冗余变径/法兰删并，仅允许白名单路径且不写盘。"""
    payload, _ = load_sim_dwg(_require_allowed_file(dwg_path), allowed_roots=ALLOWED_READ_ROOTS)
    plan = plan_splice_merge(payload, reducer_handle)
    return {"can_write": False, **{k: v for k, v in plan.items() if k != "projected_objects"}}


def t30_native_plan_gap_repair(
    dwg_path: str,
    duct_handle: str,
    target_handle: str,
    max_gap_mm: float = 50.0,
) -> dict[str, Any]:
    """只读推演明确刚性断口修复（拒绝非唯一端点、不等高、不等径或臆造 ID），仅允许白名单路径且不写盘。"""
    payload, _ = load_sim_dwg(_require_allowed_file(dwg_path), allowed_roots=ALLOWED_READ_ROOTS)
    plan = plan_gap_repair(payload, duct_handle, target_handle, max_gap_mm=max_gap_mm)
    return {"can_write": False, **{k: v for k, v in plan.items() if k != "projected_objects"}}


def t30_native_audit_split_sheets(
    air_dwg: str,
    water_dwg: str,
    air_pdf: str | None = None,
    water_pdf: str | None = None,
) -> dict[str, Any]:
    """只读跨图核验示例项目五层独立风/水 DWG 及 A1 1:150 单页 PDF（含过期图纸检测，仅允许白名单路径）。"""
    safe_air = _require_allowed_file(air_dwg)
    safe_water = _require_allowed_file(water_dwg)
    safe_air_pdf = _require_allowed_file(air_pdf) if air_pdf else None
    safe_water_pdf = _require_allowed_file(water_pdf) if water_pdf else None
    res = audit_split_sheets(
        safe_air,
        safe_water,
        air_pdf=safe_air_pdf,
        water_pdf=safe_water_pdf,
    )
    return {"can_write": False, **res}


def t30_native_diagnose_job(job_dir: str) -> dict[str, Any]:
    """只读诊断受控执行任务目录状态与基准恢复可用性（已消费任务严禁重试，仅允许白名单目录）。"""
    p = _require_allowed_dir(job_dir)
    return {"can_write": False, **diagnose_job(p)}


READ_TOOLS = (
    t30_native_capabilities,
    t30_native_probe_live_t30,
    t30_native_active_doc_status,
    t30_native_read_active_handles,
    t30_native_scan_active_hvac,
    t30_native_cua_precheck,
    t30_native_compile_plan,
    t30_native_reaudit_h13,
    t30_native_audit_delta,
    t30_native_plan_reconnect,
    t30_native_plan_splice,
    t30_native_plan_gap_repair,
    t30_native_audit_split_sheets,
    t30_native_diagnose_job,
)


def main() -> Any:
    require_runtime()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")

    funcs = {fn.__name__: fn for fn in READ_TOOLS}
    if sys.argv[1:] == ["--list"]:
        return {
            "version": VERSION,
            "can_write": False,
            "tools": {k: (fn.__doc__ or "").strip() for k, fn in funcs.items()},
        }
    if sys.argv[1:] == ["--stdio"]:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations

        app = FastMCP(
            "t30_native_readonly",
            instructions="只读原生天正网络预案、只读宿主探测、CUA 预检契约、H13 重查、三端重接与分图跨图核验，不写入 CAD。",
            log_level="WARNING",
        )
        ann = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
        for fn in READ_TOOLS:
            app.add_tool(fn, annotations=ann)
        app.run(transport="stdio")
        return None
    if len(sys.argv) != 2 or sys.argv[1] not in funcs:
        raise ValueError("只允许 --list、--stdio 或列表内的只读工具名")
    raw = sys.stdin.buffer.read(1048577)
    if not raw or len(raw) > 1048576:
        raise ValueError("参数为空或超出 1 MiB")

    def _reject(token: str) -> None:
        raise ValueError(f"非法数值: {token}")

    args = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_dup_pairs, parse_constant=_reject)
    if type(args) is not dict:
        raise ValueError("参数必须为 JSON 对象")
    from pydantic import validate_call

    fn = funcs[sys.argv[1]]
    inspect.signature(fn).bind(**args)
    return validate_call(fn)(**args)


if __name__ == "__main__":
    try:
        out = main()
        if out is not None:
            print(json.dumps(out, ensure_ascii=False, allow_nan=False, indent=2))
    except Exception as exc:
        print(
            json.dumps(
                {
                    "failed": True,
                    "can_write": False,
                    "reason": f"{type(exc).__name__}: {exc}",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        sys.exit(2)
