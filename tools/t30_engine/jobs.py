"""One branch experiment per fixed plan. Staging never opens CAD; failed actions cannot be replayed."""

from pathlib import Path
import os
import sys
import json
import subprocess
import uuid
import re
import shutil
import time
from eng import BASE, require
from hvac_stage.store import decode, sha, regular
from t30_local import model, live
from t30_local.jobs import once, read_job
from t30_checkpoint import retired
from .versions import source
from .resize import draft
from .checks import disk_check, validate_snapshot, frame_check

SEED = "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482"
PLAN = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"
ALLOWED = "H14_EXCLUSIVE_BRANCH_COPY"
JOB = "branch-" + PLAN[:32]
RUNS = BASE / "runs"
HERE = Path(__file__).resolve().parent
EVIDENCE = (
    "attempt.json",
    "consumed.json",
    "before.json",
    "changed.json",
    "unselected.json",
    "reopened.json",
    "selection.txt",
    "session.json",
    "journal.jsonl",
    "checkpoints.jsonl",
    "result.dwg",
)


def spec():
    m = source("h13-04", SEED)
    p, want = draft(m, "air")
    require(
        p["plan_sha256"] == PLAN
        and not p["blocking"]
        and len(p["edits"]) == 29
        and len(p["derived_lengths"]) == 1
        and len(p["labels"]) == 4,
        "仅接受已锁定的三办公室 H14 计划",
    )
    return m, p, want


def directory(job):
    require(job == JOB, "未登记的联动任务")
    r = RUNS / job
    for t in (BASE, RUNS, r):
        require(t.resolve() == t and not t.is_junction() and not t.is_symlink(), "不可用的路径")
    return r


def copy_new(src, dest, expected):
    require(sha(regular(src)) == expected, "副本来源变化")
    with src.open("rb") as inp, dest.open("xb") as out:
        shutil.copyfileobj(inp, out)
        out.flush()
        os.fsync(out.fileno())
    require(
        sha(regular(dest)) == expected and not src.samefile(dest) and dest.stat().st_nlink == 1,
        "不是独立副本",
    )


def stage(expected_sha256, plan_sha256):
    require(expected_sha256 == SEED and plan_sha256 == PLAN, "不属于当前批准预案，核对试件及计划")
    root = directory(JOB)
    retired.require_new(root)
    if root.exists():
        return status(JOB)
    m, p, want = spec()
    root.mkdir(exist_ok=False)
    directory(JOB)
    copy_new(m["path"], root / "base.dwg", SEED)
    once(root / "plan.json", p)
    once(root / "projection.json", want)
    once(
        root / "manifest.json",
        dict(
            job_id=JOB,
            source_sha256=SEED,
            plan_sha256=PLAN,
            files={n: sha(regular(root / n)) for n in ("base.dwg", "plan.json", "projection.json")},
        ),
    )
    return status(JOB)


def verified(job):
    root = directory(job)
    m, p, want = spec()
    manifest = read_job(root, "manifest.json")
    require(
        manifest
        == dict(
            job_id=JOB,
            source_sha256=SEED,
            plan_sha256=PLAN,
            files={n: sha(regular(root / n)) for n in ("base.dwg", "plan.json", "projection.json")},
        )
        and manifest["files"]["base.dwg"] == SEED
        and (root / "base.dwg").stat().st_nlink == 1,
        "副本或任务摘要错误",
    )
    for name, value in [("plan.json", p), ("projection.json", want)]:
        require(
            model.fingerprint(read_job(root, name)) == model.fingerprint(value),
            "任务与重算不同 " + name,
        )
    return root, m, p, want


def fresh(root):
    return {p.name for p in root.iterdir()} == {
        "manifest.json",
        "plan.json",
        "projection.json",
        "base.dwg",
    }


