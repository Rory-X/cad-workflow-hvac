"""Offline fault injection against the installed assembly orchestrator. No AutoCAD, process, real drawing or job write."""

# ruff: noqa: E402
import sys
import json
import math
import contextlib
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from copy import deepcopy

sys.path.insert(0, "CAD_WORKFLOW_ROOT/tools")
from eng import require
from t30_checkpoint import ledger
from t30_engine import jobs, desktop as engine, checks
from t30_local import live
from t30_stretch import h14, guard as gates


class Object:
    def __init__(self, h, r, uid, ids, sim):
        self.Handle = h
        self.ObjectName = live.CLASSES[r["dxf_class"]]
        self.Layer = r["layer"]
        self.ObjectID = uid
        if r["kind"] == "text":
            self.TextString = r["text"]
            self.Alignment = 1
            self.TextAlignmentPoint = r["point"]
        else:
            for k, v in (r["fields"] | r["geometry"]).items():
                setattr(self, "hvac_" + k.lower(), v)
            for i in range(1, 5):
                setattr(self, "hvac_idcnt" + str(i), ids.get(r["ports"].get(str(i)), 0))
            if r["kind"] == "reducer":
                self.hvac_r28 = round(math.dist(self.hvac_pt0, self.hvac_pt2), 6)
        self.sim = sim

    def __getattr__(self, name):
        if name.lower().startswith("hvac_"):
            return self.__dict__.get(name.lower())
        raise AttributeError(name)

    def __setattr__(self, name, v):
        if name.lower().startswith("hvac_"):
            name = name.lower()
        if name in self.__dict__ and "sim" in self.__dict__:
            sim = self.sim
            require(not sim.readonly, "mock attempted to write read-only doc")
            sim.puts.append((self.Handle, name))
            sim.dirty = True
            if hasattr(v, "varianttype"):
                v = list(v.value)
            if sim.fault == "auto" and self.Handle == "1D7" and name == "hvac_r7":
                self.__dict__["hvac_r28"] = 580.237021
            if self.Handle in ("1D6", "1E7", "1E8", "1E9") and name in ("hvac_pt0", "hvac_pt2"):
                x = self.__dict__["hvac_pt0"]
                y = self.__dict__["hvac_pt2"]
                a = v if name == "hvac_pt0" else x
                b = v if name == "hvac_pt2" else y
                require(
                    sum((p - q) * (r - s) for p, q, r, s in zip(y, x, b, a)) > 0, "法兰临时翻转或零长"
                )
            if sim.fault == "setter" and len(sim.puts) == 2:
                self.__dict__[name] = v
                raise RuntimeError("simulated error after setter")
        self.__dict__[name] = v


