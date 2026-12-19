"""Cross-Root Persistent Request & Semantic Intent Registry with exclusive file locking and append-only audit log."""

from __future__ import annotations

import contextlib
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any, Iterator

from .model import BASE, fingerprint, read_json, require, valid_hash

INTENT_STATES = (
    "read_only_review",
    "in_progress",
    "consumed_with_side_effects",
    "unknown_interrupted",
    "consumed_terminal",
)

BLOCKING_INTENT_STATES = frozenset(
    {
        "in_progress",
        "consumed_with_side_effects",
        "unknown_interrupted",
        "consumed_terminal",
    }
)

DEFAULT_LIVE_REGISTRY_PATH = BASE / "cache/t30_native_intent_registry.json"

_STRIPPED_INTENT_KEYS = frozenset(
    {
        "job_dir",
        "job_id",
        "request_id",
        "code_version",
        "git_head",
        "manifest_version",
        "timestamp",
        "timestamps",
        "created_at",
        "updated_at",
        "issued_at_s",
        "expires_at_s",
        "consumed_ns",
        "captured_ns",
        "time_ns",
        "comment",
        "comments",
        "note",
        "notes",
        "ordering",
        "plan_sha256",
        "review_sha256",
        "challenge_sha256",
        "nonce",
        "source_path",
        "base_copy",
        "reset_handle",
        "dynamic_post_wblock_reset",
        "superseding_authorization",
        "source_sha256",
    }
)

_SET_LIST_KEYS = frozenset(
    {
        "authorized_scopes",
        "remove_handles",
        "retain_handles",
        "protected_handles",
        "required_protected_handles",
        "handles",
        "air_handles",
        "water_handles",
        "expected_overlap",
        "forbidden_handles",
        "move_handles",
        "erase_handles",
        "expected_moving",
        "fixed_handles",
        "parametric_geometry_handles",
        "relinked_neighbor_handles",
        "extended_water_header_handles",
    }
)

_ENTITY_LIST_KEYS = frozenset(
    {
        "expected_entities",
        "expected_reopen_entities",
        "add_entities",
        "expected_fcu_specs",
        "expected_grid_anchors",
        "edits",
        "text_edits",
    }
)


