"""Experimental property-only T30 writer for one authorized, empty, isolated desktop.

This never accepts commands, scripts, target paths, COM member names or raw object IDs.
The only Open calls concern an independent work.dwg copied here from a pinned artifact.
"""

import copy
import time

from eng import require
from hvac_stage.store import regular, sha

from .jobs import check_job_scope, complete, copy_input, once, read_job, verified
from .live import get_live, guard, host, ids, match
from .model import ALIASES, fingerprint, load


def eligible(info, pid, app, plan):
    require(
        info["pid"] == pid
        and info["documents"] == 0
        and app.Documents.Count == 0
        and app.GetAcadState().IsQuiescent,
        "已有打开图纸或会话变化，绝不接管",
    )
    require(
        plan["backend"] == "t30_isolated"
        and plan["source"] in ALIASES
        and not plan["blocking"]
        and plan["change"]["op"] in ("set_flow", "resize_duct", "rename_fcu", "set_text"),
        "无可执行的原生动作",
    )


def frame(d, m, plan, stable):
    stable()
    require(d.ModelSpace.Count == len(m["rows"]), "工作区对象数异常")
    objects, byid = ids(d, m, stable)
    target = plan["handle"]
    if target not in objects:
        objects[target] = d.HandleToObject(target)
    measured = {}
    for i, (h, o) in enumerate(objects.items()):
        if i % 12 == 0:
            stable()
        record = get_live(o, m["rows"][h], byid)
        require("unresolved" not in record["ports"].values(), "有未解析端口，拒绝写入")
        measured[h] = record
    stable()
    return measured


def check_baseline(m, observed):
    for h, got in observed.items():
        ref = m["rows"][h]
        r = match(ref, got)
        require(
            not r["different_fields"] and got["kind"] == ref["kind"],
            "初始属性、类别、坐标或端口不符：" + h,
        )
        for key in (
            "R2",
            "R3",
            "R27",
            "S5",
            "DNDIAMETER",
            "SYSTYPE",
            "FLOWDIR",
            "FITTINGTYPE",
            "INUMBER",
        ):
            if key in ref.get("fields", {}) and ref["kind"] in (
                "duct",
                "terminal",
                "fcu",
                "pipe",
                "pipe_fitting",
            ):
                require(got["fields"].get(key) == ref["fields"][key], "关键字段缺失或改变：" + h)


def predicted(before, plan):
    want = copy.deepcopy(before)
    for c in plan["changes"]:
        r = want[c["handle"]]
        field = c["field"]
        key = field.split(".")[-1]
        part = r if field == "text" else r["fields"]
        require(
            field in ("fields.R27", "fields.R2", "fields.S5", "text") and part[key] == c["before"],
            "原值不匹配",
        )
        part[key] = c["after"]
    return want


def equal_measurements(want, actual):
    bad = sorted(h for h in set(want) | set(actual) if want.get(h) != actual.get(h))
    require(not bad, "局部修改不符或发生越界变化：" + str(bad[:10]))


def modify(o, item, ref):
    require(
        o.Handle == item["handle"] == ref["handle"] and o.Layer == ref["layer"], "修改前对象身份冲突"
    )
    field = item["field"]
    v = item["after"]
    old = item["before"]
    if field == "fields.R27":
        require(
            o.ObjectName in ("TDbHvacDuct", "TDbHvacEquipment")
            and o.Hvac_Runtime in (1, 11)
            and o.Hvac_R27 == old,
            "R27 目标值变化",
        )
        o.Hvac_R27 = float(v)
    elif field == "fields.R2":
        require(
            o.ObjectName == "TDbHvacDuct"
            and o.Hvac_Runtime == 1
            and o.Hvac_R2 == old
            and not ref["neighbors"],
            "仅未接管的直管可改宽",
        )
        o.Hvac_R2 = float(v)
    elif field == "fields.S5":
        require(
            o.ObjectName == "TDbHvacEquipment"
            and o.Hvac_Runtime == 8
            and o.Hvac_S4 == "风机盘管"
            and o.Hvac_S5 == old,
            "非原盘管",
        )
        o.Hvac_S5 = v
    elif field == "text":
        require(o.ObjectName == "AcDbText" and o.TextString == old, "非原文字")
        o.TextString = v
    else:
        raise ValueError("不允许写入该属性")
    o.Update()


