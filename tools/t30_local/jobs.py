"""Opaque job IDs, reproduced plans, tamper checks and one-shot new-directory actions."""

import json
import os
import re
import shutil
import time
import uuid

from eng import BASE, require
from hvac_stage.store import decode, regular, sha
from localcad import core

from .live import execute, pid_ok
from .model import ALIASES, fingerprint, get, load, valid_hash
from .plan import delta, preview
import workspace_auth as access
from .model import resolve

RUNS = BASE / "runs"
CORE_CONFIRM = "CREATE_DEMO_COPY"
NATIVE_CONFIRM = "ISOLATED_T30_COPY"


def jobpath(job, existing=True):
    require(type(job) is str and re.fullmatch("local-[a-f0-9]{32}", job), "无效的局部任务 ID")
    root = RUNS / job
    require(
        root.parent == RUNS
        and RUNS.resolve() == RUNS
        and not RUNS.is_junction()
        and root.resolve() == root
        and not root.is_symlink()
        and not root.is_junction(),
        "路径不符合工作区约定",
    )
    if existing:
        require(root.is_dir(), "任务尚未建立")
    return root


def job_name(key, request_id):
    valid_hash(key)
    require(
        type(request_id) is str and re.fullmatch("[a-zA-Z0-9_-]{8,64}", request_id),
        "请求编号需为 8–64 位字母数字、横线、下划线",
    )
    return "local-" + fingerprint([key, request_id])[:32]


def once(p, data):
    with p.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())


def read_job(root, name, limit=2 * 1024**2):
    return decode(regular(root / name, limit))


def stage(source, expected_sha256, handle, change, plan_sha256, request_id):
    require(source in ALIASES, "仅支持登记别名的隔离副本")
    grant = access.require_project(source=resolve(source))
    job = job_name(plan_sha256, request_id)
    folder = jobpath(job, False)
    plan = preview(source, expected_sha256, handle, change)
    require(plan["plan_sha256"] == plan_sha256, "预览哈希不符，参数或基线发生变化")
    m = load(source, expected_sha256)
    p = m["path"]
    require(m["alias"] and source in ALIASES, "当前只对登记案例创建试验工作包")
    access.require_project(source=p, binding=grant.binding)
    if os.path.lexists(folder):
        check_job_scope(folder, plan)
        response = status(job)
        require(response.get("plan_sha256") == plan_sha256, "同名任务不完整，禁止重试")
        return dict(response, reused=True)
    folder.mkdir(exist_ok=False)
    jobpath(job)
    with p.open("rb") as f, (folder / "base.dwg").open("xb") as out:
        shutil.copyfileobj(f, out)
    require(sha(p) == sha(regular(folder / "base.dwg")) == expected_sha256, "输入在复制过程中发生变化")
    once(folder / "plan.json", plan)
    once(folder / "projection.json", projection(m, plan))
    manifest = dict(
        job=job,
        request_id=request_id,
        grant_binding=grant.binding,
        plan_sha256=plan_sha256,
        files={n: sha(folder / n) for n in ["base.dwg", "plan.json", "projection.json"]},
    )
    once(folder / "manifest.json", manifest)
    return dict(status(job), reused=False)


def projection(m, plan):
    expected_sha256 = plan["source_sha256"]
    patch = {
        "schema": 1,
        "format": "T30-LOCAL-INTENT",
        "projected_only": True,
        "source_sha256": expected_sha256,
        "focus": plan["handle"],
        "before": {h: get(m, h) for h in plan["write_handles"]},
        "changes": plan["changes"],
        "adjacent": {h: get(m, h) for h in plan["review_handles"]},
        "requires_reconnection": bool(plan["blocking"])
        and plan["change"]["op"] in ("move_xy", "resize_duct", "set_dn"),
        "unsafe_to_execute_as_script": True,
    }
    import copy

    projected = copy.deepcopy(patch["before"])
    for item in plan["changes"]:
        row = projected[item["handle"]]
        keys = item["field"].split(".")
        field = keys[-1]
        part = row if len(keys) == 1 else row[keys[0]]
        require(part[field] == item["before"], "局部快照原值不一致")
        part[field] = item["after"]
        if item["field"].startswith("fields."):
            label = {
                "S5": "name",
                "R2": "width_mm",
                "R3": "height_mm",
                "DNDIAMETER": "dn",
                "R27": "flow_m3h",
            }.get(field)
            if label:
                row[label] = item["after"]
        row["evidence"] = "hypothetical_only"
        if plan["change"]["op"] == "move_xy" and "water_port_mm" in row:
            row["water_port_mm"] = {
                v["port"]: v["projected_port_mm"]
                for v in plan["reconnection_review"]
                if "projected_port_mm" in v
            }
    patch.update(
        after_projection=projected,
        reconnection_review=plan["reconnection_review"],
        connections_rebuilt=False,
    )
    return patch


