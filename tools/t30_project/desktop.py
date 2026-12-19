"""Fresh proof of zero-document ownership. Explicit property setters only. Never repeat a setter or Close."""

from pathlib import Path
import os
import hmac
import sys
import re
import json
import time
from eng import BASE, require
from hvac_stage.store import sha
from t30_local import model, live, native
from t30_local.jobs import once
from t30_engine.jobs import copy_new, validate_installation
from t30_intent import scene
from . import evidence, jobs, records


def writable(doc, obj, ref):
    require(
        obj.Handle == ref["handle"]
        and obj.Layer == ref["layer"]
        and obj.ObjectName == live.CLASSES[ref["dxf_class"]]
        and obj.Hvac_Runtime == ref["fields"]["RUNTIME"],
        "原生对象身份变化",
    )
    layer = doc.Layers.Item(ref["layer"])
    require(
        layer.Name == ref["layer"]
        and not layer.Lock
        and not layer.Freeze
        and layer.LayerOn
        and obj.Visible,
        "目标层或构件不可编辑",
    )


def change(doc, item, ref, stable, idle, log, first=False):
    h = item["handle"]
    k = item["field"]
    old = item["before"]
    goal = item["after"]
    stable()
    obj = doc.HandleToObject(h)
    writable(doc, obj, ref)
    require(
        k in ("fields.R27", "fields.S5") and ref["fields"][k.split(".")[1]] == old and old != goal,
        "非许可字段或实值已变",
    )
    if k == "fields.R27":
        require(
            ref["kind"] in ("terminal", "duct")
            and obj.Hvac_Runtime in (1, 11)
            and type(goal) in (int, float)
            and 0 < goal <= 100000,
            "非目标送风属性",
        )
    else:
        require(
            ref["kind"] == "fcu"
            and obj.Hvac_Runtime == 8
            and obj.Hvac_S4 == "风机盘管"
            and type(goal) is str,
            "非目标盘管",
        )

    def read():
        return live.normalized(obj.Hvac_R27 if k == "fields.R27" else obj.Hvac_S5)

    actual = read()
    if not first and actual == goal:
        stable()
        log("already_target", handle=h, field=k, value=goal)
        return
    require(actual == old, "不是计划原值，停止 " + h)
    stable()
    log("setter", handle=h, field=k, value=actual)
    writable(doc, obj, ref)
    require(read() == old, "写前状态变化")
    stable()
    if k == "fields.R27":
        obj.Hvac_R27 = float(goal)
    else:
        obj.Hvac_S5 = goal
    # No Update() call or retry after a setter error: the property may already have taken effect.
    idle()
    stable()
    actual = read()
    log("readback", handle=h, field=k, value=actual)
    require(actual == goal, "即时回读不符，保留现场")


def assert_task(root, attempt):
    require(
        not os.path.lexists(root / "failure.json")
        and not os.path.lexists(root / "receipt.json")
        and jobs.read(root, "attempt.json") == attempt == jobs.read(root, "consumed.json")
        and sha(jobs.item(root, "manifest.json")) == attempt["manifest_sha256"],
        "任务状态变化",
    )


def empty(app, info, attempt):
    require(
        info["pid"] == attempt["pid"]
        and info["documents"] == app.Documents.Count == 0
        and info["elevated"] is False
        and app.GetAcadState().IsQuiescent
        and jobs.process_stamp(info["pid"]) == attempt["host_started"],
        "会话、权限或文档数不符合条件",
    )


