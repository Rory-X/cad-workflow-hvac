"""Fixed H14 handoff, budget and exclusive creation of bounded immutable evidence.

A digest is an integrity check, never an authorization or proof of license.
"""

import json
import os
import math
import time
import hmac
import hashlib
import secrets
import re
from eng import require
from t30_local.model import fingerprint
from . import QUEUE, MANIFEST, VERSION, REVIEW

BINDINGS = "0444cb49462b076ef98cc420579f04cc763dad2057bc45cae2ba9379f60211b1"
STEPS = "checkpoints.jsonl"
NS = 10**9
START_LIMIT = 180 * NS
SAVE_LIMIT = 230 * NS
CLOSE_LIMIT = 325 * NS
MAX_EVIDENCE = 2 * 1024**2


def metadata():
    return dict(checkpoint_version=VERSION, queue_sha256=QUEUE, bindings_sha256=BINDINGS)


def identity(attempt):
    from t30_engine import jobs

    fixed = metadata() | dict(
        job=jobs.JOB, plan_sha256=jobs.PLAN, manifest_sha256=MANIFEST, review_sha256=REVIEW
    )
    require(
        type(attempt) is dict
        and set(attempt)
        == set(fixed)
        | {"parent_pid", "parent_started", "host_started", "pid", "nonce", "started", "worker_seal"}
        and all(attempt[k] == v for k, v in fixed.items()),
        "预检身份或版本不符",
    )
    for k in ("parent_pid", "pid"):
        require(type(attempt[k]) is int and 0 < attempt[k] < 2**32, "进程标识异常")
    require(
        attempt["pid"] != attempt["parent_pid"]
        and type(attempt["parent_started"]) in (int, float)
        and math.isfinite(attempt["parent_started"])
        and attempt["parent_started"] > 0
        and all(type(attempt[k]) is int and attempt[k] > 0 for k in ("host_started", "started"))
        and int(attempt["parent_started"] * 1000) <= attempt["started"] // 1_000_000
        and attempt["host_started"] <= attempt["started"] // 1_000_000,
        "宿主身份或时序异常",
    )
    require(
        type(attempt["nonce"]) is str
        and re.fullmatch("[0-9a-f]{32}", attempt["nonce"])
        and type(attempt["worker_seal"]) is str
        and re.fullmatch("[0-9a-f]{64}", attempt["worker_seal"]),
        "一次性口令校验资料缺失",
    )


def mcp_parent(pid, started):
    # Also require the registered, isolated stdio entrypoint. A generic Python parent is not enough.
    import psutil
    import sys
    from pathlib import Path
    from eng import BASE

    require(
        type(pid) is int and pid > 0 and type(started) in (int, float) and started > 0, "进程资料异常"
    )
    server = psutil.Process(pid)
    cmd = server.cmdline()
    require(
        server.create_time() == started
        and len(cmd) == 6
        and cmd[1:5] == ["-I", "-B", "-X", "utf8"]
        and Path(cmd[5]) == BASE / "tools/server.py"
        and Path(cmd[0]) in (Path(sys._base_executable), BASE / "venv/Scripts/python.exe")
        and Path(server.exe()) == Path(sys._base_executable)
        and server.is_running(),
        "非登记的 MCP 服务进程",
    )
    return True


def sign(data, secret):
    require(type(secret) is str and re.fullmatch("[a-f0-9]{64}", secret), "未收到授权进程的单次移交")
    return hmac.digest(bytes.fromhex(secret), fingerprint(data).encode("ascii"), "sha256").hex()


def seal(attempt):
    require("worker_seal" not in attempt, "禁止再次移交")
    secret = secrets.token_hex(32)
    return attempt | dict(worker_seal=sign(attempt, secret)), secret


def verify_secret(attempt, secret):
    identity(attempt)
    data = {k: v for k, v in attempt.items() if k != "worker_seal"}
    require(hmac.compare_digest(sign(data, secret), attempt["worker_seal"]), "任务不属于本次工作进程")


def pairs(p):
    d = dict(p)
    require(len(d) == len(p), "JSON 重复键")
    return d


