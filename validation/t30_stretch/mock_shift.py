import os
# ruff: noqa: E402
"""Offline controlled stand-in: temporary non-DWG placeholders and in-memory COM doubles. No CAD launch, no real action, no credential or receipt generated."""

from pathlib import Path
import sys
import json
import tempfile
import contextlib
import time
from types import SimpleNamespace
from copy import deepcopy
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from eng import require
from t30_stretch import desktop as drv, evidence as ev, commands as c, guard, jobs
from t30_local import live
from hvac_stage.store import sha as file_sha

CASES = (
    "normal",
    "occupied",
    "locked",
    "proxy",
    "off_axis",
    "bad_baseline",
    "extra_file",
    "wrong_selection",
    "ambiguous",
    "command_fault",
    "dropped",
    "water_leak",
    "layer_drift",
    "tag_drift",
    "wrong_dir",
    "save_fault",
    "saved_dirty",
    "reopen_drift",
    "unrelated_edit",
    "water_short",
    "air_wrong",
    "changed_after_water",
    "changed_after_pick",
    "late_doc",
    "extra_copy",
    "trace_edit",
    "disk_fault",
    "timeout",
)


def group(keys):
    return "(" + " ".join('"' + k + '"' for k in keys) + ")"


class Obj:
    def __init__(self, r, ids, obs):
        self.Handle = r["handle"]
        self.Layer = r["layer"]
        self.ObjectName = live.CLASSES[r["dxf_class"]]
        self.ObjectID = ids[self.Handle]
        self.Visible = True
        if r["kind"] == "text":
            self.TextString = r["text"]
            self.Alignment = 1
            self.TextAlignmentPoint = r["point"]
            return
        self.data = {}
        self.box = r["geometry"]
        if r["kind"].startswith("pipe"):
            self.data.update({k.lower(): v for k, v in r["fields"].items()})
            return
        self.data.update({"hvac_" + k.lower(): v for k, v in (r["geometry"] | r["fields"]).items()})
        self.Hvac_R28 = obs.get("R28")
        for j in range(1, 5):
            self.data["hvac_idcnt" + str(j)] = ids.get(r["ports"].get(str(j)), 0)

    def __getattr__(self, k):
        if k.lower().startswith("hvac_"):
            return self.data.get(k.lower())
        return self.data[k.lower()]

    def GetBoundingBox(self):
        return self.box["lo"], self.box["hi"]


