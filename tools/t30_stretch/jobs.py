"""No desktop until a separate, explicit approval and per-process, per-boot, per-manifest handoff."""

from pathlib import Path
import sys
import os
import hmac
import secrets
import time
import re
import json
import subprocess
from eng import require, BASE
from hvac_stage.store import regular, sha, closed
from t30_local import live
from t30_local.jobs import once
from t30_engine import jobs as branch, checks
from t30_project.jobs import item, read, listing
from t30_project.desktop import issuing_process
from . import guard, commands, VERSION
from .evidence import build, comparison, verify_frame, fp, SEED, PLAN, JOB, REF, REF_HASH

HERE = Path(__file__).resolve().parent
BASE_FILES = {"manifest.json", "review.json", "base.dwg", "plan.json"}
ARTIFACTS = {
    "attempt.json",
    "consumed.json",
    "work.dwg",
    "result.dwg",
    "before.json",
    "changed.json",
    "reopened.json",
    "selected.json",
    "session.json",
    "journal.jsonl",
    *commands.OUTPUT.values(),
}
EXEC = "H15_LICENSED_EXCLUSIVE_3PORT_SHIFT_COPY"
PREPARE = "H15_PREPARE_3PORT_SHIFT_COPY"
REVIEW = "63c09c84d73a45971ca573985419f7cf2a11fee43a21931b3f6bb679aa698d2e"
SECRET = secrets.token_bytes(32)
PHASES = [
    "admitted",
    "copy",
    "open_write",
    "before",
    "stretch",
    "measured",
    "changed",
    "save",
    "close_saved",
    "open_readonly",
    "reopened",
    "water",
    "air",
    "selected",
    "close_readonly",
    "empty",
    "disk_verified",
    "result",
]


def folder(job):
    require(job == JOB, "非指定的三端试件")
    root = BASE / "runs" / JOB
    for p in (BASE, BASE / "runs", root):
        require(
            p.resolve() == p
            and not p.is_junction()
            and not p.is_symlink()
            and (not os.path.lexists(p) or p.is_dir() and not p.lstat().st_file_attributes & 1024),
            "任务路径冲突",
        )
    return root


def baseline(root, t):
    require(
        t.case == "h15"
        and t.review["review_sha256"]
        == REVIEW
        == fp({k: v for k, v in t.review.items() if k != "review_sha256"})
        and t.plan["plan_sha256"] == PLAN
        and sha(regular(t.m["path"])) == SEED == sha(item(root, "base.dwg"))
        and not t.m["path"].samefile(root / "base.dwg")
        and sha(regular(REF)) == REF_HASH,
        "基准、历史证据或工作副本变化",
    )


def manifest(root):
    return dict(
        version=VERSION,
        job_id=JOB,
        source_sha256=SEED,
        plan_sha256=PLAN,
        review_sha256=REVIEW,
        files={k: sha(item(root, k)) for k in sorted(BASE_FILES - {"manifest.json"})},
    )


def verify(job):
    root = folder(job)
    require(root.is_dir() and BASE_FILES <= listing(root), "工作包缺件")
    t = build("h15")
    baseline(root, t)
    require(
        read(root, "manifest.json") == manifest(root)
        and fp(read(root, "plan.json")) == fp(t.plan)
        and fp(read(root, "review.json")) == fp(t.review),
        "试移预案或摘要不符",
    )
    return root, t


def prior():
    s = branch.status(branch.JOB)
    require(
        s.get("state") == "verified_copy"
        and s.get("verified_output") is True
        and s["plan_sha256"] == branch.PLAN
        and len(s["receipt"]["selected"]) == 36
        and s["receipt"]["full_record_review"]["disk_matches"],
        "先完成独立 H14 实测验收，不能共用批准或会话证明",
    )
    return fp(s["receipt"])


def stage(expected_sha256, plan_sha256, review_sha256, confirmation):
    require(
        confirmation == PREPARE
        and expected_sha256 == SEED
        and plan_sha256 == PLAN
        and review_sha256 == REVIEW
        and HERE == BASE / "tools/t30_stretch",
        "非本项已锁定计划或不是部署版本",
    )
    branch.validate_installation()
    root = folder(JOB)
    if os.path.lexists(root):
        return status(JOB)
    t = build("h15")
    require(t.review["review_sha256"] == REVIEW, "预案变化")
    root.mkdir(exist_ok=False)
    folder(JOB)
    branch.copy_new(t.m["path"], root / "base.dwg", SEED)
    once(root / "review.json", t.review)
    once(root / "plan.json", t.plan)
    once(root / "manifest.json", manifest(root))
    return status(JOB)


