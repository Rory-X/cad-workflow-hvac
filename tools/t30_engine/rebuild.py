"""Rebuild one fully constrained subgraph. No DWG edits or live reconnection commands."""

from copy import deepcopy
import math
from eng import require
from t30_local.model import handle, fingerprint
from . import VERSION
from .air import network, section, slot_for, across, coord, vec, dot, direction, TOL
from .resize import draft, fields_delta, label_map


def contract(m, zone, reducer, settings):
    """Remove a redundant transition and merge duct spans after equal sizing, keeping the downstream ID."""
    tag = handle(reducer)
    net = network(m, zone)
    p, f = draft(m, zone, **settings)
    require(tag in net["rows"] and f[tag]["kind"] == "reducer", "只处理同区变径")
    r = f[tag]
    require(section(r, "1") == section(r, "2"), "两端截面不同，不可删除变径")
    require(
        p["blocking"] == [tag + " 两端同径，应另做删变径与接续"], "另有变径、缺标注或限速等条件未解决"
    )
    inlet = slot_for(r, net["parent"][tag])
    outlet = "2" if inlet == "1" else "1"
    a, b = [across(f, tag, k) for k in (inlet, outlet)]
    left, right = [r["ports"][k] for k in (inlet, outlet)]
    require(
        all(f[k]["kind"] == "flange" for k in (left, right)) and len(set((a, b, left, right, tag))) == 5,
        "必须为法兰—变径—法兰",
    )
    require(
        f[a]["fields"] == f[b]["fields"]
        and len(f[a]["ports"]) == len(f[b]["ports"]) == 2
        and net["loads"][a] == net["loads"][b],
        "流量、高度、系统或下游不同",
    )
    delete = {tag, left, right, a}
    anch = net["parent"][a]
    require(anch not in delete and anch is not None, "缺固定上游")
    ia = slot_for(f[a], anch)
    ib = slot_for(f[b], right)
    peer = slot_for(f[anch], a)
    start = f[a]["geometry"][coord(f[a], ia)]
    end = f[b]["geometry"][coord(f[b], "2" if ib == "1" else "1")]
    u = direction(start, end)
    order = [a, left, tag, right, b]
    prev = anch
    cursor = start
    for h in order:
        o = f[h]
        entry = slot_for(o, prev)
        exit = "2" if entry == "1" else "1"
        P = o["geometry"][coord(o, entry)]
        Q = o["geometry"][coord(o, exit)]
        require(
            math.dist(P, cursor) <= TOL
            and dot(u, direction(P, Q)) > 0.999999
            and all(
                math.dist(vec(start, pt), [dot(vec(start, pt), u) * x for x in u]) <= TOL
                for pt in (P, Q)
            ),
            "不能合并非同轴、逆向或未闭合直段",
        )
        cursor = Q
        prev = h
    require(not any(set(x["depends"]) & delete for x in p["labels"].values()), "需人工重新绑定标注")
    # No relabeling the upstream segment with a downstream identity if it owns a fixed tag.
    require(
        m["lineage"] in ("air-a", "air-b", "hydro") and a in ("1E6", "1EC") and b in ("1DC", "1E0"),
        "没有短管及文字绑定证据",
    )
    f[b]["geometry"][coord(f[b], ib)] = list(start)
    f[b]["ports"][ib] = anch
    f[anch]["ports"][peer] = b
    for h in delete:
        del f[h]
    paths = {t: (name, [k for k in ids if k not in delete]) for t, (name, ids) in m["paths"].items()}
    rows = {h: v for h, v in m["rows"].items() if h not in delete}
    working = {**m, "rows": rows, "paths": paths, "frame": f}
    post = network(working, zone)["report"]
    require(
        post["members"] + len(delete) == net["report"]["members"]
        and post["total_m3h"] == p["after"]["total_m3h"],
        "改接后不守恒",
    )
    linked = []
    prev_frame = {h: deepcopy(o) for h, o in m["frame"].items() if h in f}
    for h, r in f.items():
        require(not set(r["ports"].values()) & delete, "有悬空引用")
        if prev_frame[h]["ports"] != r["ports"]:
            linked.append(dict(handle=h, before=prev_frame[h]["ports"], after=r["ports"]))
            prev_frame[h]["ports"] = r["ports"]
    require({o["handle"] for o in linked} == {anch, b}, "非预期改接")
    result = dict(
        version=VERSION,
        source=m["source"],
        source_sha256=m["sha256"],
        zone=zone,
        resize_plan=p["plan_sha256"],
        inputs=p["inputs"],
        remove=sorted(delete),
        survivor=b,
        length_after_mm=round(math.dist(start, end), 6),
        rewire=linked,
        edits=fields_delta(prev_frame, f),
        labels=label_map(m, f),
        after=post,
        can_write=False,
        scope="仅为拟删除与端口重接推演，需另做原生管件重建与系统选择。",
    )
    return {**result, "plan_sha256": fingerprint(result)}


def reconcile(m, zone, observed):
    """Only restore missing reciprocal references to an unchanged measured source, never remap moved endpoints."""
    original = m["frame"]
    require(original.keys() == observed.keys(), "句柄不全或有增删，不能原位修复")
    refs = network(m, zone)["rows"]
    recovered = deepcopy(observed)
    patches = []
    for h, got in observed.items():
        want = original[h]
        require(
            got.keys() == want.keys() and all(v == got[k] for k, v in want.items() if k != "ports"),
            "有字段或坐标变化，需重新追踪",
        )
        require(got["ports"].items() <= want["ports"].items(), "不能替换未知端口或现有接管")
        for slot, j in want["ports"].items():
            if slot in got["ports"]:
                continue
            require(
                h in refs
                and j in refs
                and {got["kind"], original[j]["kind"]}.isdisjoint({"fcu", "flex", "terminal"}),
                "仅恢复本区已测刚性风管件",
            )
            other = original[j]
            p = slot_for(other, h)
            gap = math.dist(got["geometry"][coord(got, slot)], other["geometry"][coord(other, p)])
            require(gap <= TOL and section(got, slot) == section(other, p), "接头不符")
            patches.append(dict(handle=h, slot=slot, peer=j, peer_slot=p, gap_mm=round(gap, 5)))
            recovered[h]["ports"][slot] = j
    require(
        1 <= len(patches) <= 2 and len({tuple(sorted((e["handle"], e["peer"]))) for e in patches}) == 1,
        "一次仅支持一对已测断口",
    )
    result = network(m, zone, recovered)["report"]
    return dict(
        source_sha256=m["sha256"],
        observed_sha256=fingerprint(observed),
        restore=patches,
        projected=result,
        can_write=False,
        scope="对照未移动的同版回读，仅建议恢复一对已知引用；不会写入 ID、执行系统修复或触碰 CAD。",
    )