def report(root, m, p, want):
    require(not (root / "failure.json").exists(), "任务已中止，不承认结果")
    attempt = read_job(root, "attempt.json")
    consumed = read_job(root, "consumed.json")
    session = read_job(root, "session.json")
    from t30_checkpoint.ledger import check_session

    check_session(session, attempt)
    live.pid_ok(attempt["pid"])
    require(
        consumed == attempt
        and attempt["plan_sha256"] == PLAN
        and attempt["job"] == JOB
        and session["pid"] == attempt["pid"]
        and session["documents_before"] == session["documents_after"] == 0
        and session["read_only_reopen"] is True
        and session["saved"] is True
        and session["dbmod_saved"] == 0
        and session["dbmod_reopened"] in (0, 4),
        "缺授权执行凭证或会话不符",
    )
    readings = {n: read_job(root, n + ".json") for n in ("before", "changed", "unselected", "reopened")}
    measurements = {n: validate_snapshot(m, p, want, r, n != "before") for n, r in readings.items()}
    frame_check(readings["changed"]["frame"], readings["reopened"]["frame"], 0.00001)
    require(
        readings["changed"]["lengths"] == readings["reopened"]["lengths"]
        and readings["changed"]["text"] == readings["reopened"]["text"],
        "重开前后不一致",
    )
    changed_lengths = {
        h for h, v in readings["before"]["lengths"].items() if v != readings["reopened"]["lengths"][h]
    }
    require(changed_lengths == {"1D7"}, "非计划变径长度变化")
    selected = selection_read(regular(root / "selection.txt", 4096).read_bytes(), want)
    result = regular(root / "result.dwg")
    new = sha(result)
    require(
        new != SEED
        and session["result_sha256"] == new == sha(regular(root / "work.dwg"))
        and sha(regular(m["path"])) == SEED
        and result.stat().st_nlink == 1,
        "图纸指纹不匹配",
    )
    disk = disk_check(m, p, model.disk_index(result, new))
    from t30_stretch.h14 import receipt

    full = receipt(root, attempt, m, p, want, result, new, readings)
    return dict(
        job=JOB,
        source_sha256=SEED,
        plan_sha256=PLAN,
        result_sha256=new,
        checked=measurements,
        disk=disk,
        selected=selected,
        files={n: sha(regular(root / n)) for n in EVIDENCE},
        full_record_review=full,
        source_unchanged=True,
        engineering_clearance=False,
        scope="仅校验此副本的已读字段、XTXZ 选集和可读图面，不是设计审查",
    )


def selection_read(data, want):
    text = data.decode("ascii").strip()
    require(re.fullmatch(r'9\s+(?:"[A-F0-9]+"\s+){36}DONE', text), "不完整的天正选集或基准未重置")
    handles = re.findall(r'"([A-F0-9]+)"', text)
    require(len(set(handles)) == 36 and set(handles) == want.keys(), "系统选择不完整或选到其他对象")
    return sorted(handles)


def status(job_id):
    root, m, p, want = verified(job_id)
    out = dict(
        job_id=job_id,
        folder=str(root),
        source_sha256=SEED,
        plan_sha256=PLAN,
        state="staged" if fresh(root) else "started_or_unknown",
        verified_output=False,
        allow_retry=False,
    )
    if retired.archived(root):
        out.update(execution_retired=True, can_stage=False, can_write=False)
        try:
            from t30_checkpoint.ledger import progress
            from .desktop import write_sequence

            evidence = retired.details(root)
            failure = read_job(root, "failure.json")
            rows = regular(root / "journal.jsonl", 500000).read_text("utf8").splitlines()
            require(bool(rows) and retired.details(root) == evidence, "中止证据读取时变化")
            prior_progress = progress(root, (m, p, want, write_sequence(p, m)))
            require(not prior_progress["checked"] and retired.details(root) == evidence, "检查点变化")
        except (ValueError, OSError, KeyError, TypeError):
            return out | dict(
                state="integrity_conflict",
                retirement=dict(evidence_intact=False),
                reason="中止现场证据不完整或已变化，仍禁止重发",
            )
        return out | dict(
            state="stopped_check_files",
            failure=failure,
            last_step=rows[-1][:520],
            retirement=evidence,
            field_progress=prior_progress,
        )
    if (root / "failure.json").exists():
        out.update(state="stopped_check_files", failure=read_job(root, "failure.json"))
    elif (root / "receipt.json").exists():
        r = report(root, m, p, want)
        require(
            model.fingerprint(read_job(root, "receipt.json")) == model.fingerprint(r), "回执与复核冲突"
        )
        out.update(
            state="verified_copy", verified_output=True, result=str(root / "result.dwg"), receipt=r
        )
    if (root / "journal.jsonl").exists():
        lines = regular(root / "journal.jsonl", 500000).read_text("utf8").splitlines()
        out["last_step"] = lines[-1][:520] if lines else None
        from t30_checkpoint.ledger import progress
        from .desktop import write_sequence

        out["field_progress"] = progress(root, (m, p, want, write_sequence(p, m)))
    return out