def verified(job):
    root = jobpath(job)
    manifest = read_job(root, "manifest.json")
    key = manifest["plan_sha256"]
    require(job_name(key, manifest["request_id"]) == job == manifest["job"], "任务与预览编号冲突")
    require(set(manifest["files"]) == {"base.dwg", "plan.json", "projection.json"}, "清单错误")
    for n, digest_ in manifest["files"].items():
        require(sha(regular(root / n)) == digest_, "任务文件被修改：" + n)
    intent = read_job(root, "plan.json")
    require(intent["source"] in ALIASES, "源证据不是本地登记项")
    plan = preview(intent["source"], intent["source_sha256"], intent["handle"], intent["change"])
    require(
        plan == intent
        and plan["plan_sha256"] == key
        and manifest["files"]["base.dwg"] == plan["source_sha256"],
        "任务发生变化，拒绝执行",
    )
    require(
        read_job(root, "projection.json")
        == projection(load(plan["source"], plan["source_sha256"]), plan),
        "局部投影被改动",
    )
    return root, plan


def status(job_id):
    folder, plan = verified(job_id)
    state = "preview_only" if plan["backend"] == "plan_only" else "staged"
    key = plan["plan_sha256"]
    ret = dict(
        deliverable_eligible=False,
        job_id=job_id,
        folder=str(folder),
        plan_sha256=key,
        source_sha256=plan["source_sha256"],
        backend=plan["backend"],
        executed=False,
        verified_output=False,
        engineering_clearance=False,
    )
    if (folder / "attempt.json").exists():
        state = "started_or_unknown"
        ret["executed"] = None
    if (folder / "failure.json").exists():
        state = "stopped_check_files"
        ret["failure"] = read_job(folder, "failure.json")
    if (folder / "receipt.json").exists():
        require(
            (folder / "attempt.json").is_file()
            and not (folder / "failure.json").exists()
            and plan["backend"] != "plan_only",
            "状态冲突，禁止认定执行成功",
        )
        r = read_job(folder, "receipt.json")
        out = regular(folder / "result.dwg")
        require(
            r["plan_sha256"] == key
            and sha(out) == r["result_sha256"]
            and r["source_sha256"] == plan["source_sha256"]
            and r["verified_output"] is True,
            "结果指纹或执行记录变化",
        )
        require(
            r["source_unchanged"] is True
            and r["write_handles"] == plan["write_handles"]
            and read_job(folder, "attempt.json")["plan_sha256"] == key,
            "回执目标不符",
        )
        if plan["backend"] == "t30_isolated":
            from .native import predicted, equal_measurements, check_baseline

            b = read_job(folder, "before.json")
            a = read_job(folder, "reopened.json")
            details = r["verification"]
            require(
                details["reopened"] is True
                and details["unchanged_others"] is True
                and fingerprint(b) == details["before_fingerprint"]
                and fingerprint(a) == details["after_fingerprint"],
                "原生重开记录不完整",
            )
            src = load(plan["source"], plan["source_sha256"])
            require(
                set(b) == ({h for h, t in src["rows"].items() if t["native_record"]} | {plan["handle"]}),
                "原生对象范围不符",
            )
            check_baseline(src, b)
            equal_measurements(predicted(b, plan), a)
        renewed = validate_disk(
            load(plan["source"], plan["source_sha256"]), load(str(out), r["result_sha256"]), plan
        )
        require(renewed == r["disk_check"], "回执与重新读取范围不符")
        ret.update(result_path=str(out), receipt=r, verified_output=True, executed=True)
        state = "verified_copy"

    return dict(
        **ret,
        state=state,
        can_retry=False,
        blocking=plan["blocking"],
        advice="证据文件与原件不覆盖；失败、超时或已执行不重放。未执行的包内 base.dwg 仍是原图。",
    )


