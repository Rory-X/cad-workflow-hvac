"""Project joins in WCS from measured geometry. Fixed axes, not a collision or fabrication release."""

from copy import deepcopy
import math
from eng import require
from t30_local.model import fingerprint
from . import VERSION
from .air import (
    WIDTHS,
    TOL,
    PARTS,
    coord,
    slot_for,
    vec,
    dot,
    direction,
    add,
    network,
    size,
    section,
    across,
    check_inputs,
)


def fitting_geometry(tag, old, new, blocking):
    k = old["kind"]
    g = old["geometry"]
    f = old["fields"]
    target = new["geometry"]
    nf = new["fields"]
    p, q = g["PT0"], g["PT2"]
    if k == "tee":
        center = [(x + y) / 2 for x, y in zip(p, q)]
        branch = g["PT3"]
        main = f["R5"]
        side = f["R9"]
        w = nf["R5"]
        b = nf["R9"]
        require(main == f["R7"] and w == nf["R7"], "三通非等宽直通：" + tag)
        require(abs(dot(direction(center, branch), direction(p, q))) < 0.001, "三通支口非正交：" + tag)
        require(
            abs(math.dist(center, p) - side) <= TOL
            and abs(math.dist(center, branch) - max(side, main / 2 + 100)) <= TOL,
            "三通超出本机已测几何族：" + tag,
        )
        if b > w:
            blocking.append(tag + " 支口大于直通宽度，需更换管件族")
        for name in ("PT0", "PT2", "PT3"):
            length = b if name != "PT3" else max(b, w / 2 + 100)
            target[name] = add(center, direction(center, g[name]), length)
    if k == "elbow":
        center = g["PT1"]
        require(
            nf["R5"] == nf["R7"] and abs(dot(direction(center, p), direction(center, q))) < 0.001,
            "非等宽直角弯头",
        )
        for name in ("PT0", "PT2"):
            require(abs(math.dist(center, g[name]) - (f["R5"] + 50.2)) <= TOL, "弯头非已测族：" + tag)
            target[name] = add(center, direction(center, g[name]), nf["R5"] + 50.2)
    if k == "reducer":
        # Preserve a custom transition length; only resize the length of the observed automatic family.
        def length(x):
            return max(200.0, abs(x["R5"] - x["R7"]) * math.sqrt(3) / 2)

        current = math.dist(p, q)
        if nf["R5"] == nf["R7"] and nf["R6"] == nf["R8"]:
            blocking.append(tag + " 两端同径，应另做删变径与接续")
        if abs(current - length(f)) > TOL:
            blocking.append(tag + " 原变径为非标准实测长度，不擅自改端点")
        elif abs(length(nf) - length(f)) > 0.001:
            target["PT2"] = add(p, direction(p, q), length(nf))


def set_duct_end(frame, h, slot, xyz):
    need = frame[h]
    require(need["kind"] == "duct", "非直管末端")
    need["geometry"][coord(need, slot)] = list(xyz)


def project(net, frame, blocking):
    old = net["rows"]
    for h, r in old.items():
        if r["kind"] not in PARTS:
            continue
        replacement = frame[h]
        for i in r["ports"]:
            duct = across(old, h, i)
            w = frame[duct]["fields"]["R2"]
            replacement["fields"][{"1": "R5", "2": "R7", "3": "R9"}[i]] = w
        if replacement["fields"] == r["fields"]:
            continue
        fitting_geometry(h, r, replacement, blocking)
        for slot, neighbor in r["ports"].items():
            oldpt = r["geometry"][coord(r, slot)]
            pt = replacement["geometry"][coord(r, slot)]
            peer = old[neighbor]
            other = slot_for(peer, h)
            if peer["kind"] == "duct":
                set_duct_end(frame, neighbor, other, pt)
                continue
            require(peer["kind"] == "flange", "无已核验法兰")
            fl = frame[neighbor]
            fl["fields"]["R2"] = section(replacement, slot)[0]
            if pt != oldpt:
                shift = vec(oldpt, pt)
                for key in ("PT0", "PT2"):
                    fl["geometry"][key] = add(peer["geometry"][key], shift)
                back = "2" if other == "1" else "1"
                end = fl["ports"][back]
                set_duct_end(frame, end, slot_for(frame[end], neighbor), fl["geometry"][coord(fl, back)])
    for h in net["ducts"]:
        before = old[h]["geometry"]
        g = frame[h]["geometry"]
        if g == before:
            continue
        original = direction(before["START"], before["END"])
        axis = vec(g["START"], g["END"])
        require(dot(axis, original) > TOL, "直管越过固定端或变成零长度：" + h)
        for key in ("START", "END"):
            diff = vec(before[key], g[key])
            require(
                math.dist(diff, [t * dot(diff, original) for t in original]) < TOL, "出现横向断口：" + h
            )
        if math.dist(g["START"], g["END"]) < 100:
            blocking.append(h + " 改后直段小于试件预警长度 100 mm")


