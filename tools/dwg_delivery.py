"""Export the saved native DWG without conversion. A byte copy is a candidate only."""
from __future__ import annotations

import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import stat
from graphlib import CycleError, TopologicalSorter
import subprocess

import workspace_auth as auth
from t30_native.guard import CONFIRM_PREPARE, ExecutionGate
from t30_native.model import BASE, is_binary_ac1032_dwg, once_json, read_json

INVENTORY = Path(__file__).with_name("dwg_inventory.ps1")
PIN = "c896feae8cd6db13e93bc4849be948bace93609fd0b846509e3c7672a1c6149f"
MAX_FILES = 64
LIMIT = 64 * 1024**2


def inventory(path, key):
    """Use a pinned external reader. Failures never imply an empty or plain drawing."""
    dll = auth.safe_path(auth.ROOT / "bin/ACadSharp.dll", existing=True)
    auth.check(dll.is_file() and auth.digest(INVENTORY) == PIN)
    exe = auth.safe_path(Path(os.environ["ProgramFiles"]) / "PowerShell/7/pwsh.exe", existing=True)
    proc = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-File", str(INVENTORY),
         "-Drawing", str(path), "-Fingerprint", key], capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=60, stdin=subprocess.DEVNULL,
        env={**os.environ, "PSModulePath": str(exe.parent / "Modules")})
    auth.check(proc.returncode == 0 and auth.digest(INVENTORY) == PIN)
    data = json.loads(proc.stdout.decode("utf-8-sig"))
    auth.check(data["sha256"] == key and data["version"] == "AC1032" and data["blocks"] and data["layers"]
               and type(data["native"]) is dict and type(data["xrefs"]) is list and type(data["issues"]) is list)
    return data


def _relative(value):
    p = PureWindowsPath(value)
    auth.check(not p.drive and not p.root and ".." not in p.parts and p.suffix.lower() == ".dwg"
               and not any(":" in part or part.endswith((" ", ".")) or "%" in part for part in p.parts),
               "外参路径需为包内相对 DWG 路径。")
    return Path(*p.parts)


def _reference(parent, value, project):
    raw = PureWindowsPath(value)
    auth.check(not raw.drive and not raw.root and raw.suffix.lower() == ".dwg")
    for part in raw.parts:
        if part == "..":
            auth.check(parent != project)
            parent = parent.parent
        else:
            auth.check(":" not in part and "%" not in part and not part.endswith((" ", ".")))
            parent = auth.safe_path(parent / part, existing=True)
    auth.check(parent.is_relative_to(project) and parent.is_file())
    return parent


def _source(path):
    path = auth.safe_path(path, existing=True)
    attrs = getattr(path.stat(), "st_file_attributes", 0)
    auth.check(not attrs & (stat.FILE_ATTRIBUTE_READONLY | stat.FILE_ATTRIBUTE_ENCRYPTED |
                            stat.FILE_ATTRIBUTE_OFFLINE), "文件受保护或不在本地，请先核实可用工作副本。")
    auth.check(path.suffix.lower() == ".dwg" and path.stat().st_size <= LIMIT and is_binary_ac1032_dwg(path),
               "仅保留已保存的二进制 AC1032 DWG，禁止自动转换。")
    auth.check(not any(os.path.lexists(path.with_suffix(ext)) for ext in (".dwl", ".dwl2")),
               "存在文档锁，禁止处理活动或状态未知的图。")
    return auth.digest(path)


