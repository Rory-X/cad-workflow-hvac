"""Closed on any uncertainty. Only named, already-open, authorized saved, independent local copies."""

import json
import re
import subprocess
import sys
import uuid
import os
import time
from pathlib import Path
from eng import BASE, require
from hvac_stage.store import regular, run_locked, sha
from localcad import SHELL
from t30_placements import geometry as geom
from t30_local import live, model
from t30_recovery import store as rec
from t30_project.jobs import process_stamp
from t30_disk.pins import H13_FILES
from . import plan, assess

LABEL = "READ_NAMED_SAVED_COPY_ONLY"
EXCLUDE = (
    "h10-",
    "local-",
    "project-",
    "branch-",
    "stretch-",
    "verify-",
    "modeler-",
    "placement-",
    "layer-witness-",
    "air-",
    "h09-",
    "trial-",
)


def independent(path, key):
    require(
        type(path) is str
        and 0 < len(path) < 450
        and re.fullmatch(r'[Ee]:[\\/][^:*?"<>|\x00-\x1f]+', path),
        "必须给具体已打开且获准的完整独立副本路径",
    )
    p = Path(path)
    require(
        p.parent.parent in (BASE / "inbox", BASE / "runs")
        and p.suffix.casefold() == ".dwg"
        and ".." not in p.parts
        and p.as_posix().lower() == path.replace("\\", "/").lower()
        and not any(part.endswith((" ", ".")) for part in p.parts[1:]),
        "独立副本路径不符",
    )
    require(
        not p.parent.name.lower().startswith(EXCLUDE)
        and p.stem.lower() not in ("work", "base", "result", "probe", "test", "subject", "seed"),
        "不能用工作包、原动作或测试目录抽查",
    )
    require(
        rec.guard(path, key) == p
        and not model.by_sha(key)
        and key not in {v[1] for v in H13_FILES.values()},
        "不是独立副本或已有专用接口",
    )
    allowed = {
        p.name.casefold(),
        p.with_suffix(".dwl").name.casefold(),
        p.with_suffix(".dwl2").name.casefold(),
    }
    for f in p.parent.iterdir():
        require(f.name.casefold() in allowed and rec.checked(f) == f, "副本目录含其他对象，保持现场")
    return p


def request(path, key, handles, digest, pid, confirmation):
    require(confirmation == LABEL, "需要用户指定唯一已开独立副本，参数本身不授予权限")
    live.pid_ok(pid)
    model.valid_hash(key)
    model.valid_hash(digest)
    ids = plan.explicit(handles)
    p = independent(path, key)
    return dict(
        path=p.as_posix(), key=key, handles=ids, digest=digest, pid=pid, confirmation=confirmation
    )


HEADER = Path(__file__).resolve().with_name("header.ps1")
PIN = "37494dd703f49354d061be488e6ab26eb2f01f09a8629e537f5667161cd24515"


def hints(p, key, family, units):
    require(sha(rec.checked(HEADER)) == PIN and rec.guard(p.as_posix(), key) == p, "读桥或磁盘变更")
    result = run_locked(
        [
            str(SHELL),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(HEADER),
            "-Drawing",
            str(p),
            "-Fingerprint",
            key,
        ],
        seconds=45,
    )
    require(
        sha(rec.checked(HEADER)) == PIN
        and rec.guard(p.as_posix(), key) == p
        and result["key"] == key
        and uuid.UUID(result["family"]).hex == family
        and result["units"] == units,
        "文件头、家族或版本不符",
    )
    require(
        all(geom.num(result[k]) and 2000000 < result[k] < 3000000 for k in ["TDUUPDATE", "TDUCREATE"])
        and result["TDUUPDATE"] >= result["TDUCREATE"],
        "无可用版本时间",
    )
    require(
        all(geom.vector(result[k]) for k in ["EXTMIN", "EXTMAX", "INSBASE"])
        and all(u <= v for u, v in zip(result["EXTMIN"], result["EXTMAX"], strict=True)),
        "文件范围未初始化",
    )
    return result


def header_matches(get, header):
    for key in ("TDUUPDATE", "TDUCREATE"):
        v = get(key)
        require(geom.num(v) and abs(v - header[key]) < 2e-8, "文件头时间不符，重新确认另存版本")
    for key in ("INSBASE", "EXTMIN", "EXTMAX"):
        p = get(key)
        require(
            geom.vector(p) and max(abs(x - y) for x, y in zip(p, header[key], strict=True)) <= 1e-5,
            "文档基点或范围不符：" + key,
        )


def precheck(req):
    p = independent(req["path"], req["key"])
    frame = rec.load(req["path"], req["key"])
    require(
        frame.family and not frame.issues, "文件家族未知或存在原始图层异常，不对异常副本发起现场查询"
    )
    b = plan.resolve(req["path"], req["key"], req["handles"], req["digest"])
    require(
        frame.model and b.path == p and b.top == frame.top and b.units == frame.units,
        "文档范围或版次不符",
    )
    for h, r in b.rows.items():
        require(
            h in frame.native
            and frame.rows[h][4]
            and frame.rows[h][:2] == (r["dxf_class"], frame.model)
            and frame.layers[frame.rows[h][2]][0] == r["layer"],
            "两路磁盘身份不一致",
        )
    return b, hints(p, req["key"], frame.family, frame.units), frame.model