def parse(raw):
    def invalid(text):
        raise ValueError("非有限 JSON")

    return json.loads(raw.decode("utf8"), object_pairs_hook=pairs, parse_constant=invalid)


def read_input(raw):
    require(type(raw) is bytes and 0 < len(raw) <= 2048, "移交输入超限")
    d = parse(raw)
    require(type(d) is dict and set(d) == {"attempt", "secret"}, "工作进程输入结构错误")
    verify_secret(d["attempt"], d["secret"])
    return d["attempt"], d["secret"]


class Budget:
    def __init__(self, attempt):
        self.started = attempt["started"]
        self.born = time.monotonic_ns()
        self.delay = time.time_ns() - self.started
        self.clip = SAVE_LIMIT
        require(0 <= self.delay <= START_LIMIT, "任务已过期")

    def now(self):
        n = time.monotonic_ns() - self.born + self.delay
        clock = time.time_ns() - self.started
        require(0 <= n <= self.clip and 0 <= clock <= self.clip, "预留时间不足，禁止继续发起动作")
        return n

    def baseline(self, elapsed):
        require(
            type(elapsed) is int and elapsed >= 0 and self.now() + elapsed * 38 + 10 * NS < SAVE_LIMIT,
            "首帧耗时超出试验预算，禁止写入",
        )

    def after_save(self):
        self.clip = CLOSE_LIMIT
        self.now()


def lines(raw, cap, max_count):
    require(type(raw) is bytes and 0 < len(raw) <= cap and raw.endswith(b"\n"), "证据大小或结尾不完整")
    parts = raw[:-1].split(b"\n")
    require(0 < len(parts) <= max_count and all(v.strip() for v in parts), "证据行数或空行异常")
    return [parse(v) for v in parts]


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode(
        "utf8"
    )


def link(attempt, first):
    return fingerprint(
        dict(version=VERSION, job=fingerprint(attempt), queue=QUEUE, initial=fingerprint(first))
    )


def event(phase, prev, record):
    return dict(
        index=phase["index"],
        updated=phase["updated"],
        automatic=phase["automatic"],
        confirmed=phase["confirmed"],
        frame_sha256=phase["frame_sha256"],
        prev=prev,
        chain=fingerprint([prev, record]),
    )


def write_row(stream, record):
    data = encode(record)
    require(len(data) <= 60000 and stream.tell() + len(data) <= MAX_EVIDENCE, "帧证据超限")
    require(stream.write(data) == len(data), "未完整记录帧")
    stream.flush()
    os.fsync(stream.fileno())


class Recorder:
    def __init__(self, spec, initial, attempt, clock):
        from .prefix import Prefix

        identity(attempt)
        self.flow = Prefix(spec, initial)
        self.prev = link(attempt, initial)
        self.clock = clock
        self.sha = hashlib.sha256()
        self.started = attempt["started"]
        self.last = 0

    def record(self, stream, i, snap, put):
        self.flow.advance(i, snap, put)
        phase = self.flow.phases[-1]
        interval = self.clock.now()
        require(self.last <= interval <= SAVE_LIMIT, "计时器异常")
        self.last = interval
        row = dict(
            index=i,
            elapsed_ns=interval,
            observed_ns=time.time_ns(),
            previous=self.prev,
            updated=put,
            frame=snap,
        )
        require(self.started <= row["observed_ns"] <= self.started + SAVE_LIMIT, "采样超期")
        w = event(phase, self.prev, row)
        write_row(stream, row)
        self.sha.update(encode(row))
        self.prev = w["chain"]
        return w

    def done(self, observed):
        return self.flow.end(observed) | dict(
            chain=self.prev, file_sha256=self.sha.hexdigest(), last_elapsed_ns=self.last
        )


def agree(x, y):
    return hmac.compare_digest(fingerprint(x), fingerprint(y))