def apply_in_host(job, key, pid, token):
    root, plan = verified(job)
    check_job_scope(root, plan)
    attempt = read_job(root, "attempt.json")
    require(
        attempt["attempt"] == token
        and attempt["plan_sha256"] == key == plan["plan_sha256"]
        and not (root / "failure.json").exists()
        and not (root / "receipt.json").exists(),
        "任务不是本次授权",
    )
    m = load(plan["source"], plan["source_sha256"])
    require(0 < m["meta"]["readback_objects"] == m["meta"]["native_count"], "缺少完整原生基线")
    with host(pid) as (app, info, trial):
        eligible(info, pid, app, plan)
        once(root / "consumed.json", dict(plan_sha256=key))
        p = copy_input(root, plan)
        eligible(info, pid, app, plan)

        def open_work(ro, checksum):
            require(
                app.Documents.Count == 0 and sha(regular(p)) == checksum,
                "工作副本发生变化或用户打开其他文档",
            )
            app.Documents.Open(str(p), ro)
            time.sleep(1.5)
            trial.wait_idle(app)
            doc = trial.active(app, p, ro)
            require(doc.GetVariable("DBMOD") in (0, 4), "工作副本载入即出现改动，停止")
            return doc

        d = open_work(False, plan["source_sha256"])

        def stable():
            guard(app, d, p, pid, False)

        initial = int(d.GetVariable("DBMOD"))
        before = frame(d, m, plan, stable)
        check_baseline(m, before)
        want = predicted(before, plan)
        once(root / "before.json", before)
        require(
            d.GetVariable("DBMOD") == initial and sha(regular(p)) == plan["source_sha256"],
            "基准在执行前发生变化",
        )
        for c in plan["changes"]:
            check_job_scope(root, plan)
            stable()
            h = c["handle"]
            modify(d.HandleToObject(h), c, m["rows"][h])
            trial.wait_idle(app)
        after = frame(d, m, plan, stable)
        equal_measurements(want, after)
        stable()
        require(sha(regular(p)) == plan["source_sha256"], "保存前副本变化")
        check_job_scope(root, plan)
        d.Save()
        trial.wait_idle(app)
        stable()
        require(d.Saved and d.GetVariable("DBMOD") == 0, "保存未确认")
        new = sha(regular(p))
        require(new != plan["source_sha256"], "内容未保存")
        stable()
        require(d.Saved and d.GetVariable("DBMOD") == 0, "出现其他编辑")
        d.Close(False)
        trial.wait_idle(app)
        ro = open_work(True, new)

        def check():
            guard(app, ro, p, pid, True)

        measured = frame(ro, m, plan, check)
        equal_measurements(want, measured)
        once(root / "reopened.json", measured)
        check()
        require(sha(regular(p)) == new and ro.GetVariable("DBMOD") in (0, 4), "重开期间副本有新变化")
        ro.Close(False)
        trial.wait_idle(app)
        require(app.Documents.Count == 0 and sha(regular(p)) == new, "会话结束状态异常")
        details = dict(
            engine="T30 COM property edits",
            native_observed=m["meta"]["native_count"],
            reopened=True,
            unchanged_others=True,
            before_fingerprint=fingerprint(before),
            after_fingerprint=fingerprint(measured),
            current_selection_verified=False,
            scope="仅核对回读字段及连接 ID，不代替天正系统选择、出图、完整选型与签审。",
        )
        return complete(root, plan, p, details)
