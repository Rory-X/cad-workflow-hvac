"""Only one desktop attempt per physical change. All CAD access is isolated in a hidden child worker."""

from pathlib import Path
import os
import re
import sys
import json
import time
import uuid
import secrets
import hmac
import subprocess
from eng import require, BASE
from hvac_stage.store import sha, regular, decode, closed
from t30_local import model, live
from t30_local.jobs import once
from t30_engine.jobs import copy_new, validate_installation
from t30_intent import scene
import workspace_auth as access
from . import intake, records, evidence, VERSION
from .host_identity import process_stamp as process_stamp

RUNS = BASE / "runs"
# Short-lived capability bound to the issuing stdio process. Never serialized to the job manifest.
_SECRET = secrets.token_bytes(32)


def challenge_digest(d):
    return hmac.digest(_SECRET, model.fingerprint(d).encode("ascii"), "sha256").hex()


HERE = Path(__file__).resolve().parent
JOB_RE = r"project-[0-9a-f]{40}"
BASE_FILES = {"base.dwg", "request.json", "review.json", "manifest.json"}
ARTIFACTS = (
    "attempt.json",
    "consumed.json",
    "before.json",
    "changed.json",
    "reopened.json",
    "session.json",
    "work.dwg",
    "result.dwg",
    "journal.jsonl",
)


def folder(job, exists=True):
    require(type(job) is str and re.fullmatch(JOB_RE, job), "非法项目任务编号")
    p = RUNS / job
    for t in (BASE, RUNS, p):
        require(
            t.resolve() == t and not t.is_symlink() and not t.is_junction(),
            "拒绝链接、重解析或路径变化",
        )
    require(not exists or p.is_dir(), "任务不存在")
    return p


def item(root, name):
    p = regular(root / name, 16 * 1024**2 if not name.endswith(".dwg") else 64 * 1024**2)
    require(p.stat().st_nlink == 1, "任务不接受硬链接")
    return p


def read(root, name):
    return decode(item(root, name))


def listing(root):
    names = set()
    for p in root.iterdir():
        require(
            not p.is_symlink() and not p.is_junction() and p.is_file() and p.stat().st_nlink == 1,
            "任务出现链接、目录或非法文件",
        )
        names.add(p.name)
    return names


def manifest(root, review):
    names = BASE_FILES - {"manifest.json"}
    return dict(
        version=VERSION,
        job_id=root.name,
        source_sha256=review["source_sha256"],
        plan_sha256=review["plan_sha256"],
        review_sha256=review["review_sha256"],
        files={n: sha(item(root, n)) for n in sorted(names)},
    )


def validate_source(s, root):
    p = intake.eligible_source(s.source, s.sha)
    require(
        not p.samefile(item(root, "base.dwg")) and sha(item(root, "base.dwg")) == s.sha,
        "输入基准被替换或指向同一文件",
    )
    return p


def verify(job):
    root = folder(job)
    req = closed(read(root, "request.json"), ["ticket", "plan_sha256", "master", "review_sha256"], ["grant_binding"])
    m = read(root, "manifest.json")
    review = read(root, "review.json")
    require(
        m == manifest(root, review)
        and m["review_sha256"]
        == req["review_sha256"]
        == model.fingerprint({k: v for k, v in review.items() if k != "review_sha256"}),
        "任务清单或预览摘要被改动",
    )
    s, p, raw, want = intake.bind(req["ticket"], req["plan_sha256"], req["master"], True)
    require(
        model.fingerprint(want) == model.fingerprint(review)
        and intake.physical_job(s.sha, p["changes"]) == job
        and want["can_prepare"],
        "输入、意图或影响范围与锁定版本不一致",
    )
    validate_source(s, root)
    return root, s, p, raw, want


