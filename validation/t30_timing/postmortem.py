import os
"""Read-only, case-specific postmortem. Never opens a desktop or retries a task.

Inputs: pinned two-connection MCP evidence, local job files, and the benchmark.
The in-memory document is not inspected. Output: a share-limited local summary.
"""

from pathlib import Path
from datetime import datetime, timezone, timedelta
import json
import sys
import hashlib

BASE = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
PLAN = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"
CASE = "branch-" + PLAN[:32]
SEED = "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482"
FOLDER = BASE / "runs" / CASE
RELEASE = BASE / "validation/releases/checkpoint-1_15-20261214"
KEY = "48fb3fa51672e4d83500a878038c4e1f6904a95aaac5a2df623941b74bec7dfa"
REVIEW = "42cf2c7c85369139b11927aa05d22bbbecd6d3c82850916988cc3db83cac98c1"


RECORDS = {
    "bench1.json": "331153bac44bdedc55789385fb6d7f991ef7757a1f381d30e70d24aef68b3266",
    "bench_stamp.py": "597371a0d42f03ed6ae3080f2b2bed7a16fe8516344b36049d8329475c11ffaf",
    "host_snapshot.py": "f5d83ba3b22958b0a2a056f4ae01f3c0d7261ba99dec41de29106c12d91e8cfa",
    "mcp-1797238429927430500/06-t30_trial_review.json": "54cbd876b636f1ea2387355bb26a713ceca241f7bfccfa15195a85c19d034f84",
    "mcp-1797238429927430500/08-t30_engine_status.json": "bc4527019c4e30ba4a35721942a1fecc5f2b9d0b775e2069bc5b21648a84749d",
    "mcp-1797238429927430500/09-t30_session_status.json": "6b034aa38b595844697d1053c79bb7b60dbe68fe205bbd6417429bf6e6ad3120",
    "mcp-1797238429927430500/10-t30_apply_branch-error.json": "e777efc48798aa467a745a8a3910a3b2d31564a8901ce81ac49d4145c7d3e9e9",
    "mcp-1797238429927430500/11-t30_engine_status.json": "05e7e0b0a6286080c7793da16effcdaac241b89d5c01c0682a0e521453b98fcb",
    "mcp-1797238429927430500/server.json": "dd620150ee53fefd30089209cbcdffa026eb0b699b2760930cafcb8e62cba795",
    "mcp-1797238811115079100/04-t30_engine_status.json": "05e7e0b0a6286080c7793da16effcdaac241b89d5c01c0682a0e521453b98fcb",
    "mcp-1797238811115079100/05-t30_session_status.json": "6fd78fbb3d12c33cba87c0d7dbcaad8f1a7d7faf8adc407d1a728cf68de55820",
    "mcp-1797238811115079100/06-t30_trial_review.json": "54cbd876b636f1ea2387355bb26a713ceca241f7bfccfa15195a85c19d034f84",
    "mcp-1797238811115079100/server.json": "dd620150ee53fefd30089209cbcdffa026eb0b699b2760930cafcb8e62cba795",
}
STOP = {
    "attempt.json": "436ef1c25f6391ec7ec4675d9d0020a65472dc7e6554c82285dd09e9a23a1e79",
    "consumed.json": "436ef1c25f6391ec7ec4675d9d0020a65472dc7e6554c82285dd09e9a23a1e79",
    "failure.json": "c1a8dcd6eef95a88d96dc5bc7e1ee73b9e5c0bb3c0954dd6c932c7f2f4db8026",
    "journal.jsonl": "a1c1196c8c6718885d08abb4ff34293a2da79ba923fc4ac7f938aee1db2ff281",
}
BASELINE = "3567350e90f188655174e207feaf966c9d28e02f5d48cc373f6084f26633b64c"


def require(v):
    if not v:
        raise ValueError("evidence mismatch: stop, do not replay")


def safe(p):
    require(
        p.resolve() == p
        and p.is_file()
        and p.stat().st_nlink == 1
        and not any(k.lstat().st_file_attributes & 1024 for k in (p, *p.parents))
    )
    return p


def sha(p):
    with safe(p).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def load(p):
    def unique(pairs):
        d = dict(pairs)
        require(len(d) == len(pairs))
        return d

    return json.loads(safe(p).read_bytes(), object_pairs_hook=unique)


def release_bytes():
    previous = load(RELEASE / "installed.json")
    r = BASE / "validation/releases/identity-1_16-20261214"
    # This historical check is not the 1.16 installation verifier. Reconstruct
    # 1.15 from unchanged paths and matching original bytes, never roll files back.
    if not r.exists():
        return all(sha(BASE / k) == h for k, h in previous.items())
    require(
        sha(r / "installed.json") == "2f6bc6132d08f50bc5d6cda009d1da2f7e43598e0d519a8d6523d9538bfd7686"
    )
    patch = BASE / "validation/releases/intentfix-1_16_1-20261214"
    require(
        sha(patch / "installed.json")
        == "0bba3ee530d3dddb0da4a566f52ca7ddefe3acb6d9de624351172da6fdd7c45d"
    )
    notes = BASE / "validation/releases/notes-1_17-20261214"
    require(
        sha(notes / "installed.json")
        == "6ec7c1cb6432a03830d54186a6ef954d26672ff94445e804873a0d39043ab26c"
    )
    for layer in (r, patch, notes, BASE / "validation/releases/flow-1_18-20261214"):
        current = load(layer / "installed.json")
        replaced = load(layer / "replaced.json")
        require(previous.keys() <= current.keys())
        for k, h in previous.items():
            if current[k] != h:
                require(replaced[k] == h and sha(layer / "backup" / k) == h)
        previous = current
    require(all(sha(BASE / k) == h for k, h in previous.items()))
    return True


