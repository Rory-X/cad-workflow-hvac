"""Supplemental attestation for the existing H14 adapter; replays field events without CAD."""

import time
import os
import re
from eng import require
from hvac_stage.store import sha
from t30_project.jobs import item, listing, read
from t30_project.desktop import issuing_process
from t30_engine import jobs, desktop
from t30_local.model import fingerprint
from t30_checkpoint import ledger, contract
from . import guard

FILES = {"base.dwg", "plan.json", "projection.json", "manifest.json"}


def preflight(root, m, plan, pid):
    import psutil

    jobs.retired.require_new(root)
    stamp = guard.admit(pid)
    ledger.mcp_parent(os.getpid(), psutil.Process().create_time())
    review = guard.recheck_h14(root, m, plan, stamp, pid)
    require(
        review == ledger.REVIEW and sha(item(root, "manifest.json")) == ledger.MANIFEST,
        "不是锁定的 H14 复核版本",
    )
    require(
        contract.attest(m, desktop.write_sequence(plan, m)) == ledger.BINDINGS, "本机接口声明未确认"
    )
    fresh_root, _, fresh_plan, _ = jobs.verified(jobs.JOB)
    require(
        fresh_root == root
        and ledger.agree(fresh_plan, plan)
        and sha(item(root, "manifest.json")) == ledger.MANIFEST,
        "预检期间工作包有变化",
    )
    require(
        listing(root) == FILES and guard.admit(pid) == stamp and jobs.fresh(root),
        "预检后会话或目录变化",
    )
    return dict(
        **ledger.metadata(),
        host_started=stamp,
        review_sha256=review,
        manifest_sha256=sha(item(root, "manifest.json")),
        parent_pid=os.getpid(),
        parent_started=psutil.Process().create_time(),
    )


def verify_owner(root, attempt):
    ledger.identity(attempt)
    require(root == jobs.directory(jobs.JOB), "任务路径变化")
    require(
        issuing_process(attempt["parent_pid"], attempt["parent_started"])
        and ledger.mcp_parent(attempt["parent_pid"], attempt["parent_started"])
        and guard.process_stamp(attempt["pid"]) == attempt["host_started"]
        and attempt["manifest_sha256"] == sha(item(root, "manifest.json"))
        and ledger.agree(read(root, "attempt.json"), attempt)
        and not any(os.path.lexists(root / name) for name in ["failure.json", "receipt.json"]),
        "原 MCP、会话或一次性任务变化",
    )


def worker_check(root, attempt, secret, m, queue):
    from .evidence import build

    jobs.retired.require_new(root)
    ledger.verify_secret(attempt, secret)
    verify_owner(root, attempt)
    require(contract.attest(m, queue) == attempt["bindings_sha256"], "工作进程声明已变")
    verify_owner(root, attempt)
    require(
        listing(root) == FILES | {"attempt.json"}
        and 0 <= time.time_ns() - attempt["started"] <= 180_000_000_000
        and attempt["review_sha256"] == build("h14").review["review_sha256"],
        "先前任务、审查或时效不符",
    )


def target_set(doc, plan, m):
    for h in plan["native_handles"] + list(plan["labels"]):
        guard.visible(doc, h, m["rows"][h])


def trace(
    lines, queue, pid, sha256, *, frames=None, attempt=None, m=None, plan=None, want=None, readings=None
):
    require(
        frames is not None
        and attempt is not None
        and readings is not None
        and attempt["pid"] == pid
        and m is not None
        and plan is not None
        and want is not None,
        "须有本次完整逐步记录",
    )
    return ledger.verify_bytes(
        lines, frames, (m, plan, want, queue), attempt, readings["before"], readings["changed"], sha256
    )


def receipt(root, attempt, m, plan, want, result, new, readings):
    required = FILES | set(jobs.EVIDENCE) | {"work.dwg"}
    require(
        required <= listing(root) <= required | {"work.bak", "receipt.json"}
        and sha(item(root, "work.dwg")) == new == sha(item(root, "result.dwg"))
        and not item(root, "work.dwg").samefile(item(root, "result.dwg"))
        and attempt["manifest_sha256"] == sha(item(root, "manifest.json"))
        and re.fullmatch("[0-9a-f]{32}", attempt["nonce"])
        and type(attempt["host_started"]) is int
        and attempt["host_started"] > 0,
        "试验工作目录或会话资料不符",
    )
    ledger.identity(attempt)
    require(ledger.agree(read(root, "attempt.json"), read(root, "consumed.json")), "一次性任务身份冲突")
    require(ledger.agree(read(root, "attempt.json"), attempt), "任务记录被替换")
    summary = trace(
        item(root, "journal.jsonl").read_bytes(),
        desktop.write_sequence(plan, m),
        attempt["pid"],
        new,
        frames=item(root, ledger.STEPS).read_bytes(),
        attempt=attempt,
        m=m,
        plan=plan,
        want=want,
        readings=readings,
    )
    require(
        fingerprint(readings["changed"])
        == fingerprint(readings["unselected"])
        == fingerprint(readings["reopened"]),
        "系统选择前后或重开实值有变化",
    )
    review = guard.disk_h14(result, new)
    require(review["review_sha256"] == attempt["review_sha256"], "源审查版本不符")
    return review | dict(execution_trace=summary)
