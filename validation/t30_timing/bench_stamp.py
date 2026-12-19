import os
"""Non-interactive benchmark. Never starts or contacts CAD. No results grant write access."""

from pathlib import Path
import sys
import statistics
import time
import json
import hashlib
from unittest.mock import patch

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
D = Path(__file__).resolve().parent
sys.path[:0] = [str(D), str(E / "tools")]
import host_snapshot as host  # noqa: E402


def negative_tests():
    counts = []

    def reject(name, f):
        try:
            f()
        except (ValueError, OSError):
            counts.append(name)
        else:
            raise AssertionError(name)

    host.unique([(1, 0), (2, 3)], 2)
    for name, rows, pid in [
        ("missing", [], 2),
        ("wrong", [(3, 2)], 2),
        ("two", [(2, 1), (3, 1)], 2),
        ("terminated", [(2, 0)], 2),
        ("duplicate", [(2, 0), (2, 3)], 2),
        ("boolean", [(2, 3)], True),
        ("missing_threads", [(2, None)], 2),
        ("negative", [(2, -1)], 2),
        ("bad_pid", [(True, 4)], 1),
    ]:
        reject(name, lambda: host.unique(rows, pid))
    for name, second, stamps in [
        ("pid_reuse", [(2, 1)], [100, 101]),
        ("wrong_start", [(2, 1)], [101, 100]),
        ("new_instance", [(2, 1), (4, 1)], [100, 100]),
        ("lost_instance", [], [100, 100]),
        ("partial_scan", OSError("incomplete"), [100, 100]),
    ]:
        with (
            patch.object(host, "scan", side_effect=[[(2, 3)], second]),
            patch.object(host, "probe", side_effect=stamps),
        ):
            reject(name, lambda: host.checked_stamp(2, 100))
    with patch.object(host, "_snap", return_value=host.INVALID_HANDLE_VALUE):
        reject("invalid_snapshot", host.scan)
    for flag, where in [(False, "first_failed"), (True, "truncated")]:
        with (
            patch.object(host, "_snap", return_value=2),
            patch.object(host, "_first", return_value=flag),
            patch.object(host, "_next", return_value=0),
            patch.object(host, "_close", return_value=1) as close,
        ):
            reject(where, host.scan)
            close.assert_called_once_with(2)
    return counts


def run():
    host.check(
        sys.flags.isolated
        and sys.dont_write_bytecode
        and not sys.flags.optimize
        and sys.executable == str(E / "venv/Scripts/python.exe"),
        "isolated python only",
    )
    rejected = negative_tests()
    live = [k for k, n in host.scan() if n]
    host.check(len(live) == 1, "requires a single host process; no CAD operation")
    pid = live[0]
    start = host.probe(pid)
    from t30_project.jobs import process_stamp

    def measure(f, n):
        values = []
        for _ in range(n):
            t = time.perf_counter_ns()
            stamp = f()
            values.append((time.perf_counter_ns() - t) / 1e6)
            host.check(stamp == start, "timestamp inconsistent")
        return dict(
            samples_ms=values, median_ms=round(statistics.median(values), 4), max_ms=max(values)
        )

    total = len(host.psutil.pids())
    slow = measure(lambda: process_stamp(pid), 2)
    fast = measure(lambda: host.checked_stamp(pid, start), 40)
    return dict(
        passed=True,
        release_change=False,
        cad_api_calls=0,
        write_requests=0,
        session_authority=False,
        process_count_at_start=total,
        stamp_all_equal=True,
        baseline=slow,
        double_snapshot=fast,
        ratio_of_medians=round(slow["median_ms"] / fast["median_ms"], 1),
        rejections=rejected,
        code_sha256={
            x: hashlib.sha256((D / x).read_bytes()).hexdigest()
            for x in ["host_snapshot.py", "bench_stamp.py"]
        },
    )


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
