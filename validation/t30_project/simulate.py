import os
# ruff: noqa: E402
"""Controlled replay of the desktop adapter with a fake application and disposable directory only.
No live host, real job staging, DWG write or operating-system CAD registration is used.
"""

from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import sys
import json
import time
from copy import deepcopy as cp
from unittest.mock import patch
from contextlib import ExitStack

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools"), str(HERE)]
from t30_project import jobs, desktop, intake, records
from t30_local import live
from t30_local.jobs import once
from t30_engine import versions
from hvac_stage.store import sha
from eng import require
from check_real import getscene, case


class Object:
    def __init__(self, doc, k):
        self.doc = doc
        self.row = doc.data[k]
        self.Handle = k
        self.Layer = self.row["layer"]
        self.ObjectName = self.row["object_name"]
        self.Visible = True

    def __getattr__(self, name):
        if name.startswith("Hvac_"):
            return self.row["fields"][name[5:].upper()]
        raise AttributeError(name)

    def __setattr__(self, k, value):
        if k not in ("Hvac_R27", "Hvac_S5"):
            return super().__setattr__(k, value)
        d = self.doc
        d.sim.setters += 1
        require(not d.ReadOnly, "尝试写入只读副本")
        d.data[self.Handle]["fields"][k[5:]] = value
        d.mod = 1
        d.Saved = False
        if d.sim.fault == "setter_after_effect":
            raise RuntimeError("simulated after effect")
        if d.sim.fault == "wrong_value":
            d.data[self.Handle]["fields"][k[5:]] = value + 1
        if d.sim.fault == "other_edit":
            d.data["143"]["fields"]["R27"] += 1
        if d.sim.fault == "autofollow" and d.sim.setters == 1:
            d.data["1C5"]["fields"]["R27"] = 2000.0
        if d.sim.fault == "switch_mid":
            d.sim.documents = 2
        if d.sim.fault == "substitution":
            d.sim.path_changed = True


class Doc:
    def __init__(self, sim, filename, readonly):
        self.sim = sim
        self.data = cp(sim.saved if readonly else sim.pre)
        self.ReadOnly = readonly
        self.mod = 1 if sim.fault == "dirty_on_open" else 0
        self.Saved = not self.mod
        self.FullName = filename
        self.ModelSpace = NS(Count=sim.count)
        self.Layers = NS(
            Item=lambda layer: NS(
                Name=layer,
                Lock=sim.fault == "locked",
                LayerOn=sim.fault != "hidden",
                Freeze=sim.fault == "frozen",
            )
        )
        if sim.fault == "reopen_loss" and readonly:
            self.data = cp(sim.pre)
        if sim.fault == "initial_wrong" and not readonly:
            self.data["142"]["fields"]["R27"] += 1
        if sim.fault == "initial_disconnect" and not readonly:
            self.data["1C5"]["ports"].pop("1")

    def HandleToObject(self, h):
        return Object(self, h)

    def GetVariable(self, k):
        return dict(
            INSUNITS=0 if self.sim.fault == "units" else 4,
            TILEMODE=1,
            UCSORG=(1, 0, 0) if self.sim.fault == "ucs" else (0, 0, 0),
            UCSXDIR=(1, 0, 0),
            UCSYDIR=(0, 1, 0),
            DBMOD=self.mod,
        )[k]

    def Regen(self, value):
        require(value == 1, "regen")

    def Save(self):
        self.sim.saves += 1
        require(not self.ReadOnly and self.sim.saves == 1, "保存被重发")
        self.sim.saved = cp(self.data)
        # The test work file is already a disposable isolated copy; never touch input or production files.
        require(Path(self.FullName) == self.sim.root / "work.dwg", "外部路径")
        if self.sim.fault != "silent_save":
            Path(self.FullName).write_bytes(self.sim.result_bytes)
        if self.sim.fault == "save_after_effect":
            raise RuntimeError("save stopped")
        self.mod = 1 if self.sim.fault == "dirty_after_save" else 0
        self.Saved = not self.mod

    def Close(self, save):
        require(save is False and self.sim.documents == 1 and self.mod == 0, "不能关闭")
        self.sim.closes += 1
        self.sim.documents = 0