def _graph(source, grant):
    project = Path(grant.project)
    auth.check(source.is_relative_to(project), "请使用项目内的已保存工作副本，保留原有外参目录。")
    queue = [source]
    records, issues = {}, []
    graph = TopologicalSorter()
    budget = 0
    while queue:
        path = queue.pop()
        if path in records:
            continue
        auth.check(len(records) < MAX_FILES and path.is_relative_to(project))
        auth.require_project(source=path, binding=grant.binding)
        key = _source(path)
        budget += path.stat().st_size
        auth.check(budget <= 4 * LIMIT, "外参包超过处理上限。")
        try:
            data = inventory(path, key)
        except Exception:
            issues.append("disk_inventory_unverified")
            data = None
        records[path] = (key, data)
        if not data:
            continue
        issues.extend(data["issues"])
        if path == source and not data["native"]:
            issues.append("source_has_no_detected_native_objects_possible_T3")
        if path != source and data["native"]:
            issues.append("native_xref_requires_independent_acceptance")
        for raw in data["xrefs"]:
            try:
                ref = _reference(path.parent, raw, project)
                auth.check(ref != path and ref.is_relative_to(project))
                auth.safe_path(ref, existing=True)
                auth.check(ref.is_file())
            except (ValueError, OSError, TypeError):
                issues.append("unresolved_or_unsafe_xref")
                continue
            graph.add(path, ref)
            queue.append(ref)
    try:
        graph.prepare()
    except CycleError:
        issues.append("circular_xref")
    return records, sorted(set(issues))


def _writable(path):
    # Check actual write access without changing any bytes, ACLs or file attributes.
    with auth.safe_path(path, existing=True).open("r+b"):
        pass


def dimension(reactors, duct):
    peers = reactors.get(duct, [])
    if len(peers) != 1 or peers[0] == duct or reactors.get(peers[0]) != [duct]:
        return None
    label = peers[0]
    if any((label in refs or duct in refs) for h, refs in reactors.items() if h not in (duct, label)):
        return None
    return label


def package(source, generation=None):
    """No CAD, shell commands supplied by users, arbitrary output names or overwrites."""
    auth.check(generation in (None, "20V10", "30V1"), "请选择源图的天正对象代际。")
    source = Path(source)
    grant = auth.require_project(source=source)
    records, issues = _graph(source, grant)
    if grant.native:
        import cad_runtime
        native = cad_runtime.select(True)
        if not generation:
            issues.append("source_generation_unconfirmed")
        elif native.hvac.generation != generation:
            issues.append("cross_generation_unverified")
    job_id = "native-" + secrets.token_hex(12)
    folder = auth.safe_path(Path(grant.output) / job_id)
    auth.require_project(output=folder, binding=grant.binding)
    folder.mkdir(exist_ok=False)
    bundle = folder / "drawings"
    project = Path(grant.project)
    main_rel = source.relative_to(project).as_posix()
    manifest = {}
    for path, (key, data) in records.items():
        rel = path.relative_to(project)
        dest = auth.safe_path(bundle / rel)
        auth.require_project(source=path, output=dest, binding=grant.binding)
        dest.parent.mkdir(parents=True, exist_ok=True)
        auth._copy_new(path, dest, key)
        _writable(dest)
        manifest[rel.as_posix()] = key
    main = bundle / main_rel
    for path, (key, _) in records.items():
        auth.check(_source(path) == key == _source(bundle / path.relative_to(project)))
    auth.require_project(source=source, output=main, binding=grant.binding)
    data = records[source][1]
    if not grant.native:
        issues.append("native_authorization_missing")
    if data and "TCH_DBHVACDUCT" not in data["native"].values():
        issues.append("no_supported_duct_trial")
    report = dict(status="unverified", deliverable_eligible=False, job_id=job_id, main=str(main),
                  format="AC1032", file_write_access=True, byte_identical=True, source_unchanged=True,
                  native_edit_verified=False, linked_edit_verified=False, generation=generation, sha256=manifest[main_rel],
                  native_records=len(data["native"]) if data else None, files=manifest,
                  runtime_id=grant.runtime_id, issues=issues, engineering_approved=False)
    if not issues:
        # Bind the exact approved saved source AND every independently copied dependency.
        auth.check(BASE == auth.ROOT)
        job = auth.safe_path(auth.ROOT / "runs" / job_id)
        ducts = sorted(h for h, cls in data["native"].items() if cls == "TCH_DBHVACDUCT")
        pairs = [(h, dimension(data["reactors"], h)) for h in ducts]
        duct, tag = next(((h, tag) for h, tag in pairs if data["native"].get(tag) == "TCH_HVACDIMENSION"),
                         (ducts[0], None))
        plan = dict(op="native_delivery_trial", files=manifest, main=main_rel, source_path=str(source), generation=generation,
                    runtime_id=grant.runtime_id, duct=duct, dimension=tag,
                    field="Hvac_R2" if tag else "Hvac_R27", delta=1)
        stage = ExecutionGate.stage_plan(job, source, plan, CONFIRM_PREPARE, project_binding=grant.binding,
                                         user_prepare_confirm=True)
        auth.check(stage["source_sha256"] == report["sha256"])
        report.update(status="awaiting_native_trial", review_sha256=stage["review_sha256"],
                      trial=dict(handle=duct, dimension=tag, field=plan["field"], delta=1, scope="sacrificial_copy_only"))
    once_json(auth.safe_path(folder / "candidate.json"), report)
    return report


