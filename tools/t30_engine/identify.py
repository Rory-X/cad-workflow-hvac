"""Infer FCU supply trees from a complete measured frame, without historic handles or room maps."""

from collections import Counter
from pathlib import Path
import json
import sys
import subprocess
from eng import BASE, require
from hvac_stage.store import regular, sha
from t30_local import live, model
from .air import AIR, network
from .resize import draft


def infer(frame):
    require(1 <= len(frame) <= 2400, "原生候选必须 1–2400 个")
    rows = {}
    graph = {}
    terms = []
    units = []
    for h, r in frame.items():
        k = r["kind"]
        require(
            model.handle(h) == h == r["handle"]
            and k in AIR | {"pipe", "pipe_fitting"}
            and r["object_name"] == live.CLASSES[r["dxf_class"]],
            "未知或无法识别的原生对象 " + h,
        )
        rows[h] = dict(**r, native_record=True)
        if k not in AIR:
            continue
        require(
            model.KINDS.get(r["fields"]["RUNTIME"]) == k and (k == "fcu" or r["fields"]["S3"] == "送风"),
            "仅自动识别已覆盖的送风系统",
        )
        if k == "terminal":
            terms.append(h)
            continue
        if k == "fcu":
            units.append(h)
        graph[h] = {j for slot, j in r["ports"].items() if k != "fcu" or slot == "4"}
    # A component without equipment is admissible only if exactly one free duct end
    # is not an outlet. Recheck the full flow sum and all references after orientation.
    seen = set()
    for start in sorted(graph):
        if start in seen:
            continue
        component = [start]
        seen.add(start)
        for node in component:
            for j in sorted(graph[node]):
                require(j in graph and node in graph[j], "缺失或非互指 " + node)
                if j not in seen:
                    seen.add(j)
                    component.append(j)
        if set(component) & set(units):
            continue
        candidates = []
        for h in component:
            if len(graph[h]) != 1 or rows[h]["kind"] != "duct":
                continue
            g = rows[h]["geometry"]
            if not any(
                model.point_dist(frame[t]["geometry"]["PT0"][:2], g["START"][:2], g["END"][:2]) < 0.5
                for t in terms
            ):
                candidates.append(h)
        require(len(candidates) == 1, "没有设备时不能判定唯一入口，禁止猜方向")
        units.append(candidates[0])
    require(1 <= len(units) <= 64, "仅支持一至 64 个唯一送风源")
    parent = {}
    leaves = {}
    for root in sorted(units):
        require(root not in parent, "盘管之间跨接")
        order = [root]
        parent[root] = None
        for h in order:
            rows[h]["zone"] = root
            if len(graph[h]) == 1 and root != h:
                require(rows[h]["kind"] == "duct", "非直管末支")
                leaves[h] = rows[h]["geometry"]
            for j in sorted(graph[h]):
                require(j in graph and h in graph[j], "缺失或非互指 " + h)
                if j == parent[h]:
                    continue
                require(j not in parent, "多源共网、成环或跨区")
                parent[j] = h
                order.append(j)
    require(set(parent) == set(graph), "有与盘管断开的对象，不静默丢弃")
    paths = {}
    assigned = set()
    for t in sorted(terms):
        xy = frame[t]["geometry"]["PT0"][:2]
        matches = [
            h for h, g in leaves.items() if model.point_dist(xy, g["START"][:2], g["END"][:2]) < 0.5
        ]
        require(len(matches) == 1 and matches[0] not in assigned, "末端无唯一挂接或一管多风口 " + t)
        cur = matches[0]
        assigned.add(cur)
        route = []
        rows[t]["zone"] = rows[cur]["zone"]
        while cur is not None:
            if rows[cur]["kind"] == "duct":
                route.append(cur)
            cur = parent[cur]
        paths[t] = (None, route[::-1])
    require(set(leaves) == assigned, "存在无风口对应的末支")
    derived = dict(rows=rows, paths=paths, frame=frame, lineage="unregistered")
    reports = {h: network(derived, h)["report"] for h in sorted(units)}
    return derived, reports


