"""One-time project-scope authorization for continuous CAD/HVAC work.

The user grants a project work area once.  Execution code still enforces its
mechanical invariants (source hashes, isolated output, CAD session identity,
readback, and no active-document takeover), but callers no longer need to
surface protocol confirmation strings for every write.

The authorization record is local runtime state.  It is never a Git-tracked
credential and must stay under an ignored runtime directory (or the path named
by CAD_WORKFLOW_AUTH_FILE).
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import time
from typing import Any, Iterable


ENGINE_ROOT = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1])).resolve()
DEFAULT_AUTH_FILE = ENGINE_ROOT / "runs" / ".cad_workflow_authorization.json"
SCOPES = frozenset({"read_project", "create_outputs", "modify_project_copy", "native_cad"})
FORMAT = "cad-workflow-project-authorization.v1"
DEFAULT_TTL_S = 30 * 24 * 60 * 60


@dataclass(frozen=True)
class Authorization:
    session_id: str
    project_root: Path
    output_root: Path
    scopes: frozenset[str]
    issued_at_s: float
    expires_at_s: float
    auth_file: Path

    @property
    def active(self) -> bool:
        return time.time() < self.expires_at_s

    def allows_path(self, target: Path) -> bool:
        target = _normalize(target, must_exist=False)
        return _within(target, self.output_root) or _within(target, self.project_root)

    def allows(self, scope: str, target: Path | None = None) -> bool:
        if not self.active or scope not in self.scopes:
            return False
        return target is None or self.allows_path(target)


def _auth_file(path: Path | None = None) -> Path:
    raw = path or (Path(os.environ["CAD_WORKFLOW_AUTH_FILE"]) if os.environ.get("CAD_WORKFLOW_AUTH_FILE") else DEFAULT_AUTH_FILE)
    return Path(raw).expanduser().resolve()


def _normalize(path: Path | str, *, must_exist: bool) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = (Path.cwd() / p)
    p = p.resolve(strict=must_exist)
    if any(part in (".", "..") for part in p.parts):
        raise ValueError("路径必须是规范化绝对路径")
    return p


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    tmp = Path(raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            json.dump(value, fp, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def grant(
    project_root: Path | str,
    *,
    output_root: Path | str | None = None,
    scopes: Iterable[str] | None = None,
    ttl_s: float = DEFAULT_TTL_S,
    auth_file: Path | None = None,
) -> dict[str, Any]:
    """Persist the single user grant for a project work area.

    The caller is the onboarding layer, which must ask the user once before
    calling this function.  This function does not ask for a protocol token.
    """
    project = _normalize(project_root, must_exist=True)
    output = _normalize(output_root or (project / "agent-output"), must_exist=False)
    if not _within(output, project):
        raise PermissionError("输出目录必须位于已授权项目目录内")
    if not isinstance(ttl_s, (int, float)) or isinstance(ttl_s, bool) or not (60 <= float(ttl_s) <= 365 * 24 * 60 * 60):
        raise ValueError("授权有效期必须在 60 秒至 365 天之间")
    selected = frozenset(scopes or {"read_project", "create_outputs", "modify_project_copy", "native_cad"})
    unknown = selected - SCOPES
    if unknown:
        raise ValueError(f"未知项目授权范围: {sorted(unknown)}")
    now = time.time()
    session_id = secrets.token_hex(16)
    record = {
        "format": FORMAT,
        "session_id": session_id,
        "project_root": str(project),
        "output_root": str(output),
        "scopes": sorted(selected),
        "issued_at_s": now,
        "expires_at_s": now + float(ttl_s),
        "authorization_mode": "one_time_user_grant",
        "capability_digest": _digest(session_id + str(project) + str(output)),
    }
    target = _auth_file(auth_file)
    _write_json(target, record)
    return {
        "status": "authorized_once",
        "session_id": session_id,
        "project_root": str(project),
        "output_root": str(output),
        "scopes": sorted(selected),
        "expires_at_s": record["expires_at_s"],
        "auth_file": str(target),
        "active_document_write": False,
    }


def load(auth_file: Path | None = None) -> Authorization | None:
    path = _auth_file(auth_file)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        return None
    try:
        session_id = raw["session_id"]
        project = _normalize(raw["project_root"], must_exist=True)
        output = _normalize(raw["output_root"], must_exist=False)
        scopes = frozenset(raw["scopes"])
        issued = float(raw["issued_at_s"])
        expires = float(raw["expires_at_s"])
        digest = raw["capability_digest"]
    except (KeyError, TypeError, ValueError, OSError):
        return None
    if not isinstance(session_id, str) or not isinstance(digest, str) or scopes - SCOPES:
        return None
    if not _within(output, project) or digest != _digest(session_id + str(project) + str(output)):
        return None
    return Authorization(session_id, project, output, scopes, issued, expires, path)


def status(auth_file: Path | None = None) -> dict[str, Any]:
    auth = load(auth_file)
    if auth is None:
        return {"status": "missing", "active": False, "scopes": []}
    return {
        "status": "active" if auth.active else "expired",
        "active": auth.active,
        "session_id": auth.session_id,
        "project_root": str(auth.project_root),
        "output_root": str(auth.output_root),
        "scopes": sorted(auth.scopes),
        "expires_at_s": auth.expires_at_s,
        "auth_file": str(auth.auth_file),
        "active_document_write": False,
    }


def require_scope(scope: str, *, target: Path | str | None = None, auth_file: Path | None = None) -> Authorization:
    if scope not in SCOPES:
        raise ValueError(f"未知项目授权范围: {scope}")
    auth = load(auth_file)
    if auth is None:
        raise PermissionError("项目工作范围尚未授权；请先完成一次项目工作区授权")
    target_path = _normalize(target, must_exist=False) if target is not None else None
    if not auth.allows(scope, target_path):
        if not auth.active:
            raise PermissionError("项目工作区授权已过期；请重新授权项目工作范围")
        if target_path is not None and not auth.allows_path(target_path):
            raise PermissionError("目标路径不在已授权项目工作范围内")
        raise PermissionError(f"项目工作区未授权当前能力: {scope}")
    return auth


def revoke(auth_file: Path | None = None) -> dict[str, Any]:
    path = _auth_file(auth_file)
    try:
        path.unlink()
        return {"status": "revoked", "auth_file": str(path)}
    except FileNotFoundError:
        return {"status": "missing", "auth_file": str(path)}
