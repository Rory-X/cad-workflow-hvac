import os
# ruff: noqa: E402
"""Replay the unchanged checkpoint choreography with a fake CAD and real, read-only OS identity queries.
No DCOM attachment, real document calls, worker launch, package creation, retry or live authorization.
"""

from pathlib import Path
import sys
from unittest.mock import patch
import time
import statistics
import json

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.extend([str(E / "tools"), str(E / "validation/t30_engine")])
from t30_project import host_identity as host, jobs as project
from t30_stretch import h14, guard
from t30_checkpoint import ledger
from t30_engine import jobs, desktop
from t30_local import native, live
from eng import require
import mock_sequence as mock


def summarize(seq):
    return dict(
        count=len(seq),
        median_ms=round(statistics.median(seq), 4),
        max_ms=round(max(seq), 4),
        p95_ms=round(sorted(seq)[(len(seq) * 95 - 1) // 100], 4),
        total_s=round(sum(seq) / 1000, 4),
    )


def main():
    require(
        sys.flags.isolated
        and not sys.flags.optimize
        and sys.dont_write_bytecode
        and Path(sys.executable) == E / "venv/Scripts/python.exe"
        and sys.argv[1:] == ["--os-only"],
        "requires explicit OS-only benchmark",
    )
    pids = [k for k, n in host.scan() if n]
    require(len(pids) == 1, "benchmark requires one already-running process")
    pid = pids[0]
    start = host.process_stamp(pid)
    require(
        guard.process_stamp is project.process_stamp is host.process_stamp,
        "not the integrated process check",
    )
    require(
        ledger.SAVE_LIMIT == 230 * ledger.NS and ledger.CLOSE_LIMIT == 325 * ledger.NS,
        "budgets changed",
    )
    spec = jobs.spec()
    queue = desktop.write_sequence(spec[1], spec[0])
    probes = []
    frames = []
    steps = []
    events = {}
    counts = []
    same = {}
    times = {}

    def hook(phase, sim, root, stack, attempt, payload):
        require(
            type(sim) is mock.Sim
            and root == sim.root
            and not root.is_relative_to(E)
            and root.name.startswith("t30-mock-")
            and attempt["pid"] == 1
            and pid != 1,
            "only detached mocks",
        )
        if phase == "start":
            require(desktop.live is live and not (root / "work.dwg").exists(), "wrong fixture")
            before = guard.fixed
            observed = h14.verify_owner
            original = native.frame
            started = time.perf_counter()

            def stamp():
                t = time.perf_counter_ns()
                seen = guard.process_stamp(pid)
                probes.append((time.perf_counter_ns() - t) / 1e6)
                require(seen == start, "OS process changed")

            def fixed(app, doc, *args):
                require(app is doc is sim, "not simulated host")
                before(app, doc, *args)
                stamp()

            def owner(r, item):
                require(r == root and item == attempt, "not simulated job")
                observed(r, item)
                stamp()

            def count(doc, *args):
                require(doc is sim, "detached model only")
                t = time.perf_counter_ns()
                i = len(probes)
                r = original(doc, *args)
                counts.append(len(probes) - i)
                frames.append((time.perf_counter_ns() - t) / 1e6)
                return r

            def baseline(clock, elapsed):
                times.update(
                    baseline_ms=round(elapsed / 1e6, 5),
                    precondition_s=round((clock.now() + 38 * elapsed + 10 * ledger.NS) / 1e9, 4),
                )
                return original_baseline(clock, elapsed)

            original_baseline = ledger.Budget.baseline
            for obj, key, f in [
                (guard, "fixed", fixed),
                (h14, "verify_owner", owner),
                (native, "frame", count),
                (ledger.Budget, "baseline", baseline),
            ]:
                stack.enter_context(patch.object(obj, key, f))
            times["begin"] = started
        elif phase == "end":
            times["elapsed_s"] = round(time.perf_counter() - times.pop("begin"), 5)
            data = (root / "journal.jsonl").read_bytes()
            lines = [json.loads(q) for q in data.splitlines()]
            rec = (root / ledger.STEPS).read_bytes()
            trace = ledger.verify_bytes(
                data,
                rec,
                (*spec, queue),
                attempt,
                payload["before"],
                payload["changed"],
                "simulated-saved",
            )
            require(
                trace["put"] == trace["fields"] == 34
                and trace["already_target"] == 0
                and trace["journal_events"] == 158,
                "incomplete mock run",
            )
            for e in lines:
                if e["phase"] == "checkpoint":
                    steps.append(e["time_ns"])
                if e["phase"] in ("save", "close_saved", "desktop_complete"):
                    events[e["phase"]] = round((e["time_ns"] - attempt["started"]) / 1e9, 6)
            same.update(
                checkpoint_version=trace["checkpoint_version"],
                checks=len(steps),
                journal_events=len(lines),
                simulated_reopen_equal=payload["changed"]
                == payload["unselected"]
                == payload["reopened"],
            )
        elif phase == "outcome":
            require(not payload and not (root / "receipt.json").exists(), str(payload)[:160])

    x = mock.exercise(spec, "normal", hook=hook)
    require(
        len(frames) == 39
        and set(counts) == {14}
        and len(steps) == 34
        and same["simulated_reopen_equal"]
        and events["save"] < 230
        and events["desktop_complete"] < 325,
        "check coverage or timing",
    )
    require(host.process_stamp(pid) == start, "changed host after test")
    return dict(
        passed=True,
        version=host.VERSION,
        simulated_cad_only=True,
        real_desktop_calls=0,
        real_job_requests=0,
        actual_saves=0,
        can_execute=False,
        observed_pid_persisted=False,
        desktop_verified=False,
        real_identity_queries=summarize(probes),
        native_frame_simulated=summarize(frames),
        native_frame_stamp_checks=14,
        additional_per_sample=2,
        events_s=events,
        elapsed=times,
        proof=same,
        fixture=x,
        limits="实测 Windows 身份查询。仅以临时内存对象代替天正、进程外 COM、磁盘操作和选集，非实图执行时间或授权。",
    )


if __name__ == "__main__":
    print(json.dumps(main(), indent=2, ensure_ascii=False, allow_nan=False))
