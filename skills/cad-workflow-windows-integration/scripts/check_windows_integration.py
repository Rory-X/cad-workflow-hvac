from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from typing import Any

SCHEMA = "cad-workflow-windows-integration.v1"
REQUIRED_FILES = (
    "tools/server.py",
    "tools/hvac_stage/bridge.py",
    "tools/t30_native/reader.py",
    "skills/autocad-hvac/SKILL.md",
    "skills/tangent-hvac-modeler/SKILL.md",
    "validation/requirements-lock.txt",
    "validation/sources.json",
)
KEY_IMPORTS = {
    "mcp": "mcp",
    "pydantic": "pydantic",
    "numpy": "numpy",
    "openpyxl": "openpyxl",
    "ezdxf": "ezdxf",
    "PyMuPDF": "fitz",
    "psychrolib": "psychrolib",
    "python-hvac": "hvac",
    "pywin32": "win32com.client",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def win_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_hidden(args: list[str], cwd: Path, timeout: int = 45) -> dict[str, Any]:
    try:
        env = os.environ.copy()
        env["CAD_WORKFLOW_ROOT"] = str(cwd)
        if args and Path(args[0]).name.lower() in {"python.exe", "python"}:
            env["CAD_WORKFLOW_PYTHON"] = str(Path(args[0]).resolve())
        p = subprocess.run(
            args,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=win_flags(),
            check=False,
        )
        return {
            "returncode": p.returncode,
            "stdout": p.stdout.decode("utf-8-sig", "replace"),
            "stderr": p.stderr.decode("utf-8-sig", "replace"),
        }
    except Exception as exc:  # pragma: no cover - OS-dependent
        return {"returncode": None, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}"}


def json_command(py: Path, code: str, root: Path, timeout: int = 90) -> dict[str, Any]:
    r = run_hidden([str(py), "-I", "-B", "-X", "utf8", "-c", code], root, timeout)
    out = r["stdout"].strip()
    try:
        data = json.loads(out)
    except Exception:
        data = None
    r["json"] = data
    return r


def resolve_root(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    env = os.environ.get("CAD_WORKFLOW_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[3]))


def source_revision(root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"branch": None, "head": None, "dirty": None, "tags": []}
    if not (root / ".git").exists():
        out["error"] = "no .git directory"
        return out
    for key, args in {
        "branch": ["rev-parse", "--abbrev-ref", "HEAD"],
        "head": ["rev-parse", "HEAD"],
        "dirty": ["status", "--porcelain"],
    }.items():
        r = run_hidden(["git", "-C", str(root), *args], root, 20)
        if r["returncode"] != 0:
            out[f"{key}_error"] = r["stderr"].strip()[-300:]
        elif key == "dirty":
            out[key] = bool(r["stdout"].strip())
        else:
            out[key] = r["stdout"].strip()
    r = run_hidden(["git", "-C", str(root), "tag", "--points-at", "HEAD"], root, 20)
    if r["returncode"] == 0:
        out["tags"] = [x for x in r["stdout"].splitlines() if x]
    return out


def check_environment(root: Path, py: Path) -> dict[str, Any]:
    files = {}
    missing = []
    for rel in REQUIRED_FILES:
        p = root / rel
        files[rel] = {"exists": p.is_file(), "sha256": sha256(p) if p.is_file() else None}
        if not p.is_file():
            missing.append(rel)

    deps: dict[str, Any] = {}
    for label, module in KEY_IMPORTS.items():
        result = json_command(
            py,
            "import importlib.util, json, importlib.metadata; "
            f"m={module!r}; spec=importlib.util.find_spec(m.split('.')[0]); "
            "print(json.dumps({'found': bool(spec), 'module': m}, ensure_ascii=False))",
            root,
            20,
        )
        item = result.get("json") or {"found": False, "error": result["stderr"][-300:]}
        try:
            item["distribution_version"] = importlib.metadata.version(label)
        except Exception:
            item["distribution_version"] = None
        item["returncode"] = result["returncode"]
        deps[label] = item

    sources_path = root / "validation/sources.json"
    sources: dict[str, Any] = {}
    if sources_path.is_file():
        try:
            sources = json.loads(sources_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            sources = {"error": f"{type(exc).__name__}: {exc}"}

    detected = json_command(py, f"import sys,json;sys.path.insert(0,{str(root / 'tools')!r});"
                            "import cad_runtime;print(json.dumps(cad_runtime.discover()[0]))", root)
    runtime = detected.get("json") or {"issues": ["runtime_discovery_failed"]}
    candidate_paths = [root / "bin/ACadSharp.dll"]
    for c in runtime.get("plain_candidates", []):
        candidate_paths.extend((Path(c["console"]), Path(c["root"]) / "acad.exe"))
    for c in runtime.get("native_candidates", []):
        candidate_paths.extend((Path(c["interface"]), Path(c["tangent_root"]) / "sys/ThvacUserData.ini"))
    cad_files = [{"path": str(p), "exists": p.is_file(), "sha256": sha256(p) if p.is_file() else None} for p in candidate_paths]

    env_code = (
        "import json, platform, sys; "
        "print(json.dumps({'platform':platform.platform(),'machine':platform.machine(),'python':sys.version,'executable':sys.executable,'isolated':sys.flags.isolated,'dont_write_bytecode':sys.dont_write_bytecode,'utf8_mode':sys.flags.utf8_mode}, ensure_ascii=False))"
    )
    env = json_command(py, env_code, root, 20).get("json") or {}
    return {
        "files": files,
        "missing_required_files": missing,
        "python": env,
        "dependencies": deps,
        "autocad_t30_files": cad_files, "runtime": runtime,
        "sources": {k: {x: v.get(x) for x in ("version", "profile", "file", "use") if x in v} for k, v in sources.items() if isinstance(v, dict)},
    }


def check_agent(root: Path, py: Path) -> dict[str, Any]:
    env_names = ("CODEX_AGENT_NAME", "AGENT_NAME", "OPENAI_MODEL", "CODEX_MODEL", "MODEL")
    identity = {k: os.environ.get(k) for k in env_names if os.environ.get(k)}
    skill = root / "skills/cad-workflow-windows-integration/SKILL.md"
    server_code = (
        f"import sys, json; sys.path.insert(0, {str(root / 'tools')!r}); "
        "import server; print(json.dumps({'module':'server','tool_count':len(server.app._tool_manager._tools) if hasattr(server.app, '_tool_manager') else None}, ensure_ascii=False))"
    )
    server = json_command(py, server_code, root, 90)
    reader = run_hidden([str(py), "-I", "-B", "-X", "utf8", str(root / "tools/t30_native/reader.py"), "--list"], root, 90)
    try:
        reader_json = json.loads((reader["stdout"] or reader["stderr"]).strip())
    except Exception:
        reader_json = {"failed": reader["returncode"] != 0, "stdout_tail": reader["stdout"][-500:], "stderr_tail": reader["stderr"][-500:]}
    doctor_code = (
        f"import sys, json; sys.path.insert(0, {str(root / 'tools')!r}); "
        "from localcad import doctor; print(json.dumps(doctor(), ensure_ascii=False, default=str))"
    )
    doctor = json_command(py, doctor_code, root, 90)
    cad_probe_code = (
        f"import sys, json; sys.path.insert(0, {str(root / 'tools')!r}); "
        "from cad_probe import find_core; "
        "print(json.dumps({'autocad_core_console': str(find_core()), 'discovered': True}, ensure_ascii=False))"
    )
    cad_probe = json_command(py, cad_probe_code, root, 90)
    return {
        "agent_identity": identity or {"status": "not_exposed_by_host"},
        "skill_present": skill.is_file(),
        "server_import": server.get("json") or {"ok": server["returncode"] == 0, "stderr": server["stderr"][-500:]},
        "native_reader": reader_json,
        "cad_doctor": doctor.get("json") or {"ok": doctor["returncode"] == 0, "stderr": doctor["stderr"][-500:]},
        "cad_probe": cad_probe.get("json") or {"ok": cad_probe["returncode"] == 0, "stderr": cad_probe["stderr"][-500:]},
    }


def check_scope(paths: list[str], root: Path) -> dict[str, Any]:
    items = []
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        item = {"path": str(p), "exists": p.exists(), "is_file": p.is_file(), "is_dir": p.is_dir()}
        if p.is_file():
            item["sha256"] = sha256(p)
        try:
            item["within_project"] = p.is_relative_to(root)
        except AttributeError:
            item["within_project"] = str(p).lower().startswith(str(root).lower())
        items.append(item)
    return {"authorized_paths": items, "unread_project_data_dirs": [str(root / x) for x in ("projects", "inbox", "runs", "deliverables") if (root / x).exists()]}


def derive_status(env: dict[str, Any], agent: dict[str, Any], scope: dict[str, Any]) -> tuple[str, list[str], list[str]]:
    blocked: list[str] = []
    partial: list[str] = []
    if env.get("missing_required_files"):
        blocked.append("missing_required_source_files")
    reader = agent.get("native_reader") or {}
    if reader.get("failed"):
        blocked.append("native_reader_failed_or_source_pin_drift")
    if not agent.get("skill_present"):
        blocked.append("integration_skill_missing")
    doctor = agent.get("cad_doctor") or {}
    if doctor.get("missing"):
        partial.append("autocad_or_t30_dependency_missing")
    if not doctor.get("profile_detected"):
        partial.append("unique_hvac_profile_not_found")
    if not agent.get("cad_probe", {}).get("discovered"):
        partial.append("authenticated_console_not_found")
    if not agent.get("server_import", {}).get("tool_count"):
        partial.append("mcp_unavailable")
    if any(not v["found"] for v in env["dependencies"].values()):
        partial.append("python_dependencies_missing")
    if not doctor.get("reader_hash_ok"):
        partial.append("disk_reader_not_verified")
    runtime = doctor.get("runtime", {})
    if runtime.get("interface_check", {}).get("status") != "declarations_match":
        partial.append("native_interface_unconfirmed")
    if runtime.get("capabilities", {}).get("plain_dwg") != "verified_project_probe":
        partial.append("no_current_project_write_evidence")
    if not any(a.get("is_file") for a in scope.get("authorized_paths", [])):
        partial.append("no_authorized_drawing_copy_supplied")
    if blocked:
        return "blocked", blocked, partial
    if partial:
        return "partial", blocked, partial
    return "ready", blocked, partial


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only Windows integration health check for CAD_Workflow")
    ap.add_argument("--root", default=None)
    ap.add_argument("--authorized-copy", action="append", default=[])
    ap.add_argument("--json", action="store_true")
    ns = ap.parse_args()
    root = resolve_root(ns.root)
    configured_python = os.environ.get("CAD_WORKFLOW_PYTHON")
    py = Path(configured_python).expanduser().resolve() if configured_python else root / "venv/Scripts/python.exe"
    if not py.is_file():
        py = Path(sys.executable).resolve()
    env = check_environment(root, py)
    agent = check_agent(root, py)
    scope = check_scope(ns.authorized_copy, root)
    status, blocked, partial = derive_status(env, agent, scope)
    result = {
        "schema": SCHEMA,
        "summary": {"status": status, "scope": "integration_only", "native_write_verified": False, "project_root": str(root), "python_used": str(py)},
        "source_revision": source_revision(root),
        "environment": env,
        "agent_integration": agent,
        "drawing_scope": scope,
        "engineering_feedback": [],
        "next_actions": [
            "如果状态为 blocked，先修复源码/自锁/路径问题，不要接触活动 DWG。",
            "如果状态为 partial，运行 cad_versions 分层核对宿主、插件、许可和读取器，保留可用的离线或普通 DWG 能力。",
            "环境通过后再按 t30_scope_dwg → t30_disk_inventory → t30_system_bind 进入图纸与暖通工程反馈。",
        ],
        "refusal_reasons": blocked,
        "partial_reasons": partial,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if status == "ready" else (2 if status == "blocked" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
