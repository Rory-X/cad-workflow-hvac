"""Three-mode strict 2-phase explicit authorization gate executor (`real_live_t30_com`, `mock_com_test`, `simulated_host`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from . import live_bridge
from .guard import (
    CHALLENGE_TTL_S,
    CONFIRM_EXECUTE,
    ExecutionGate,
    reject_retired_token,
)
from .ledger import execute_controlled_transaction, execute_live_t30_transaction
from .model import (
    LOCKED_LIVE_PID,
    SimHost,
    require,
)


def prepare_execution(
    job_dir: Path,
    source_path: Path,
    plan_payload: dict[str, Any],
    confirmation: str | None = None,
    *,
    project_binding: str | None = None,
    user_prepare_confirm: bool = False,
    registry_path: Path | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
    sheet_role: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze immutable baseline + plan/review digests without touching CAD. Refuses without explicit boolean prepare consent."""
    if type(user_prepare_confirm) is not bool or user_prepare_confirm is not True:
        raise PermissionError("拒绝未获明确布尔准备批准 (user_prepare_confirm is True) 的第 1 阶段准备请求")
    return ExecutionGate.stage_plan(
        job_dir,
        source_path,
        plan_payload,
        confirmation=confirmation,
        project_binding=project_binding,
        user_prepare_confirm=user_prepare_confirm,
        registry_path=registry_path,
        batch_key=batch_key,
        sheet_role=sheet_role,
    )


def authorize_zero_doc_session(
    job_dir: Path,
    review_sha256: str,
    user_authorized_pid: int | None,
    host_obj: SimHost | None = None,
    *,
    expected_plan_sha256: str | None = None,
    live_app: Any = None,
    provider: Any = None,
    user_explicit_confirm: bool = False,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    allow_cleared_pid: bool = False,
    challenge_ttl_s: float = CHALLENGE_TTL_S,
) -> dict[str, Any]:
    """Phase 2a: Bind an existing reviewed staged job_dir + fresh zero-doc host session (requires external license confirmation for live/mock COM)."""
    if type(user_license_confirmed) is not bool:
        raise PermissionError("user_license_confirmed 必须为严格布尔值")
    if user_authorized_pid is None or type(user_authorized_pid) is not int or user_authorized_pid <= 0:
        raise PermissionError("缺少有效的用户授权零文档宿主 PID")
    if user_authorized_pid == LOCKED_LIVE_PID and not allow_cleared_pid:
        raise PermissionError(f"安全禁止接触活动只读 AutoCAD 进程 PID {LOCKED_LIVE_PID}")
    reject_retired_token(job_dir.name)

    if host_obj is not None:
        if type(user_explicit_confirm) is not bool or user_explicit_confirm is not True:
            raise PermissionError("模拟宿主会话仍需明确执行批准")
        ch = ExecutionGate.issue_challenge(
            job_dir,
            review_sha256,
            user_authorized_pid,
            host_obj,
            provider=host_obj.snapshot_provider(),
            expected_plan_sha256=expected_plan_sha256,
            allow_live_pid=allow_cleared_pid,
            challenge_ttl_s=challenge_ttl_s,
        )
        return {**ch, "execution_mode": "simulated_host"}

    project_grant = None
    if type(user_explicit_confirm) is not bool or user_explicit_confirm is not True:
        try:
            project_grant = ExecutionGate.project_authorization(
                job_dir, review_sha256, expected_plan_sha256=expected_plan_sha256
            )
        except Exception as exc:
            raise PermissionError("缺少有效项目授权，拒绝原生会话请求") from exc
        if project_grant is None:
            raise PermissionError("拒绝未获用户明确项目授权的会话请求")

    # Real or Mock AutoCAD 2024 + THvac30V1 COM session check (fail-closed on negative caption & unverified license!)
    app, info = live_bridge.connect_live_t30(
        app_override=live_app,
        provider=provider,
        require_licensed=True,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
    )
    if not info.get("license_verified", False) or info.get("negative_signal_detected", True):
        raise PermissionError(
            f"AutoCAD 许可门控阻塞 ({info.get('license_status')}: {info.get('license_reason')})"
        )
    require(info["pid"] == user_authorized_pid, f"实时宿主 PID={info['pid']} 与用户授权 PID={user_authorized_pid} 不符")
    require(info["documents"] == 0, f"需要零文档会话，当前打开文档数={info['documents']}（绝不接管或关闭已有图纸）")
    require(info["is_quiescent"] and info["window_enabled"], "宿主非空闲或存在阻塞对话框")
    ch = ExecutionGate.issue_challenge(
        job_dir,
        review_sha256,
        user_authorized_pid,
        app,
        provider=provider,
        expected_plan_sha256=expected_plan_sha256,
        allow_live_pid=allow_cleared_pid,
        challenge_ttl_s=challenge_ttl_s,
    )
    mode = "mock_com_test" if live_app is not None else "real_live_t30_com"
    return {**ch, "execution_mode": mode, "host_info": info}


