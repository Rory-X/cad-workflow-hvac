"""Read-only object-level COM, under the same mutex as the other T30 helpers."""

import contextlib
import json
import math
import subprocess
import sys
from pathlib import Path

from eng import BASE, require
from hvac_stage.pins import PINNED
from hvac_stage.store import regular, sha

from .model import KINDS, NATIVE, handle, load, valid_hash

CLASSES = {
    "TCH_DBHVACDUCT": "TDbHvacDuct",
    "TCH_DBHEQUIPMENT": "TDbHvacEquipment",
    "TCH_DBHFITTING": "TDbHvacFitting",
    "TCH_PIPE": "TDbPipe",
    "TCH_PIPEFITTING": "TDbPipeFitting",
    "TextEntity": "AcDbText",
    "Line": "AcDbLine",
}
AIR_KEYS = {
    1: ("START", "END", "R2", "R3", "R27", "S3"),
    2: ("PT0", "PT1", "PT2", "PT3", "R3", "R5", "R7", "R8", "S3"),
    4: ("PT0", "PT2", "R5", "R6", "R7", "R8", "S3"),
    5: ("PT0", "PT1", "PT2", "PT3", "R3", "R5", "R7", "R9", "R10", "S3"),
    6: ("PT0", "R2", "R3", "S3", "S4", "S5"),
    8: ("PT0", "PT1", "R2", "R3", "S3", "S4", "S5"),
    9: ("PT0", "PT2", "R2", "R3", "S3"),
    11: ("PT0", "R2", "R3", "R27", "S3", "S4", "S5"),
}