def reviewed(job_id, review_sha256):
    auth.check(re.fullmatch(r"native-[a-f0-9]{24}", job_id) and auth.ROOT == BASE)
    job = auth.safe_path(auth.ROOT / "runs" / job_id, existing=True)
    plan, review, _ = ExecutionGate.load_verified_staged_plan(job, review_sha256)
    source = Path(plan["source_path"])
    auth.check(plan["op"] == "native_delivery_trial" and _relative(plan["main"]).name == source.name and
               plan["field"] == ("Hvac_R2" if plan["dimension"] else "Hvac_R27") and plan["delta"] == 1 and
               re.fullmatch(r"[A-F0-9]+", plan["duct"]) and review.get("grant_binding"))
    grant = auth.require_project(source=source, binding=review["grant_binding"], native=True)
    bundle = Path(grant.output) / job_id / "drawings"
    main = bundle / _relative(plan["main"])
    import cad_runtime
    auth.check(Path(grant.project) / _relative(plan["main"]) == source)
    auth.check(plan["generation"] == cad_runtime.select(True).hvac.generation)
    auth.check(plan["runtime_id"] == grant.runtime_id and plan["files"][plan["main"]] == plan["source_sha256"])
    check_files(plan, grant, bundle)
    _writable(main)
    return job, plan, grant, bundle


def check_files(plan, grant, bundle):
    for rel, key in plan["files"].items():
        src = Path(grant.project) / _relative(rel)
        dest = bundle / _relative(rel)
        auth.require_project(source=src, output=dest, binding=grant.binding, native=True)
        auth.check(_source(src) == key == _source(dest), "原图、主图或外参已变化。")


def status(job_id):
    """Never treat a project-supplied JSON file as evidence or as a write grant."""
    auth.check(re.fullmatch(r"native-[a-f0-9]{24}", job_id))
    grant = auth.require_project()
    job = auth.safe_path(auth.ROOT / "runs" / job_id)
    if not (job / "receipt.json").exists():
        return dict(status="unknown" if (job / "attempt.json").exists() else "unverified",
                    deliverable_eligible=False, can_retry=False)
    # The trusted receipt digest is kept in the engine's decision store.
    receipt = auth.safe_path(job / "receipt.json", existing=True)
    key = auth.delivery_key(grant, job_id)
    auth.check(auth.digest(receipt) == key)
    result = read_json(receipt)
    _, plan, active, _ = reviewed(job_id, result["review_sha256"])
    auth.check(active == grant and result["runtime_id"] == grant.runtime_id and
               result["sha256"] == plan["source_sha256"] and auth.digest(receipt) == key)
    from native_acceptance import compare
    snapshots = []
    for name in ("before", "main", "changed", "reopened"):
        path = auth.safe_path(job / (name + ".json"), existing=True)
        auth.check(auth.digest(path) == result["snapshots"][name])
        snapshots.append(read_json(path))
    proof = compare(*snapshots, plan["duct"])
    auth.check(all(result[k] == value for k, value in proof.items()) and
               result["deliverable_eligible"] is proof["linked_edit_verified"])
    auth.check(_source(job / "trial" / _relative(plan["main"])) == result["trial_sha256"])
    return result
