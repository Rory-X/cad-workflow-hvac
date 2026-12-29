"""G03 Controlled execution guard: dual-snapshot host identity (fail-closed), zero-doc lock, 2-phase gate, baseline recovery."""

from __future__ import annotations

import cad_runtime
import ctypes as c
from ctypes import wintypes as w
import hmac
import json
from math import isfinite
import os
from pathlib import Path
import re
import secrets
import shutil
import time
import traceback
from typing import Any

from .intent_registry import (
    IntentRegistry,
    compute_semantic_intent_sha256,
    resolve_registry_path,
)
from .model import (
    ACAD_IMAGE,
    LOCKED_LIVE_PID,
    RETIRED_TOKENS,
    THVAC_PROFILE,
    fingerprint,
    once_json,
    read_json,
    require,
    sha256_file,
    valid_hash,
)

CONFIRM_PREPARE = "NATIVE_STAGE_VERIFIED_COPY"
CONFIRM_EXECUTE = "NATIVE_AUTHORIZE_WRITE_COPY"
CHALLENGE_TTL_S = 90


def check_regular_file(path: Path, limit: int = 100 * 1024**2) -> Path:
    """Enforce regular file with zero symlinks, junctions, reparse points, or hardlinks."""
    require(path.is_absolute() and ".." not in path.parts, f"必须为无相对跳转的绝对路径: {path}")
    for part in (path, *path.parents):
        attrs = getattr(part.lstat(), "st_file_attributes", 0)
        require(not (attrs & 1024), f"拒绝重解析点/符号链接/联接点路径: {part}")
    resolved = path.resolve(strict=True)
    require(resolved == path, f"规范路径不一致: {path}")
    st = path.stat()
    require(path.is_file() and st.st_nlink == 1, f"拒绝非常规文件或硬链接: {path}")
    require(0 <= st.st_size <= limit, f"文件大小超限: {path}")
    return path


def is_transient_readonly_com_error(exc: BaseException, host_obj: Any = None) -> bool:
    """True ONLY for transient read-only COM errors (RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER, or win32com dynamic proxy AttributeError)."""
    ename = type(exc).__name__
    if ename == "com_error":
        hr = getattr(exc, "hresult", None)
        if hr is None:
            args = getattr(exc, "args", ())
            if args and isinstance(args[0], int):
                hr = args[0]
        return hr in (-2147418111, -2147417846)
    if ename == "AttributeError":
        is_win32_com = host_obj is not None and "win32com" in getattr(type(host_obj), "__module__", "")
        tb_from_win32_dynamic = False
        tb = exc.__traceback__
        if tb is not None:
            for frame, _ in traceback.walk_tb(tb):
                fn = frame.f_code.co_filename.replace("\\", "/").lower()
                if fn.endswith("win32com/client/dynamic.py"):
                    tb_from_win32_dynamic = True
                    break
        return is_win32_com or tb_from_win32_dynamic or ("<unknown>." in str(exc))
    return False


def _com_read(host_obj: Any, fn: Any, err_msg: str, timeout_s: float = 6.0) -> Any:
    """Retry ONLY transient read-only COM errors; raise ValueError immediately on plain objects."""
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return fn()
        except Exception as exc:
            if is_transient_readonly_com_error(exc, host_obj=host_obj):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)
                continue
            if type(exc).__name__ == "AttributeError":
                raise ValueError(err_msg) from exc
            raise


def _host_doc_count(host_obj: Any) -> int:
    if hasattr(host_obj, "documents"):
        return len(host_obj.documents)
    if "win32com" in getattr(type(host_obj), "__module__", "") or hasattr(host_obj, "Documents"):
        return int(_com_read(host_obj, lambda: host_obj.Documents.Count, "无法识别宿主文档集合接口"))
    raise ValueError("无法识别宿主文档集合接口")