def snapshot(t, record, name):
    require(
        name in ("before", "changed", "reopened", "selected")
        and set(record) == {"frame", "text", "lengths"},
        "回读阶段不明",
    )
    review = verify_frame(t.m, t.plan, t.target, record["frame"], name != "before")
    review["text_count"] = checks.check_text(t.m, {"labels": {}}, record["text"], False)
    for h, r in record["text"].items():
        require(checks.close_xyz(t.m["rows"][h]["point"], r["point"], 0.00001), "普通标牌位移 " + h)
    review["lengths"] = checks.length_check(record["frame"], record["lengths"])
    require(
        record["lengths"]
        == {h: r["fields"]["R28"] for h, r in t.disk["rows"].items() if r["kind"] == "reducer"},
        "变径长度变化",
    )
    return review


def assert_envelope(attempt):
    closed(
        attempt,
        [
            "version",
            "job_id",
            "pid",
            "stamp",
            "source_sha256",
            "plan_sha256",
            "review_sha256",
            "manifest_sha256",
            "prior_receipt",
            "issued_ms",
            "nonce",
            "seal",
            "parent_pid",
            "parent_started",
        ],
    )
    live.pid_ok(attempt["pid"])
    require(
        attempt["version"] == VERSION
        and attempt["job_id"] == JOB
        and attempt["source_sha256"] == SEED
        and attempt["plan_sha256"] == PLAN
        and attempt["review_sha256"] == REVIEW
        and type(attempt["issued_ms"]) is int
        and type(attempt["stamp"]) is int
        and attempt["stamp"] > 0
        and all(
            re.fullmatch("[0-9a-f]{64}", attempt[n])
            for n in ("manifest_sha256", "prior_receipt", "nonce", "seal")
        )
        and type(attempt["parent_pid"]) is int
        and attempt["parent_pid"] > 0
        and type(attempt["parent_started"]) in (float, int)
        and attempt["parent_started"] > 0,
        "授权试验身份缺失",
    )


def validate_trace(root, attempt, t, new):
    lines = [
        json.loads(line)
        for line in regular(root / "journal.jsonl", 24000).read_text("utf8").splitlines()
    ]
    require(
        [rec["phase"] for rec in lines] == PHASES
        and all(type(rec["ns"]) is int and rec["nonce"] == attempt["nonce"] for rec in lines)
        and all(a["ns"] <= b["ns"] for a, b in zip(lines, lines[1:]))
        and lines[0]["ns"] >= attempt["issued_ms"] * 1000000,
        "操作阶段、次序或身份异常",
    )
    for line in lines:
        stage = line["phase"]
        if stage in commands.OUTPUT:
            require(
                line["command_sha256"] == fp(commands.expression(stage))
                and line["evidence_sha256"] == sha(item(root, commands.OUTPUT[stage])),
                "操作计划或选集回执错位",
            )
        if stage in ("before", "changed", "reopened", "selected"):
            require(line["evidence_sha256"] == sha(item(root, stage + ".json")), "回读证据错位")
        if stage in ("close_saved", "open_readonly", "disk_verified", "result"):
            require(line["sha256"] == new, "保存、重开或发布文件不一致")
    return len(lines)


