"""A proposed size-annotation schedule. Does not insert drawing objects or reserve clearances."""

from collections import Counter
import math
from eng import require
from t30_local import model
from t30_disk import evidence
from t30_engine import air, resize, versions, bridge
from . import VERSION, links


def crosscheck(m, derived, tree, zone):
    require(m["sha256"] == derived["sha256"], "登记与磁盘指纹不同")
    net = air.network(m, zone)
    require(
        net["report"]["root"] == tree["root"]
        and set(net["report"]["terminals"]) == set(tree["terminals"])
        and net["report"]["members"] == tree["members"],
        "登记范围不同",
    )
    for h, t in tree["terminals"].items():
        require(
            t["ducts"] == m["paths"][h][1] and t["flow_m3h"] == m["frame"][h]["fields"]["R27"],
            "登记末端或路径不符 " + h,
        )
    for h in sorted(net["ducts"]):
        a = m["frame"][h]
        b = derived["frame"][h]
        require(
            all(a[k] == b[k] for k in ("layer", "dxf_class", "ports", "kind"))
            and all(a["fields"][k] == b["fields"][k] for k in ("R2", "R3", "R27"))
            and all(math.dist(a["geometry"][k], b["geometry"][k]) <= air.TOL for k in ("START", "END")),
            "登记与文件的直管证据不符 " + h,
        )


def xy_box(a, b, margin):
    return [
        min(a[0], b[0]) - margin,
        min(a[1], b[1]) - margin,
        max(a[0], b[0]) + margin,
        max(a[1], b[1]) + margin,
    ]


def overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and b[1] <= a[3] and a[1] <= b[3]


def obstacles(frame, plain):
    out = []
    ignored = 0
    for h, r in sorted(frame.items()):
        g = r["geometry"]
        f = r["fields"]
        if r["kind"] == "duct":
            out.append((h, "duct", xy_box(g["START"], g["END"], f["R2"] / 2)))
    for h, r in plain.items():
        if r["kind"] not in ("text", "mtext"):
            continue
        p = r.get("point")
        d = r.get("display")
        txt = r.get("text", "")
        if (
            not p
            or not d
            or r["kind"] != "text"
            or d[0] not in ("Left", "Center", "Right")
            or d[1] not in ("Baseline", "Middle", "Top", "Bottom")
            or not math.isfinite(d[4])
            or abs(d[4]) > 100
            or not txt
            or not 0 < d[3] <= 1e5
            or not 0 < d[5] <= 20
            or not all(math.isfinite(v) for v in p)
        ):
            ignored += 1
            continue
        ht = d[3]
        w = len(txt) * ht * max(1, d[5])
        x, y = p[:2]
        tx = -w * {"Left": 0, "Center": 0.5, "Right": 1}[d[0]]
        co, si = math.cos(d[4]), math.sin(d[4])
        corners = [
            (x + u * co - v * si, y + u * si + v * co)
            for u in (tx - 0.15 * ht, tx + w + 0.15 * ht)
            for v in (-1.2 * ht, 1.2 * ht)
        ]
        xs, ys = zip(*corners, strict=True)
        out.append((h, "text", [min(xs), min(ys), max(xs), max(ys)]))
    return out, ignored


def arrange(r, caption, ht, boxes):
    """Finite 2D review only. Try preferred side at several stations then the other side."""
    g = r["geometry"]
    a, b = g["START"], g["END"]
    delta = [b[i] - a[i] for i in range(2)]
    span = math.hypot(*delta)
    w = r["fields"]["R2"]
    need = ht * (len(caption) * 0.84 + 1)
    margin = ht * 0.8
    if span < need or abs(b[2] - a[2]) > 0.15 or min(abs(v) for v in delta) > 0.001:
        return dict(
            state="leader_or_detail",
            reason="span_or_orientation",
            length_xy_mm=round(span, 3),
            required_xy_mm=round(need, 3),
            center=None,
        )
    horizontal = abs(delta[0]) > abs(delta[1])
    half = [need / 2, margin] if horizontal else [margin, need / 2]
    off = w / 2 + margin + ht * 0.5
    reasons = set()
    tried = 0
    for frac in (0.5, 0.33, 0.67, 0.2, 0.8):
        if span * min(frac, 1 - frac) < need / 2:
            continue
        for side in [1, -1]:
            tried += 1
            pt = [a[i] + delta[i] * frac for i in range(2)]
            center = pt.copy()
            center[1 if horizontal else 0] += side * off
            box = [round(center[i] - half[i], 6) for i in range(2)] + [
                round(center[i] + half[i], 6) for i in range(2)
            ]
            blocked = [(h, k) for h, k, bx in boxes if overlap(box, bx)]
            if blocked:
                reasons.update(blocked)
                continue
            boxes.append((r["handle"], "proposed", box))
            return dict(
                state="candidate_only",
                center=[round(x, 6) for x in center],
                axis_xy=[round(x, 6) for x in pt],
                rotation_deg=0 if horizontal else 90,
                estimated_xy_box=box,
                tested=tried,
            )
    return dict(
        state="leader_or_detail",
        center=None,
        reason="plan_overlap",
        tested=tried,
        overlap_count=len(reasons),
        examples=[dict(handle=h, kind=k) for h, k in sorted(reasons)[:10]],
    )


