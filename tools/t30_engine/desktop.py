"""One-shot H14 adapter. No user-provided expressions, paths, property names or runtime IDs."""

import json
import os
import time
from eng import require
from hvac_stage.store import sha, regular
from t30_local import native, live
from t30_local.jobs import once, read_job
from .jobs import PLAN, SEED, JOB, verified, copy_new, report, selection_read, directory
from .checks import validate_snapshot, close_xyz

# Keys are the measured API vocabulary, never user input. The exact field list is plan-pinned too.
PROPS = {
    "fields.R2": "Hvac_R2",
    "fields.R5": "Hvac_R5",
    "fields.R7": "Hvac_R7",
    "fields.R9": "Hvac_R9",
    "fields.R28": "Hvac_R28",
    "geometry.PT0": "Hvac_Pt0",
    "geometry.PT2": "Hvac_Pt2",
    "geometry.PT3": "Hvac_Pt3",
    "geometry.START": "Hvac_Start",
    "geometry.END": "Hvac_End",
    "text": "TextString",
}
FIELDS = {
    "reducer": {"fields.R5", "fields.R7", "fields.R28", "geometry.PT2"},
    "tee": {"fields.R5", "fields.R7", "fields.R9", "geometry.PT0", "geometry.PT2", "geometry.PT3"},
    "flange": {"fields.R2", "geometry.PT0", "geometry.PT2"},
    "duct": {"fields.R2", "geometry.START", "geometry.END"},
    "text": {"text"},
}


def write_sequence(plan, m):
    from t30_local.model import fingerprint

    require(
        plan["plan_sha256"] == PLAN == fingerprint({k: v for k, v in plan.items() if k != "plan_sha256"})
        and m["sha256"] == SEED,
        "试验计划指纹不符",
    )
    queue = list(plan["edits"])
    for x in plan["derived_lengths"]:
        queue.append(
            dict(
                handle=x["handle"],
                kind="reducer",
                field=x["field"],
                before=x["before_mm"],
                after=x["after_mm"],
            )
        )
    for h, x in plan["labels"].items():
        queue.append(dict(handle=h, kind="text", field="text", before=x["before"], after=x["after"]))
    require(len(queue) == len({(c["handle"], c["field"]) for c in queue}) == 34, "计划范围异常")
    for c in queue:
        h = c["handle"]
        field = c["field"]
        r = m["rows"][h]
        v = c["after"]
        require(c["kind"] == r["kind"] and field in FIELDS[r["kind"]] and field in PROPS, "无对应适配器")
        if field == "text":
            require(
                r["layer"] == "H01-REF-TEXT"
                and r["text"] == c["before"]
                and len(v) < 120
                and not any(t in v for t in "\r\n%\\"),
                "非指定文字",
            )
        elif field.startswith("geometry."):
            require(close_xyz(c["before"], v, 140) and v[2] == c["before"][2] == 3000, "坐标位移越界")
        else:
            require(
                0 < v <= 1300 and (v in (400.0, 630.0) or (field == "fields.R28" and h == "1D7")),
                "非批准尺寸",
            )

    # Change the section before its derived length. Check R28 only after the endpoints:
    # if the runtime derived it already, no independent setter should be sent.
    # For 0.2 mm flanges move the leading face first so the temporary axis cannot invert.
    def priority(c):
        name = c["field"]
        h = c["handle"]
        kind = c["kind"]
        order = 0 if name.startswith("fields.") else 1
        if name == "fields.R28":
            order = 3
        if kind == "flange" and name.startswith("geometry."):
            g = m["frame"][h]["geometry"]
            from .air import dot, vec

            along = dot(vec(g["PT0"], g["PT2"]), vec(c["before"], c["after"]))
            require(abs(along) > 0.00001, "法兰位移不在原轴线上")
            order = 1 if (name == "geometry.PT2") == (along > 0) else 2
        return (["reducer", "tee", "flange", "duct", "text"].index(kind), h, order, name)

    return sorted(queue, key=priority)


def equal_value(field, a, b):
    if field.startswith("geometry."):
        return close_xyz(a, b, 0.002)
    if field == "fields.R28":
        return type(a) in (int, float) and abs(a - b) <= 0.002
    return a == b


