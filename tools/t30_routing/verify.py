"""Rebuild all systems from edited scratch fields; discard stale paths, section evidence and edge caches."""

from copy import deepcopy
import math
from eng import require
from t30_disk import evidence
from t30_systems import bind, study
from t30_engine.air import add
from t30_local.model import fingerprint
from .geometry import core, state, axis, projected_crossings
from .clearance import screen


def rebuild(m, rows, delta):
    for h, row in rows.items():
        require(h == row["handle"], "对象标识不一致")
        if row["kind"] in ("duct", "flex"):
            row["inferred"].pop("section", None)
        if row["kind"] == "pipe":
            a, b = [row["geometry"][k] for k in ("START", "END")]
            axis(a, b)
            row["inferred"]["LENGTH"] = {"value": round(math.dist(a, b), 6), "basis": "endpoint_chord"}
    evidence.connect(rows)
    evidence.infer_sections(rows)
    old = m["idx"]["rows"]
    ctx = m["ctx"]
    master = deepcopy(ctx["master"])
    (zone,) = [z for z in master["zones"] if z["id"] == m["z"]]
    zone["equipment_mm"] = add(zone["equipment_mm"], delta)
    header = m["idx"]["summary"].copy()
    header.update(
        sha256=state(rows),
        parsed=len(rows),
        tch=len(rows),
        selected_records=len(rows),
        top=header["top"] + len(rows) - len(old),
    )
    trial = bind.bind(dict(summary=header, rows=rows, unsupported={}), master, "projection", False)
    require(trial["units"] == ctx["units"] and trial["roots"] == ctx["roots"], "设备、分区或源端改变")
    for t, before in ctx["outlets"].items():
        after = trial["outlets"][t]
        require(
            before["route"] == [h for h in after["route"] if h in old]
            and all(before[k] == after[k] for k in ("terminal_wcs", "room", "zone", "flow_m3h")),
            "末端、末支、风量或风路改变 " + t,
        )
    for h, r in ctx["ducts"].items():
        require(
            all(
                trial["ducts"][h][k] == r[k] for k in ("width_mm", "height_mm", "terminals", "flow_m3h")
            ),
            "截面或服务改变 " + h,
        )
    for h, r in ctx["pipes"].items():
        require(
            all(
                trial["pipes"][h][k] == r[k] for k in ("slot", "service", "zones", "dn_label", "forward")
            ),
            "供回服务、流向或 DN 改变 " + h,
        )
    for z, p in ctx["water_paths"].items():
        for s, r in p.items():
            after = trial["water_paths"][z][s]
            require([h for h in after["path"] if h in old] == r["path"], "水支路漏件或顺序变化")
            expect = (
                add(r["equipment_point_candidate"], delta)
                if z == m["z"]
                else r["equipment_point_candidate"]
            )
            require(math.dist(expect, after["equipment_point_candidate"]) < 0.001, "设备接水口偏离 " + z)
    return trial


def validate(m, rows, labels, delta, cfg):
    old = m["idx"]["rows"]
    require(set(rows) == set(old) | set(labels) and not set(old) & set(labels), "增量清单不符")
    changed = {h for h, r in rows.items() if h not in old or core(r) != core(old[h])}
    require(changed and not changed.intersection(cfg.get("fixed", [])), "将改变锁定构件")
    arms = m["chains"]
    allowed = set(m["parent"]) | {h for a in arms.values() for h in a["flow_order"]}
    require(changed <= allowed | set(labels), "越出局部允许集")
    for h in changed & old.keys():
        a = core(old[h])
        b = core(rows[h])
        require(all(a[k] == b[k] for k in a if k not in ("geometry", "ports")), "非几何字段改变 " + h)
        if a["kind"] in ("pipe", "duct"):
            p, q = [a["geometry"][i] for i in ("START", "END")]
            u, v = [b["geometry"][i] for i in ("START", "END")]
            i = axis(p, q)
            require(axis(u, v) == i and (q[i] - p[i]) * (v[i] - u[i]) > 0, "直管反折 " + h)
        else:
            shifts = {
                tuple(round(t - x, 5) for x, t in zip(p, b["geometry"][k], strict=True))
                for k, p in a["geometry"].items()
            }
            require(len(shifts) == 1, "刚体变形 " + h)
    for h in changed:
        if rows[h]["kind"] in ("pipe", "duct"):
            a, b = [rows[h]["geometry"][k] for k in ("START", "END")]
            axis(a, b)
            require(math.dist(a, b) + 1e-6 >= cfg["min_" + rows[h]["kind"] + "_mm"], "小于最短直段 " + h)
    for arm in arms.values():
        h = arm["anchor"]
        require(
            rows[h]["geometry"] == old[h]["geometry"] and len(rows[h]["ports"]) == len(old[h]["ports"]),
            "水干管锚点被移动",
        )
    for h in changed:
        if rows[h]["kind"] != "pipe_fitting":
            continue
        for j, q in rows.items():
            if h != j and q["kind"] == "pipe_fitting":
                require(
                    math.dist(rows[h]["geometry"]["PT0"], q["geometry"]["PT0"]) > 0.15,
                    "节点重叠 " + h + " " + j,
                )
    require(
        math.dist(rows[m["fcu"]]["geometry"]["PT0"], add(old[m["fcu"]]["geometry"]["PT0"], delta))
        < 0.00001,
        "设备未移到目标位置",
    )
    # Interfaces lacking a measured rigid endpoint must follow the equipment by the exact same displacement.
    for h in m["common"][: m["common"].index(m["ducts"][0])]:
        require(
            all(
                math.dist(rows[h]["geometry"][k], add(v, delta)) < 0.00001
                for k, v in old[h]["geometry"].items()
            ),
            "柔接总成未与盘管同步 " + h,
        )
    trial = rebuild(m, rows, delta)
    sp = screen(m, rows, trial, changed, cfg)
    prev = projected_crossings(old, changed)
    post = projected_crossings(rows, changed)
    require(prev.keys() == post.keys(), "附加引用数量变化")
    sp["cross_references"] = {k: {"prior": prev[k], "after": v} for k, v in post.items()}
    return trial, changed, sp