def _walk(lines_in, rows, m, plan, want, queue, attempt, before):
    from .prefix import Prefix, get
    from t30_engine import jobs

    identity(attempt)
    require(len(rows) <= len(queue) == 34, "逐步证据不齐")
    flow = Prefix((m, plan, want, queue), before)
    prev = link(attempt, before)
    sha = hashlib.sha256()
    time0 = attempt["started"]
    elapsed = 0
    it = iter(lines_in)
    last = time0

    def take(phase, **props):
        nonlocal last
        entry = next(it, None)
        require(type(entry) is dict, "缺少日志 " + phase)
        stamp = entry.get("time_ns")
        require(
            type(stamp) is int
            and last <= stamp <= time0 + CLOSE_LIMIT
            and agree(entry, dict(phase=phase, time_ns=stamp, **props)),
            "日志字段或时序不符 " + phase,
        )
        last = stamp

    take("enter", pid=attempt["pid"], plan=jobs.PLAN)
    take("copied")
    take("open", ro=False)
    take("read", stage="before")
    take("checked", stage="before")
    for i, (c, row) in enumerate(zip(queue[: len(rows)], rows, strict=True)):
        require(
            type(row) is dict
            and set(row) == {"index", "elapsed_ns", "observed_ns", "previous", "updated", "frame"}
            and row["previous"] == prev
            and type(row["index"]) is int
            and row["index"] == i
            and type(row["elapsed_ns"]) is int
            and elapsed <= row["elapsed_ns"] <= SAVE_LIMIT
            and type(row["observed_ns"]) is int,
            "快照错位或链中断",
        )
        args = dict(handle=c["handle"], field=c["field"])
        expected = get(flow.current, c)
        take("prior", **args, value=expected)
        put = row["updated"]
        require(type(put) is bool, "非法写入标志")
        if put:
            take("put", **args)
            take("read_after_put", **args, value=get(row["frame"], c))
        else:
            take("already_target", **args)
        require(last <= row["observed_ns"] <= time0 + SAVE_LIMIT, "快照时间越界")
        elapsed = row["elapsed_ns"]
        flow.advance(i, row["frame"], put)
        ev = event(flow.phases[-1], prev, row)
        take("checkpoint", **ev)
        require(last >= row["observed_ns"], "记录顺序错位")
        prev = ev["chain"]
        sha.update(encode(row))
    return take, it, flow, prev, sha, elapsed, lambda: last


def replay(lines_in, rows, m, plan, want, queue, attempt, before, changed, final_hash=None):
    require(len(rows) == len(queue) == 34, "逐步证据不齐")
    take, it, flow, prev, sha, elapsed, last_seen = _walk(
        lines_in, rows, m, plan, want, queue, attempt, before
    )
    time0 = attempt["started"]
    take("regen")
    take("read", stage="changed")
    take("checked", stage="changed")
    summary = flow.end(changed) | dict(chain=prev, file_sha256=sha.hexdigest(), last_elapsed_ns=elapsed)
    take("barrier", **summary)
    require(
        last_seen() <= time0 + SAVE_LIMIT
        and summary["put"] > 0
        and summary["put"] + summary["automatic"] == 34,
        "检查超时或字段数不符",
    )
    if final_hash is not None:
        take("presave_checked", frame_sha256=summary["last"])
        take("save")
        require(last_seen() <= time0 + SAVE_LIMIT, "超期保存")
        take("close_saved", sha256=final_hash)
        take("open", ro=True)
        take("read", stage="unselected")
        take("checked", stage="unselected")
        take("select")
        take("selected", count=36)
        take("read", stage="reopened")
        take("checked", stage="reopened")
        take("close_readonly")
        take("desktop_complete")
        take("check_result")
    require(next(it, None) is None, "多出操作")
    return summary | dict(
        fields=34,
        already_target=summary["automatic"],
        journal_events=len(lines_in),
        auto_observations=[
            dict(
                first_seen_after=x["index"] + 1,
                step=j + 1,
                handle=queue[j]["handle"],
                field=queue[j]["field"],
            )
            for x in flow.phases
            for j in x["automatic"]
        ],
        checkpoint_version=VERSION,
    )