def metadata(doc, batch, header, model_handle, ro):
    get = doc.GetVariable
    require(
        Path(doc.FullName) == batch.path
        and Path(get("DWGPREFIX")) / get("DWGNAME") == batch.path
        and doc.Saved
        and bool(doc.ReadOnly) is True
        and bool(doc.ReadOnly) == ro
        and get("DWGTITLED") == 1
        and get("DBMOD") == 0
        and get("CMDACTIVE") == 0
        and not get("CMDNAMES")
        and get("CPROFILE") == "THvac30V1",
        "当前文档身份、命令或保存状态不符合",
    )
    require(
        get("TILEMODE") == 1
        and get("WORLDUCS") == 1
        and tuple(get("UCSORG")) == (0, 0, 0)
        and tuple(get("UCSXDIR")) == (1, 0, 0)
        and tuple(get("UCSYDIR")) == (0, 1, 0),
        "限世界坐标系模型空间",
    )
    require(
        get("INSUNITS") == plan.UNITS[batch.units]
        and get("FULLOPEN") == 1
        and get("WRITESTAT") == 0
        and ro is True,
        "图内单位、完整打开或只读状态不符",
    )
    header_matches(get, header)
    space = doc.ModelSpace
    oid = space.ObjectID
    require(
        space.Count == batch.top and space.Handle == model_handle and type(oid) is int and oid > 0,
        "模型或所有者不符",
    )
    return oid


def twice(batch, doc, check):
    def sample():
        out = {}
        for h, r in batch.rows.items():
            owner = check()
            obj = doc.HandleToObject(h)
            out[h] = assess.read_object(obj, r, owner)
            require(check() == owner, "读取时模型发生变化")
        return out

    first = sample()
    second = sample()
    require(first == second, "两次只读实值不一致，整批作废")
    return first


def session(req, stamp):
    from hvac_stage import resident

    info = resident.call_live()
    require(
        info.get("pid") == req["pid"]
        and info.get("session_verified") is True
        and info.get("profile") == "THvac30V1"
        and info.get("elevated") is False
        and info.get("documents") == 1
        and info.get("registered_h10") is False
        and process_stamp(req["pid"]) == stamp,
        "需要唯一且明确指定的已保存非 H10 副本和新核实的普通权限 PID",
    )


def issuer():
    import psutil

    proc = psutil.Process()
    require(
        Path(sys.executable) == BASE / "venv/Scripts/python.exe"
        and len(sys.argv) == 1
        and Path(sys.argv[0]) == BASE / "tools/server.py"
        and sys.flags.isolated
        and sys.dont_write_bytecode,
        "仅正式只读协议进程",
    )
    return dict(parent=os.getpid(), started=proc.create_time(), sent_ns=time.time_ns())


def validate_parent(identity):
    from t30_project.desktop import issuing_process

    require(
        type(identity) is dict
        and set(identity) == {"parent", "started", "sent_ns"}
        and type(identity["sent_ns"]) is int
        and type(identity["started"]) is float
        and 0 <= time.time_ns() - identity["sent_ns"] < 165_000_000_000
        and issuing_process(identity["parent"], identity["started"]),
        "只读交接已失效",
    )


def run(req, identity):
    from t30_engine.jobs import validate_installation

    validate_parent(identity)
    validate_installation()
    require(req == request(**req), "客户端参数不一致")
    pid = req["pid"]
    initial = process_stamp(pid)
    batch, header, mid = precheck(req)
    validate_parent(identity)
    session(req, initial)
    with live.host(pid) as (app, info, trial):
        require(
            info["pid"] == pid
            and info["profile"] == "THvac30V1"
            and info["elevated"] is False
            and info["documents"] == app.Documents.Count == 1,
            "应用未就绪",
        )
        doc = app.ActiveDocument
        require(Path(doc.FullName) == batch.path, "目标文档不是授权副本，未读取任何构件")
        ro = bool(doc.ReadOnly)
        hwnd = int(app.HWND)
        baseline = metadata(doc, batch, header, mid, ro)

        def check():
            live.guard(app, doc, batch.path, pid, ro)
            require(
                metadata(doc, batch, header, mid, ro) == baseline
                and int(app.HWND) == hwnd
                and app.ActiveDocument.ModelSpace.ObjectID == baseline,
                "实例、文档或模型有变化",
            )
            return baseline

        check()
        measured = twice(batch, doc, check)
        check()
        other, last = trial.connect()
        require(
            last == info and int(other.HWND) == hwnd and process_stamp(pid) == initial, "会话归属已变"
        )
        check()
    require(independent(req["path"], req["key"]) == batch.path, "副本变化")
    validate_installation()
    validate_parent(identity)
    return assess.report(batch, measured, "live_saved_copy") | dict(
        stable_two_reads=True, read_only_document=ro, full_open_checked=True, header_hints_checked=True
    )


def submit(path, key, handles, digest, pid, confirmation):
    from t30_engine.jobs import validate_installation

    req = request(path, key, handles, digest, pid, confirmation)
    validate_installation()
    require(Path(__file__).resolve().parent == BASE / "tools/t30_spot", "仅正式注册版受控读取")
    script = regular(BASE / "tools/t30_spot/worker.py")
    blob = json.dumps(dict(req=req, identity=issuer()), ensure_ascii=True, allow_nan=False).encode(
        "ascii"
    )
    require(len(blob) < 8192, "请求过长")
    try:
        r = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(script)],
            input=blob,
            cwd=BASE,
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=165,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("只读抽查超时，保留现场，重新确认文档后再查") from exc
    require(r.returncode == 0 and not r.stderr and len(r.stdout) < 1048576, "抽查没有可确认的回执")
    ack = json.loads(r.stdout.decode("ascii"))
    require(ack.get("ok") is True, ack.get("error", "只读查询失败"))
    z = ack["data"]
    require(
        z.get("stable_two_reads") is True
        and z.get("live_read") is True
        and z.get("can_write") is False
        and z.get("batch_sha256") == digest
        and z["sha256"] == key
        and [i["handle"] for i in z["items"]] == req["handles"],
        "样本回执不对应",
    )
    independent(req["path"], key)
    return z
