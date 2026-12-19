"""Single 50 mm stretch in the locked Hydro derivative. All entry points require an approved, empty session."""

from pathlib import Path
import os
import time
import json
from eng import require, BASE
from hvac_stage.store import sha
from t30_local import live, native
from t30_local.jobs import once
from t30_project import desktop as common
from t30_project.jobs import item, read, listing
from t30_engine.jobs import validate_installation, copy_new
from . import evidence as ev, commands, guard, jobs


def assert_job(root, attempt):
    require(
        root == jobs.folder(ev.JOB)
        and not os.path.lexists(root / "failure.json")
        and not os.path.lexists(root / "receipt.json")
        and read(root, "attempt.json") == attempt == read(root, "consumed.json")
        and sha(item(root, "manifest.json")) == attempt["manifest_sha256"]
        and read(root, "manifest.json") == jobs.manifest(root),
        "试验包、基准或状态发生变化",
    )


def replay(root, t, attempt, app, info, trial, log):
    pid = attempt["pid"]
    stamp = attempt["stamp"]
    work = root / "work.dwg"
    expected = t.review["expected_selection"]
    first = None

    def empty():
        require(
            info["pid"] == pid
            and info["documents"] == app.Documents.Count == 0
            and info["elevated"] is False
            and info["profile"] == "THvac30V1"
            and guard.process_stamp(pid) == stamp
            and app.GetAcadState().IsQuiescent,
            "不是已验证的同次独占空闲会话",
        )

    def idle():
        trial.wait_idle(app)

    def task():
        assert_job(root, attempt)
        require(common.issuing_process(attempt["parent_pid"], attempt["parent_started"]), "父进程已失效")

    def opening(ro, key):
        task()
        empty()
        jobs.baseline(root, t)
        allowed = jobs.BASE_FILES | {"attempt.json", "consumed.json", "journal.jsonl", "work.dwg"}
        extra = {"before.json", "changed.json", "gesture.txt"} if ro else set()
        names = listing(root)
        require(
            allowed | extra <= names <= allowed | extra | ({"work.bak"} if ro else set())
            and sha(item(root, "work.dwg")) == key,
            "副本指纹或初始文件集变化",
        )
        log("open_readonly" if ro else "open_write", sha256=key)
        app.Documents.Open(str(work), ro)
        time.sleep(1.5)
        idle()
        doc = trial.active(app, work, ro)

        def stable():
            guard.fixed(app, doc, work, ro, pid, stamp, 89)
            task()

        stable()
        db = int(doc.GetVariable("DBMOD"))
        require(db in (0, 4), "副本载入时出现未经核实的编辑")
        return doc, stable, db

    def snap(doc, stable, phase):
        stable()
        frame = native.frame(doc, t.m, {"handle": "137"}, stable)
        texts = {
            h: live.get_live(doc.HandleToObject(h), v, {})
            for h, v in t.m["rows"].items()
            if v["kind"] == "text"
        }
        lengths = {
            h: live.normalized(doc.HandleToObject(h).Hvac_R28)
            for h, v in frame.items()
            if v["kind"] == "reducer"
        }
        state = dict(frame=frame, text=texts, lengths=lengths)
        stable()
        once(root / (phase + ".json"), state)
        jobs.snapshot(t, state, phase)
        log(phase, evidence_sha256=sha(item(root, phase + ".json")))
        return ev.fp(state)

    def post(phase, doc, stable):
        task()
        selection = commands.post(root, phase, doc, stable, idle, expected)
        log(
            phase,
            command_sha256=ev.fp(commands.expression(phase)),
            evidence_sha256=sha(item(root, commands.OUTPUT[phase])),
        )
        return selection

    task()
    empty()
    jobs.baseline(root, t)
    log("admitted")
    copy_new(root / "base.dwg", work, ev.SEED)
    log("copy")
    d, stable, db = opening(False, ev.SEED)
    first = snap(d, stable, "before")
    for h in ev.MOVING:
        guard.visible(d, h, t.m["frame"][h])
    stable()
    jobs.baseline(root, t)
    require(sha(item(root, "work.dwg")) == ev.SEED and d.GetVariable("DBMOD") == db, "写前基准已变")
    acted = post("stretch", d, stable)
    require(
        acted["previous"] == ev.MOVING and int(d.GetVariable("DBMOD")) & 1,
        "未确认单次伸缩作用于预期对象",
    )
    d.Regen(1)
    idle()
    stable()
    log("measured")
    changed = snap(d, stable, "changed")
    require(changed != first, "无原生位移")
    jobs.baseline(root, t)
    stable()
    require(
        sha(item(root, "work.dwg")) == ev.SEED and d.GetVariable("DBMOD") & 1, "保存前基准或内容异常"
    )
    log("save")
    d.Save()
    idle()
    stable()
    new = sha(item(root, "work.dwg"))
    require(new != ev.SEED and d.Saved and d.GetVariable("DBMOD") == 0, "未确认保存")
    log("close_saved", sha256=new)
    stable()
    require(d.Saved and d.GetVariable("DBMOD") == 0 and sha(item(root, "work.dwg")) == new, "有新编辑")
    d.Close(False)
    idle()
    empty()
    ro, check, db2 = opening(True, new)
    require(snap(ro, check, "reopened") == changed, "保存后只读重开不一致")
    check()
    require(sha(item(root, "work.dwg")) == new and ro.GetVariable("DBMOD") == db2, "重开时发生变化")
    selected = {}
    for phase in ("water", "air"):
        selected[phase] = post(phase, ro, check)
        require(
            selected[phase] == expected[phase]
            and ro.GetVariable("DBMOD") in (0, 4)
            and sha(item(root, "work.dwg")) == new,
            "选集或只读状态异常",
        )
    require(
        set(selected["water"]) & set(selected["air"]) == {"137"}
        and snap(ro, check, "selected") == changed,
        "选集或选择后原生属性改变",
    )
    db3 = ro.GetVariable("DBMOD")
    check()
    require(db3 in (0, 4) and sha(item(root, "work.dwg")) == new, "关闭前出现新编辑")
    log("close_readonly")
    ro.Close(False)
    idle()
    empty()
    task()
    require(sha(item(root, "work.dwg")) == new, "关闭后磁盘变化")
    log("empty")
    once(
        root / "session.json",
        dict(
            pid=pid,
            host_started=stamp,
            documents_before=0,
            documents_after=0,
            read_only_reopen=True,
            saved=True,
            dbmod_saved=0,
            dbmod_reopened=db2,
            dbmod_selected=db3,
            result_sha256=new,
        ),
    )
    return new