def stage(ticket, plan_sha256, review_sha256, confirmation=None, master=None):
    require(confirmation is None or confirmation == intake.ACCEPT, '工作包类型不符')
    require(type(ticket) is dict and type(ticket.get('source')) is str, '请输入本项目图纸')
    grant = access.require_project(source=ticket['source'], native=True)
    model.valid_hash(review_sha256)
    validate_installation()
    s, p, raw, rv = intake.bind(ticket, plan_sha256, master, True)
    require(rv["review_sha256"] == review_sha256, "复核摘要不一致")
    job = intake.physical_job(s.sha, p["changes"])
    root = folder(job, False)
    access.require_project(source=s.source, binding=grant.binding, native=True)
    if os.path.lexists(root):
        check_scope(root, s.source)
        response = status(job)
        require(
            response.get("review_sha256") == review_sha256,
            "物理变更已有不同请求，查原任务，不另开重试 " + job,
        )
        return {**response, "reused": True}
    root.mkdir(exist_ok=False)
    folder(job)
    copy_new(intake.eligible_source(s.source, s.sha), root / "base.dwg", s.sha)
    once(
        root / "request.json",
        dict(ticket=ticket, plan_sha256=plan_sha256, master=master, review_sha256=review_sha256, grant_binding=grant.binding),
    )
    once(root / "review.json", rv)
    once(root / "manifest.json", manifest(root, rv))
    check_scope(root, s.source)
    return {**status(job), "reused": False}


def trace(root, plan):
    data = item(root, "journal.jsonl").read_bytes()
    require(len(data) <= 524288 and data.endswith(b"\n"), "操作记录不完整")
    lines = [json.loads(t) for t in data.decode("utf8").splitlines()]
    events = [v["phase"] for v in lines]
    require(len(lines) < 600, "记录长度异常")
    expect = ["authorized", "work_copy", "open_write", "native_before"]
    ops = []
    for n, e in enumerate(plan["changes"]):
        h = e["handle"]
        key = e["field"]
        idx = len(expect)
        require(idx < len(lines), "缺任务动作记录")
        if events[idx] == "already_target":
            phases = ["already_target"]
        else:
            phases = ["setter", "readback"]
        for j, kind in enumerate(phases):
            v = lines[idx + j]
            require(
                v["phase"] == kind
                and v["handle"] == h
                and v["field"] == key
                and v["value"] == (e["before"] if kind == "setter" else e["after"]),
                "任务动作、顺序或实值不符",
            )
        expect.extend(phases)
        ops.append(phases[0])
    expect.extend(
        [
            "native_changed",
            "save",
            "close_saved",
            "open_readonly",
            "native_reopened",
            "close_readonly",
            "empty_host",
            "disk_check",
            "publish_copy",
        ]
    )
    require(events == expect and ops and ops[0] == "setter", "记录顺序异常或无实测修改")
    return dict(
        events=len(events), setters=ops.count("setter"), observed_already=ops.count("already_target")
    )


def report(state):
    root, s, p, raw, review = state
    names = listing(root)
    allowed = BASE_FILES | set(ARTIFACTS) | {"work.bak", "receipt.json"}
    require(
        names <= allowed and set(ARTIFACTS) <= names and "failure.json" not in names,
        "任务中断、文件缺失或附加内容，拒绝验收",
    )
    attempt = read(root, "attempt.json")
    session = read(root, "session.json")
    live.pid_ok(attempt["pid"])
    key = sha(item(root, "result.dwg"))
    require(
        read(root, "consumed.json") == attempt
        and attempt["job_id"] == root.name
        and attempt["review_sha256"] == review["review_sha256"]
        and attempt["plan_sha256"] == p["plan_sha256"]
        and attempt["release"] == VERSION
        and re.fullmatch("[0-9a-f]{32}", attempt["nonce"])
        and re.fullmatch("[a-f0-9]{64}", attempt["worker_seal"])
        and type(attempt["parent_pid"]) is int
        and attempt["parent_pid"] > 0
        and type(attempt["parent_started"]) in (int, float)
        and attempt["parent_started"] > 0
        and session["pid"] == attempt["pid"]
        and session["host_started"] == attempt["host_started"]
        and session["documents_before"] == session["documents_after"] == 0
        and session["saved"] is True
        and session["dbmod_saved"] == 0
        and session["read_only_reopen"] is True
        and session["dbmod_reopened"] in (0, 4)
        and key == session["result_sha256"] == sha(item(root, "work.dwg")) != s.sha,
        "执行记录、宿主或成果不一致",
    )
    require(not item(root, "result.dwg").samefile(root / "work.dwg"), "结果不是独立副本")
    validate_source(s, root)
    before_hashes = {n: sha(item(root, n)) for n in ARTIFACTS}
    logs = trace(root, p)
    dest = str(root / "result.dwg")
    cand = scene.load(dest, key, need_top=True)
    raw_b = records.scan(dest, key)
    checks = evidence.evidence_check(
        s, cand, p, *[read(root, k + ".json") for k in ("before", "changed", "reopened")], raw, raw_b
    )
    hashes = {n: sha(item(root, n)) for n in ARTIFACTS}
    require(
        sha(item(root, "manifest.json")) == attempt["manifest_sha256"]
        and hashes["result.dwg"] == hashes["work.dwg"] == key
        and hashes == before_hashes
        and manifest(root, review) == read(root, "manifest.json"),
        "任务证据变更",
    )
    validate_source(s, root)
    return dict(
        version=VERSION,
        job_id=root.name,
        source_sha256=s.sha,
        plan_sha256=p["plan_sha256"],
        review_sha256=review["review_sha256"],
        result_sha256=key,
        checks=checks,
        trace=logs,
        files=hashes,
        source_unchanged=True,
        reopened=True,
        selection_verified=False,
        engineering_approved=False,
        scope="本工作副本改动后的读盘、实值回读、重开和供风树检查；未执行 XTXZ 或专业标注同步。",
    )