class Sim:
    def __init__(self, fixture, root, fault):
        self.pre = fixture.before
        self.result_bytes = fixture.candidate_bytes
        self.count = len(fixture.s.top["rows"])
        self.saved = None
        self.root = root
        self.fault = fault
        self.setters = 0
        self.saves = 0
        self.closes = 0
        self.opens = []
        self.documents = int(fault == "open_user_document")
        self.path_changed = False
        self.Documents = self

    @property
    def Count(self):
        return self.documents

    def GetAcadState(self):
        return NS(IsQuiescent=self.fault != "busy")

    def Open(self, name, readonly):
        require(
            Path(name) == self.root / "work.dwg"
            and self.documents == 0
            and type(readonly) is bool
            and len(self.opens) < 2,
            "不允许的打开操作",
        )
        self.opens.append(readonly)
        self.documents = 1
        self.d = Doc(self, name, readonly)

    def wait_idle(self, app):
        require(app is self, "wrong host")

    def active(self, app, path, ro):
        require(app is self and Path(self.d.FullName) == path and self.d.ReadOnly == ro, "错误目标")
        return self.d

    def check(self, app, doc, path, pid, ro):
        require(
            app is self
            and self.documents == 1
            and doc is self.d
            and doc.ReadOnly == ro
            and not self.path_changed
            and path == self.root / "work.dwg",
            "模拟现场变化",
        )


def fixture(code):
    path, spec, b, a, r = versions.proof(code)
    s = getscene(spec["source"])
    cand = getscene("h13-" + code)
    ticket, plan = case(
        s, "把办公室A风口风量调到800m3/h" if code == "04" else "把FP-204盘管的代号改为FP-204-H13"
    )
    raw = records.scan(s.source, s.sha)
    raw2 = records.scan(cand.source, cand.sha)
    rv = intake.review(ticket, plan["plan_sha256"])
    require(not rv["can_prepare"], "不允许真实试验")
    return NS(
        s=s,
        can=cand,
        plan=plan,
        rv=rv,
        ticket=ticket,
        raw=raw,
        raw2=raw2,
        before=b,
        after=a,
        candidate_bytes=path.read_bytes(),
    )