def metrics(m, trial):
    ctx = m["ctx"]
    z = m["z"]
    opts = study.prepare(ctx, None)
    use = {k: v for k, v in opts.items() if k in ("air", "coolant", "water", "water_velocity_screen_ms")}
    a = study.evaluate(ctx, use)
    b = study.evaluate(trial, use)
    out = {}
    for key in ("air", "water"):
        name = "paths" if key == "air" else "circuits"
        report = {}
        for h, old in a[key][name].items():
            new = b[key][name][h]
            diff = round(new["length_m"] - old["length_m"], 6)
            if h not in (ctx["zones"][z]["terminals"] if key == "air" else [z]):
                require(diff == 0, "越区长度变化")
                continue
            report[h] = dict(
                old_straight_m=old["length_m"],
                new_straight_m=new["length_m"],
                delta_m=diff,
                old_straight_pa=old["straight_pa"],
                new_straight_pa=new["straight_pa"],
            )
        out[key] = report
    return dict(
        **out,
        assumptions=use,
        other_zones_length_unchanged=True,
        complete_pressure_pa=None,
        scope="直段长度与沿程，不含弯头或新增件的局阻；不推断静压合格、总阻力下降或水管真实内径。",
    )


def substitute(v, mapping):
    if type(v) is dict:
        return {mapping.get(k, k): substitute(t, mapping) for k, t in v.items()}
    if type(v) in (tuple, list):
        return [substitute(t, mapping) for t in v]
    return mapping.get(v, v) if type(v) is str else v


def delta_record(m, rows, changed, labels):
    old = m["idx"]["rows"]
    data = {}
    anchors = set()
    for h in sorted(changed):
        b = core(rows[h])
        peers = set(b["ports"].values())
        anchors.update(peers - changed)
        if h not in old:
            data[h] = dict(op="proposed_new", after=b)
            continue
        a = core(old[h])
        keys = sorted(k for k in b if a[k] != b[k])
        data[h] = dict(
            op="project_existing",
            kind=rows[h]["kind"],
            before={k: a[k] for k in keys},
            after={k: b[k] for k in keys},
        )
    unchanged = {h: core(old[h]) for h in old if h not in changed}
    require(all(core(rows[h]) == v for h, v in unchanged.items()), "允许集外变化")
    # Replay forward and reverse on an independent value-only view. Never send to CAD.
    scratch = {h: core(v) for h, v in old.items()}
    for h, d in data.items():
        scratch[h] = scratch.get(h, {}) | d["after"]
    require(fingerprint(scratch) == state(rows), "正向清单无法重建结果")
    for h, d in data.items():
        if "before" in d:
            scratch[h].update(d["before"])
        else:
            del scratch[h]
    require(fingerprint(scratch) == state(old), "反向清单未还原已读字段")
    return dict(
        changes=substitute(data, labels),
        preserved=len(unchanged),
        protected_sha256=fingerprint(unchanged),
        fixed_neighbours=sorted(anchors),
        value_roundtrip=True,
        proposed_new=sorted(labels.values()),
        existing_changed=len(changed) - len(labels),
        scope="仅本版受支持的顶层专业字段，@ 为临时角色，既不是 DWG 句柄也不是原生 ID。原图、普通文字与建筑对象未纳入反演。",
    )