def execute(request, timeout):
    args = [
        sys.executable,
        "-I",
        "-B",
        "-X",
        "utf8",
        str(Path(__file__).resolve().with_name("worker.py")),
    ]
    try:
        r = subprocess.run(
            args,
            input=json.dumps(request, ensure_ascii=True, allow_nan=False).encode(),
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            cwd=BASE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("工作进程超时；结果未知，查任务状态，不重发。") from exc
    require(r.returncode == 0, "执行器未正常返回；查任务状态，不重发。")
    result = json.loads(r.stdout.decode("utf-8-sig"))
    require(result.get("ok") is True, result.get("reason", "未确认结果，保留现场"))
    return result["result"]


def pid_ok(pid):
    require(type(pid) is int and 0 < pid < 2**32, "需要刚查得的有效 PID")


@contextlib.contextmanager
def host(pid):
    import win32event
    import win32gui

    pid_ok(pid)
    for key in ["eng.py", "t30_lab/trial.py"]:
        require(sha(regular(BASE / "tools" / key)) == PINNED[key], "桌面依赖发生变化")
    import cad_runtime
    choice = cad_runtime.select(True)
    require(choice.host.release == "24.3" and choice.hvac.generation == "30V1"
            and choice.profile == "THvac30V1" and choice.language == "zh-CN", "旧实验适配器不能跨版本复用")
    from t30_lab import trial

    mu = win32event.CreateMutex(None, False, r"Local\CadWorkflowT30S1Lab")
    require(win32event.WaitForSingleObject(mu, 0) == 0, "另一 CAD 任务占用会话")
    try:
        a, info = trial.wait_read(trial.connect, 4)
        require(info["pid"] == pid and win32gui.IsWindowEnabled(a.HWND), "会话已切换或有对话框")
        yield a, info, trial
    finally:
        win32event.ReleaseMutex(mu)


def guard(a, doc, p, pid, ro):
    import win32gui
    import win32process

    require(
        a.GetAcadState().IsQuiescent
        and a.Documents.Count == 1
        and win32gui.IsWindowEnabled(a.HWND)
        and win32process.GetWindowThreadProcessId(a.HWND)[1] == pid,
        "用户切换图纸、窗口被阻塞或进程变化",
    )
    require(
        Path(doc.FullName) == p
        and Path(a.ActiveDocument.FullName) == p
        and bool(doc.ReadOnly) == ro
        and doc.GetVariable("CMDACTIVE") == 0
        and doc.GetVariable("CPROFILE") == "THvac30V1"
        and not doc.GetVariable("CMDNAMES"),
        "授权文档已变化，停止",
    )


def candidates(m):
    return sorted(h for h, t in m["rows"].items() if t["dxf_class"] in NATIVE)


def ids(d, m, guard_fn):
    keys = candidates(m)
    require(len(keys) <= 2400, "登记原生对象多于 2400，拒绝不完整映射")
    by_id = {}
    objects = {}
    for i, h in enumerate(keys):
        if i % 20 == 0:
            guard_fn()
        o = d.HandleToObject(h)
        require(str(o.Handle).upper() == h, "COM 句柄已变化")
        uid = int(o.ObjectID) & 0xFFFFFFFF
        require(uid and uid not in by_id, "本次原生候选低位 ID 冲突，无法唯一判断")
        by_id[uid] = h
        objects[h] = o
    return objects, by_id


def normalized(v):
    if type(v) in (tuple, list):
        return [round(float(x), 6) for x in v]
    if type(v) is float:
        require(math.isfinite(v), "非有限 COM 值")
        return round(v, 6)
    require(v is None or type(v) in (str, int, bool), "非数据 COM 字段")
    return v


def get_live(o, ref, by_id):
    h = ref["handle"]
    cl = ref["dxf_class"]
    require(o.Handle == h and o.ObjectName == CLASSES[cl], "COM 类、代理或句柄不符：" + h)
    r = dict(
        handle=h, dxf_class=cl, object_name=o.ObjectName, layer=o.Layer, fields={}, geometry={}, ports={}
    )
    if cl == "TCH_PIPE" or cl == "TCH_PIPEFITTING":
        keys = (
            ["SysType", "DNDiameter", "Length", "FlowDir", "SElevation", "EElevation"]
            if cl == "TCH_PIPE"
            else ["INumber", "FittingType"]
        )
        for k in keys:
            r["fields"][k.upper()] = normalized(getattr(o, k))
        lo, hi = o.GetBoundingBox()
        r["geometry"] = {"lo": normalized(lo), "hi": normalized(hi)}
        r["kind"] = NATIVE[cl]
    elif cl in NATIVE:
        runtime = int(o.Hvac_Runtime)
        r["kind"] = KINDS.get(runtime, "unmapped")
        r["fields"]["RUNTIME"] = runtime
        for name in AIR_KEYS.get(runtime, ("S3", "S4", "S5")):
            v = normalized(getattr(o, "Hvac_" + name))
            if v is not None:
                r["geometry" if name in ("START", "END") or name.startswith("PT") else "fields"][
                    name
                ] = v
        for i in range(1, 5):
            value = int(getattr(o, "Hvac_IdCNT" + str(i))) & 0xFFFFFFFF
            if value:
                r["ports"][str(i)] = by_id.get(value, "unresolved")
    elif cl == "TextEntity":
        text = str(o.TextString)
        require(len(text) <= 512, "长文本不在本次范围")
        r.update(
            kind="text",
            text=text,
            point=normalized(o.InsertionPoint if int(o.Alignment) == 0 else o.TextAlignmentPoint),
        )
    elif cl == "Line":
        r.update(kind="line", point=normalized(o.StartPoint), end=normalized(o.EndPoint))
    return r


def match(ref, obs):
    issues = []
    checked = 0

    def cmp(k, x, y, tol=None):
        nonlocal checked
        checked += 1
        if tol is not None and isinstance(x, list) and isinstance(y, list):
            ok = len(x) == len(y) and all(abs(u - v) <= tol for u, v in zip(x, y))
        elif tol is not None and type(x) in (int, float) and type(y) in (int, float):
            ok = abs(x - y) <= tol
        else:
            ok = x == y
        if not ok:
            issues.append(k)

    cmp("layer", ref["layer"], obs["layer"])
    for k in ["text", "point", "end"]:
        if k in ref:
            cmp(k, ref[k], obs.get(k), None if k == "text" else 0.15)
    if "fields" in ref:
        for k, v in ref["fields"].items():
            if k in obs["fields"]:
                cmp(
                    "fields." + k,
                    v,
                    obs["fields"][k],
                    0.15 if k in ("LENGTH", "SELEVATION", "EELEVATION") else 0.001,
                )
        for k, v in ref.get("geometry", {}).items():
            if k in obs["geometry"]:
                cmp("geometry." + k, v, obs["geometry"][k], 0.15)
            else:
                issues.append("geometry." + k + ":missing")
        if "ports" in ref:
            cmp("ports", ref["ports"], obs["ports"])
    return {
        "checked": checked,
        "different_fields": issues,
        "comparison": "registered_subset" if "fields" in ref else "disk_subset_only",
    }


def validated_request(source, expected_sha256, handles, expected_pid):
    pid_ok(expected_pid)
    valid_hash(expected_sha256)
    require(type(handles) is list and 1 <= len(handles) <= 32, "每次 1–32 个句柄")
    keys = [handle(h) for h in handles]
    require(len(set(keys)) == len(keys), "句柄重复")
    return dict(source=source, expected_sha256=expected_sha256, handles=keys, expected_pid=expected_pid)


def probe(source, expected_sha256, handles, expected_pid, change=None):
    args = validated_request(source, expected_sha256, handles, expected_pid)
    if change is not None:
        from .plan import action

        require(len(handles) == 1, "现场预览一次只可指定一个目标")
        args["change"] = action(change)
    return execute(dict(mode="read", args=args), 125)


def probe_in_host(source, expected_sha256, handles, expected_pid, change=None):
    keys = validated_request(source, expected_sha256, handles, expected_pid)["handles"]
    m = load(source, expected_sha256)
    p = m["path"]
    require(
        all(k in m["rows"] and m["rows"][k]["dxf_class"] in CLASSES for k in keys),
        "不支持或未在磁盘顶层找到，停止内存检查",
    )
    with host(expected_pid) as (app, info, trial):
        require(info["documents"] == 1, "仅支持一份匹配的已开副本")
        d = app.ActiveDocument
        path = Path(d.FullName)
        if source == "gz-5f-h10":
            from hvac_stage.resident import identify

            state, approved = identify(app, info)
            require(state["readable"] and approved == path, "需要唯一登记 H10 副本")
        else:
            require(
                p == path and any(path.is_relative_to(BASE / n) for n in ("inbox", "runs")),
                "只读目标必须为授权 inbox/runs 副本，与打开文档全路径一致",
            )
        require(sha(regular(path, 100 * 1024**2)) == expected_sha256, "现场副本磁盘指纹不符")
        ro = bool(d.ReadOnly)
        trial.active(app, path, ro)

        def stamp():
            guard(app, d, path, expected_pid, ro)
            return dict(
                saved=bool(d.Saved),
                dbmod=int(d.GetVariable("DBMOD")),
                model_count=int(d.ModelSpace.Count),
                units=d.GetVariable("INSUNITS"),
            )

        before = stamp()
        require(before["model_count"] == len(m["rows"]), "当前对象数量与磁盘不同；需重新建立基准")

        def stable():
            require(stamp() == before, "抽查时会话已变化")

        objects, byid = ids(d, m, stable)
        result = []
        for h in keys:
            stable()
            ref = m["rows"][h]
            o = objects.get(h) if h in objects else d.HandleToObject(h)
            live = get_live(o, ref, byid)
            assessment = match(ref, live)
            result.append(
                dict(
                    **live,
                    against_disk=assessment,
                    disk_layer=ref["layer"],
                    earlier_reopen_layer=ref.get("readback_layer"),
                )
            )
        stable()
        last, final = trial.connect()
        require(
            final == info
            and int(last.HWND) == int(app.HWND)
            and sha(regular(path, 100 * 1024**2)) == expected_sha256,
            "结束时目标已变",
        )
        return dict(
            live_read=True,
            local_projection=project_live(result[0], change) if change is not None else None,
            disk_sha256=expected_sha256,
            session=before,
            dirty=not before["saved"] or bool(before["dbmod"]),
            write_allowed=False,
            pre_post_match=True,
            candidate_ids=len(byid),
            objects=result,
            scope="只读当前属性；仅将候选原生对象内唯一低位 ID 解析为句柄。未重开、未选择、未修复；未保存内容仍以用户工作图为准。",
        )


def project_live(row, change):
    """A local scratch projection from measured fields. Never borrow the archived graph for an unsaved edit."""
    from .plan import action
    from .model import fingerprint

    op = action(change)
    mode = op["op"]
    k = row["kind"]
    changes = []

    def put(name, current, after):
        if current != after:
            changes.append(dict(field=name, before=current, after=after))

    if mode == "move_xy":
        require(k != "unmapped" and math.hypot(op["dx_mm"], op["dy_mm"]) >= 0.01, "未识别构件或位移太小")
        points = {"geometry." + n: v for n, v in row["geometry"].items()}
        points.update({n: row[n] for n in ("point", "end") if n in row})
        for n, p in points.items():
            require(len(p) == 3, "缺少 XYZ")
            put(n, p, [round(p[0] + op["dx_mm"], 6), round(p[1] + op["dy_mm"], 6), p[2]])
    elif mode == "set_flow" and k in ("duct", "terminal"):
        put("fields.R27", row["fields"]["R27"], op["flow_m3h"])
    elif mode == "set_text" and k == "text" and op["text"].strip():
        put("text", row["text"], op["text"])
    elif mode == "rename_fcu" and k == "fcu":
        put("fields.S5", row["fields"]["S5"], op["tag"])
    elif mode == "resize_duct" and k == "duct":
        for name, key in [("R2", "width_mm"), ("R3", "height_mm")]:
            put("fields." + name, row["fields"][name], op[key])
    elif mode == "set_dn" and k == "pipe":
        put("fields.DNDIAMETER", row["fields"]["DNDIAMETER"], op["dn"])
    require(changes, "现场没有可用于此操作的字段或新旧值相同")
    return dict(
        backend="plan_only",
        source="live_fields_only",
        observed_sha256=fingerprint(row),
        target=row["handle"],
        changes=changes,
        direct_port_references=row["ports"],
        executed=False,
        can_stage=False,
        scope="内存局部投影，不推断全网、管件方向、相邻可行性或其他人工修改；水管 lo/hi 仅为包围盒。不得转为写入。",
    )