def run_one(t, fault):
    with tempfile.TemporaryDirectory(prefix="offline-only-") as folder, ExitStack() as scope:
        root = Path(folder).resolve()
        app = Sim(t, root, fault)
        mode = "simulated_only"
        state = root, t.s, t.plan, t.raw, t.rv

        def regular(path, *_):
            require(path.parent == root and path.is_file() and path.resolve() == path, "仅临时文件")
            return path

        def duplicate(a, b, key):
            require(a.parent == root == b.parent and sha(a) == key and not b.exists(), "非模拟副本")
            with b.open("xb") as fp:
                fp.write(a.read_bytes())

        def dispatch_read(name, key, need_top):
            require(Path(name).parent == root and sha(Path(name)) == key == t.can.sha, "非模拟成果")
            return t.can

        def scan(name, key):
            require(Path(name).parent == root and sha(Path(name)) == key == t.can.sha, "非模拟成果")
            return t.raw2

        def nohost(*a, **kw):
            raise RuntimeError("test must never enter a live host")

        for module, k, v in [
            (jobs, "regular", regular),
            (
                jobs,
                "validate_source",
                lambda s, r: require(r == root and sha(root / "base.dwg") == s.sha, "基准变化"),
            ),
            (jobs, "process_stamp", lambda pid: 7.0 if fault == "pid_reuse" else 5.0),
            (live, "host", nohost),
            (live, "guard", app.check),
            (desktop.native, "frame", lambda d, *args: cp(d.data)),
            (desktop, "copy_new", duplicate),
            (desktop.time, "sleep", lambda _: None),
            (desktop.scene, "load", dispatch_read),
            (records, "scan", scan),
        ]:
            scope.enter_context(patch.object(module, k, v))
        (root / "base.dwg").write_bytes(t.s.top["path"].read_bytes())
        once(root / "request.json", {"type": mode})
        once(root / "review.json", t.rv)
        once(root / "manifest.json", jobs.manifest(root, t.rv))
        attempt = dict(
            job_id=root.name,
            pid=456,
            host_started=5.0,
            review_sha256=t.rv["review_sha256"],
            plan_sha256=t.plan["plan_sha256"],
            release=jobs.VERSION,
            nonce="0" * 32,
            parent_pid=345,
            parent_started=1.0,
            worker_seal="0" * 64,
            manifest_sha256=sha(root / "manifest.json"),
            issued_ms=time.time_ns() // 1_000_000,
        )
        once(root / "attempt.json", attempt)
        once(root / "consumed.json", attempt)
        logfile = root / "journal.jsonl"
        notes = []

        def log(phase, **values):
            line = dict(phase=phase, ns=time.time_ns(), **values)
            notes.append(phase)
            with logfile.open("a", encoding="utf8") as stream:
                stream.write(json.dumps(line, ensure_ascii=False) + "\n")
            if phase == "readback" and fault == "halt":
                once(root / "failure.json", dict(qa=True))
            if phase == "native_changed" and fault == "disk_drift":
                (root / "work.dwg").write_bytes(b"TEST")

        err = None
        out = None
        try:
            key = desktop.perform(
                state, attempt, app, dict(pid=456, documents=0, elevated=fault == "elevated"), app, log
            )
            desktop.publish(state, attempt, key, log)
            if fault == "corrupt_log":
                log("extra")
            if fault == "corrupt_frame":
                (root / "changed.json").write_text("{}", "utf8")
            if fault == "corrupt_result":
                (root / "result.dwg").write_bytes(b"TEST")
            out = jobs.report(state)
        except (ValueError, RuntimeError) as e:
            err = str(e)[:100]
        require(
            sha(root / "base.dwg") == t.s.sha and not (root / "receipt.json").exists(),
            "不允许生成真实回执",
        )
        require(
            len(app.opens) <= 2
            and app.opens in ([], [False], [False, True])
            and app.saves <= 1
            and app.closes <= 2
            and app.setters <= len(t.plan["changes"]),
            "操作被重发",
        )
        if fault in ("ok", "autofollow"):
            require(
                not err
                and out
                and out["checks"]["observed"] == t.plan["changes"]
                and app.saves == 1
                and app.closes == 2
                and app.documents == 0
                and app.setters == len(t.plan["changes"]) - int(fault == "autofollow"),
                str(err),
            )
        else:
            require(err and not out, "未拦截 " + fault)
            if fault in ("pid_reuse", "open_user_document", "elevated", "busy"):
                require(not app.opens, "不应打开副本")
            if fault in (
                "locked",
                "hidden",
                "frozen",
                "units",
                "ucs",
                "dirty_on_open",
                "initial_wrong",
                "initial_disconnect",
            ):
                require(app.setters == 0 and app.saves == 0, "不应修改或保存")
            if fault in ("setter_after_effect", "wrong_value", "halt", "switch_mid", "substitution"):
                require(app.setters == 1 and app.saves == app.closes == 0, "异常后不应继续")
            if fault in ("other_edit", "disk_drift"):
                require(app.saves == app.closes == 0, "越界后不应保存")
            if fault in ("silent_save", "dirty_after_save", "save_after_effect"):
                require(app.saves == 1 and not app.closes, "保存未核，不应关闭")
            if fault == "reopen_loss":
                require(app.closes == 1 and app.opens == [False, True], "重开失败保留现场")
        return dict(
            mode=mode,
            case=fault,
            setters=app.setters,
            saves=app.saves,
            closes=app.closes,
            opened_readonly_flags=app.opens,
            stopped=bool(err),
            last=notes[-1] if notes else None,
            reason=err,
            receipt_written=False,
        )


def run():
    variants = [
        "ok",
        "autofollow",
        "open_user_document",
        "elevated",
        "busy",
        "pid_reuse",
        "locked",
        "hidden",
        "frozen",
        "units",
        "ucs",
        "dirty_on_open",
        "initial_wrong",
        "initial_disconnect",
        "setter_after_effect",
        "wrong_value",
        "other_edit",
        "switch_mid",
        "substitution",
        "halt",
        "disk_drift",
        "silent_save",
        "dirty_after_save",
        "save_after_effect",
        "reopen_loss",
        "corrupt_log",
        "corrupt_frame",
        "corrupt_result",
    ]
    a = fixture("04")
    results = [run_one(a, v) for v in variants]
    b = fixture("03")
    rename = run_one(b, "ok")
    require(rename["setters"] == 1, "改代号次数错误")
    return dict(
        flow=results,
        rename=rename,
        scope="内存中的替代宿主和一次性临时文件。使用已封存 H13 字节模拟保存结果，未调用 AutoCAD、真实授权或项目写入，也不生成生产回执。",
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