class Sim:
    def __init__(self, root, t, fault):
        self.root = root
        self.t = t
        self.fault = fault
        self.ModelSpace = SimpleNamespace(Count=89)
        self.Documents = self
        self.Layers = self
        self.Count = int(fault == "occupied")
        self.ReadOnly = False
        self.Saved = True
        self.events = []
        self.posts = []
        self.got = deepcopy(t.m["frame"])
        self.saved = None
        self.active = False
        self.copyfail = False
        self.vars = dict(
            DBMOD=0,
            DWGTITLED=1,
            INSUNITS=4,
            TILEMODE=1,
            WORLDUCS=1,
            PERSPECTIVE=0,
            VIEWDIR=(0, 0, 1),
            VIEWTWIST=0,
            UCSORG=(0, 0, 0),
            UCSXDIR=(1, 0, 0),
            UCSYDIR=(0, 1, 0),
        )
        self.load()

    def load(self):
        ids = {h: i + 1 for i, h in enumerate(self.t.m["rows"])}
        self.objects = {
            h: Obj(self.got.get(h, r), ids, self.t.disk["rows"].get(h, {}).get("fields", {}))
            for h, r in self.t.m["rows"].items()
            if h in self.got or r["kind"] == "text"
        }

    def GetAcadState(self):
        return SimpleNamespace(IsQuiescent=True)

    def GetVariable(self, k):
        return self.vars[k]

    def Item(self, layer):
        return SimpleNamespace(Name=layer, Lock=self.fault == "locked", Freeze=False, LayerOn=True)

    def HandleToObject(self, h):
        return self.objects[h]

    def Open(self, path, ro):
        require(not self.Count and Path(path) == self.root / "work.dwg", "mock wrong file")
        self.Count = 1
        self.ReadOnly = ro
        self.active = True
        self.events.append("reopen" if ro else "open")
        if ro:
            self.got = deepcopy(self.saved)
            self.load()
            if self.fault == "reopen_drift":
                self.objects["142"].data["hvac_r27"] = 5000
        elif self.fault == "proxy":
            self.objects["137"].ObjectName = "AcDbProxyEntity"
        elif self.fault == "off_axis":
            self.vars["UCSXDIR"] = (0, 1, 0)
        elif self.fault == "bad_baseline":
            self.objects["20E"].data["dndiameter"] = 25.0

    def PostCommand(self, cmd):
        phase = next((k for k in c.OUTPUT if cmd == c.expression(k)), None)
        require(
            phase and phase not in self.posts and (phase != "stretch") == self.ReadOnly,
            "repeat or wrong doc",
        )
        self.events.append(phase)
        self.posts.append(phase)
        p = self.root / c.OUTPUT[phase]
        bad = self.fault
        if phase == "stretch":
            if bad == "timeout":
                return
            if bad == "command_fault":
                raise RuntimeError("after queue")
            if bad == "wrong_selection":
                p.write_text(group(ev.MOVING[:-1]) + " " + group(c.RIGID) + " DONE", "ascii")
                return
            data = group(ev.MOVING) + " " + group(c.RIGID) + " S " + group(ev.MOVING) + " DONE"
            self.got = deepcopy(self.t.target)
            self.vars["DBMOD"] = 1
            self.Saved = False
            if bad == "dropped":
                self.got["1FE"] = deepcopy(self.t.m["frame"]["1FE"])
            if bad == "water_leak":
                self.got["214"]["geometry"]["lo"][2] += 1
            if bad == "layer_drift":
                self.got["217"]["layer"] = "wrong"
            if bad == "wrong_dir":
                self.got["20E"]["fields"]["FLOWDIR"] = "起点->终点"
            self.load()
            if bad == "tag_drift":
                self.objects["4D"].TextString = "not agreed"
            if bad == "unrelated_edit":
                self.objects["143"].data["hvac_r27"] = 1000
            if bad == "ambiguous":
                data = (
                    group(ev.MOVING)
                    + " "
                    + group(c.RIGID)
                    + " S "
                    + group(ev.MOVING[:-1] + ["143"])
                    + " DONE"
                )
        else:
            ids = list(self.t.review["expected_selection"][phase])
            if phase == "water" and bad == "water_short":
                ids = ids[:-1]
            if phase == "water" and bad == "changed_after_water":
                self.vars["DBMOD"] = 1
            if phase == "air" and bad == "air_wrong":
                ids[-1] = "FFF"
            if phase == "air" and bad == "changed_after_pick":
                self.objects["20E"].data["length"] = 800.0
            if phase == "air" and bad == "late_doc":
                self.Count = 2
            data = "1D8 " + group(ids) + " DONE"
        with p.open("x", encoding="ascii") as f:
            f.write(data)

    def Regen(self, n):
        self.events.append("regen")

    def Save(self):
        require(not self.ReadOnly and not self.Saved, "saving an invalid state")
        self.events.append("save")
        if self.fault == "save_fault":
            raise RuntimeError("after save dispatch")
        self.saved = deepcopy(self.got)
        (self.root / "work.dwg").write_bytes(b"SIMULATED-ONLY-CHANGED")
        self.Saved = self.fault != "saved_dirty"
        self.vars["DBMOD"] = 0 if self.Saved else 1

    def Close(self, resave):
        require(
            not resave and self.Count == 1 and self.Saved and not self.vars["DBMOD"],
            "closed pending edits",
        )
        self.events.append("close")
        self.Count = 0
        if self.fault == "extra_copy" and not self.ReadOnly:
            (self.root / "side-file").touch()

    def guard(self, app, doc, work, pid, ro):
        require(
            app is self
            and doc is self
            and self.Count == 1
            and work == self.root / "work.dwg"
            and pid == 1
            and ro == self.ReadOnly,
            "identity changed",
        )