def perform(state, attempt, app, info, trial, log):
    root, s, p, raw, rv = state
    work = root / "work.dwg"
    pid = attempt["pid"]
    keys = p["expected_top_existing"]
    assert_task(root, attempt)
    empty(app, info, attempt)
    jobs.validate_source(s, root)
    log("authorized")
    copy_new(root / "base.dwg", work, s.sha)
    log("work_copy")

    def idle():
        trial.wait_idle(app)

    def opening(ro, key):
        assert_task(root, attempt)
        empty(app, info, attempt)
        require(sha(jobs.item(root, "work.dwg")) == key, "任务副本已变")
        allowed = jobs.BASE_FILES | {"attempt.json", "consumed.json", "journal.jsonl", "work.dwg"}
        if ro:
            allowed |= {"before.json", "changed.json", "work.bak"}
        require(jobs.listing(root) <= allowed, "打开前出现其他文件，停止")
        log("open_readonly" if ro else "open_write")
        app.Documents.Open(str(work), ro)
        time.sleep(1.5)
        idle()
        doc = trial.active(app, work, ro)

        def stable():
            live.guard(app, doc, work, pid, ro)
            assert_task(root, attempt)
            require(
                jobs.item(root, "work.dwg").stat().st_nlink == 1
                and doc.GetVariable("INSUNITS") == 4
                and doc.GetVariable("TILEMODE") == 1
                and doc.ModelSpace.Count == len(s.top["rows"])
                and tuple(doc.GetVariable("UCSORG")) == (0, 0, 0)
                and tuple(doc.GetVariable("UCSXDIR")) == (1, 0, 0)
                and tuple(doc.GetVariable("UCSYDIR")) == (0, 1, 0),
                "不是原单文档 WCS 毫米任务副本",
            )

        stable()
        db = int(doc.GetVariable("DBMOD"))
        require(db in (0, 4), "载入即发生编辑")
        return doc, stable, db

    def snapshot(doc, stable, name):
        stable()
        frame = native.frame(doc, s.top, {"handle": keys[0]}, stable)
        stable()
        once(root / (name + ".json"), frame)
        log("native_" + name)
        return frame

    doc, stable, db = opening(False, s.sha)
    before = snapshot(doc, stable, "before")
    evidence.compare_frame(s.disk, before)
    want, target = evidence.patch(before, p)
    require(target == rv["independent_recalculation"]["trees_after"], "实测联算不符")
    for h in keys:
        writable(doc, doc.HandleToObject(h), before[h])
    stable()
    require(
        doc.GetVariable("DBMOD") == db and sha(jobs.item(root, "work.dwg")) == s.sha,
        "写入前工作图被改变",
    )
    jobs.validate_source(s, root)
    for i, event in enumerate(p["changes"]):
        require(jobs.process_stamp(pid) == attempt["host_started"], "有新进程或 PID 复用")
        jobs.check_scope(root, s.source, expected=attempt["grant_binding"])
        change(doc, event, before[event["handle"]], stable, idle, log, i == 0)
    stable()
    doc.Regen(1)
    idle()
    changed = snapshot(doc, stable, "changed")
    native.equal_measurements(want, changed)
    stable()
    require(
        sha(jobs.item(root, "work.dwg")) == s.sha and int(doc.GetVariable("DBMOD")) & 1,
        "保存前内容已变或更改未落入数据库",
    )
    jobs.validate_source(s, root)
    stable()
    jobs.check_scope(root, s.source, expected=attempt["grant_binding"])
    log("save")
    doc.Save()
    idle()
    stable()
    new = sha(jobs.item(root, "work.dwg"))
    require(new != s.sha and doc.Saved and doc.GetVariable("DBMOD") == 0, "保存失败或尚有更改")
    log("close_saved")
    stable()
    require(doc.Saved and doc.GetVariable("DBMOD") == 0, "出现新编辑")
    doc.Close(False)
    idle()
    empty(app, info, attempt)
    check, guard, db2 = opening(True, new)
    reopened = snapshot(check, guard, "reopened")
    native.equal_measurements(want, reopened)
    guard()
    require(
        sha(jobs.item(root, "work.dwg")) == new and check.GetVariable("DBMOD") == db2,
        "只读复核期间状态不符",
    )
    log("close_readonly")
    guard()
    check.Close(False)
    idle()
    empty(app, info, attempt)
    log("empty_host")
    assert_task(root, attempt)
    require(sha(jobs.item(root, "work.dwg")) == new, "关闭后图纸变化")
    once(
        root / "session.json",
        dict(
            pid=pid,
            host_started=attempt["host_started"],
            documents_before=0,
            documents_after=0,
            saved=True,
            dbmod_saved=0,
            dbmod_reopened=db2,
            read_only_reopen=True,
            result_sha256=new,
        ),
    )
    return new


