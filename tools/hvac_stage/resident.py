import os
# ruff: noqa: E402
"""Read-only client for an existing session. No COM setters, prompts or document operations."""

import json
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
if __name__ == "__main__":
    sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(ROOT / "tools")]
from eng import require

from hvac_stage.audit import AIR, READ
from hvac_stage.pins import PINNED
from hvac_stage.store import case, index, regular, run_locked, sha


def call_live(pid=None):
    require(pid is None or type(pid) is int and 0 < pid < 2**32, "需要刚读取的有效 PID")
    args = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve())]
    if pid is not None:
        args.append(str(pid))
    return run_locked(args, seconds=45 if pid else 14)


def identify(app, info):
    state = dict(**info, session_verified=True, write_allowed=False, registered_h10=False, readable=False)
    if info["documents"] != 1:
        return dict(**state, reason="只在唯一打开的登记副本上复核"), None
    d = app.ActiveDocument
    path = Path(d.FullName)
    if (
        not path.is_absolute()
        or path.parent.parent != ROOT / "runs"
        or path.suffix.lower() != ".dwg"
        or ":" in path.name
    ):
        return dict(**state, reason="非 runs 单次任务副本，未读图"), None
    if sha(regular(path)) != index()["dwg_sha256"]:
        return dict(**state, reason="磁盘指纹不是已登记的 H10，未查对象"), None
    get = d.GetVariable
    state.update(
        registered_h10=True,
        saved=bool(d.Saved),
        dbmod=int(get("DBMOD")),
        read_only_document=bool(d.ReadOnly),
        dirty=not d.Saved or bool(get("DBMOD")),
        units=int(get("INSUNITS")),
    )
    valid = (
        not get("CMDNAMES")
        and get("CMDACTIVE") == 0
        and get("DWGTITLED") == 1
        and Path(get("DWGPREFIX")) / get("DWGNAME") == path
        and get("CPROFILE") == info["profile"]
        and get("TILEMODE") == 1
        and state["units"] == 4
        and tuple(get("UCSORG")) == (0, 0, 0)
        and tuple(get("UCSXDIR")) == (1, 0, 0)
        and tuple(get("UCSYDIR")) == (0, 1, 0)
    )
    state.update(
        readable=bool(valid),
        reason=("有未保存状态，只读抽查，不能据此发布或改图" if state["dirty"] else "仅允许只读抽查")
        if valid
        else "当前模式、命令、单位或坐标系不符",
    )
    return state, path


def inspect_handles(a, d, path, state):
    A = case(AIR)
    R = case(READ)
    origin = A["origin_for_local_coordinates_mm"]
    raw = A["raw"]
    water = R["st"]["water"]
    errors = []
    checked = 0
    ports = 0
    unique = {}
    obs = {}

    def same():
        require(
            a.GetAcadState().IsQuiescent
            and a.Documents.Count == 1
            and Path(a.ActiveDocument.FullName) == path
            and Path(d.FullName) == path
            and d.GetVariable("CMDACTIVE") == 0
            and d.GetVariable("DBMOD") == state["dbmod"]
            and bool(d.Saved) == state["saved"],
            "会话切换或发生改动",
        )

    def obj(h):
        if h not in obs:
            if len(obs) % 16 == 0:
                same()
            o = d.HandleToObject(h)
            require(o.Handle == h, "句柄不符")
            uid = int(o.ObjectID) & 0xFFFFFFFF
            require(uid != 0 and uid not in unique, "对象低位 ID 冲突")
            unique[uid] = h
            obs[h] = o
        return obs[h]

    def pos(p, local):
        return len(p) == 3 and all(abs((c - b) - r) < 0.15 for c, b, r in zip(p, origin, local))

    def test(ok, h, kind):
        if not ok:
            errors.append({"handle": h, "field": kind})

    for h, t in raw.items():
        k = t["RUNTIME"]
        if k not in (1, 8, 11):
            continue
        o = obj(h)
        checked += 1
        test(o.Layer == t["layer"], h, "layer")
        if k == 1:
            test(
                (o.Hvac_R2, o.Hvac_R3, o.Hvac_R27, o.Hvac_S3) == (t["R2"], t["R3"], t["R27"], t["S3"]),
                h,
                "duct",
            )
            test(pos(o.Hvac_Start, t["START"]) and pos(o.Hvac_End, t["END"]), h, "duct_xyz")
        else:
            test(o.Hvac_S5 == t["S5"] and pos(o.Hvac_Pt0, t["PT0"]), h, "equipment")
            if k == 11:
                test(o.Hvac_R27 == t["R27"], h, "terminal_q")
    for h, t in water.items():
        if t["kind"] != "TCH_PIPE":
            continue
        o = obj(h)
        checked += 1
        test(
            (o.Layer, o.SysType, o.DNDiameter, o.FlowDir)
            == (t["layer"], t["SYSTYPE"], t["DNDIAMETER"], t["FLOWDIR"])
            and abs(o.Length - t["LENGTH"]) < 0.15,
            h,
            "pipe",
        )
    for g, z in A["groups"].items():
        same()
        h = z["fcu"]
        o = obj(h)
        p = R["st"]["ports"][g]
        for i, tgt in enumerate((p["s"], p["r"], raw[h]["links"]["4"]), 2):
            ptr = int(getattr(o, "Hvac_IdCNT" + str(i))) & 0xFFFFFFFF
            test(ptr == int(obj(tgt).ObjectID) & 0xFFFFFFFF, h, "cnt_" + str(i))
            ports += 1
    same()
    test(d.ModelSpace.Count == R["st"]["count"], "Model", "count")
    return dict(
        sampled=checked,
        port_checks=ports,
        unique_ids_checked=len(unique),
        mismatch_count=len(errors),
        examples=errors[:20],
        sample_matches=not errors,
        scope="内存抽查直管、盘管和送风点，低位 ID 唯一性限本次关联对象。没有运行系统选择、修复或重开，不能保证全部对象或未保存变更与磁盘相同。",
    )


def probe(pid):
    import win32event
    import win32gui

    for key in ("t30_lab/trial.py", "eng.py"):
        require(sha(regular(ROOT / "tools" / key)) == PINNED[key], "依赖版本已变更")
    from t30_lab.trial import connect, wait_read

    mutex = win32event.CreateMutex(None, False, r"Local\CadWorkflowT30S1Lab")
    require(win32event.WaitForSingleObject(mutex, 0) == 0, "独占锁不可用")
    try:
        a, info = wait_read(connect, 4)
        require(pid is None or info["pid"] == pid, "PID 已变化")
        require(win32gui.IsWindowEnabled(a.HWND), "可能有模态窗口")
        state, path = identify(a, info)
        if pid is None or not state["readable"]:
            return state
        hwnd = int(a.HWND)
        result = inspect_handles(a, a.ActiveDocument, path, state)
        last, checkinfo = connect()
        end, checkpath = identify(last, checkinfo)
        require(state == end and path == checkpath and int(last.HWND) == hwnd, "前后状态不一致，结果作废")
        return dict(**state, **result, pre_post_match=True)
    finally:
        win32event.ReleaseMutex(mutex)


if __name__ == "__main__":
    try:
        result = probe(int(sys.argv[1]) if len(sys.argv) == 2 else None)
    except Exception as exc:
        reason = (
            str(exc)[:120]
            if isinstance(exc, (RuntimeError, ValueError))
            else "未能识别单一可用会话或读取登记属性，请检查忙碌、版本与权限"
        )
        result = dict(
            session_verified=False,
            readable=False,
            write_allowed=False,
            reason=reason,
            category=type(exc).__name__,
        )
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