def _canonicalize_value(val: Any, key_name: str | None = None) -> Any:
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k in sorted(val):
            if k in _STRIPPED_INTENT_KEYS:
                continue
            out[k] = _canonicalize_value(val[k], key_name=k)
        return out
    if isinstance(val, (list, tuple)):
        items = [_canonicalize_value(x) for x in val]
        if key_name in _SET_LIST_KEYS:
            norm_items = [x.upper() if isinstance(x, str) else x for x in items]
            return sorted(norm_items, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        if key_name in _ENTITY_LIST_KEYS:
            return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        return items
    return val


def compute_semantic_intent_sha256(plan_payload: dict[str, Any], source_sha256: str) -> str:
    """Compute canonical semantic intent SHA-256 depending ONLY on (source_sha256, op, canonical_semantic_effect).

    Strips job_dir, job_id, request_id, code_version, git_head, manifest_version, timestamps, comments, and ordering.
    """
    require(isinstance(plan_payload, dict), "plan_payload 必须为字典")
    src_sha = valid_hash(source_sha256)
    op = str(plan_payload.get("op") or "generic")
    canonical_effect = _canonicalize_value({k: v for k, v in plan_payload.items() if k != "op"})
    return fingerprint(
        {
            "source_sha256": src_sha,
            "op": op,
            "canonical_semantic_effect": canonical_effect,
        }
    )


def compute_batch_key(source_sha256: str, batch_kind: str = "g08_split_pair") -> str:
    valid_hash(source_sha256)
    require(isinstance(batch_kind, str) and bool(batch_kind.strip()), "batch_kind 不能为空")
    return f"{source_sha256}:{batch_kind.strip()}"


def normalize_batch_key(batch_key: str | tuple[str, str] | list[str] | None) -> str | None:
    if batch_key is None:
        return None
    if isinstance(batch_key, (tuple, list)):
        require(len(batch_key) == 2, "batch_key 元组必须为 (source_sha256, batch_kind)")
        return compute_batch_key(str(batch_key[0]), str(batch_key[1]))
    require(isinstance(batch_key, str) and bool(batch_key.strip()), "batch_key 必须为非空字符串或二元组")
    return batch_key.strip()


def resolve_registry_path(
    job_dir: Path,
    *,
    registry_path: Path | None = None,
    is_live_real: bool = False,
) -> Path:
    """Resolve registry JSON path.

    - Explicit registry_path always wins.
    - Real live execution (or jobs under CAD_WORKFLOW_ROOT/runs) defaults to DEFAULT_LIVE_REGISTRY_PATH.
    - SimHost / mock_com_test defaults to job_dir.parent / ".t30_intent_registry.json".
    """
    if registry_path is not None:
        return Path(registry_path)
    if is_live_real:
        return DEFAULT_LIVE_REGISTRY_PATH
    try:
        resolved = Path(job_dir).resolve()
        if resolved.is_relative_to((BASE / "runs").resolve()):
            return DEFAULT_LIVE_REGISTRY_PATH
    except OSError:
        pass
    return Path(job_dir).parent / ".t30_intent_registry.json"


def _audit_path_for(registry_path: Path) -> Path:
    if registry_path.suffix == ".json":
        return registry_path.with_suffix(".audit.jsonl")
    return Path(str(registry_path) + ".audit.jsonl")


def _lock_path_for(registry_path: Path) -> Path:
    return Path(str(registry_path) + ".lock")


@contextlib.contextmanager
def _exclusive_file_lock(registry_path: Path, timeout_s: float = 10.0) -> Iterator[None]:
    """Acquire cross-process exclusive file lock (msvcrt.locking on Windows, fcntl.flock fallback on POSIX)."""
    require(timeout_s > 0, "锁超时时间必须大于 0")
    lock_path = _lock_path_for(registry_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    deadline = time.monotonic() + float(timeout_s)
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\x00")
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待意图注册表独占锁超时 ({timeout_s}s): {lock_path.name}") from exc
                    time.sleep(0.02)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"等待意图注册表独占锁超时 ({timeout_s}s): {lock_path.name}") from exc
                    time.sleep(0.02)
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def _empty_store() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "intents": {},
        "requests": {},
        "batches": {},
    }


def _load_store_locked(registry_path: Path) -> dict[str, Any]:
    if not registry_path.exists():
        return _empty_store()
    data = read_json(registry_path)
    require(isinstance(data, dict), f"意图注册表格式非法: {registry_path}")
    data.setdefault("schema_version", 1)
    data.setdefault("intents", {})
    data.setdefault("requests", {})
    data.setdefault("batches", {})
    return data