def label_map(m, frame):
    """Explicit bindings only. Never locate by substring or execute free text."""
    lineage = m["lineage"]
    rows = m["rows"]
    result = {}

    def label(h, v, refs):
        r = rows[h]
        require(r["kind"] == "text" and r["layer"] == "H01-REF-TEXT", "非登记的普通标签")
        if r["text"] != v:
            result[h] = dict(before=r["text"], after=v, depends=refs)

    if lineage in ("s1-a", "s1-b"):
        f = frame["B8"]["fields"]
        w = f["R2"]
        q = f["R27"]
        label("45", f"S1    {w:g}×200    L=4000", ["B8"])
        label("4D", f"FCU-01   {q:g} m³/h", ["B8"])
        label(
            "4F",
            f"S1    (4000,7000)  →  (8000,7000)       中心标高 3.000 m       接口风量 {q:g} m³/h",
            ["B8"],
        )
    elif lineage in ("air-a", "air-b", "hydro"):

        def width(h):
            return frame[h]["fields"]["R2"]

        def flow(h):
            return frame[h]["fields"]["R27"]

        for h, tag, k in [("45", "S1", "1D8"), ("46", "S2", "1DC"), ("47", "S3", "1E0")]:
            label(h, f"{tag}   {width(k):g}×200   /   {flow(k):g}", [k])
        for h, name, k in [("48", "A", "142"), ("49", "B", "143"), ("4A", "C", "1F1")]:
            label(h, f"办公室 {name}    {flow(k):g}", [k])
        for h, name, k in [("4B", "B1", "1E5"), ("4C", "B2", "1EB")]:
            label(h, f"{name}  {width(k):g}×200", [k])
        label("4D", "FCU-01   /   " + frame["137"]["fields"]["S5"], ["137"])
        if lineage == "hydro":
            title = "风机盘管    /    送风与冷冻水接管校样    /    "
        else:
            title = (
                "送风系统    /    三办公室    /    试算 "
                + ("H14" if m["source"] == "h13-04" or frame != m["frame"] else lineage[-1].upper())
                + "     ·     "
            )
        label("4E", f"{title}{flow('1C5'):g} m3/h", ["1C5"])
    return result


def fields_delta(before, after):
    require(before.keys() == after.keys(), "原生句柄集合变化")
    events = []
    for h in sorted(before):
        a = before[h]
        b = after[h]
        require(a.keys() == b.keys(), "对象字段改变")
        for key in sorted(a):
            if key not in ("geometry", "fields"):
                require(a[key] == b[key], "端口、类或其他保护字段改变：" + h)
                continue
            require(a[key].keys() == b[key].keys(), "字段缺失：" + h)
            for sub in sorted(a[key]):
                x, y = a[key][sub], b[key][sub]
                if x != y:
                    events.append(
                        dict(handle=h, kind=a["kind"], field=key + "." + sub, before=x, after=y)
                    )
    return events


def draft(m, zone, main_ms=5.0, branch_ms=3.0, widths=WIDTHS, changes=None, shrink=False):
    flows = check_inputs(main_ms, branch_ms, widths, {} if changes is None else changes)
    require(type(zone) is str and zone.strip() and len(zone) <= 40, "需要明确分区")
    main_ms, branch_ms = float(main_ms), float(branch_ms)
    net = network(m, zone)
    frame = deepcopy(m["frame"])
    sizes, blocked = size(net, frame, main_ms, branch_ms, widths, flows, shrink)
    project(net, frame, blocked)
    after = network(m, zone, frame)
    for s in sizes:
        h = s["handle"]
        g = frame[h]["geometry"]
        s["length_after_mm"] = round(math.dist(g["START"], g["END"]), 4)
    events = fields_delta(m["frame"], frame)
    labels = label_map(m, frame)
    # H13 did not read R28. Report it separately as a geometric requirement,
    # and only try a setter after measuring the actual length property in the test host.
    derived = []
    for h, row in net["rows"].items():
        if row["kind"] != "reducer":
            continue

        def span(g):
            return round(math.dist(g["PT0"], g["PT2"]), 6)

        old = span(row["geometry"])
        new = span(frame[h]["geometry"])
        if old != new:
            derived.append(
                dict(
                    handle=h,
                    field="fields.R28",
                    before_mm=old,
                    after_mm=new,
                    basis="PT0-PT2; 须与现场实值核对",
                )
            )
    if m["lineage"] not in ("air-a", "air-b", "hydro") and events:
        blocked.append("缺此版本的图面标注绑定，不自动改字")
    targets = sorted({e["handle"] for e in events})
    review = sorted({k for h in targets for k in frame[h]["ports"].values()} - set(targets))
    if not events and not labels:
        blocked.append("未发生变化")
    payload = dict(
        version=VERSION,
        source=m["source"],
        source_sha256=m["sha256"],
        evidence=m["proof"],
        zone=zone,
        inputs=dict(
            main_ms=float(main_ms),
            branch_ms=float(branch_ms),
            widths_mm=list(widths),
            flow_changes=flows,
            shrink=shrink,
        ),
        before=net["report"],
        after=after["report"],
        sizing=sizes,
        edits=events,
        derived_lengths=derived,
        labels=labels,
        native_handles=targets,
        review_handles=review,
        protected_top_count=len(m["rows"]) - len(targets) - len(labels),
        projected_frame_sha256=fingerprint(frame),
        blocking=sorted(set(blocked)),
        projection_only=True,
        engineering_clearance=False,
        scope="同高、同轴、保留已测拓扑；只按登记对象改普通文字。几何族由本机样件拟合，不替代天正重开或系统选择。",
    )
    return dict(**payload, plan_sha256=fingerprint(payload)), frame