def _host_is_quiescent(host_obj: Any) -> bool:
    if hasattr(host_obj, "is_quiescent"):
        return bool(host_obj.is_quiescent)
    if "win32com" in getattr(type(host_obj), "__module__", "") or hasattr(host_obj, "GetAcadState"):
        return bool(_com_read(host_obj, lambda: host_obj.GetAcadState().IsQuiescent, "无法识别宿主空闲状态接口"))
    raise ValueError("无法识别宿主空闲状态接口")


def _host_profile(host_obj: Any) -> str:
    if hasattr(host_obj, "profile"):
        return str(host_obj.profile)
    if "win32com" in getattr(type(host_obj), "__module__", "") or hasattr(host_obj, "Preferences"):
        return str(
            _com_read(host_obj, lambda: host_obj.Preferences.Profiles.ActiveProfile, "无法识别宿主配置名称接口")
        )
    raise ValueError("无法识别宿主配置名称接口")


class _ProcessEntry32W(c.Structure):
    _fields_ = [
        ("dwSize", w.DWORD),
        ("cntUsage", w.DWORD),
        ("th32ProcessID", w.DWORD),
        ("th32DefaultHeapID", c.c_size_t),
        ("th32ModuleID", w.DWORD),
        ("cntThreads", w.DWORD),
        ("th32ParentProcessID", w.DWORD),
        ("pcPriClassBase", w.LONG),
        ("dwFlags", w.DWORD),
        ("szExeFile", w.WCHAR * 260),
    ]


class WindowsSnapshotProvider:
    """Real Windows ToolHelp32 dual-snapshot provider (read-only, zero caching, fail-closed elevation check)."""

    SNAP_PROCESS = 2
    ERROR_NO_MORE_FILES = 18
    INVALID_HANDLE_VALUE = w.HANDLE(-1).value

    def __init__(self) -> None:
        k = c.WinDLL("kernel32", use_last_error=True)
        self._snap = k.CreateToolhelp32Snapshot
        self._snap.argtypes = [w.DWORD, w.DWORD]
        self._snap.restype = w.HANDLE
        self._first = k.Process32FirstW
        self._next = k.Process32NextW
        for fn in (self._first, self._next):
            fn.argtypes = [w.HANDLE, c.POINTER(_ProcessEntry32W)]
            fn.restype = w.BOOL
        self._close = k.CloseHandle
        self._close.argtypes = [w.HANDLE]
        self._close.restype = w.BOOL

    def scan(self) -> list[tuple[int, int]]:
        require(c.sizeof(_ProcessEntry32W) in (556, 568), "unexpected Windows ABI")
        snap = self._snap(self.SNAP_PROCESS, 0)
        if not snap or snap == self.INVALID_HANDLE_VALUE:
            raise c.WinError(c.get_last_error())
        hits: list[tuple[int, int]] = []
        try:
            proc = _ProcessEntry32W()
            proc.dwSize = c.sizeof(_ProcessEntry32W)
            if not self._first(snap, c.byref(proc)):
                raise c.WinError(c.get_last_error())
            while True:
                if proc.szExeFile.casefold() == "acad.exe":
                    hits.append((int(proc.th32ProcessID), int(proc.cntThreads)))
                c.set_last_error(0)
                if not self._next(snap, c.byref(proc)):
                    err = c.get_last_error()
                    if err != self.ERROR_NO_MORE_FILES:
                        raise c.WinError(err)
                    break
        finally:
            self._close(snap)
        return hits

    def probe(self, pid: int) -> dict[str, Any]:
        import psutil
        import win32api
        import win32security

        proc = psutil.Process(pid)
        born = proc.create_time()
        require(isinstance(born, (int, float)) and isfinite(born) and born > 0, "无有效进程启动时间")
        # FAIL-CLOSED elevation check: if OpenProcess/OpenProcessToken fails (e.g. ACCESS_DENIED on elevated host), refuse!
        try:
            hproc = win32api.OpenProcess(0x410, False, pid)
        except Exception as exc:
            raise PermissionError(f"无法打开宿主进程令牌核验权限（可能为提权进程 PID={pid}），安全拒绝") from exc
        try:
            try:
                tok = win32security.OpenProcessToken(hproc, 8)
                try:
                    elevated = bool(win32security.GetTokenInformation(tok, win32security.TokenElevation))
                finally:
                    win32api.CloseHandle(tok)
            except Exception as exc:
                raise PermissionError(f"无法读取宿主进程提权标志（PID={pid}），安全拒绝") from exc
        finally:
            win32api.CloseHandle(hproc)
        return {
            "pid": proc.pid,
            "start_ms": int(round(born * 1000)),
            "exe": proc.exe(),
            "elevated": elevated,
            "running": proc.is_running() and proc.name().casefold() == "acad.exe",
        }