def exercise(t, fault):
    require(fault in CASES, "未知模拟类型")
    with tempfile.TemporaryDirectory(prefix="offline-shift-") as path, contextlib.ExitStack() as stack:
        root = Path(path)
        require(root.resolve() == root and root != c.ROOT and not root.is_relative_to(E), "mock dir")

        def check(p, *args):
            require(p.parent == root and p.resolve() == p and p.is_file(), "mock path")
            return p

        def read(r, k):
            return json.loads(check(r / k).read_text("utf8"))

        def digest(p):
            if check(p).read_bytes() == b"SIMULATED-ONLY":
                return ev.SEED
            return file_sha(p)

        def once(p, o):
            require(p.parent == root and p.name != "receipt.json", "no real receipt")
            jobs.once(p, o)

        def record(k, v):
            stack.enter_context(patch.object(k[0], k[1], v))

        def copy(src, dest, key):
            require(check(src) and digest(src) == key and dest.parent == root, "mock copy")
            with dest.open("xb") as f:
                f.write(src.read_bytes())

        def base(r, t0):
            require(r == root and t0 is t and digest(r / "base.dwg") == ev.SEED, "base")

        counter = [0]

        def clock():
            counter[0] += 2
            return counter[0]

        for obj, attrs in [
            (
                jobs,
                dict(
                    regular=check,
                    read=read,
                    item=lambda r, k: check(r / k),
                    baseline=base,
                    folder=lambda name: root,
                    prior=lambda: "a" * 64,
                    sha=digest,
                ),
            ),
            (
                drv,
                dict(
                    once=once,
                    read=read,
                    item=lambda r, k: check(r / k),
                    copy_new=copy,
                    sha=digest,
                    time=SimpleNamespace(sleep=lambda n: None),
                ),
            ),
            (guard, dict(process_stamp=lambda pid: 100)),
            (drv.common, dict(issuing_process=lambda x, y: True)),
            (
                c,
                dict(
                    ROOT=root,
                    item=lambda r, k: check(r / k),
                    time=SimpleNamespace(sleep=lambda n: None, monotonic=clock),
                ),
            ),
        ]:
            for k, v in attrs.items():
                record((obj, k), v)
        # Retain the actual fixed expression in memory; command traffic only reaches the in-memory Sim.
        stack.enter_context(patch.object(c, "ROOT", ev.BASE / "runs" / ev.JOB))
        fixed = {k: c.expression(k) for k in c.OUTPUT}
        stack.enter_context(patch.object(c, "ROOT", root))
        record((c, "expression"), lambda stage: fixed[stage])
        sim = Sim(root, t, fault)
        record((live, "guard"), sim.guard)
        trial = SimpleNamespace(wait_idle=lambda a: None, active=lambda a, p, r: sim)
        info = dict(pid=1, documents=sim.Count, profile="THvac30V1", elevated=False)
        (root / "base.dwg").write_bytes(b"SIMULATED-ONLY")
        once(root / "review.json", t.review)
        once(root / "plan.json", t.plan)
        once(root / "manifest.json", jobs.manifest(root))
        a = dict(
            version=jobs.VERSION,
            job_id=ev.JOB,
            pid=1,
            stamp=100,
            source_sha256=ev.SEED,
            plan_sha256=ev.PLAN,
            review_sha256=jobs.REVIEW,
            manifest_sha256=file_sha(root / "manifest.json"),
            prior_receipt="a" * 64,
            issued_ms=1,
            nonce="c" * 64,
            seal="d" * 64,
            parent_pid=2,
            parent_started=1.0,
        )
        for n in ["attempt", "consumed"]:
            once(root / (n + ".json"), a)
        journal = root / "journal.jsonl"
        journal.touch()
        events = []

        def log(phase, **kwargs):
            events.append(phase)
            with journal.open("a", encoding="utf8") as f:
                f.write(
                    json.dumps(dict(phase=phase, nonce=a["nonce"], ns=time.time_ns(), **kwargs)) + "\n"
                )

        if fault == "extra_file":
            (root / "side-file").touch()
        faulted = None
        try:
            key = drv.replay(root, t, a, sim, info, trial, log)
            log("disk_verified", sha256=key)
            copy(root / "work.dwg", root / "result.dwg", key)
            log("result", sha256=key)
            if fault == "trace_edit":
                journal.write_text(
                    journal.read_text("utf8").replace(
                        '"phase": "open_readonly"', '"phase": "open_write"'
                    ),
                    "utf8",
                )
            record(
                (jobs, "comparison"),
                lambda *a: dict(disk_matches=fault != "disk_fault", simulation=True),
            )
            review = jobs.report(root, t)
            require(review["trace_count"] == len(jobs.PHASES), "复查模拟器记录")
        except Exception as exc:
            faulted = type(exc).__name__ + ": " + str(exc)[:120]
        require((faulted is None) == (fault == "normal"), str((fault, faulted, events)))
        require(
            len(sim.posts) == len(set(sim.posts))
            and sim.events.count("save") <= 1
            and not (root / "receipt.json").exists(),
            "模拟发布或重发",
        )
        if fault == "normal":
            require(
                sim.events
                == ["open", "stretch", "regen", "save", "close", "reopen", "water", "air", "close"]
                and events == jobs.PHASES
                and sim.Count == 0,
                "模拟阶段不符",
            )
        if fault in ("occupied", "extra_file"):
            require(not sim.events, "空会话门槛")
        if fault in ("locked", "off_axis", "proxy", "bad_baseline"):
            require(not sim.posts, "初态不符却提交动作")
        if fault in (
            "timeout",
            "command_fault",
            "wrong_selection",
            "ambiguous",
            "dropped",
            "water_leak",
            "layer_drift",
            "tag_drift",
            "wrong_dir",
            "unrelated_edit",
        ):
            require("save" not in sim.events and "close" not in sim.events, "故障不应保存或关闭")
        if fault in ("save_fault", "saved_dirty"):
            require("close" not in sim.events, "未确认保存却关闭")
        if fault in (
            "reopen_drift",
            "late_doc",
            "water_short",
            "air_wrong",
            "changed_after_water",
            "changed_after_pick",
        ):
            require(sim.events.count("close") == 1 and sim.ReadOnly, "复核故障不应关闭")
        return dict(test=fault, passed=True, events=sim.events, log_phases=events, error=faulted)


if __name__ == "__main__":
    require(len(sys.argv) == 1, "无参数")
    t = ev.build("h15")
    print(
        json.dumps(
            dict(
                cases=[exercise(t, k) for k in CASES],
                no_real_job=True,
                cad_started=False,
                verified_native=False,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
