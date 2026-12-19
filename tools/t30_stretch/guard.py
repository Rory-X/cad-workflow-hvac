"""Session ownership checks and pre-consumption guard for the two isolated trials."""

from eng import require
from hvac_stage import resident
from t30_local import live
from t30_project.jobs import process_stamp


def admit(pid):
    live.pid_ok(pid)
    start = process_stamp(pid)
    info = resident.call_live()
    require(
        info.get("session_verified") is True
        and info.get("pid") == pid
        and info.get("elevated") is False
        and type(info.get("documents")) is int
        and info["documents"] == 0
        and info.get("profile") == "THvac30V1"
        and start == process_stamp(pid),
        "唯一有效零文档天正未就绪，未进入试验",
    )
    return start


def fixed(app, doc, work, ro, pid, stamp, top):
    live.guard(app, doc, work, pid, ro)
    get = doc.GetVariable
    require(
        get("DWGTITLED") == 1
        and get("INSUNITS") == 4
        and get("TILEMODE") == 1
        and get("WORLDUCS") == 1
        and tuple(get("UCSORG")) == (0, 0, 0)
        and tuple(get("UCSXDIR")) == (1, 0, 0)
        and tuple(get("UCSYDIR")) == (0, 1, 0)
        and get("PERSPECTIVE") == 0
        and tuple(get("VIEWDIR")) == (0, 0, 1)
        and abs(get("VIEWTWIST")) < 1e-9
        and doc.ModelSpace.Count == top
        and work.resolve() == work
        and not work.lstat().st_file_attributes & 1024
        and work.stat().st_nlink == 1
        and process_stamp(pid) == stamp,
        "宿主、空间、顶视、WCS 或文档改变",
    )


def visible(doc, h, ref):
    o = doc.HandleToObject(h)
    layer = doc.Layers.Item(ref["layer"])
    require(
        o.Handle == h == ref["handle"]
        and o.Layer == ref["layer"] == layer.Name
        and o.ObjectName == live.CLASSES[ref["dxf_class"]]
        and not layer.Lock
        and not layer.Freeze
        and layer.LayerOn
        and o.Visible,
        "目标身份、图层或可见性阻塞 " + h,
    )
    if ref.get("fields", {}).get("RUNTIME") is not None:
        require(o.Hvac_Runtime == ref["fields"]["RUNTIME"], "天正身份变化 " + h)
    return o


def recheck_h14(root, m, p, stamp, pid):
    from t30_engine import jobs
    from .evidence import build, fp

    trial = build("h14")
    require(
        root == jobs.directory(jobs.JOB)
        and m["sha256"] == trial.m["sha256"]
        and fp(p) == fp(trial.plan)
        and jobs.fresh(root)
        and stamp == process_stamp(pid),
        "执行前试件或 PID 改变",
    )
    return trial.review["review_sha256"]


def disk_h14(result, new):
    from .evidence import build, comparison

    out = comparison(build("h14"), str(result), new)
    require(out["disk_matches"], "H14 存盘后原生几何、完整实体或受保护项复核失败")
    return out