def analyze(m, frame, root=None, settings=None, origin="archive_reconstruction"):
    require(
        m["meta"]["units"] == "Millimeters" and len(frame) == m["meta"]["native_count"],
        "非毫米或未完整回读",
    )
    for h, o in frame.items():
        r = m["rows"].get(h)
        require(
            r and o["layer"] == r["layer"] and o["dxf_class"] == r["dxf_class"],
            "类别或层与磁盘不同 " + h,
        )
    derived, reports = infer(frame)
    preview = None
    if root is not None:
        focus = model.handle(root)
        require(focus in reports, "指定对象不是已识别的送风源")
        derived.update(source=m["source"], sha256=m["sha256"], proof=origin)
        preview = draft(derived, focus, **(settings or {}))[0]
        preview["drawing_top_level"] = len(m["rows"])
        preview["protected_top_count"] = None
        preview["scope"] = "只覆盖原生投影；不绑定图面文字、不猜房号，不能生成写入任务。"
        preview["plan_sha256"] = model.fingerprint(
            {k: v for k, v in preview.items() if k != "plan_sha256"}
        )
    else:
        require(not settings, "指定机组后才可试算")
    return dict(
        proof=origin,
        source_sha256=m["sha256"],
        frame_sha256=model.fingerprint(frame),
        kinds=dict(Counter(x["kind"] for x in frame.values())),
        zones=reports,
        preview=preview,
        can_write=False,
        scope="仅供风。分区键为盘管或唯一入口直管句柄；风口取唯一末支平面位置，不是天正端口或房间识别。水侧只查盘管所指管种。",
    )


def authorized(path, expected_sha256, pid):
    live.pid_ok(pid)
    model.valid_hash(expected_sha256)
    p = Path(path)
    require(
        p.is_absolute()
        and any(p.is_relative_to(BASE / n) for n in ("inbox", "runs"))
        and p.suffix.lower() == ".dwg"
        and ".." not in p.parts,
        "仅限获准的 inbox/runs 完整 DWG 路径",
    )
    require(
        regular(p, 100 * 1024**2) == model.resolve(path) and sha(p) == expected_sha256, "路径或版本不符"
    )
    return p


def measure(path, expected_sha256, pid, root, settings):
    p = authorized(path, expected_sha256, pid)
    m = dict(model.load(path, expected_sha256))
    m["source"] = path
    require(
        m["meta"]["units"] == "Millimeters"
        and 1 <= m["meta"]["native_count"] <= 2400
        and m["meta"]["native_count"] == len(live.candidates(m)),
        "单位、对象数或未知代理不受支持",
    )
    with live.host(pid) as (app, info, trial):
        require(info["documents"] == app.Documents.Count == 1, "需仅打开一份已明确授权的毫米副本")
        ro = bool(app.ActiveDocument.ReadOnly)
        doc = trial.active(app, p, ro)

        def guard():
            live.guard(app, doc, p, pid, ro)
            require(
                doc.GetVariable("DBMOD") == 0
                and doc.Saved
                and doc.ModelSpace.Count == len(m["rows"])
                and doc.GetVariable("INSUNITS") == 4,
                "不读取有未保存变更、多图或模型数量不符的副本",
            )

        guard()
        objects, ids = live.ids(doc, m, guard)
        frame = {}
        for i, (h, o) in enumerate(objects.items()):
            if i % 10 == 0:
                guard()
            frame[h] = live.get_live(o, m["rows"][h], ids)
        guard()
        trial.active(app, p, ro)
        require(sha(regular(p, 100 * 1024**2)) == expected_sha256, "读取时磁盘已变")
        return analyze(m, frame, root, settings, "live_saved_single_copy")


def read_live(path, expected_sha256, pid, root, settings):
    authorized(path, expected_sha256, pid)
    data = dict(path=path, expected_sha256=expected_sha256, pid=pid, root=root, settings=settings)
    blob = json.dumps(data, ensure_ascii=True, allow_nan=False).encode()
    require(len(blob) <= 16384, "请求过大")
    worker = regular(Path(__file__).resolve().with_name("measure.py"))
    run = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(worker)],
        input=blob,
        timeout=240,
        cwd=BASE,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    require(run.returncode == 0, "未完成独立只读识别")
    out = json.loads(run.stdout)
    require(out.get("ok") is True, out.get("reason", "未验证"))
    return out["answer"]