def leader(row, caption, ht, boxes, failed):
    """A leader ends on the edge of a horizontal note; reject crossing text and other duct bands."""
    a, b = (row["geometry"][k] for k in ("START", "END"))
    if (
        abs(b[2] - a[2]) > 0.15
        or math.dist(a[:2], b[:2]) < 0.15
        or min(abs(b[i] - a[i]) for i in (0, 1)) > 0.001
    ):
        return failed
    normal = 1 if abs(b[0] - a[0]) > abs(b[1] - a[1]) else 0
    half = [ht * (len(caption) * 0.84 + 1) / 2, ht * 0.8]
    gap = 0.08 * ht
    w = row["fields"]["R2"]
    h = row["handle"]
    tried = 0

    def free(box, lead=False):
        return not any(
            overlap(box, bx) for k, kind, bx in boxes if not (lead and kind == "duct" and k == h)
        )

    for clear in (1.25, 2.75, 4.5, 6.5):
        for side in (1, -1):
            for station in (0.5, 0.3, 0.7):
                tip = [round(a[i] + station * (b[i] - a[i]), 6) for i in (0, 1)]
                bend = tip.copy()
                bend[normal] = round(tip[normal] + side * (w / 2 + ht * clear), 6)
                first = xy_box(tip, bend, gap)
                if not free(first, True):
                    continue
                for direction in (1, -1):
                    tried += 1
                    end = bend.copy()
                    end[1 - normal] = round(end[1 - normal] + direction * ht * 0.75, 6)
                    second = xy_box(bend, end, gap)
                    if not free(second):
                        continue
                    center = end.copy()
                    center[1 - normal] = round(center[1 - normal] + direction * half[1 - normal], 6)
                    box = [round(center[i] - half[i], 6) for i in range(2)] + [
                        round(center[i] + half[i], 6) for i in range(2)
                    ]
                    if not free(box):
                        continue
                    boxes.extend([(h, "proposed", box), (h, "leader", first), (h, "leader", second)])
                    return dict(
                        state="leader_candidate",
                        center=center,
                        axis_xy=tip,
                        rotation_deg=0,
                        estimated_xy_box=box,
                        leader_xy=[tip, bend, end],
                        leader_boxes=[first, second],
                        tested=tried,
                        direct_failure=failed["reason"],
                    )
    return {**failed, "leader_candidates_tested": tried}