def execute_authorized(
    job_dir: Path,
    request_id: str,
    review_sha256: str,
    user_authorized_pid: int | None,
    fresh_challenge: dict[str, Any] | None,
    challenge_sha256: str | None,
    confirmation: str,
    apply_fn: Callable[..., list[dict[str, Any]]],
    *,
    expected_plan_sha256: str | None = None,
    host_obj: SimHost | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Callable[..., dict[str, Any]] | None = None,
    select_fn: Callable[..., dict[str, Any]] | None = None,
    expected_selection: dict[str, Any] | None = None,
    expected_changes: list[dict[str, Any]] | None = None,
    allowed_changed_handles: set[str] | list[str] | None = None,
    allowed_removed_handles: set[str] | list[str] | None = None,
    verify_reopen_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    reopen_path_fn: Callable[[Any, Path, int, int], Path] | None = None,
    check_untargeted_unchanged: bool = True,
    allow_new_entities: bool = False,
    user_explicit_confirm: bool = False,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    allow_cleared_pid: bool = False,
    budget_ms: float = 120_000.0,
    discipline_check: str = "air",
    registry_path: Path | None = None,
    superseding_authorization: dict[str, Any] | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
    sheet_role: str | None = None,
) -> dict[str, Any]:
    """Phase 2b: Strict gated single-shot execution separating `simulated_host`, `mock_com_test`, and `real_live_t30_com`."""
    reject_retired_token(job_dir.name)
    reject_retired_token(request_id)
    reject_retired_token(confirmation)
    if user_authorized_pid is None or type(user_authorized_pid) is not int or user_authorized_pid <= 0:
        raise PermissionError("缺少用户明确授权的零文档宿主 PID，拒绝执行")
    if user_authorized_pid == LOCKED_LIVE_PID and not allow_cleared_pid:
        raise PermissionError(f"安全禁止接触活动只读 AutoCAD 进程 PID {LOCKED_LIVE_PID}")
    if confirmation != CONFIRM_EXECUTE:
        raise PermissionError("第 2 阶段执行确认口令缺失或无效，拒绝执行")
    if not isinstance(fresh_challenge, dict) or not isinstance(challenge_sha256, str):
        raise PermissionError("缺少第 2 阶段新鲜会话挑战凭据，拒绝执行")

    if host_obj is not None:
        return execute_controlled_transaction(
            job_dir,
            request_id,
            review_sha256,
            user_authorized_pid,
            fresh_challenge,
            challenge_sha256,
            confirmation,
            host_obj,
            apply_fn,
            expected_plan_sha256=expected_plan_sha256,
            budget_ms=budget_ms,
            discipline_check=discipline_check,
            registry_path=registry_path,
            superseding_authorization=superseding_authorization,
            batch_key=batch_key,
            sheet_role=sheet_role,
        )

    project_grant = None
    if type(user_explicit_confirm) is not bool or user_explicit_confirm is not True:
        try:
            project_grant = ExecutionGate.project_authorization(
                job_dir, review_sha256, expected_plan_sha256=expected_plan_sha256
            )
        except Exception as exc:
            raise PermissionError("缺少有效项目授权，拒绝原生执行") from exc
        if project_grant is None:
            raise PermissionError("真机/Mock T30 COM 执行必须先获得项目授权或明确执行批准")

    # Real or Mock AutoCAD 2024 + T30 COM execution path: strictly gated!
    if type(user_license_confirmed) is not bool:
        raise PermissionError("user_license_confirmed 必须为严格布尔值")
    return execute_live_t30_transaction(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        apply_fn,
        expected_plan_sha256=expected_plan_sha256,
        read_fn=read_fn,
        select_fn=select_fn,
        expected_selection=expected_selection,
        expected_changes=expected_changes,
        allowed_changed_handles=allowed_changed_handles,
        allowed_removed_handles=allowed_removed_handles,
        verify_reopen_fn=verify_reopen_fn,
        reopen_path_fn=reopen_path_fn,
        check_untargeted_unchanged=check_untargeted_unchanged,
        allow_new_entities=allow_new_entities,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        app_override=live_app,
        provider=provider,
        budget_ms=budget_ms,
        allow_live_pid=allow_cleared_pid,
        registry_path=registry_path,
        superseding_authorization=superseding_authorization,
        batch_key=batch_key,
        sheet_role=sheet_role,
    )
