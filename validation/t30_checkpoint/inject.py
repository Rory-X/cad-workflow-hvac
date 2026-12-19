import os
# ruff: noqa: E402
"""Inject faults into the actual H14 orchestration, with temporary non-DWG fixtures only.
Never dispatches a command, calls a real application, creates a job or publishes a receipt."""

from pathlib import Path
import sys
import json
from copy import deepcopy
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.extend([str(E / "tools"), str(E / "validation/t30_engine"), str(HERE)])
import mock_sequence as mock
from t30_stretch import h14
from t30_engine import jobs, desktop
from t30_checkpoint import ledger
from t30_local import native, live, model
from eng import require

CASES = {
    "manual": (34, None),
    "length_by_section": (33, None),
    "length_by_geometry": (33, None),
    "early_tee": (31, None),
    "multi_width": (18, None),
    "all_native": (5, None),
    "paired_flanges": (30, None),
    "protected": (1, "计划外字段"),
    "lost_port": (4, "计划外字段"),
    "flip": (1, "轴线反转"),
    "revert": (7, "回退"),
    "tiny_drift": (7, "漂移"),
    "premature": (2, "中间态不是唯一"),
    "future_unknown": (1, "中间态不是唯一"),
    "pending_drift": (1, "未执行项偏离首帧"),
    "premature_label": (1, "普通文字提前变动"),
    "immediate_drift": (2, "即时回读和完整快照不一致"),
    "prior_target": (1, "写前实值偏离"),
    "lost_evidence": (1, "checkpoint write failed"),
    "unexpected_auto": (1, "跳过期间"),
    "first_read_slow": (0, "首帧耗时"),
    "frame_too_late": (3, "budget exhausted"),
    "invalid_before": (0, "属性、标识或端口变化"),
    "before_overwritten": (34, "持久化读数"),
    "step_truncated": (34, "结尾不完整"),
    "log_removed": (34, "日志字段或时序不符"),
    "regen_drift": (34, "末步后读数发生变化"),
    "reopen_drift": (34, "重开后完整读数变化"),
    "selection_drift": (34, "选集后完整读数变化"),
    "owner_lost": (3, "missing owner"),
    "duplicate_setter_target": (1, "写前实值偏离"),
    "axis_zero": (1, "中间态不是唯一"),
    "switch_after_sample": (2, "active changed"),
    "flange_width": (2, "中间态不是唯一"),
    "changed_guarded_label": (1, "计划外字段"),
    "stale_saved_marker": (34, "观察后工作副本被替换"),
    "presave_drift": (34, "重放后保存前完整读数变化"),
    "late_put": (0, "写前实值偏离"),
    "overdue_put": (0, "injected overdue"),
    "overdue_save": (34, "injected overdue"),
    "overdue_close": (34, "injected overdue"),
    "overdue_readonly": (34, "injected overdue"),
    "host_busy": (0, "不是已核验的空会话"),
}
TRIGGERS = {
    "length_by_section": {0: [2]},
    "length_by_geometry": {1: [2]},
    "early_tee": {4: [7, 8, 9]},
    "multi_width": {0: [1, 2, 3, 10, 13, 23], 4: [5, 6, 7, 8, 9, 14, 17, 20, 26, 28]},
    "all_native": {0: list(range(1, 30))},
    "paired_flanges": {11: [12], 15: [16], 18: [19], 21: [22]},
    "unexpected_auto": {0: [1], 1: [2]},
    "duplicate_setter_target": {0: [1]},
}