def publish(state, attempt, key, log):
    root, s, p, raw, rv = state
    work = root / "work.dwg"
    assert_task(root, attempt)
    jobs.validate_source(s, root)
    log("disk_check")
    dest = scene.load(str(work), key, need_top=True)
    raw_after = records.scan(str(work), key)
    evidence.evidence_check(
        s,
        dest,
        p,
        *[jobs.read(root, t + ".json") for t in ("before", "changed", "reopened")],
        raw,
        raw_after,
    )
    assert_task(root, attempt)
    jobs.validate_source(s, root)
    copy_new(work, root / "result.dwg", key)
    log("publish_copy")


def issuing_process(pid, started):
    # On this host a Windows venv .exe is a launcher between the server and the interpreter.
    import psutil

    require(type(pid) is int and pid > 0, "错误的父进程")
    parent = psutil.Process().parent()
    venv = BASE / "venv/Scripts/python.exe"
    require(parent is not None and Path(sys.executable) == venv, "非指定 Python 运行环境")
    if parent.pid != pid:
        require(Path(parent.exe()) == venv, "非已知的 Windows Python 启动器")
        parent = parent.parent()
    require(
        parent is not None
        and parent.pid == pid
        and parent.create_time() == started
        and Path(parent.exe()) == Path(sys._base_executable),
        "父进程不是原始 MCP 实例",
    )
    return True


def verify_handoff(attempt, secret, state):
    orig = {
        k: v
        for k, v in attempt.items()
        if k not in ("nonce", "worker_seal", "parent_pid", "parent_started")
    }
    root, _, p, _, rv = state
    require(
        type(secret) is str
        and re.fullmatch("[0-9a-f]{64}", secret)
        and hmac.compare_digest(model.fingerprint([secret, orig]), attempt["worker_seal"])
        and issuing_process(attempt["parent_pid"], attempt["parent_started"]),
        "不是获准进程发起的一次性移交",
    )
    require(
        orig["release"] == jobs.VERSION
        and orig["job_id"] == root.name
        and orig["review_sha256"] == rv["review_sha256"]
        and orig["plan_sha256"] == p["plan_sha256"]
        and orig["manifest_sha256"] == sha(jobs.item(root, "manifest.json"))
        and type(orig["issued_ms"]) is int
        and 0 <= time.time_ns() // 1_000_000 - orig["issued_ms"] <= 240_000
        and orig["host_started"] == jobs.process_stamp(orig["pid"]),
        "工作进程启动时任务或宿主已变化",
    )


def run(attempt, handoff):
    require(Path(__file__).resolve().parent == BASE / "tools/t30_project", "仅在正式安装中启用")
    validate_installation()
    require(issuing_process(attempt["parent_pid"], attempt["parent_started"]), "移交进程不符")
    state = jobs.verify(attempt["job_id"])
    root = state[0]
    require(
        jobs.listing(root) == jobs.BASE_FILES | {"attempt.json"}
        and jobs.read(root, "attempt.json") == attempt,
        "任务已有执行痕迹",
    )
    verify_handoff(attempt, handoff, state)
    jobs.check_scope(root, state[1].source, expected=attempt["grant_binding"])
    once(root / "consumed.json", attempt)
    with (root / "journal.jsonl").open("x", encoding="utf8") as stream:

        def log(phase, **kwargs):
            stream.write(
                json.dumps(
                    dict(phase=phase, ns=time.time_ns(), **kwargs), ensure_ascii=False, allow_nan=False
                )
                + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())

        try:
            with live.host(attempt["pid"]) as (app, info, trial):
                key = perform(state, attempt, app, info, trial, log)
            publish(state, attempt, key, log)
        except Exception as err:
            log(
                "stopped",
                kind=type(err).__name__,
                reason=str(err)[:160] if isinstance(err, (ValueError, RuntimeError)) else "未确认",
            )
            raise
    receipt = jobs.report(state)
    assert_task(root, attempt)
    once(root / "receipt.json", receipt)