def report(root, t):
    names = listing(root)
    required = BASE_FILES | ARTIFACTS
    require(
        required <= names <= required | {"work.bak", "receipt.json"}, "存在异常、中断、遗漏或未知文件"
    )
    attempt = read(root, "attempt.json")
    assert_envelope(attempt)
    baseline(root, t)
    require(
        attempt == read(root, "consumed.json")
        and attempt["manifest_sha256"] == sha(item(root, "manifest.json"))
        and read(root, "manifest.json") == manifest(root)
        and attempt["prior_receipt"] == prior(),
        "执行、前序或工作包不一致",
    )
    candidate = item(root, "result.dwg")
    key = sha(candidate)
    work = item(root, "work.dwg")
    require(key != SEED and key == sha(work) and not candidate.samefile(work), "成果不是独立同版副本")
    session = read(root, "session.json")
    require(
        session["pid"] == attempt["pid"]
        and session["host_started"] == attempt["stamp"]
        and session["read_only_reopen"] is True
        and session["saved"] is True
        and session["documents_before"] == session["documents_after"] == session["dbmod_saved"] == 0
        and session["dbmod_reopened"] in (0, 4)
        and session["dbmod_selected"] in (0, 4)
        and session["result_sha256"] == key,
        "缺保存、重开或空会话证据",
    )
    count = validate_trace(root, attempt, t, key)
    review = {}
    seen = {}
    for stage in ["before", "changed", "reopened", "selected"]:
        row = read(root, stage + ".json")
        review[stage] = snapshot(t, row, stage)
        seen[stage] = fp(row)
    require(
        seen["changed"] == seen["reopened"] == seen["selected"] != seen["before"],
        "重开前后或选集后记录不同",
    )
    sets = {
        k: commands.parse(item(root, name).read_bytes(), k, t.review["expected_selection"])
        for k, name in commands.OUTPUT.items()
    }
    require(set(sets["air"]) & set(sets["water"]) == {"137"}, "选集交集无效")
    checked = comparison(t, str(candidate), key)
    require(checked["disk_matches"], "结果实值或保护集不匹配")
    baseline(root, t)
    proof = {name: sha(item(root, name)) for name in sorted(required)}
    require(
        proof["work.dwg"] == proof["result.dwg"] == key and not os.path.lexists(root / "failure.json"),
        "发布时底本变化",
    )
    return dict(
        job_id=JOB,
        source_sha256=SEED,
        plan_sha256=PLAN,
        review_sha256=REVIEW,
        result_sha256=key,
        prior_h14=attempt["prior_receipt"],
        checked=review,
        sets=sets,
        trace_count=count,
        entity_review=checked,
        files=proof,
        source_unchanged=True,
        reopen_verified=True,
        engineering_approved=False,
        annotation_updated=False,
        scope="单台试件的字段、双选集、三端同轴位移和重开；不是任意盘管重接或工程合格。",
    )


def status(job_id):
    root = folder(job_id)
    result = dict(
        job_id=JOB,
        source_sha256=SEED,
        plan_sha256=PLAN,
        review_sha256=REVIEW,
        verified_output=False,
        allow_retry=False,
        can_write=False,
    )
    if not os.path.lexists(root):
        return result | dict(state="not_prepared")
    try:
        _, t = verify(job_id)
        names = listing(root)
        require(BASE_FILES <= names, "缺初始文件")
        state = "staged" if names == BASE_FILES else "started_or_unknown"
        if "journal.jsonl" in names:
            try:
                result["last_step"] = json.loads(
                    item(root, "journal.jsonl").read_text("utf8").splitlines()[-1]
                )["phase"]
            except (IndexError, ValueError, KeyError):
                result["last_step"] = "unconfirmed"
        if "failure.json" in names:
            state = "stopped_check_files"
            result["failed"] = True
        elif "receipt.json" in names:
            receipt = report(root, t)
            require(
                fp(receipt) == fp(read(root, "receipt.json"))
                and not os.path.lexists(root / "failure.json"),
                "证据与回执不一致",
            )
            state = "verified_copy"
            result.update(verified_output=True, receipt=receipt, result=str(root / "result.dwg"))
        return result | dict(state=state)
    except Exception as exc:
        return result | dict(
            state="integrity_conflict",
            reason=str(exc)[:150] if isinstance(exc, ValueError) else "现场状态未知，禁止重发",
        )


def challenge(data):
    return hmac.digest(SECRET, fp(data).encode("ascii"), "sha256").hex()


def permit(job_id, review_sha256, expected_pid):
    require(
        job_id == JOB and review_sha256 == REVIEW and HERE == BASE / "tools/t30_stretch",
        "非本次部署试验",
    )
    branch.validate_installation()
    root, t = verify(job_id)
    require(listing(root) == BASE_FILES, "非初始任务，禁止重发")
    previous = prior()
    stamp = guard.admit(expected_pid)
    baseline(root, t)
    require(
        listing(root) == BASE_FILES and read(root, "manifest.json") == manifest(root), "检查时任务变化"
    )
    payload = dict(
        version=VERSION,
        job_id=JOB,
        pid=expected_pid,
        stamp=stamp,
        source_sha256=SEED,
        plan_sha256=PLAN,
        review_sha256=REVIEW,
        manifest_sha256=sha(item(root, "manifest.json")),
        prior_receipt=previous,
        issued_ms=time.time_ns() // 1_000_000,
    )
    return dict(
        fresh_challenge=payload,
        challenge_sha256=challenge(payload),
        valid_seconds=90,
        can_write=False,
        scope="非许可；须另获本次移位、独占、保存关闭副本、重开及风水双选集授权。",
    )