class Sim:
    def __init__(self, root, m, fault):
        self.root = root
        self.fault = fault
        self.Documents = self
        self.Count = 0
        self.readonly = False
        self.dirty = False
        self.puts = []
        self.events = []
        self.objects = {}
        self.saved = {}
        self.ModelSpace = SimpleNamespace(Count=len(m["rows"]))
        ids = {h: i + 1 for i, h in enumerate(m["rows"])}
        for h, r in m["rows"].items():
            if h in m["frame"] or r["kind"] == "text":
                self.objects[h] = Object(h, m["frame"].get(h, r), ids[h], ids, self)
        self.native = list(m["frame"])

    def GetAcadState(self):
        return SimpleNamespace(IsQuiescent=True)

    def Open(self, path, ro):
        require(Path(path) == self.root / "work.dwg" and not self.Count, "mock wrong target")
        self.Count = 1
        self.readonly = ro
        self.events.append("reopen" if ro else "open")
        if ro:
            for h, o in self.objects.items():
                o.__dict__.update(deepcopy(self.saved[h]))
            if self.fault == "drift":
                self.objects["143"].__dict__["hvac_r27"] = 999.0

    def GetVariable(self, key):
        return {"DBMOD": int(self.dirty), "INSUNITS": 4, "TILEMODE": 1}[key]

    def HandleToObject(self, h):
        return self.objects[h]

    def Regen(self, n):
        self.events.append("regen")
        if self.fault == "extra":
            self.objects["1EC"].__dict__["hvac_r2"] = 500.0

    def Save(self):
        require(self.dirty and not self.readonly, "mock save state")
        self.events.append("save")
        if self.fault == "save":
            raise RuntimeError("simulated save error")
        self.saved = {
            h: deepcopy({k: v for k, v in o.__dict__.items() if k != "sim"})
            for h, o in self.objects.items()
        }
        self.dirty = False
        (self.root / "work.dwg").write_bytes(b"SIMULATED-SAVED-NOT-DWG")

    @property
    def Saved(self):
        return not self.dirty

    def Close(self, resave):
        require(not resave and not self.dirty, "mock close would discard edits")
        self.events.append("close")
        self.Count = 0

    def PostCommand(self, cmd):
        require(
            self.readonly and cmd.count("XTXZ") > 0 and cmd.count("RCOV") == 0, "unexpected selection"
        )
        self.events.append("mock_select")
        keys = self.native[:-1] if self.fault == "selection" else self.native
        (self.root / "selection.txt").write_text(
            "9 " + "".join('"' + h + '" ' for h in keys) + "DONE", "ascii"
        )

    def guard(self, app, doc, work, pid, ro):
        require(
            app is doc is self
            and self.Count == 1
            and ro == self.readonly
            and work == self.root / "work.dwg",
            "identity",
        )
        if self.fault == "switch" and len(self.puts) == 4:
            raise ValueError("simulated switch")