def status(job_id):
    root = folder(job_id)
    attempted = None
    reason = None
    try:
        names = listing(root)
        attempted = bool(names - BASE_FILES)
        verified = verify(job_id)
    except Exception as exc:
        return dict(
            job_id=job_id,
            state="integrity_conflict",
            attempt_artifacts=attempted,
            verified_output=False,
            allow_retry=False,
            reason=str(exc)[:180] if isinstance(exc, ValueError) else "文件或源版本不完整，禁止重发",
        )
    _, s, p, _, rv = verified
    # A long verification can overlap another process taking the single-use ticket.
    names = listing(root)
    require(BASE_FILES <= names, "工作包文件缺失")
    attempted = bool(names - BASE_FILES)
    state = "started_or_unknown" if attempted else "staged"
    out = dict(
        job_id=job_id,
        folder=str(root),
        plan_sha256=p["plan_sha256"],
        source_sha256=s.sha,
        review_sha256=rv["review_sha256"],
        allow_retry=False,
        deliverable_eligible=False,
        verified_output=False,
        changes=p["changes"],
        can_write=False,
    )
    if "journal.jsonl" in names:
        try:
            lines = item(root, "journal.jsonl").read_bytes().decode("utf8").splitlines()
            out["last_step"] = json.loads(lines[-1])["phase"] if lines else None
        except Exception:
            out["last_step"] = "unconfirmed"
    if "failure.json" in names:
        state = "stopped_check_files"
        out["failure"] = read(root, "failure.json")
    elif "receipt.json" in names:
        try:
            receipt = report(verified)
            require(
                model.fingerprint(receipt) == model.fingerprint(read(root, "receipt.json")),
                "回执与复算不符",
            )
            out.update(verified_output=True, receipt=receipt, result=str(root / "result.dwg"))
            state = "verified_copy"
        except Exception as exc:
            state = "integrity_conflict"
            reason = str(exc)[:180] if isinstance(exc, ValueError) else "回执未核实"
    return {**out, "state": state, "reason": reason}


def check_scope(root, source, *, expected=None):
    binding = read(root, 'request.json').get('grant_binding')
    require(isinstance(binding, str) and (expected is None or binding == expected), '项目授权记录不一致。')
    return access.require_project(source=source, native=True, binding=binding)


def permit(job_id, review_sha256, expected_pid):
    from hvac_stage.resident import call_live

    access.require_project(native=True)
    validate_installation()
    model.valid_hash(review_sha256)
    root, s, p, raw, rv = verify(job_id)
    grant = check_scope(root, s.source)
    require(
        listing(root) == BASE_FILES and rv["review_sha256"] == review_sha256,
        "任务非初始状态或版本不符，不得重发",
    )
    stamp = process_stamp(expected_pid)
    info = call_live()
    require(
        info.get("session_verified") is True
        and info.get("documents") == 0
        and info.get("pid") == expected_pid
        and info.get("elevated") is False
        and stamp == process_stamp(expected_pid),
        "唯一已授权天正、空闲和零文档核验失败",
    )
    require(
        listing(root) == BASE_FILES and read(root, "manifest.json") == manifest(root, rv),
        "会话检查后任务已变",
    )
    now = time.time_ns() // 1_000_000
    payload = dict(
        grant_binding=grant.binding,
        job_id=job_id,
        pid=expected_pid,
        host_started=stamp,
        review_sha256=review_sha256,
        manifest_sha256=sha(item(root, "manifest.json")),
        issued_ms=now,
        plan_sha256=p["plan_sha256"],
        release=VERSION,
    )
    return dict(
        fresh_challenge=payload,
        challenge_sha256=challenge_digest(payload),
        valid_seconds=90,
        changes=p["changes"],
        can_write=False,
        scope="仅确认当前未打开图纸的专用会话，不是许可或用户同意。仅在同一项目授权内有效，90 秒内一次提交。",
    )