def apply(job_id, plan_sha256, expected_pid, confirmation):
    live.pid_ok(expected_pid)
    require(confirmation == ALLOWED and plan_sha256 == PLAN and job_id == JOB, "非指定独占试验")
    require(HERE == BASE / "tools/t30_engine", "仅限部署版本执行")
    validate_installation()
    root, m, p, want = verified(job_id)
    retired.require_new(root)
    require(fresh(root), "已有执行痕迹。只查状态，不得重发")
    from t30_stretch.h14 import preflight

    extra = preflight(root, m, p, expected_pid)
    attempt = dict(
        **extra,
        pid=expected_pid,
        nonce=uuid.uuid4().hex,
        job=job_id,
        plan_sha256=PLAN,
        started=time.time_ns(),
    )
    from t30_checkpoint.ledger import seal

    attempt, secret = seal(attempt)
    once(root / "attempt.json", attempt)
    try:
        worker = regular(HERE / "worker.py")
        req = json.dumps(dict(attempt=attempt, secret=secret), allow_nan=False).encode()
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(worker)],
            input=req,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            cwd=BASE,
            timeout=360,
        )
        require(result.returncode == 0, "执行未确认，查看现场和记录，不得重发")
        data = json.loads(result.stdout.decode("utf-8-sig"))
        require(data.get("ok") is True, data.get("reason", "结果不明"))
    except Exception as exc:
        if not (root / "receipt.json").exists() and not (root / "failure.json").exists():
            once(
                root / "failure.json",
                dict(
                    error=type(exc).__name__,
                    reason=str(exc)[:300] if isinstance(exc, ValueError) else "执行未确认，禁止重发",
                ),
            )
        raise ValueError("未确认完成；先查 t30_engine_status，保留现场，禁止重发") from exc
    return status(job_id)


def validate_installation():
    manifest = decode(regular(BASE / "validation/releases/flow-1_18-20261214/installed.json"))
    core = {n: v for n, v in manifest.items() if n.startswith(("tools/", "cases/"))}
    require(
        len(core) == 169
        and all(
            "tools/t30_dimchain/" + name + ".py" in core
            for name in ("__init__", "bridge", "core", "primitive", "reader")
        )
        and all(
            "tools/t30_multizone/" + name + ".py" in core
            for name in (
                "__init__",
                "bridge",
                "reader",
                "control",
                "analysis",
                "pressure",
                "project",
                "handoff",
            )
        )
        and all(
            "tools/t30_notes/" + name in core
            for name in (
                "__init__.py",
                "bridge.py",
                "codec.py",
                "query.py",
                "reader.py",
                "store.py",
                "notes.ps1",
            )
        )
        and all(
            "tools/t30_circuit/" + name + ".py" in core
            for name in ("__init__", "bridge", "graph", "impact", "reader", "trace", "views")
        )
        and "tools/t30_project/host_identity.py" in core
        and "tools/t30_project/jobs.py" in core
        and "tools/t30_checkpoint/retired.py" in core
        and "tools/t30_engine/jobs.py" in core
        and all(
            "tools/t30_checkpoint/" + f in core
            for f in ("__init__.py", "ledger.py", "prefix.py", "contract.py", "declarations.ps1")
        )
        and all(
            n in core
            for n in (
                "tools/t30_stretch/worker.py",
                "tools/t30_stretch/desktop.py",
                "tools/t30_stretch/commands.py",
                "tools/t30_stretch/h14.py",
                "tools/t30_engine/desktop.py",
            )
        )
        and "tools/t30_engine/worker.py" in core
        and "tools/hvac_stage/bridge.py" in core
        and "tools/server.py" in core,
        "缺正式发布清单",
    )
    # The aggregate pin excludes this file to avoid a self-referential hash. Its own
    # manifest entry is checked against the live source in the same loop below.
    require(
        model.fingerprint({n: h for n, h in core.items() if n != "tools/t30_engine/jobs.py"})
        == "c457888fa3d030c53a7b1256a03e4d032e00c8aa93ab2ef7dd03507aad3c6850",
        "执行依赖集合与本版不符",
    )
    for n, expected in core.items():
        require(sha(regular(BASE / n)) == expected, "部署依赖已变，禁止实写 " + n)