def exercise(spec, fault, *, hook=None):
    m, p, want = spec
    with tempfile.TemporaryDirectory(prefix="t30-mock-") as name, contextlib.ExitStack() as stack:
        root = Path(name)
        assert root.is_absolute() and root != jobs.directory(jobs.JOB)
        sim = Sim(root, m, fault)
        attempt, secret = ledger.seal(
            dict(
                job=jobs.JOB,
                pid=1,
                plan_sha256=jobs.PLAN,
                nonce="f" * 32,
                host_started=1,
                started=engine.time.time_ns(),
                parent_pid=2,
                parent_started=1.0,
                manifest_sha256=ledger.MANIFEST,
                review_sha256=ledger.REVIEW,
                **ledger.metadata(),
            )
        )
        jobs.once(root / "attempt.json", attempt)
        trial = SimpleNamespace(
            wait_read=lambda f, n: f(), active=lambda a, path, ro: sim, wait_idle=lambda a: None
        )

        def mocked_host(pid):
            return contextlib.nullcontext(
                (
                    sim,
                    dict(pid=1, documents=int(fault == "occupied"), elevated=False, profile="THvac30V1"),
                    trial,
                )
            )

        def reg(path, *args):
            require(path.parent == root, "mock path")
            return path

        def copy(src, dest, key):
            reg(src)
            reg(dest)
            require(not dest.exists(), "duplicate mock copy")
            dest.write_bytes(b"SIMULATED-BASE-NOT-DWG" if dest.name == "work.dwg" else src.read_bytes())

        def fake_sha(path):
            return (
                jobs.SEED if reg(path).read_bytes() == b"SIMULATED-BASE-NOT-DWG" else "simulated-saved"
            )

        def once(path, value):
            reg(path)
            if path.name == "receipt.json":
                require(value == {"mock": True}, "never generate a real receipt")
                sim.events.append("mock_end")
                return
            jobs.once(path, value)

        def finish(root0, mm, plan, frame):
            require(root == root0 and sim.Count == 0, "incomplete session")
            for tag in ("before", "changed", "unselected", "reopened"):
                checks.validate_snapshot(
                    mm,
                    plan,
                    frame,
                    json.loads((root / (tag + ".json")).read_text("utf8")),
                    tag != "before",
                )
            reads = {
                tag: json.loads((root / (tag + ".json")).read_text("utf8"))
                for tag in ("before", "changed", "unselected", "reopened")
            }
            replay = h14.trace(
                (root / "journal.jsonl").read_bytes(),
                engine.write_sequence(plan, mm),
                1,
                "simulated-saved",
                frames=(root / ledger.STEPS).read_bytes(),
                attempt=attempt,
                m=mm,
                plan=plan,
                want=frame,
                readings=reads,
            )
            assert (
                replay["put"] == len(sim.puts)
                and replay["fields"] == 34
                and replay["checkpoint_version"] == "1.15.0"
            )
            if hook is not None:
                hook("end", sim, root, stack, attempt, reads)
            return {"mock": True}

        def substitute(obj, k, value):
            stack.enter_context(patch.object(obj, k, value))

        substitute(live, "host", mocked_host)
        substitute(live, "guard", sim.guard)
        substitute(
            h14,
            "worker_check",
            lambda root, attempt, secret, mm, q: ledger.verify_secret(attempt, secret),
        )
        from t30_project import jobs as project_jobs

        substitute(project_jobs, "item", lambda target, n: reg(target / n))
        substitute(h14, "verify_owner", lambda root, attempt: None)
        substitute(gates, "fixed", lambda a, d, p, r, pid, stamp, top: sim.guard(a, d, p, pid, r))
        substitute(gates, "visible", lambda d, h, r: d.HandleToObject(h))
        substitute(engine, "verified", lambda job: (root, m, p, want))
        substitute(engine, "read_job", lambda folder, name: attempt)
        substitute(engine, "copy_new", copy)
        substitute(engine, "regular", reg)
        substitute(engine, "sha", fake_sha)
        substitute(engine, "once", once)
        substitute(engine, "directory", lambda job: root)
        substitute(engine, "report", finish)
        substitute(
            engine,
            "time",
            SimpleNamespace(
                sleep=lambda n: None, monotonic=engine.time.monotonic, time_ns=engine.time.time_ns
            ),
        )
        failure = None
        try:
            if hook is not None:
                hook("start", sim, root, stack, attempt, None)
            engine.run(attempt, secret)
        except Exception as exc:
            failure = f"{type(exc).__name__}: {str(exc)[:135]}"
        if hook is not None:
            hook("outcome", sim, root, stack, attempt, failure)
        if hook is not None and fault in ("fault_probe", "cascade_probe"):
            require(
                bool(failure) == (fault == "fault_probe") and len(sim.puts) == len(set(sim.puts)),
                "mock expectation",
            )
            return dict(events=sim.events, puts=len(sim.puts), stopped=failure is not None)
        no_problem = fault in ("normal", "auto")
        require(no_problem == (failure is None), (fault, failure, sim.events))
        require(len(sim.puts) == len(set(sim.puts)), "repeated setter")
        if no_problem:
            require(
                len(sim.puts) == (33 if fault == "auto" else 34)
                and sim.events
                == ["open", "regen", "save", "close", "reopen", "mock_select", "close", "mock_end"],
                str((fault, sim.events, sim.puts)),
            )
        elif fault in ("setter", "switch", "extra", "save", "occupied"):
            require("close" not in sim.events and "reopen" not in sim.events, "failed edit closed")
        else:
            require(
                sim.Count == 1 and sim.readonly and "mock_end" not in sim.events,
                "failed read-only check incorrectly passed",
            )
        if fault == "occupied":
            require(not sim.puts and not sim.events, "opened with existing doc")
        return dict(
            simulation=fault,
            expected_outcome=True,
            simulated_events=sim.events,
            unique_setters=len(sim.puts),
            failure=failure,
        )


if __name__ == "__main__":
    spec = jobs.spec()
    out = [
        exercise(spec, f)
        for f in (
            "normal",
            "auto",
            "occupied",
            "setter",
            "switch",
            "extra",
            "save",
            "selection",
            "drift",
        )
    ]
    print(
        json.dumps(
            dict(
                scope="内存测试替身 + 临时占位；未调用真实宿主、许可、选择、DWG 写入或原生发布。",
                cases=out,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