def check_challenge(state, d, checksum):
    root, s, p, raw, rv = state
    closed(
        d,
        [
            "job_id",
            "pid",
            "host_started",
            "review_sha256",
            "manifest_sha256",
            "issued_ms",
            "grant_binding",
            "plan_sha256",
            "release",
        ],
    )
    model.valid_hash(checksum)
    model.valid_hash(d["grant_binding"])
    check_scope(root, s.source, expected=d["grant_binding"])
    live.pid_ok(d["pid"])
    require(
        type(d["issued_ms"]) is int
        and 0 <= time.time_ns() // 1_000_000 - d["issued_ms"] <= 90_000
        and hmac.compare_digest(challenge_digest(d), checksum)
        and d["job_id"] == root.name
        and d["release"] == VERSION
        and d["review_sha256"] == rv["review_sha256"]
        and d["plan_sha256"] == p["plan_sha256"]
        and d["manifest_sha256"] == sha(item(root, "manifest.json"))
        and d["host_started"] == process_stamp(d["pid"]),
        "会话确认过期或任务、宿主已变",
    )


def dispatch(job_id, review_sha256, expected_pid, fresh_challenge, challenge_sha256, confirmation=None):
    require((confirmation is None or confirmation == intake.EXEC) and HERE == BASE / 'tools/t30_project',
            '项目工作包的内部执行类型不匹配')
    access.require_project(native=True)
    live.pid_ok(expected_pid)
    model.valid_hash(review_sha256)
    validate_installation()
    intake.cap(fresh_challenge, 4096)
    state = verify(job_id)
    root = state[0]
    require(
        listing(root) == BASE_FILES
        and fresh_challenge["pid"] == expected_pid
        and review_sha256 == fresh_challenge["review_sha256"],
        "拒绝已执行、错版或移机会话",
    )
    check_challenge(state, fresh_challenge, challenge_sha256)
    from hvac_stage.resident import call_live

    info = call_live()
    require(
        info.get("session_verified") is True
        and info.get("documents") == 0
        and info.get("pid") == expected_pid
        and info.get("elevated") is False,
        "空会话已变化",
    )
    check_challenge(state, fresh_challenge, challenge_sha256)
    require(listing(root) == BASE_FILES, "任务出现执行痕迹")
    import psutil

    handoff = secrets.token_hex(32)
    attempt = dict(
        **fresh_challenge,
        nonce=uuid.uuid4().hex,
        worker_seal=model.fingerprint([handoff, fresh_challenge]),
        parent_pid=os.getpid(),
        parent_started=psutil.Process().create_time(),
    )
    once(root / "attempt.json", attempt)
    try:
        worker = regular(HERE / "worker.py")
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(worker)],
            input=json.dumps(dict(attempt=attempt, handoff=handoff), allow_nan=False).encode("ascii"),
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            cwd=BASE,
            timeout=620,
        )
        require(proc.returncode == 0 and json.loads(proc.stdout).get("ok") is True, "执行未确认")
        out = status(job_id)
        require(out["verified_output"], "回执未核成")
        out.update(deliverable_eligible=False, native_delivery='unverified')
        out['project_result'] = access.export_verified(
            state[1].source, root, fresh_challenge['grant_binding'], out['receipt']['result_sha256'], native=True
        )
        return out
    except Exception as exc:
        if not os.path.lexists(root / "receipt.json") and not os.path.lexists(root / "failure.json"):
            once(
                root / "failure.json",
                dict(
                    error=type(exc).__name__,
                    reason="未确认执行完成，请保留现场，查最后步骤；禁止重发。",
                ),
            )
        raise ValueError("未确认完成；只查 t30_project_status，不得重发") from exc