def verify_bytes(log_bytes, step_bytes, spec, attempt, before, changed, final_hash=None):
    events = lines(log_bytes, 500000, 200)
    rows = lines(step_bytes, MAX_EVIDENCE, 34)
    summary = replay(events, rows, *spec, attempt, before, changed, final_hash)
    require(summary["file_sha256"] == hashlib.sha256(step_bytes).hexdigest(), "证据文件编码或摘要改变")
    return summary


def check_files(root, spec, attempt, before, changed, final_hash=None):
    from t30_project.jobs import item, read

    require(
        agree(read(root, "attempt.json"), attempt)
        and agree(read(root, "consumed.json"), attempt)
        and agree(read(root, "before.json"), before)
        and agree(read(root, "changed.json"), changed),
        "持久化读数或任务身份不符",
    )
    return verify_bytes(
        item(root, "journal.jsonl").read_bytes(),
        item(root, STEPS).read_bytes(),
        spec,
        attempt,
        before,
        changed,
        final_hash,
    )


def check_immediate(snap, item, updated, observed):
    from .prefix import get

    require(
        (updated and len(observed) == 1 and agree(get(snap, item), observed[0]))
        or (not updated and not observed),
        "即时回读和完整快照不一致",
    )


def check_session(session, attempt):
    identity(attempt)
    require(
        type(session) is dict
        and type(session.get("dbmod_reopened")) is int
        and session["dbmod_reopened"] in (0, 4)
        and type(session.get("result_sha256")) is str
        and re.fullmatch("[a-f0-9]{64}", session["result_sha256"])
        and agree(
            session,
            dict(
                pid=attempt["pid"],
                documents_before=0,
                documents_after=0,
                saved=True,
                dbmod_saved=0,
                dbmod_reopened=session["dbmod_reopened"],
                read_only_reopen=True,
                result_sha256=session["result_sha256"],
            ),
        ),
        "保存或重开会话记录类型不符",
    )


def _completed(raw, cap, maximum):
    require(type(raw) is bytes and 0 < len(raw) <= cap, "记录大小异常")
    end = raw.rfind(b"\n") + 1
    return (lines(raw[:end], cap, maximum) if end else []), end < len(raw)


def diagnose(log, raw, spec, attempt, first):
    # Only acknowledge a prefix where both independently written files agree. Never an execution token.
    records, t1 = _completed(raw, MAX_EVIDENCE, 34)
    events, t2 = _completed(log, 500000, 200)
    require(b"".join(encode(r) for r in records) == raw[: raw.rfind(b"\n") + 1], "快照编码已变")
    n = sum(type(x) is dict and x.get("phase") == "checkpoint" for x in events)
    require(n <= len(records) <= n + 1, "记录和操作日志错位")
    _, _, flow, _, _, _, _ = _walk(events, records[:n], *spec, attempt, first)

    def target(i):
        if not 0 <= i < 34:
            return None
        step = flow.queue[i]
        return dict(step=i + 1, handle=step["handle"], field=step["field"])

    return dict(
        matched_steps=n,
        observed_complete_lines=len(records),
        unpaired_frame=len(records) != n,
        truncated=t1 or t2,
        last_matched=target(n - 1),
        first_unconfirmed=target(n),
        recorded_puts=sum(x["updated"] for x in flow.phases),
        may_retry=False,
        verified_by_this_count=False,
        scope="仅截至双侧匹配的步骤，未确认项可能已执行；不代表保存、重开或授权",
    )


def progress(root, spec):
    from t30_project.jobs import item, read

    out = dict(checked=False, may_retry=False, verified_by_this_count=False)
    if not os.path.lexists(root / STEPS):
        return out
    try:
        attempt = read(root, "attempt.json")
        require(agree(attempt, read(root, "consumed.json")), "任务不符")
        result = diagnose(
            item(root, "journal.jsonl").read_bytes(),
            item(root, STEPS).read_bytes(),
            spec,
            attempt,
            read(root, "before.json"),
        )
        out.update(result, checked=True)
    except (
        ValueError,
        OSError,
        RuntimeError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
    ):
        out["reason"] = "缺失、仍在写入或证据异常；保留现场，不重发"
    return out