def _unique_live_pid(hits: list[tuple[int, int]], expected_pid: int) -> None:
    require(type(expected_pid) is int and 0 < expected_pid < 2**32, "无效 PID")
    seen: set[int] = set()
    live: list[int] = []
    for k, threads in hits:
        require(type(k) is int and 0 < k < 2**32 and k not in seen and type(threads) is int and threads >= 0, "进程快照异常")
        seen.add(k)
        if threads > 0:
            live.append(k)
    require(live == [expected_pid], f"非唯一活动宿主 acad.exe: 期望 {expected_pid}, 实际 {live}")


def verify_host_identity(
    expected_pid: int,
    expected_started: int | None = None,
    provider: Any = None,
    *,
    allow_live_pid: bool = False,
) -> dict[str, Any]:
    """Dual-snapshot host identity verification. Rejects PID reuse, switch, elevation, or -1."""
    if expected_pid == LOCKED_LIVE_PID and not allow_live_pid:
        raise PermissionError(f"安全禁止接触活动只读 AutoCAD 进程 PID {LOCKED_LIVE_PID}")
    require(type(expected_pid) is int and 0 < expected_pid < 2**32, "PID 必须为正整数")
    prov = provider if provider is not None else WindowsSnapshotProvider()

    _unique_live_pid(prov.scan(), expected_pid)
    p1 = prov.probe(expected_pid)
    _unique_live_pid(prov.scan(), expected_pid)
    p2 = prov.probe(expected_pid)

    require(p1 == p2, "两次快照间宿主身份发生变化")
    expected_image = ACAD_IMAGE if provider is not None else cad_runtime.select(True).acad
    require(p1["running"] and Path(p1["exe"]) == expected_image, "AutoCAD 可执行文件与选定安装不一致")
    require(p1["elevated"] is False, "拒绝提权状态的宿主进程")
    if expected_started is not None:
        require(p1["start_ms"] == expected_started, "宿主启动时间与授权不一致（疑似 PID 复用）")
    return {
        "pid": expected_pid,
        "host_started": p1["start_ms"],
        "exe": p1["exe"],
        "elevated": False,
        "snapshots": 2,
    }


def reject_retired_token(value: str) -> None:
    require(isinstance(value, str), "标识必须为字符串")
    for tok in RETIRED_TOKENS:
        if tok.lower() in value.lower():
            raise PermissionError(f"禁止复用或绕过已封存/旧版票据: {tok}")


class ZeroDocLock:
    """Exclusive lock ensuring zero-document quiescent THvac30V1 session ownership."""

    def __init__(
        self,
        lock_path: Path,
        host_obj: Any,
        expected_pid: int,
        expected_started: int | None = None,
        provider: Any = None,
        *,
        allow_live_pid: bool = False,
    ):
        self.lock_path = lock_path
        self.host_obj = host_obj
        self.expected_pid = expected_pid
        self.expected_started = expected_started
        self.provider = provider
        self.allow_live_pid = allow_live_pid
        self._acquired = False

    def __enter__(self) -> dict[str, Any]:
        identity = verify_host_identity(
            self.expected_pid,
            self.expected_started,
            self.provider,
            allow_live_pid=self.allow_live_pid,
        )
        doc_count = _host_doc_count(self.host_obj)
        require(doc_count == 0, f"需要零文档会话，当前打开文档数={doc_count}")
        require(getattr(self.host_obj, "elevated", False) is False, "宿主权限异常")
        expected_profile = THVAC_PROFILE if self.provider is not None else cad_runtime.select(True).profile
        require(_host_profile(self.host_obj) == expected_profile, "专业配置不符")
        require(_host_is_quiescent(self.host_obj) is True, "宿主非空闲状态")
        if hasattr(self.host_obj, "cmdnames"):
            require(
                not getattr(self.host_obj, "cmdnames", "") and getattr(self.host_obj, "cmdactive", 0) == 0,
                "宿主存在活动命令",
            )
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self.lock_path.open("x", encoding="utf-8") as fp:
                fp.write(f"pid={identity['pid']}\nhost_started={identity['host_started']}\n")
                fp.flush()
                os.fsync(fp.fileno())
        except FileExistsError as exc:
            raise RuntimeError(f"零文档独占锁已被占用: {self.lock_path.name}") from exc
        self._acquired = True
        return identity

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._acquired and self.lock_path.exists():
            try:
                self.lock_path.unlink()
            except OSError:
                pass
            self._acquired = False