def apply_field(obj, c, ref, stable, log, idle):
    field = c["field"]
    h = c["handle"]
    prop = PROPS[field]
    v = c["after"]
    stable()
    require(
        obj.Handle == h == ref["handle"]
        and obj.Layer == ref["layer"]
        and obj.ObjectName == live.CLASSES[ref["dxf_class"]]
        and field in FIELDS[ref["kind"]],
        "写前对象身份异常 " + h,
    )
    if field != "text":
        require(obj.Hvac_Runtime == ref["fields"]["RUNTIME"], "专业类型变化")
    old = live.normalized(getattr(obj, prop))
    log("prior", handle=h, field=field, value=old)
    if equal_value(field, old, v):
        log("already_target", handle=h, field=field)
        return False
    require(equal_value(field, old, c["before"]), "实际字段不是原值或目标值，停止 " + h + "." + field)
    if field.startswith("geometry."):
        import pythoncom
        from win32com.client import VARIANT

        value = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(map(float, v)))
    elif field == "text":
        value = v
    else:
        value = float(v)
    stable()
    log("put", handle=h, field=field)
    setattr(obj, prop, value)
    idle()
    stable()
    new = live.normalized(getattr(obj, prop))
    log("read_after_put", handle=h, field=field, value=new)
    require(equal_value(field, new, v), "属性未确认，禁止重发 " + h + "." + field)
    return True


def selection_expression(root):
    # Fixed, tested air-system seed. Values are constants, including the only output location.
    require(root == directory(JOB), "非任务目录")
    folder = root.as_posix() + "/"
    dest = folder + "selection.txt"
    cond = (
        '(and (= (strcase (getvar "DWGNAME")) "WORK.DWG") (= (strcase (vl-string-translate "\\\\" "/" (getvar "DWGPREFIX"))) "'
        + folder.upper()
        + '") (= (getvar "CPROFILE") "THvac30V1") (= (getvar "INSUNITS") 4) (= (getvar "TILEMODE") 1))'
    )
    body = """(sssetfirst nil nil) (setq s (ssget "_X" '((0 . "TCH_DBHVACDUCT") (410 . "Model")))) (command "_.SELECT" s "") (setq s (ssget "_P")) (if (and s (= (sslength s) 9)) (progn (princ "9 " f) (command "XTXZ" "F" '(2500.0 7000.0 3000.0)) (if (= (getvar "CMDNAMES") "XTXZ") (command "")) (if (= (getvar "CMDNAMES") "XTXZ") (command)) (setq s (ssget "_P")) (if s (progn (setq i 0) (repeat (sslength s) (prin1 (cdr (assoc 5 (entget (ssname s i)))) f) (princ " " f) (setq i (1+ i))) (sssetfirst nil nil)))))"""
    cmd = (
        "(if "
        + cond
        + " ((lambda (f / s i) (if f (progn (vl-load-com) "
        + body
        + ' (princ "DONE" f) (close f))) (princ)) (open "'
        + dest
        + '" "w")))'
    )
    require(
        len(cmd) < 1900
        and cmd.isascii()
        and cmd.count("(") == cmd.count(")")
        and not any(c in cmd for c in "\r\n"),
        "固定选集表达式异常",
    )
    return cmd + "\r"


def select(root, doc, stable, idle, want):
    output = root / "selection.txt"
    cmd = selection_expression(root)
    stable()
    require(not os.path.lexists(output), "选集文件已存在")
    doc.PostCommand(cmd)
    timeout = time.monotonic() + 32
    while time.monotonic() < timeout:
        time.sleep(0.25)
        try:
            if (
                output.exists()
                and output.stat().st_size
                and regular(output, 4096).read_bytes().rstrip().endswith(b"DONE")
            ):
                break
        except PermissionError:
            continue
    else:
        raise RuntimeError("未收到完整系统选择，不重发")
    idle()
    stable()
    return selection_read(regular(output, 4096).read_bytes(), want)