def fresh_attempt(folder, plan, token):
    require(plan["backend"] != "plan_only" and not plan["blocking"], "该预览禁止执行")
    for n in ["attempt.json", "result.dwg", "receipt.json", "failure.json", "work.dwg", "consumed.json"]:
        require(not os.path.lexists(folder / n), "已存在执行痕迹，先查 t30_job_status；不得重复提交")
    require(
        {q.name for q in folder.iterdir()}
        == {"base.dwg", "projection.json", "plan.json", "manifest.json"},
        "任务目录存在附加文件；拒绝运行",
    )
    once(
        folder / "attempt.json",
        dict(plan_sha256=plan["plan_sha256"], attempt=token, started=time.time()),
    )


def copy_input(folder, plan):
    p = folder / "work.dwg"
    source = regular(folder / "base.dwg")
    with source.open("rb") as f, p.open("xb") as out:
        shutil.copyfileobj(f, out)
    require(sha(regular(p)) == sha(source) == plan["source_sha256"], "输入或独立副本不符")
    return p


def core_commands(plan, folder):
    """Only for the registered plain H01 trial. Never serialize free text or paths into AutoLISP."""
    from .model import handle
    from .plan import action

    h = handle(plan["handle"])
    op = action(plan["change"])
    cl = {"TextEntity": "TEXT", "Line": "LINE"}[plan["reviewed_class"]]
    require(
        plan["source"] in ("demo-a", "demo-b")
        and plan["backend"] == "core_copy"
        and jobpath(folder.name) == folder,
        "禁止将原生/外来图送至普通校样执行器",
    )
    if op["op"] == "set_text":
        require(cl == "TEXT", "文本字段错误")
        codes = " ".join(str(ord(x)) for x in op["text"])
        body = f"(setq obj (subst (cons 1 (vl-list->string '({codes}))) (assoc 1 obj) obj))"
    else:
        require(op["op"] == "move_xy", "动作未登记")
        x, y = op["dx_mm"], op["dy_mm"]
        body = f"(setq dd (list {x:.6f} {y:.6f} 0.0)) (foreach k '(10 11) (if (assoc k obj) (setq obj (subst (cons k (mapcar '+ (cdr (assoc k obj)) dd)) (assoc k obj) obj))))"
    expr = f'''(progn (setq target (handent "{h}") obj (entget target)) (if (and (= (cdr (assoc 0 obj)) "{cl}") (= (cdr (assoc 410 obj)) "Model") (= (getvar "INSUNITS") 4)) (progn {body} (if (entmod obj) (princ "T30LOCAL_DONE")))) (princ))'''
    require(len(expr) < 1700 and expr.isascii() and expr.count("(") == expr.count(")"), "无效的内部操作")
    return [expr, "_.QSAVE", "_.QUIT", "_Y"]


def validate_disk(m, new, plan):
    require(m["sha256"] != new["sha256"], "结果文件没有改变")
    d = delta(m, new)
    require(
        d["layouts_match"] and d["units_match"] and not d["removed"] and not d["added"],
        "布局、单位或原有句柄集合发生变化",
    )
    expected = collections_by_handle(plan)
    visible = {
        h: {v["field"]: v["after"] for v in edits if v["field"] in ("text", "point", "end")}
        for h, edits in expected.items()
    }
    visible = {k: v for k, v in visible.items() if v}
    require(
        set(d["changed"]) == set(visible), "检测到意外图面变化或漏改：" + str(list(d["changed"])[:8])
    )
    for h, fields in visible.items():
        require(set(d["changed"][h]) == set(fields), "变化字段与预览不同")
        for f, v in fields.items():
            out = new["rows"][h][f]
            require(
                v == out
                if isinstance(v, str)
                else len(v) == len(out) and all(abs(a - b) < 0.0001 for a, b in zip(v, out)),
                "结果值不等于计划",
            )
    return dict(
        top_level=len(m["rows"]),
        observed_changed=d["changed"],
        outside_changes=0,
        unchecked_native_in_disk_reader=len(d["no_native_fields"]),
        scope="全量顶层句柄、类、层和索引中的图面字段；原生属性须另看桌面回读，不是全 DWG 等价。",
    )