def schedule(book, source, root=None, scale=150, options=None):
    require(type(scale) is int and 10 <= scale <= 500, "试排比例分母 10–500")
    key = model.handle(root) if root is not None else None
    require(key or options is None, "全图合排仅看现状，试算请指定送风根")
    s = book["data"]["summary"]
    sig = s["sha256"]
    m, trees, proof = evidence.projection_basis(book["data"])
    require(key is None or key in trees, "请用本版送风根句柄，不按文字猜选分区")
    roots = sorted(trees) if key is None else [key]
    total_count = sum(trees[k]["ducts"] for k in roots)
    require(total_count <= 120, "范围过大，限 120 直段，请缩小到一个风区")
    if source in bridge.SUPPORTED:
        top = versions.source(source, sig)
        zones = {k: top["rows"][k].get("zone") for k in roots}
        for k in roots:
            crosscheck(top, m, trees[k], zones[k])
        m = top
        rule = "registered_readback_plus_disk_tree"
    else:
        top = model.load(source, sig)
        zones = {k: k for k in roots}
        rule = "adjacent_sections_inferred_from_disk"
    zone = zones.get(key)
    require(
        top["sha256"] == sig
        and top["meta"]["total"] == s["top"]
        and top["meta"]["units"] == s["units"]
        and top["meta"]["native_count"] == s["tch"],
        "图层和专业读数不属于同一版本",
    )
    networks = {k: air.network(m, zones[k]) for k in roots}
    after = m["frame"]
    p = None
    if options is not None:
        p, after = resize.draft(m, zone, **bridge.settings(options))
    after_flow = sum(air.network(m, zones[k], after)["report"]["total_m3h"] for k in roots)
    boxes, ignored = obstacles(after, top["rows"])
    count = len(boxes)
    require(count * total_count <= 300000, "候选重叠检查预算超限")
    entries = []
    ht = 3 * scale
    for k, before in networks.items():
        for h in before["order"]:
            if h not in before["ducts"]:
                continue
            r = after[h]
            f = r["fields"]
            a = m["frame"][h]["fields"]
            w, depth = f["R2"], f["R3"]
            caption = f"{w:g}×{depth:g}"
            require(
                all(v == int(v) and 0 < v <= 10000 for v in (w, depth, a["R2"], a["R3"])),
                "非整毫米截面应核原标注格式",
            )
            refs = links.related(book, h)
            head = book["heads"][h]
            axis = r["geometry"]
            height = axis["START"][2]
            check_later = []
            if refs:
                check_later.append("unresolved_reactor")
            if head["flags"] & 5 or not head["on"] or not head["plottable"]:
                check_later.append("layer_review")
            placement = (
                dict(state="manual_review", center=None, reason=",".join(check_later))
                if check_later
                else arrange(r, caption, ht, boxes)
            )
            entries.append(
                dict(
                    duct=h,
                    root=k,
                    zone=zones[k],
                    layer=r["layer"],
                    before_section=[a["R2"], a["R3"]],
                    section_mm=[w, depth],
                    before_m3h=a["R27"],
                    flow_m3h=f["R27"],
                    velocity_ms=air.velocity(f["R27"], w, depth),
                    section_peers=proof[h]["peers"],
                    downstream=sorted(before["loads"][h]),
                    caption=caption,
                    axis_wcs_mm=axis,
                    center_z_mm=height if height == axis["END"][2] else None,
                    plain_binding=False,
                    placement=placement,
                )
            )
    require(len(entries) == len({e["duct"] for e in entries}) == total_count, "未核全直段")
    # Reserve direct placements first. Do not sacrifice a clear direct label for a short stub.
    for e in entries:
        if e["placement"]["state"] == "leader_or_detail":
            e["placement"] = leader(after[e["duct"]], e["caption"], ht, boxes, e["placement"])
    output = dict(
        engine_version=VERSION,
        source=source,
        source_sha256=sig,
        root=key,
        zone=zone,
        section_basis=rule,
        units=s["units"],
        tch_dimensions=book["coverage"]["dimensions"],
        mode="resize_review" if p else "as_stored",
        scale_denominator=scale,
        text_height_mm=ht,
        obstacles_checked=count,
        ignored_text_count=ignored,
        roots=zones,
        original_total_m3h=sum(trees[k]["total_m3h"] for k in roots),
        total_m3h=after_flow,
        items=entries,
        summary=dict(Counter(e["placement"]["state"] for e in entries)),
        blocking=p["blocking"] if p else [],
        inputs=p["inputs"] if p else None,
        registered_resize_sha256=p["plan_sha256"] if p and source in bridge.SUPPORTED else None,
        ordinary_resize_hints=p["labels"] if p else {},
        can_write=False,
        can_stage=False,
        created_dimensions=0,
        scope="按实际风管号列净断面。试排新字高为纸上 3 mm；平面矩形只筛直段、支持的普通文字、本次各区新字框与引线带。未核墙梁、符号、管件、水管、字体、另次试排、视口及打印。原普通文字不覆盖。非天正标注生成、施工或许可。",
    )
    return output | dict(review_sha256=model.fingerprint(output))