def run(attempt, secret):
    from t30_checkpoint import ledger

    ledger.verify_secret(attempt, secret)
    budget = ledger.Budget(attempt)
    from .jobs import validate_installation
    from t30_stretch import guard as gates, h14

    validate_installation()
    root, m, plan, want = verified(attempt["job"])
    pid = attempt["pid"]
    work = root / "work.dwg"
    require(
        read_job(root, "attempt.json") == attempt
        and attempt["plan_sha256"] == PLAN
        and not any(
            (root / n).exists() for n in ("failure.json", "consumed.json", "receipt.json", "work.dwg")
        ),
        "任务已变或已执行",
    )
    queue = write_sequence(plan, m)
    h14.worker_check(root, attempt, secret, m, queue)
    h14.verify_owner(root, attempt)
    budget.now()
    selection_expression(root)
    once(root / "consumed.json", attempt)
    with (root / "journal.jsonl").open("x", encoding="utf8") as stream:

        def log(phase, **data):
            stream.write(
                json.dumps(
                    dict(time_ns=time.time_ns(), phase=phase, **data),
                    ensure_ascii=False,
                    allow_nan=False,
                )
                + "\n"
            )
            stream.flush()
            os.fsync(stream.fileno())

        try:
            log("enter", pid=pid, plan=PLAN)
            with live.host(pid) as (app, info, trial):
                require(
                    info["pid"] == pid
                    and info["elevated"] is False
                    and info["profile"] == "THvac30V1"
                    and info["documents"] == app.Documents.Count == 0
                    and app.GetAcadState().IsQuiescent,
                    "不是已核验的空会话",
                )
                copy_new(root / "base.dwg", work, SEED)
                log("copied")

                def idle():
                    trial.wait_idle(app)

                def opening(ro, key):
                    budget.now()
                    require(
                        sha(regular(work)) == key
                        and work.stat().st_nlink == 1
                        and app.Documents.Count == 0
                        and app.GetAcadState().IsQuiescent,
                        "桌面或工作图已变",
                    )
                    h14.verify_owner(root, attempt)
                    log("open", ro=ro)
                    require(
                        app.Documents.Count == 0
                        and app.GetAcadState().IsQuiescent
                        and sha(regular(work)) == key,
                        "打开前会话改变",
                    )
                    budget.now()
                    app.Documents.Open(str(work), ro)
                    time.sleep(1.5)
                    idle()
                    doc = trial.active(app, work, ro)

                    def stable():
                        budget.now()
                        trial.wait_read(
                            lambda: gates.fixed(
                                app, doc, work, ro, pid, attempt["host_started"], len(m["rows"])
                            ),
                            4,
                        )
                        h14.verify_owner(root, attempt)
                        require(
                            doc.GetVariable("INSUNITS") == 4
                            and doc.GetVariable("TILEMODE") == 1
                            and not (root / "failure.json").exists()
                            and work.stat().st_nlink == 1,
                            "会话变化",
                        )
                        budget.now()

                    stable()
                    db = int(doc.GetVariable("DBMOD"))
                    require(db in (0, 4), "工作副本载入即已修改")
                    return doc, stable, db

                def sample(doc, guard):
                    observed = native.frame(doc, m, {"handle": "1D8"}, guard)
                    texts = {
                        h: live.get_live(doc.HandleToObject(h), r, {})
                        for h, r in m["rows"].items()
                        if r["kind"] == "text"
                    }
                    lengths = {
                        h: live.normalized(doc.HandleToObject(h).Hvac_R28)
                        for h, r in observed.items()
                        if r["kind"] == "reducer"
                    }
                    snap = dict(frame=observed, text=texts, lengths=lengths)
                    guard()
                    return snap

                def read(doc, guard, tag):
                    log("read", stage=tag)
                    snap = sample(doc, guard)
                    once(root / (tag + ".json"), snap)
                    validate_snapshot(m, plan, want, snap, tag != "before")
                    log("checked", stage=tag)
                    return snap

                d, stable, initial = opening(False, SEED)
                start = budget.now()
                before = read(d, stable, "before")
                budget.baseline(budget.now() - start)
                require(
                    d.GetVariable("DBMOD") == initial and sha(regular(work)) == SEED, "操作前基准已变"
                )
                h14.target_set(d, plan, m)
                spec = (m, plan, want, queue)
                recorder = ledger.Recorder(spec, before, attempt, budget)
                with (root / ledger.STEPS).open("xb") as snapshots:
                    for i, item in enumerate(queue):
                        h = item["handle"]
                        stable()
                        require(sha(regular(work)) == SEED, "检查点前工作副本发生变化")
                        bound = gates.visible(d, h, m["rows"][h])
                        observed = []

                        def record_action(phase, **data):
                            if phase == "prior":
                                recorder.flow.verify_prior(i, item, data["value"])
                            elif phase == "read_after_put":
                                observed.append(data["value"])
                            if phase == "put":
                                stable()
                                require(
                                    not os.path.lexists(root / "failure.json")
                                    and sha(regular(work)) == SEED,
                                    "写入前基准已变",
                                )
                            log(phase, **data)
                            if phase == "put":
                                stable()
                                obj = gates.visible(d, h, m["rows"][h])
                                require(obj.ObjectID == bound.ObjectID, "写入对象被替换")
                                recorder.flow.verify_prior(
                                    i, item, live.normalized(getattr(obj, PROPS[item["field"]]))
                                )
                                budget.now()

                        updated = apply_field(bound, item, m["rows"][h], stable, record_action, idle)
                        current = sample(d, stable)
                        ledger.check_immediate(current, item, updated, observed)
                        event = recorder.record(snapshots, i, current, updated)
                        require(sha(regular(work)) == SEED, "观察后工作副本被替换")
                        log("checkpoint", **event)
                stable()
                log("regen")
                stable()
                d.Regen(1)
                idle()
                changed = read(d, stable, "changed")
                barrier = recorder.done(changed)
                log("barrier", **barrier)
                replayed = ledger.check_files(root, spec, attempt, before, changed)
                require(
                    ledger.agree({k: replayed[k] for k in barrier}, barrier),
                    "保存前磁盘证据与本次工作进程不符",
                )
                stable()
                require(
                    sha(regular(work)) == SEED and d.GetVariable("DBMOD") & 1,
                    "保存前副本发生改变或无数据库编辑",
                )
                jobdir, _, validated, _ = verified(attempt["job"])
                require(jobdir == root and ledger.agree(validated, plan), "重放期间工作包改变")
                final = sample(d, stable)
                require(ledger.agree(final, changed), "重放后保存前完整读数变化")
                h14.target_set(d, plan, m)
                stable()
                log("presave_checked", frame_sha256=barrier["last"])
                budget.now()
                log("save")
                stable()
                require(sha(regular(work)) == SEED and d.GetVariable("DBMOD") & 1, "保存前工作图变化")
                budget.now()
                d.Save()
                budget.after_save()
                idle()
                stable()
                new = sha(regular(work))
                require(new != SEED and d.Saved and d.GetVariable("DBMOD") == 0, "未确认保存")
                log("close_saved", sha256=new)
                stable()
                require(d.Saved and d.GetVariable("DBMOD") == 0, "有新编辑")
                require(sha(regular(work)) == new, "关闭前磁盘变化")
                budget.now()
                d.Close(False)
                idle()
                ro, guard, db = opening(True, new)
                require(
                    ledger.agree(read(ro, guard, "unselected"), changed),
                    "重开后完整读数变化，不操作选集",
                )
                guard()
                require(
                    ro.GetVariable("DBMOD") == db and sha(regular(work)) == new, "系统选择前文档变化"
                )
                log("select")
                selected = select(root, ro, guard, idle, want)
                log("selected", count=len(selected))
                require(
                    ledger.agree(read(ro, guard, "reopened"), changed), "选集后完整读数变化，不关闭副本"
                )
                guard()
                require(
                    ro.GetVariable("DBMOD") in (0, 4) and sha(regular(work)) == new, "重开时状态变化"
                )
                log("close_readonly")
                guard()
                require(
                    ro.GetVariable("DBMOD") in (0, 4) and sha(regular(work)) == new,
                    "关闭前只读工作图变化",
                )
                budget.now()
                ro.Close(False)
                idle()
                require(app.Documents.Count == 0 and sha(regular(work)) == new, "未回到零文档或文件已变")
                log("desktop_complete")
                once(
                    root / "session.json",
                    dict(
                        pid=pid,
                        documents_before=0,
                        documents_after=0,
                        saved=True,
                        dbmod_saved=0,
                        dbmod_reopened=db,
                        read_only_reopen=True,
                        result_sha256=new,
                    ),
                )
            budget.now()
            h14.verify_owner(root, attempt)
            copy_new(work, root / "result.dwg", new)
            log("check_result")
        except Exception as exc:
            log(
                "stop",
                error=type(exc).__name__,
                hresult=getattr(exc, "hresult", None),
                reason=str(exc)[:180] if isinstance(exc, (ValueError, RuntimeError)) else None,
            )
            raise
    receipt = report(root, m, plan, want)
    once(root / "receipt.json", receipt)