def check(root):
    r1 = root / "mcp-1797238429927430500"
    r2 = root / "mcp-1797238811115079100"
    require(
        sha(RELEASE / "baseline.json") == BASELINE
        and sha(RELEASE / "installed.json") == KEY
        and release_bytes()
    )
    require(all(sha(FOLDER / k) == v for k, v in load(RELEASE / "baseline.json")["trial"].items()))
    require(all(sha(root / k) == v for k, v in RECORDS.items()))
    require(all(sha(FOLDER / k) == v for k, v in STOP.items()))
    require(load(r1 / "10-t30_apply_branch-error.json")["isError"] is True)
    status = load(r1 / "11-t30_engine_status.json")
    first = load(r1 / "08-t30_engine_status.json")
    require(
        status == load(r2 / "04-t30_engine_status.json")
        and status["state"] == "stopped_check_files"
        and status["verified_output"] is False
        and status["allow_retry"] is False
        and status["field_progress"]["checked"] is False
    )
    a = load(FOLDER / "attempt.json")
    g = load(r1 / "09-t30_session_status.json")
    after = load(r2 / "05-t30_session_status.json")
    require(
        sha(FOLDER / "attempt.json") == sha(FOLDER / "consumed.json")
        and a["job"] == first["job_id"] == status["job_id"] == CASE
        and a["plan_sha256"] == status["plan_sha256"] == first["plan_sha256"] == PLAN
        and a["review_sha256"] == REVIEW
        and status["source_sha256"] == first["source_sha256"] == SEED
    )
    require(
        g["pid"] == after["pid"] == a["pid"]
        and first["state"] == "staged"
        and g["session_verified"]
        and g["documents"] == 0
        and after["documents"] == 1
    )
    require(
        load(r1 / "06-t30_trial_review.json") == load(r2 / "06-t30_trial_review.json")
        and load(r2 / "06-t30_trial_review.json")["review_sha256"] == REVIEW
    )
    journal = [json.loads(line) for line in safe(FOLDER / "journal.jsonl").read_bytes().splitlines()]
    phases = [e["phase"] for e in journal]
    require(
        phases == ["enter", "copied", "open", "read", "stop"]
        and journal[3]["stage"] == "before"
        and journal[-1]["reason"] == "预留时间不足，禁止继续发起动作"
        and json.loads(status["last_step"]) == journal[-1]
        and status["failure"] == load(FOLDER / "failure.json")
    )
    require(
        not any(
            (FOLDER / file).exists()
            for file in [
                "before.json",
                "checkpoints.jsonl",
                "changed.json",
                "unselected.json",
                "reopened.json",
                "selection.txt",
                "session.json",
                "receipt.json",
                "result.dwg",
            ]
        )
    )
    times = [a["started"]] + [x["time_ns"] for x in journal]
    require(sorted(set(times)) == times)
    elapsed = [round((t - times[0]) / 1e9, 6) for t in times]
    local = [
        datetime.fromtimestamp(t / 1e9, timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")
        for t in times
    ]
    perf = load(root / "bench1.json")
    require(
        perf["passed"]
        and perf["stamp_all_equal"]
        and perf["write_requests"] == 0
        and all(sha(root / k) == v for k, v in perf["code_sha256"].items())
    )
    hashes = {
        name: sha(FOLDER / name)
        for name in [
            "base.dwg",
            "work.dwg",
            "journal.jsonl",
            "failure.json",
            "manifest.json",
            "attempt.json",
            "consumed.json",
        ]
    }
    require(
        hashes["base.dwg"] == hashes["work.dwg"] == SEED
        and not (FOLDER / "base.dwg").samefile(FOLDER / "work.dwg")
    )
    return dict(
        state=status["state"],
        verified_output=False,
        job_id=CASE,
        plan_sha256=PLAN,
        baseline_sha256=SEED,
        review_sha256=REVIEW,
        release_sha256=KEY,
        installed_entries_checked=len(load(RELEASE / "installed.json")),
        allow_retry=False,
        desktop_used_by_audit=False,
        documents_at_request=0,
        documents_after_stop=1,
        stop_reason=journal[-1]["reason"],
        field_progress=status["field_progress"],
        events=[
            dict(event=e, t_s=v, local_time=d)
            for e, v, d in zip(["attempt", *phases], elapsed, local, strict=True)
        ],
        baseline_read_interval_s=round((times[-1] - times[-2]) / 1e9, 6),
        baseline_complete=False,
        puts_recorded=False,
        save_recorded=False,
        verified_selection=False,
        independent_disk_copies=True,
        hashes=hashes,
        work_memory_checked=False,
        profiling=dict(
            estimated_full_frame_process_stamp_calls=16,
            estimated_cost_s=round(16 * perf["baseline"]["median_ms"] / 1000, 4),
            estimate_only=True,
            experiment_only=True,
        ),
        no_action_permitted=True,
    )


if __name__ == "__main__":
    require(
        sys.flags.isolated and not sys.flags.optimize and sys.dont_write_bytecode and len(sys.argv) == 2
    )
    p = Path(sys.argv[1])
    require(p.is_absolute() and p.resolve() == p)
    print(json.dumps(check(p), ensure_ascii=False, indent=2))