def run(spec, name, keep=None):
    m, p, want = spec
    queue = desktop.write_sequence(p, m)
    wanted, fail = CASES[name]
    log = {}
    count = {"reads": 0, "resolves": 0, "before": 0, "after": 0}
    trigger = TRIGGERS.get(name, {})

    def hook(phase, sim, root, stack, attempt, payload):
        require(
            type(sim) is mock.Sim
            and sim.root == root
            and root.name.startswith("t30-mock-")
            and not root.is_relative_to(E)
            and len(sim.objects) == 48,
            "temporary mocks only",
        )
        if phase == "start":

            def replace(obj, key, value):
                stack.enter_context(patch.object(obj, key, value))

            def change(h, k, v):
                o = sim.objects[h]
                require(type(o) is mock.Object and k in o.__dict__, "fake fields only")
                o.__dict__[k] = deepcopy(v)

            def planned(i, key="after"):
                c = queue[i]
                prop = desktop.PROPS[c["field"]]
                change(c["handle"], prop.lower() if prop.startswith("Hvac") else prop, c[key])

            old = desktop.apply_field
            oldframe = native.frame

            oldrecord = ledger.Recorder.record
            oldhas = sim.HandleToObject

            oldregen = sim.Regen
            oldget = live.get_live

            def sample(*args):
                count["reads"] += 1
                if name == "presave_drift" and count["reads"] == 37:
                    change("1D7", "hvac_r28", 580.2371)
                if name == "invalid_before" and count["reads"] == 1:
                    change("1EC", "hvac_r27", 999.0)
                if name == "reopen_drift" and sim.readonly:
                    change("1D7", "hvac_r28", 580.2371)
                if name == "selection_drift" and "mock_select" in sim.events:
                    change("1D7", "hvac_r28", 580.2371)
                return oldframe(*args)

            def resolve(h):
                count["resolves"] += 1
                return oldhas(h)

            def read(*args):
                count["after"] += 1
                return oldget(*args)

            def apply(*args):
                i = count["before"]
                count["before"] += 1
                o, c, ref, stable, sink, idle = args
                require(type(o) is mock.Object and c == queue[i], "wrong queued target")
                if name == "prior_target" and i == 1:
                    planned(1)
                if name == "duplicate_setter_target" and i == 1:
                    planned(1, "before")
                put = old(*args)
                for j in trigger.get(i, []):
                    planned(j)
                if i == 0:
                    if name == "protected":
                        change("1EC", "hvac_r27", 740.0)
                    if name == "flip":
                        planned(12)
                    if name == "premature_label":
                        planned(31)
                    if name == "future_unknown":
                        change("1E5", "hvac_r2", 999.0)
                    if name == "axis_zero":
                        change("1D6", "hvac_pt2", queue[11]["before"])
                    if name == "pending_drift":
                        change("1D7", "hvac_r28", 692.8204)
                    if name == "changed_guarded_label":
                        change("45", "TextAlignmentPoint", [6050, 7900.01, 0])
                if i == 1:
                    if name == "premature":
                        change("4B", "TextString", "arbitrary")
                    if name == "immediate_drift":
                        change("1D7", "hvac_pt2", [4580.43705, 7000.0, 3000.0])
                    if name == "flange_width":
                        change("1E7", "hvac_r2", 501.0)
                if i == 3 and name == "lost_port":
                    change("1D8", "hvac_idcnt1", 0)
                if i == 6:
                    if name == "revert":
                        planned(0, "before")
                    if name == "tiny_drift":
                        change("1D7", "hvac_pt2", [4580.43705, 7000.0, 3000.0])
                return put

            def rec(self, stream, i, snap, put):
                if name == "lost_evidence" and i == 0:
                    raise OSError("checkpoint write failed")
                if name == "frame_too_late" and i == 2:
                    raise ValueError("budget exhausted")
                v = oldrecord(self, stream, i, snap, put)
                if name == "switch_after_sample" and i == 1:
                    replace(
                        h14,
                        "verify_owner",
                        lambda *a: (_ for _ in ()).throw(ValueError("active changed")),
                    )
                if name == "owner_lost" and i == 2:
                    replace(
                        h14,
                        "verify_owner",
                        lambda *a: (_ for _ in ()).throw(ValueError("missing owner")),
                    )
                if name == "stale_saved_marker" and i == 33:
                    (root / "work.dwg").write_bytes(b"CORRUPTED MOCK ONLY")
                return v

            def regen(n):
                oldregen(n)
                if name == "regen_drift":
                    change("1D7", "hvac_r28", 580.2371)
                if name == "before_overwritten":
                    (root / "before.json").write_text("{}", "utf8")
                if name == "step_truncated":
                    f = root / ledger.STEPS
                    f.write_bytes(f.read_bytes()[:-1])

            def bad_init(self, elapsed):
                raise ValueError("首帧耗时超限")

            if name in ("overdue_put", "late_put", "overdue_save", "overdue_close", "overdue_readonly"):
                now = ledger.Budget.now
                checkpoint = {
                    "late_put": "put",
                    "overdue_put": "put",
                    "overdue_save": "save",
                    "overdue_close": "close_saved",
                    "overdue_readonly": "close_readonly",
                }[name]

                def expire(clock):
                    logpath = root / "journal.jsonl"
                    if logpath.is_file() and logpath.stat().st_size:
                        last = json.loads(logpath.read_bytes().splitlines()[-1])
                        if last["phase"] == checkpoint:
                            if name == "late_put":
                                planned(0)
                            else:
                                raise ValueError("injected overdue")
                    return now(clock)

                replace(ledger.Budget, "now", expire)
            if name == "first_read_slow":
                replace(ledger.Budget, "baseline", bad_init)
            if name == "host_busy":
                sim.Count = 1
            if name == "log_removed":
                original = ledger.check_files

                def truncated(r, *a):
                    q = (r / "journal.jsonl").read_bytes().splitlines(keepends=True)
                    (r / "journal.jsonl").write_bytes(b"".join(q[:8] + q[9:]))
                    return original(r, *a)

                replace(ledger, "check_files", truncated)
            replace(live, "get_live", read)
            replace(native, "get_live", read)
            replace(sim, "HandleToObject", resolve)
            replace(native, "frame", sample)
            replace(desktop, "apply_field", apply)
            replace(ledger.Recorder, "record", rec)
            replace(sim, "Regen", regen)
        elif phase == "end":
            events = (root / "journal.jsonl").read_bytes()
            records = (root / ledger.STEPS).read_bytes()
            s = ledger.verify_bytes(
                events,
                records,
                (*spec, queue),
                attempt,
                payload["before"],
                payload["changed"],
                "simulated-saved",
            )
            require(
                s["fields"] == 34
                and s["put"] == len(sim.puts)
                and s["already_target"] == 34 - len(sim.puts),
                "replay counts",
            )
            log.update(
                complete=True,
                post_save_replay=True,
                checks=s["fields"],
                skipped=s["already_target"],
                journal_events=s["journal_events"],
                frame_chain=s["trace"],
                last_frame=s["last"],
            )
            if keep is not None:
                keep.update(
                    log=events,
                    steps=records,
                    attempt=deepcopy(attempt),
                    readings=deepcopy(payload),
                    spec=(*spec, queue),
                )
        else:
            require(phase == "outcome", "unknown stage")
            require(len(sim.puts) == wanted and len(set(sim.puts)) == wanted, (name, sim.puts, payload))
            require(not (root / "receipt.json").exists(), "test receipt forbidden")
            if (root / ledger.STEPS).exists():
                diag = ledger.progress(root, (*spec, queue))
                require(not diag["verified_by_this_count"] and not diag["may_retry"], "unsafe diagnosis")
                if not fail:
                    require(
                        diag["checked"]
                        and diag["matched_steps"] == 34
                        and diag["recorded_puts"] == wanted
                        and not diag["unpaired_frame"],
                        "missing final steps",
                    )
                if name in ("owner_lost", "switch_after_sample", "frame_too_late"):
                    require(
                        diag["checked"]
                        and diag["matched_steps"]
                        == {"owner_lost": 3, "switch_after_sample": 2, "frame_too_late": 2}[name],
                        "partial evidence lost",
                    )
                if name in ("log_removed", "before_overwritten", "step_truncated"):
                    require(not diag["checked"], "broken chain accepted")
            else:
                diag = None
            if fail:
                require(payload and fail in payload, (name, payload, sim.events))
                require(
                    not log and "mock_end" not in sim.events and not (root / "result.dwg").exists(),
                    (name, payload, "must not publish"),
                )
                if name == "overdue_close":
                    require(
                        sim.Count == 1 and not sim.readonly and sim.events == ["open", "regen", "save"],
                        "late close",
                    )
                elif name in ("selection_drift", "reopen_drift", "overdue_readonly"):
                    require(
                        sim.readonly
                        and sim.Count == 1
                        and sim.events.count("close") == 1
                        and ("mock_select" in sim.events) == (name != "reopen_drift"),
                        "reopen state",
                    )
                else:
                    require(
                        not set(sim.events) & {"save", "close", "reopen", "mock_select"},
                        (name, "ended too late"),
                    )
                log.update(complete=False, guard_trigger=fail)
            else:
                require(
                    log.get("complete")
                    and not payload
                    and count["reads"] == 39
                    and count["after"] == 39 * 48,
                    (name, payload, count),
                )

            log["diagnostic"] = diag

    mode = "fault_probe" if fail else "cascade_probe"
    result = mock.exercise(spec, mode, hook=hook)
    return dict(name=name, **log, **result, reads=count)


def main():
    spec = jobs.spec()
    results = [run(spec, t) for t in CASES]
    good = [x for x in results if x["complete"]]
    require(len(good) == 7 and len({v["last_frame"] for v in good}) == 1, "baseline or end differs")
    require(len([v for v in results if v["stopped"]]) == len(CASES) - 7, "unexpected stop count")
    return dict(
        passed=True,
        simulation_only=True,
        real_commands=False,
        desktop_used=False,
        actual_saves=0,
        expected_pass=len(good),
        expected_stop=len(CASES) - len(good),
        cases=results,
        evidence_sha256=model.fingerprint(results),
    )


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, allow_nan=False, indent=2))