def _save_store_locked(registry_path: Path, data: dict[str, Any]) -> None:
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = registry_path.with_name(f".{registry_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    with tmp_path.open("xb") as fp:
        fp.write(raw)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(tmp_path, registry_path)


def _append_audit_locked(registry_path: Path, event: str, payload: dict[str, Any]) -> None:
    audit_path = _audit_path_for(registry_path)
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    row = {"time_ns": time.time_ns(), "event": event, **payload}
    with audit_path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        fp.flush()
        os.fsync(fp.fileno())


def _validate_superseding_authorization(
    auth: Any,
    *,
    blocked_intent_sha256: str,
    current_intent_sha256: str,
    store: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(auth, dict):
        raise PermissionError("重复或中断语义意图缺少人工签批 superseding_authorization（严禁自动重试）")
    if auth.get("user_explicit_confirm") is not True:
        raise PermissionError("superseding_authorization 缺少严格布尔 user_explicit_confirm=True")
    reason = auth.get("reason")
    if not isinstance(reason, str) or len(reason.strip()) < 8:
        raise PermissionError("superseding_authorization 缺少有效人工说明 reason（至少 8 个字符）")
    sup_sha = auth.get("supersedes_intent_sha256")
    try:
        sup_sha = valid_hash(sup_sha)
    except Exception as exc:
        raise PermissionError(f"superseding_authorization 缺少合法 supersedes_intent_sha256: {exc}") from exc
    if sup_sha != blocked_intent_sha256:
        raise PermissionError(
            f"supersedes_intent_sha256 ({sup_sha}) 与被阻断的意图摘要 ({blocked_intent_sha256}) 不一致"
        )
    if sup_sha not in store["intents"]:
        raise PermissionError(f"supersedes_intent_sha256 ({sup_sha}) 不存在于意图注册表中")
    prior = store["intents"][sup_sha]
    if prior.get("state") == "in_progress":
        raise PermissionError("禁止覆盖或接管仍在 in_progress 执行中的语义意图")
    if sup_sha == current_intent_sha256 and prior.get("state") == "consumed_terminal":
        raise PermissionError("禁止用相同语义意图摘要重复覆盖已终态完成的 consumed_terminal 记录")
    return {
        "supersedes_intent_sha256": sup_sha,
        "reason": reason.strip(),
        "user_explicit_confirm": True,
        "signed_by": str(auth.get("signed_by") or auth.get("authorized_by") or "human"),
        "authorized_ns": time.time_ns(),
    }


def _infer_batch_and_role(
    plan_payload: dict[str, Any],
    source_sha256: str,
    batch_key: str | tuple[str, str] | list[str] | None,
    sheet_role: str | None,
) -> tuple[str | None, str | None]:
    op = str(plan_payload.get("op") or "")
    eff_role = sheet_role
    if eff_role is None:
        if op == "live_split_sheet_air":
            eff_role = "air"
        elif op == "live_split_sheet_water":
            eff_role = "water"
    eff_batch = normalize_batch_key(batch_key)
    if eff_batch is None and eff_role in ("air", "water") and op in ("live_split_sheet_air", "live_split_sheet_water"):
        eff_batch = compute_batch_key(source_sha256, "g08_split_pair")
    return eff_batch, eff_role


class IntentRegistry:
    """Cross-root persistent request_id and semantic_intent_sha256 state-machine registry."""

    def __init__(self, registry_path: Path, *, lock_timeout_s: float = 10.0) -> None:
        self.registry_path = Path(registry_path)
        self.audit_path = _audit_path_for(self.registry_path)
        self.lock_timeout_s = float(lock_timeout_s)

    def read_snapshot(self) -> dict[str, Any]:
        with _exclusive_file_lock(self.registry_path, timeout_s=self.lock_timeout_s):
            return deepcopy(_load_store_locked(self.registry_path))

    def register_read_only_review(
        self,
        *,
        job_dir: Path,
        plan_payload: dict[str, Any],
        source_sha256: str,
        plan_sha256: str,
        batch_key: str | tuple[str, str] | list[str] | None = None,
        sheet_role: str | None = None,
    ) -> dict[str, Any]:
        """Record a Phase 1 staged review without modifying or deleting prior terminal/interrupted records."""
        intent_sha = compute_semantic_intent_sha256(plan_payload, source_sha256)
        eff_batch, eff_role = _infer_batch_and_role(plan_payload, source_sha256, batch_key, sheet_role)
        resolved_dir = str(Path(job_dir).resolve())

        with _exclusive_file_lock(self.registry_path, timeout_s=self.lock_timeout_s):
            store = _load_store_locked(self.registry_path)
            existing = store["intents"].get(intent_sha)
            if existing is None:
                store["intents"][intent_sha] = {
                    "semantic_intent_sha256": intent_sha,
                    "source_sha256": source_sha256,
                    "op": str(plan_payload.get("op") or "generic"),
                    "state": "read_only_review",
                    "job_dirs": [resolved_dir],
                    "latest_job_dir": resolved_dir,
                    "latest_plan_sha256": plan_sha256,
                    "batch_key": eff_batch,
                    "sheet_role": eff_role,
                    "verified": False,
                    "side_effects_started": False,
                    "history": [
                        {
                            "state": "read_only_review",
                            "job_dir": resolved_dir,
                            "plan_sha256": plan_sha256,
                            "time_ns": time.time_ns(),
                        }
                    ],
                }
            else:
                # Preserve existing blocking/review record; only append staged job_dir reference
                if resolved_dir not in existing.get("job_dirs", []):
                    existing.setdefault("job_dirs", []).append(resolved_dir)
                existing.setdefault("history", []).append(
                    {
                        "event": "staged_read_only_review",
                        "state_preserved": existing["state"],
                        "job_dir": resolved_dir,
                        "plan_sha256": plan_sha256,
                        "time_ns": time.time_ns(),
                    }
                )
            _save_store_locked(self.registry_path, store)
            _append_audit_locked(
                self.registry_path,
                "read_only_review",
                {
                    "semantic_intent_sha256": intent_sha,
                    "state": store["intents"][intent_sha]["state"],
                    "job_dir": resolved_dir,
                    "plan_sha256": plan_sha256,
                    "batch_key": eff_batch,
                    "sheet_role": eff_role,
                },
            )
            return deepcopy(store["intents"][intent_sha])

    def begin_execution(
        self,
        *,
        job_dir: Path,
        request_id: str,
        plan_payload: dict[str, Any],
        source_sha256: str,
        plan_sha256: str,
        code_version: str = "",
        batch_key: str | tuple[str, str] | list[str] | None = None,
        sheet_role: str | None = None,
        superseding_authorization: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically verify request_id & semantic_intent_sha256 uniqueness + compound batch rules, then mark in_progress."""
        require(isinstance(request_id, str) and bool(request_id.strip()), "request_id 不能为空")
        intent_sha = compute_semantic_intent_sha256(plan_payload, source_sha256)
        eff_batch, eff_role = _infer_batch_and_role(plan_payload, source_sha256, batch_key, sheet_role)
        resolved_dir = str(Path(job_dir).resolve())

        with _exclusive_file_lock(self.registry_path, timeout_s=self.lock_timeout_s):
            store = _load_store_locked(self.registry_path)

            # 1. Reject duplicate request_id across ANY dir
            if request_id in store["requests"]:
                prev_req = store["requests"][request_id]
                _append_audit_locked(
                    self.registry_path,
                    "duplicate_request_id_rejected",
                    {
                        "request_id": request_id,
                        "semantic_intent_sha256": intent_sha,
                        "job_dir": resolved_dir,
                        "existing_job_dir": prev_req.get("job_dir"),
                    },
                )
                raise ValueError(
                    f"全局请求 ID 重复（跨目录拒绝重放）: request_id={request_id!r}, "
                    f"existing_job_dir={prev_req.get('job_dir')!r}"
                )

            # 2. Compound batch checks (e.g. air verified vs water failed)
            sup_meta: dict[str, Any] | None = None
            if eff_batch is not None and eff_role is not None:
                batch_rec = store["batches"].get(eff_batch)
                if isinstance(batch_rec, dict):
                    sheet_rec = (batch_rec.get("sheets") or {}).get(eff_role)
                    if isinstance(sheet_rec, dict):
                        s_state = sheet_rec.get("state")
                        if eff_role == "air" and s_state == "consumed_terminal" and sheet_rec.get("verified") is True:
                            _append_audit_locked(
                                self.registry_path,
                                "batch_air_hard_blocked",
                                {
                                    "batch_key": eff_batch,
                                    "sheet_role": eff_role,
                                    "request_id": request_id,
                                    "semantic_intent_sha256": intent_sha,
                                    "job_dir": resolved_dir,
                                },
                            )
                            raise PermissionError(
                                f"air_already_verified_do_not_rerun: batch={eff_batch}, "
                                f"verified_intent={sheet_rec.get('semantic_intent_sha256')}"
                            )
                        if s_state in BLOCKING_INTENT_STATES:
                            prior_sha = str(sheet_rec.get("semantic_intent_sha256") or intent_sha)
                            if superseding_authorization is None:
                                prefix = (
                                    f"{eff_role}_failed_stop_and_inspect: "
                                    if s_state in ("unknown_interrupted", "consumed_with_side_effects")
                                    else f"{eff_role}_already_{s_state}: "
                                )
                                _append_audit_locked(
                                    self.registry_path,
                                    "batch_sheet_blocked",
                                    {
                                        "batch_key": eff_batch,
                                        "sheet_role": eff_role,
                                        "prior_state": s_state,
                                        "request_id": request_id,
                                        "semantic_intent_sha256": intent_sha,
                                        "job_dir": resolved_dir,
                                    },
                                )
                                raise PermissionError(
                                    f"{prefix}batch={eff_batch}, state={s_state}, prior_intent={prior_sha}"
                                )
                            sup_meta = _validate_superseding_authorization(
                                superseding_authorization,
                                blocked_intent_sha256=prior_sha,
                                current_intent_sha256=intent_sha,
                                store=store,
                            )

            # 3. Reject duplicate semantic_intent_sha256 in {in_progress, consumed_with_side_effects, unknown_interrupted, consumed_terminal}
            existing_intent = store["intents"].get(intent_sha)
            if existing_intent is not None and existing_intent.get("state") in BLOCKING_INTENT_STATES:
                if sup_meta is None:
                    if superseding_authorization is None:
                        _append_audit_locked(
                            self.registry_path,
                            "duplicate_semantic_intent_rejected",
                            {
                                "semantic_intent_sha256": intent_sha,
                                "existing_state": existing_intent.get("state"),
                                "request_id": request_id,
                                "job_dir": resolved_dir,
                                "existing_job_dir": existing_intent.get("latest_job_dir"),
                            },
                        )
                        raise PermissionError(
                            f"语义意图摘要重复（跨目录/跨请求拒绝自动重放）: semantic_intent_sha256={intent_sha}, "
                            f"state={existing_intent.get('state')}, existing_job_dir={existing_intent.get('latest_job_dir')!r}"
                        )
                    sup_meta = _validate_superseding_authorization(
                        superseding_authorization,
                        blocked_intent_sha256=intent_sha,
                        current_intent_sha256=intent_sha,
                        store=store,
                    )

            now_ns = time.time_ns()
            req_record = {
                "request_id": request_id,
                "semantic_intent_sha256": intent_sha,
                "source_sha256": source_sha256,
                "plan_sha256": plan_sha256,
                "job_dir": resolved_dir,
                "job_id": Path(job_dir).name,
                "code_version": code_version,
                "batch_key": eff_batch,
                "sheet_role": eff_role,
                "state": "in_progress",
                "started_ns": now_ns,
                "superseding_authorization": sup_meta,
            }
            store["requests"][request_id] = req_record

            if existing_intent is None:
                intent_rec = {
                    "semantic_intent_sha256": intent_sha,
                    "source_sha256": source_sha256,
                    "op": str(plan_payload.get("op") or "generic"),
                    "state": "in_progress",
                    "job_dirs": [resolved_dir],
                    "latest_job_dir": resolved_dir,
                    "latest_request_id": request_id,
                    "latest_plan_sha256": plan_sha256,
                    "batch_key": eff_batch,
                    "sheet_role": eff_role,
                    "verified": False,
                    "side_effects_started": False,
                    "history": [],
                }
                store["intents"][intent_sha] = intent_rec
            else:
                intent_rec = existing_intent
                if resolved_dir not in intent_rec.get("job_dirs", []):
                    intent_rec.setdefault("job_dirs", []).append(resolved_dir)
                intent_rec["state"] = "in_progress"
                intent_rec["latest_job_dir"] = resolved_dir
                intent_rec["latest_request_id"] = request_id
                intent_rec["latest_plan_sha256"] = plan_sha256

            intent_rec.setdefault("history", []).append(
                {
                    "state": "in_progress",
                    "request_id": request_id,
                    "job_dir": resolved_dir,
                    "plan_sha256": plan_sha256,
                    "code_version": code_version,
                    "superseding_authorization": sup_meta,
                    "time_ns": now_ns,
                }
            )

            if eff_batch is not None and eff_role is not None:
                batch_rec = store["batches"].setdefault(
                    eff_batch,
                    {
                        "batch_key": eff_batch,
                        "source_sha256": source_sha256,
                        "sheets": {},
                    },
                )
                batch_rec["sheets"][eff_role] = {
                    "sheet_role": eff_role,
                    "semantic_intent_sha256": intent_sha,
                    "request_id": request_id,
                    "job_dir": resolved_dir,
                    "state": "in_progress",
                    "verified": False,
                    "updated_ns": now_ns,
                }

            _save_store_locked(self.registry_path, store)
            _append_audit_locked(
                self.registry_path,
                "begin_execution",
                {
                    "request_id": request_id,
                    "semantic_intent_sha256": intent_sha,
                    "state": "in_progress",
                    "job_dir": resolved_dir,
                    "batch_key": eff_batch,
                    "sheet_role": eff_role,
                    "superseded": sup_meta is not None,
                },
            )
            return deepcopy(req_record)

    def transition_state(
        self,
        *,
        request_id: str,
        semantic_intent_sha256: str,
        new_state: str,
        verified: bool | None = None,
        side_effects_started: bool | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Transition a registered request and semantic intent cleanly under exclusive lock."""
        require(new_state in INTENT_STATES, f"非法意图状态: {new_state!r}")
        valid_hash(semantic_intent_sha256)

        with _exclusive_file_lock(self.registry_path, timeout_s=self.lock_timeout_s):
            store = _load_store_locked(self.registry_path)
            req_rec = store["requests"].get(request_id)
            require(isinstance(req_rec, dict), f"未知 request_id: {request_id!r}")
            intent_rec = store["intents"].get(semantic_intent_sha256)
            require(isinstance(intent_rec, dict), f"未知 semantic_intent_sha256: {semantic_intent_sha256}")

            now_ns = time.time_ns()
            req_rec["state"] = new_state
            req_rec["updated_ns"] = now_ns
            if detail:
                req_rec["detail"] = deepcopy(detail)

            intent_rec["state"] = new_state
            if verified is not None:
                intent_rec["verified"] = bool(verified)
            if side_effects_started is not None:
                intent_rec["side_effects_started"] = bool(side_effects_started)
            intent_rec.setdefault("history", []).append(
                {
                    "state": new_state,
                    "request_id": request_id,
                    "verified": intent_rec.get("verified", False),
                    "side_effects_started": intent_rec.get("side_effects_started", False),
                    "detail": deepcopy(detail) if detail else None,
                    "time_ns": now_ns,
                }
            )

            eff_batch = req_rec.get("batch_key")
            eff_role = req_rec.get("sheet_role")
            if eff_batch and eff_role and eff_batch in store["batches"]:
                sheet_rec = store["batches"][eff_batch]["sheets"].get(eff_role)
                if isinstance(sheet_rec, dict) and sheet_rec.get("request_id") == request_id:
                    sheet_rec["state"] = new_state
                    sheet_rec["updated_ns"] = now_ns
                    if verified is not None:
                        sheet_rec["verified"] = bool(verified)
                    if detail:
                        sheet_rec["detail"] = deepcopy(detail)

            _save_store_locked(self.registry_path, store)
            _append_audit_locked(
                self.registry_path,
                f"state_{new_state}",
                {
                    "request_id": request_id,
                    "semantic_intent_sha256": semantic_intent_sha256,
                    "state": new_state,
                    "verified": intent_rec.get("verified", False),
                    "side_effects_started": intent_rec.get("side_effects_started", False),
                    "batch_key": eff_batch,
                    "sheet_role": eff_role,
                    "detail": deepcopy(detail) if detail else None,
                },
            )
            return deepcopy(intent_rec)

    def inspect_batch(self, source_sha256: str, batch_kind: str = "g08_split_pair") -> dict[str, Any]:
        """Inspect compound batch state (e.g., air verified vs water failed)."""
        bkey = compute_batch_key(source_sha256, batch_kind)
        with _exclusive_file_lock(self.registry_path, timeout_s=self.lock_timeout_s):
            store = _load_store_locked(self.registry_path)
            batch_rec = store["batches"].get(bkey)
            if not isinstance(batch_rec, dict):
                return {"batch_key": bkey, "exists": False, "sheets": {}, "classifications": {}}
            sheets = deepcopy(batch_rec.get("sheets") or {})
            classifications: dict[str, str] = {}
            for role, srec in sheets.items():
                st = srec.get("state")
                if role == "air" and st == "consumed_terminal" and srec.get("verified") is True:
                    classifications[role] = "air_already_verified_do_not_rerun"
                elif st in ("unknown_interrupted", "consumed_with_side_effects"):
                    classifications[role] = f"{role}_failed_stop_and_inspect"
                elif st == "consumed_terminal":
                    classifications[role] = f"{role}_already_verified_do_not_rerun"
                else:
                    classifications[role] = str(st or "unknown")
            return {
                "batch_key": bkey,
                "exists": True,
                "source_sha256": source_sha256,
                "sheets": sheets,
                "classifications": classifications,
            }