def capture_baseline(source_path: Path, job_dir: Path) -> dict[str, Any]:
    """Capture an independent immutable baseline copy & digest before any work copy is touched."""
    check_regular_file(source_path)
    src_sha = sha256_file(source_path)
    base_copy = job_dir / ("base" + source_path.suffix)
    require(not base_copy.exists(), "独立基准副本已存在，禁止覆盖")
    with source_path.open("rb") as src, base_copy.open("xb") as dst:
        shutil.copyfileobj(src, dst)
        dst.flush()
        os.fsync(dst.fileno())
    check_regular_file(base_copy)
    copied_sha = sha256_file(base_copy)
    require(copied_sha == src_sha, "基准复制过程中指纹变化")
    baseline_meta = {
        "source_path": str(source_path),
        "base_copy": str(base_copy),
        "source_sha256": src_sha,
        "captured_ns": time.time_ns(),
    }
    once_json(job_dir / "baseline.json", baseline_meta)
    return baseline_meta


def verify_baseline_recovery(job_dir: Path, recovery_dir: Path | None = None) -> dict[str, Any]:
    """Verify independent baseline integrity and prove clean non-destructive recovery."""
    check_regular_file(job_dir / "baseline.json")
    meta = read_json(job_dir / "baseline.json")
    base_copy = Path(meta["base_copy"])
    check_regular_file(base_copy)
    actual_sha = sha256_file(base_copy)
    require(actual_sha == meta["source_sha256"], "独立基准文件已被篡改")
    recovered_path = None
    if recovery_dir is not None:
        recovery_dir.mkdir(parents=True, exist_ok=True)
        recovered_path = recovery_dir / ("recovered_v2" + base_copy.suffix)
        with base_copy.open("rb") as src, recovered_path.open("xb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        require(sha256_file(recovered_path) == meta["source_sha256"], "恢复副本指纹不符")
    return {
        "baseline_intact": True,
        "source_sha256": actual_sha,
        "recovered_path": str(recovered_path) if recovered_path else None,
        "original_untouched": True,
    }


def _verify_manifest_files_on_disk(job_dir: Path, manifest: dict[str, Any]) -> None:
    """Re-hash and verify all staged manifest files on disk (including base copy) with reparse/hardlink checks."""
    check_regular_file(job_dir / "manifest.json")
    files = manifest.get("files")
    require(isinstance(files, dict) and {"base", "baseline.json", "plan.json", "review.json"} <= set(files), "清单文件项不完整")
    baseline = read_json(check_regular_file(job_dir / "baseline.json"))
    base_copy = Path(baseline["base_copy"])
    check_regular_file(base_copy)
    require(sha256_file(base_copy) == files["base"] == manifest["source_sha256"], "工作包基准文件已被篡改")
    for rel in ("baseline.json", "plan.json", "review.json"):
        p = check_regular_file(job_dir / rel)
        require(sha256_file(p) == files[rel], f"工作包文件 {rel} 摘要与清单不符，疑似篡改")


def _validate_project_binding(source_path: Path, binding: str | None):
    """Validate the optional one-time project grant without exposing a write password."""
    if binding is None:
        return None
    require(isinstance(binding, str) and re.fullmatch(r"[0-9a-f]{64}", binding),
            "工作包中的项目授权绑定格式不合法")
    try:
        from workspace_auth import require_project
    except Exception as exc:
        raise PermissionError("项目授权模块不可用，拒绝原生执行") from exc
    return require_project(source=source_path, binding=binding, native=True)


class ExecutionGate:
    """Strict 2-phase authorization & single-shot idempotent execution gate."""

    @staticmethod
    def stage_plan(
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
        """Phase 1 ONLY: Freeze immutable baseline + plan/review digests. Never creates job_dir without explicit prepare consent."""
        if type(user_prepare_confirm) is not bool or user_prepare_confirm is not True:
            raise PermissionError("拒绝未获明确布尔准备批准 (user_prepare_confirm is True) 的第 1 阶段工作包创建")
        if not isinstance(confirmation, str) or not confirmation:
            raise PermissionError("缺少明确的第 1 阶段准备确认口令 (CONFIRM_PREPARE)，拒绝创建工作包")
        if project_binding is None and isinstance(plan_payload.get("project_binding"), str):
            project_binding = plan_payload["project_binding"]
        if project_binding is not None:
            require(isinstance(project_binding, str) and re.fullmatch(r"[0-9a-f]{64}", project_binding),
                    "项目授权绑定格式不合法")
        reject_retired_token(job_dir.name)
        reject_retired_token(confirmation)
        if confirmation != CONFIRM_PREPARE:
            raise PermissionError("Phase 1 准备确认口令不符，拒绝创建工作包")
        require(not job_dir.exists(), f"任务目录已存在，禁止复用: {job_dir.name}")
        job_dir.mkdir(parents=True, exist_ok=False)

        baseline = capture_baseline(source_path, job_dir)
        if project_binding is None:
            # A completed project grant is an internal binding, not a user-facing
            # password. Use it automatically when the source is inside that grant.
            try:
                from workspace_auth import require_project

                project_binding = require_project(
                    source=Path(baseline["source_path"]), native=True
                ).binding
            except PermissionError:
                project_binding = None
        _validate_project_binding(Path(baseline["source_path"]), project_binding)
        require("plan_sha256" not in plan_payload, "plan_payload 禁止占用保留键 plan_sha256")
        plan_body = dict(plan_payload)
        plan_body["source_sha256"] = baseline["source_sha256"]
        plan_sha = fingerprint(plan_body)
        plan_full = dict(plan_body, plan_sha256=plan_sha)
        review = {
            "job_id": job_dir.name,
            "source_sha256": baseline["source_sha256"],
            "plan_sha256": plan_sha,
            "can_write": False,
        }
        if project_binding is not None:
            review["grant_binding"] = project_binding
        review_sha = fingerprint(review)
        review["review_sha256"] = review_sha

        once_json(job_dir / "plan.json", plan_full)
        once_json(job_dir / "review.json", review)
        manifest = {
            "job_id": job_dir.name,
            "source_sha256": baseline["source_sha256"],
            "plan_sha256": plan_sha,
            "review_sha256": review_sha,
            "files": {
                "base": sha256_file(Path(baseline["base_copy"])),
                "baseline.json": sha256_file(job_dir / "baseline.json"),
                "plan.json": sha256_file(job_dir / "plan.json"),
                "review.json": sha256_file(job_dir / "review.json"),
            },
        }
        once_json(job_dir / "manifest.json", manifest)
        reg_path = resolve_registry_path(job_dir, registry_path=registry_path)
        reg_rec = IntentRegistry(reg_path).register_read_only_review(
            job_dir=job_dir,
            plan_payload=plan_full,
            source_sha256=baseline["source_sha256"],
            plan_sha256=plan_sha,
            batch_key=batch_key,
            sheet_role=sheet_role,
        )
        return {
            "status": "staged",
            "job_id": job_dir.name,
            "job_dir": str(job_dir),
            "source_sha256": baseline["source_sha256"],
            "plan_sha256": plan_sha,
            "review_sha256": review_sha,
            "semantic_intent_sha256": reg_rec["semantic_intent_sha256"],
            "can_write": False,
            "executed": False,
            "com_touched": False,
        }

    @staticmethod
    def load_verified_staged_plan(
        job_dir: Path,
        expected_review_sha256: str,
        expected_plan_sha256: str | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Reload & verify frozen plan.json, review.json, manifest.json, and live source_path SHA-256 on disk."""
        reject_retired_token(job_dir.name)
        valid_hash(expected_review_sha256)
        if expected_plan_sha256 is not None:
            valid_hash(expected_plan_sha256)
        manifest = read_json(check_regular_file(job_dir / "manifest.json"))
        _verify_manifest_files_on_disk(job_dir, manifest)
        plan = read_json(check_regular_file(job_dir / "plan.json"))
        review = read_json(check_regular_file(job_dir / "review.json"))
        baseline = read_json(check_regular_file(job_dir / "baseline.json"))

        require(manifest.get("job_id") == job_dir.name and review.get("job_id") == job_dir.name, "工作包任务 ID 与目录不符（疑似换包）")
        require(manifest.get("review_sha256") == expected_review_sha256, "review_sha256 与工作包清单不一致")
        require(review.get("review_sha256") == expected_review_sha256, "review.json 摘要与请求不一致")

        plan_body = {k: v for k, v in plan.items() if k != "plan_sha256"}
        recomputed_plan_sha = fingerprint(plan_body)
        require(
            plan.get("plan_sha256") == recomputed_plan_sha
            and manifest.get("plan_sha256") == recomputed_plan_sha
            and review.get("plan_sha256") == recomputed_plan_sha,
            "冻结 plan.json 完整性校验失败（疑似计划被篡改或换包）",
        )
        if expected_plan_sha256 is not None:
            require(recomputed_plan_sha == expected_plan_sha256, "plan_sha256 与待执行确认计划不符")

        review_body = {k: v for k, v in review.items() if k != "review_sha256"}
        require(fingerprint(review_body) == expected_review_sha256, "review.json 摘要重算不符")

        source_path = Path(baseline["source_path"])
        check_regular_file(source_path)
        current_src_sha = sha256_file(source_path)
        require(
            current_src_sha == manifest["source_sha256"] == baseline["source_sha256"] == plan.get("source_sha256"),
            "当前源图纸版本摘要与准备阶段冻结版本不符，禁止继续授权或执行",
        )
        _validate_project_binding(source_path, review.get("grant_binding"))
        return plan, review, manifest

    @staticmethod
    def project_authorization(
        job_dir: Path, expected_review_sha256: str, expected_plan_sha256: str | None = None
    ):
        """Reload a staged job and return its active project grant, if it has one."""
        _plan, review, _manifest = ExecutionGate.load_verified_staged_plan(
            job_dir, expected_review_sha256, expected_plan_sha256=expected_plan_sha256
        )
        baseline = read_json(check_regular_file(job_dir / "baseline.json"))
        return _validate_project_binding(Path(baseline["source_path"]), review.get("grant_binding"))

    @staticmethod
    def issue_challenge(
        job_dir: Path,
        review_sha256: str,
        expected_pid: int,
        host_obj: Any,
        provider: Any = None,
        *,
        expected_plan_sha256: str | None = None,
        allow_live_pid: bool = False,
        challenge_ttl_s: float = CHALLENGE_TTL_S,
    ) -> dict[str, Any]:
        """Phase 2a session challenge: binds resolved job_dir + plan_sha256 + source_sha256 + fresh zero-doc PID and persists issued_challenge.json."""
        require(
            isinstance(challenge_ttl_s, (int, float)) and not isinstance(challenge_ttl_s, bool) and 0.0 < float(challenge_ttl_s) <= CHALLENGE_TTL_S,
            f"挑战有效期必须在 (0, {CHALLENGE_TTL_S}] 秒范围内",
        )
        plan, _review, manifest = ExecutionGate.load_verified_staged_plan(
            job_dir, review_sha256, expected_plan_sha256=expected_plan_sha256
        )
        for marker in ("issued_challenge.json", "attempt.json", "consumed.json", "receipt.json", "failure.json"):
            require(
                not os.path.lexists(job_dir / marker),
                f"任务 {job_dir.name} 已存在状态标记 {marker}，拒绝再次或覆写颁发挑战",
            )
        identity = verify_host_identity(expected_pid, provider=provider, allow_live_pid=allow_live_pid)
        require(_host_doc_count(host_obj) == 0, "请求挑战时宿主必须为零文档")
        require(_host_is_quiescent(host_obj) is True, "宿主必须空闲")
        resolved_dir = str(job_dir.resolve())
        issued_at = time.time()
        challenge = {
            "job_id": job_dir.name,
            "job_dir": resolved_dir,
            "review_sha256": review_sha256,
            "plan_sha256": manifest["plan_sha256"],
            "source_sha256": manifest["source_sha256"],
            "pid": identity["pid"],
            "host_started": identity["host_started"],
            "nonce": secrets.token_hex(16),
            "issued_at_s": issued_at,
            "expires_at_s": issued_at + float(challenge_ttl_s),
        }
        c_sha = fingerprint(challenge)
        issued_record = {
            "challenge_sha256": c_sha,
            **challenge,
        }
        dest_path = job_dir / "issued_challenge.json"
        raw = (json.dumps(issued_record, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        try:
            with dest_path.open("xb") as fp:
                fp.write(raw)
                fp.flush()
                os.fsync(fp.fileno())
        except FileExistsError as exc:
            raise ValueError(f"任务 {job_dir.name} 已颁发过 issued_challenge.json，拒绝重复颁发或静默续期") from exc
        return {
            "fresh_challenge": challenge,
            "challenge_sha256": c_sha,
            "plan_sha256": plan["plan_sha256"],
            "source_sha256": manifest["source_sha256"],
        }

    @staticmethod
    def consume_single_shot(
        job_dir: Path,
        request_id: str,
        review_sha256: str,
        expected_pid: int,
        fresh_challenge: dict[str, Any],
        challenge_sha256: str,
        confirmation: str,
        host_obj: Any,
        provider: Any = None,
        *,
        expected_plan_sha256: str | None = None,
        allow_live_pid: bool = False,
        registry_path: Path | None = None,
        is_live_real: bool = False,
        superseding_authorization: dict[str, Any] | None = None,
        batch_key: str | tuple[str, str] | list[str] | None = None,
        sheet_role: str | None = None,
    ) -> dict[str, Any]:
        """Single-shot idempotent gate: verifies frozen staged bag, source version, fresh challenge, and rejects duplicates."""
        reject_retired_token(job_dir.name)
        reject_retired_token(request_id)
        reject_retired_token(confirmation)
        require(confirmation == CONFIRM_EXECUTE, "缺少明确的第 2 阶段执行确认口令")
        require(bool(re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_id)), "request_id 格式不合法")
        valid_hash(review_sha256)
        valid_hash(challenge_sha256)
        require(
            isinstance(fresh_challenge, dict)
            and hmac.compare_digest(fingerprint(fresh_challenge), challenge_sha256),
            "挑战凭据摘要不匹配",
        )

        for marker in ("attempt.json", "consumed.json", "receipt.json", "failure.json"):
            require(
                not os.path.lexists(job_dir / marker),
                f"任务 {job_dir.name} 已存在状态标记 {marker}，单次执行门禁拒绝重复提交",
            )

        plan, _review, manifest = ExecutionGate.load_verified_staged_plan(
            job_dir, review_sha256, expected_plan_sha256=expected_plan_sha256
        )
        expected_ch_keys = {
            "job_id",
            "job_dir",
            "review_sha256",
            "plan_sha256",
            "source_sha256",
            "pid",
            "host_started",
            "nonce",
            "issued_at_s",
            "expires_at_s",
        }
        resolved_dir = str(job_dir.resolve())
        issued_path = job_dir / "issued_challenge.json"
        require(issued_path.is_file(), "工作包缺少 Phase 2a 已颁发的 issued_challenge.json 凭据登记，拒绝自造/跨包挑战")
        issued_rec = read_json(check_regular_file(issued_path))
        require(
            isinstance(issued_rec, dict)
            and set(issued_rec.keys()) == {"challenge_sha256", *expected_ch_keys}
            and isinstance(issued_rec.get("challenge_sha256"), str),
            "issued_challenge.json 字段结构非法或被篡改",
        )
        issued_body = {k: issued_rec[k] for k in expected_ch_keys}
        require(
            hmac.compare_digest(fingerprint(issued_body), issued_rec["challenge_sha256"])
            and hmac.compare_digest(issued_rec["challenge_sha256"], challenge_sha256)
            and issued_body == fresh_challenge,
            "提交的挑战凭据与工作包已登记的 issued_challenge.json 完整性或内容不一致（拒绝篡改/续期/跨目录复用）",
        )
        now_s = time.time()
        issued_s = float(fresh_challenge.get("issued_at_s", -1.0))
        expires_s = float(fresh_challenge.get("expires_at_s", 0.0))
        nonce_val = fresh_challenge.get("nonce")
        require(
            set(fresh_challenge.keys()) == expected_ch_keys
            and isinstance(nonce_val, str)
            and bool(re.fullmatch(r"[a-f0-9]{32}", nonce_val))
            and fresh_challenge.get("job_id") == job_dir.name
            and fresh_challenge.get("job_dir") == resolved_dir
            and issued_rec.get("job_dir") == resolved_dir
            and issued_rec.get("nonce") == nonce_val
            and issued_rec.get("issued_at_s") == fresh_challenge.get("issued_at_s")
            and issued_rec.get("expires_at_s") == fresh_challenge.get("expires_at_s")
            and fresh_challenge.get("review_sha256") == review_sha256
            and fresh_challenge.get("plan_sha256") == manifest["plan_sha256"]
            and fresh_challenge.get("source_sha256") == manifest["source_sha256"]
            and fresh_challenge.get("pid") == expected_pid
            and issued_s <= now_s + 5.0
            and 0.0 < (expires_s - issued_s) <= CHALLENGE_TTL_S + 0.001
            and now_s <= expires_s,
            "授权挑战已过期或与冻结任务/目录/计划/源图/PID 不匹配",
        )

        identity = verify_host_identity(
            expected_pid,
            expected_started=int(fresh_challenge["host_started"]),
            provider=provider,
            allow_live_pid=allow_live_pid,
        )
        require(_host_doc_count(host_obj) == 0, "执行前宿主必须保持零文档")

        reg_path = resolve_registry_path(job_dir, registry_path=registry_path, is_live_real=is_live_real)
        reg = IntentRegistry(reg_path)
        reg_rec = reg.begin_execution(
            job_dir=job_dir,
            request_id=request_id,
            plan_payload=plan,
            source_sha256=manifest["source_sha256"],
            plan_sha256=plan["plan_sha256"],
            batch_key=batch_key,
            sheet_role=sheet_role,
            superseding_authorization=superseding_authorization,
        )

        attempt = {
            "job_id": job_dir.name,
            "request_id": request_id,
            "review_sha256": review_sha256,
            "plan_sha256": plan["plan_sha256"],
            "source_sha256": manifest["source_sha256"],
            "semantic_intent_sha256": reg_rec["semantic_intent_sha256"],
            "pid": identity["pid"],
            "host_started": identity["host_started"],
            "challenge_sha256": challenge_sha256,
            "consumed_ns": time.time_ns(),
        }
        try:
            once_json(job_dir / "attempt.json", attempt)
            once_json(job_dir / "consumed.json", attempt)
        except Exception as exc:
            reg.transition_state(
                request_id=request_id,
                semantic_intent_sha256=reg_rec["semantic_intent_sha256"],
                new_state="unknown_interrupted",
                detail={"phase": "consume_single_shot_write_marker", "error": f"{type(exc).__name__}: {exc}"},
            )
            raise
        return attempt