def validate_challenge(root, d, key, pid):
    closed(
        d,
        [
            "version",
            "job_id",
            "pid",
            "stamp",
            "source_sha256",
            "plan_sha256",
            "review_sha256",
            "manifest_sha256",
            "prior_receipt",
            "issued_ms",
        ],
    )
    live.pid_ok(pid)
    require(
        isinstance(key, str)
        and re.fullmatch("[0-9a-f]{64}", key)
        and hmac.compare_digest(challenge(d), key)
        and d["job_id"] == JOB
        and d["version"] == VERSION
        and d["pid"] == pid
        and d["source_sha256"] == SEED
        and d["plan_sha256"] == PLAN
        and d["review_sha256"] == REVIEW
        and type(d["issued_ms"]) is int
        and d["manifest_sha256"] == sha(item(root, "manifest.json"))
        and listing(root) == BASE_FILES
        and guard.process_stamp(pid) == d["stamp"]
        and 0 <= time.time_ns() // 1000000 - d["issued_ms"] <= 90000,
        "挑战不匹配、会话变化或任务已执行",
    )


def handoff(attempt, secret, root):
    assert_envelope(attempt)
    public = {
        k: v for k, v in attempt.items() if k not in ("parent_pid", "parent_started", "seal", "nonce")
    }
    require(
        type(secret) is str
        and re.fullmatch("[0-9a-f]{64}", secret)
        and hmac.compare_digest(attempt["seal"], fp([secret, public, attempt["nonce"]]))
        and issuing_process(attempt["parent_pid"], attempt["parent_started"])
        and attempt["manifest_sha256"] == sha(item(root, "manifest.json"))
        and guard.process_stamp(attempt["pid"]) == attempt["stamp"]
        and attempt["prior_receipt"] == prior()
        and 0 <= time.time_ns() // 1000000 - attempt["issued_ms"] <= 240000,
        "无有效父进程或工作包、会话变化",
    )


def dispatch(job_id, review_sha256, expected_pid, fresh_challenge, challenge_sha256, confirmation):
    require(
        HERE == BASE / "tools/t30_stretch"
        and confirmation == EXEC
        and review_sha256 == REVIEW
        and job_id == JOB,
        "须另有三端原生试件的具体批准",
    )
    live.pid_ok(expected_pid)
    branch.validate_installation()
    root = folder(job_id)
    d = fresh_challenge
    validate_challenge(root, d, challenge_sha256, expected_pid)
    _, t = verify(job_id)
    require(prior() == d["prior_receipt"] and guard.admit(expected_pid) == d["stamp"], "H14 或会话变化")
    import psutil

    secret = secrets.token_hex(32)
    nonce = secrets.token_hex(32)
    attempt = d | dict(
        nonce=nonce,
        parent_pid=os.getpid(),
        parent_started=psutil.Process().create_time(),
        seal=fp([secret, d, nonce]),
    )
    assert_envelope(attempt)
    baseline(root, t)
    validate_challenge(root, d, challenge_sha256, expected_pid)
    once(root / "attempt.json", attempt)
    try:
        worker = regular(HERE / "worker.py")
        res = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(worker)],
            input=json.dumps(dict(attempt=attempt, handoff=secret), allow_nan=False).encode("ascii"),
            capture_output=True,
            cwd=BASE,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=620,
        )
        require(res.returncode == 0 and json.loads(res.stdout).get("ok") is True, "执行未确认")
        out = status(job_id)
        require(out.get("verified_output") is True, "回执未核实")
        return out
    except Exception as exc:
        if not os.path.lexists(root / "receipt.json") and not os.path.lexists(root / "failure.json"):
            once(
                root / "failure.json",
                dict(error=type(exc).__name__, reason="执行未完成或未确认，禁止重发"),
            )
        raise ValueError("未获成功证据，仅查 t30_shift_status，保留现场，禁止重发") from exc