def run(attempt, secret):
    require(Path(__file__).resolve().parent == BASE / "tools/t30_stretch", "仅限本机正式安装")
    validate_installation()
    jobs.assert_envelope(attempt)
    require(common.issuing_process(attempt["parent_pid"], attempt["parent_started"]), "非当前 MCP 实例")
    root, t = jobs.verify(attempt["job_id"])
    require(
        listing(root) == jobs.BASE_FILES | {"attempt.json"} and read(root, "attempt.json") == attempt,
        "已执行或任务已改",
    )
    jobs.handoff(attempt, secret, root)
    for stage in commands.OUTPUT:
        commands.expression(stage)
    once(root / "consumed.json", attempt)
    with (root / "journal.jsonl").open("x", encoding="utf8") as stream:

        def log(phase, **kw):
            stream.write(
                json.dumps(
                    dict(phase=phase, nonce=attempt["nonce"], ns=time.time_ns(), **kw),
                    ensure_ascii=False,
                    allow_nan=False,
                )
                + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())

        try:
            with live.host(attempt["pid"]) as (app, info, trial):
                key = replay(root, t, attempt, app, info, trial, log)
            assert_job(root, attempt)
            jobs.baseline(root, t)
            res = ev.comparison(t, str(root / "work.dwg"), key)
            require(res["disk_matches"], "逐项磁盘检查未通过")
            log("disk_verified", sha256=key)
            assert_job(root, attempt)
            copy_new(root / "work.dwg", root / "result.dwg", key)
            log("result", sha256=key)
        except Exception as exc:
            log("stop", error=type(exc).__name__)
            raise
    receipt = jobs.report(root, t)
    assert_job(root, attempt)
    once(root / "receipt.json", receipt)