def collections_by_handle(plan):
    groups = {}
    for edit in plan["changes"]:
        groups.setdefault(edit["handle"], []).append(edit)
    return groups


def complete(folder, plan, p, details):
    root, again = verified(folder.name)
    require(root == folder and again == plan and p == folder / "work.dwg", "工作包与意图不一致")
    source = load(plan["source"], plan["source_sha256"])
    out_hash = sha(regular(p))
    new = load(str(p), out_hash)
    check = validate_disk(source, new, plan)
    require(
        sha(source["path"]) == plan["source_sha256"] and sha(regular(p)) == out_hash, "输入或结果变化"
    )
    require(not (folder / "failure.json").exists(), "先前任务已报告失败或不确定，禁止发布")
    if plan["backend"] == "t30_isolated":
        require(
            details.get("reopened") is True and details.get("unchanged_others") is True,
            "天正重开证据不完整",
        )
    target = folder / "result.dwg"
    with p.open("rb") as f, target.open("xb") as out:
        shutil.copyfileobj(f, out)
    require(sha(regular(target)) == out_hash, "发布副本变化")
    receipt = dict(
        verified_output=True,
        plan_sha256=plan["plan_sha256"],
        source_sha256=plan["source_sha256"],
        result_sha256=out_hash,
        write_handles=plan["write_handles"],
        disk_check=check,
        verification=details,
        source_unchanged=True,
        engineering_clearance=False,
    )
    once(folder / "receipt.json", receipt)
    return status(folder.name)


def check_job_scope(folder, plan):
    binding = read_job(folder, 'manifest.json').get('grant_binding')
    require(isinstance(binding, str), '任务没有项目授权记录，请重新复核。')
    return access.require_project(source=resolve(plan['source']), binding=binding,
                                  native=plan['backend'] == 't30_isolated')


def apply(job_id, plan_sha256, confirmation=None, expected_pid=None):
    access.require_project()
    folder, plan = verified(job_id)
    grant = check_job_scope(folder, plan)
    require(valid_hash(plan_sha256) == plan["plan_sha256"], "必须确认同一个预览")
    require(
        not plan["blocking"] and plan["backend"] in ("core_copy", "t30_isolated"),
        "不可执行的预览；先解决接管或资料缺口",
    )
    native = plan["backend"] == "t30_isolated"
    # Compatibility literals constrain the operation; they never grant it.
    if confirmation is None:
        confirmation = NATIVE_CONFIRM if native else CORE_CONFIRM
    if native:
        require(confirmation == NATIVE_CONFIRM, "原生隔离试验的内部确认类型不匹配")
        pid_ok(expected_pid)
        from hvac_stage.resident import call_live

        s = call_live()
        require(
            s.get("session_verified") is True and s.get("elevated") is False
            and s.get("pid") == expected_pid and s.get("documents") == 0,
            "原生写入被阻止：须为同一 PID 的独占空会话，绝不切换或关闭当前图",
        )
    else:
        require(confirmation == CORE_CONFIRM and expected_pid is None, "普通校样只允许明确的副本确认")
    token = uuid.uuid4().hex
    check_job_scope(folder, plan)
    fresh_attempt(folder, plan, token)
    try:
        if native:
            execute(dict(mode='native', args=dict(job=job_id, key=plan_sha256, pid=expected_pid, token=token)), 540)
        else:
            p = copy_input(folder, plan)
            commands = core_commands(plan, folder)
            check_job_scope(folder, plan)
            notices = core(folder, "save", p, commands)
            complete(folder, plan, p, dict(engine="AutoCAD Core Console", desktop_used=False,
                                          native_edit=False, notices=notices))
        out = status(job_id)
        require(out['verified_output'] is True, '独立副本回读未通过')
        out.update(deliverable_eligible=False, native_delivery='unverified')
        out['project_result'] = access.export_verified(resolve(plan['source']), folder, grant.binding,
                                                      out['receipt']['result_sha256'], native=native)
        return out
    except Exception as exc:
        if not (folder / "receipt.json").exists():
            once(
                folder / "failure.json",
                dict(reason=str(exc)[:265], state="unknown_or_partial", retry=False),
            )
        raise
