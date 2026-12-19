"""Scoped ordinary text impact, separate from both native objects and authorization."""

from collections import defaultdict, Counter
from decimal import Decimal
from eng import require
from t30_local.model import fingerprint
from t30_intent import planner, scene
from t30_disk import evidence
from t30_engine import air, versions
from . import VERSION, store

H10 = "gz-5f-h10"
H10_SHA = "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397"


def fmt(v, group=False):
    n = Decimal(str(v))
    require(n.is_finite() and n > 0 and n == n.quantize(Decimal("0.0001")), "风量精度越界")
    s = format(n, ",.4f" if group else ".4f")
    return s.rstrip("0").rstrip(".")


def h10(m, idx, edits):
    """One immutable layout. Resolve fields by row, column, layer and text role, not by displayed value."""
    require(m["sha256"] == idx["summary"]["sha256"] == H10_SHA, "只接受登记 H10，不能用另存版或其他楼层")
    texts = [v for v in m["rows"].values() if v["kind"] == "text" and v["layer"].startswith("H10-")]
    entries = {}
    terms = {h: r for h, r in m["frame"].items() if r["kind"] == "terminal"}
    require(set(terms) == set(m["paths"]) and len(terms) == 17, "登记末端不全")
    actual, trees, _ = evidence.projection_basis(idx)
    network_terms = {t for net in trees.values() for t in net["terminals"]}
    require(network_terms == set(terms) and len(trees) == 7, "送风树与登记不符")
    rooms = defaultdict(list)
    zones = defaultdict(list)
    q = {}
    points = {}
    for h, t in sorted(terms.items()):
        z = m["rows"][h]["zone"]
        room, path = m["paths"][h]
        require(
            type(room) is int
            and actual["paths"][h][1] == path
            and t["fields"]["R27"] == actual["frame"][h]["fields"]["R27"],
            "风口路径或读值冲突 " + h,
        )
        rooms[room].append(h)
        zones[z].append(h)
        q[h] = Decimal(str(t["fields"]["R27"]))
        points[h] = actual["frame"][h]["geometry"]["PT0"]
    require(len(rooms) == 16 and len(rooms[10]) == 2 and len(zones) == 7, "房间或分区不全")
    for z, hs in sorted(zones.items()):
        reg = air.network(m, z)["report"]
        report = trees.get(reg["root"])
        require(report and set(report["terminals"]) == set(hs), "跨区或遗漏末端")
    changed = {}
    for v in edits:
        h = v["handle"]
        require(
            v["field"] == "fields.R27"
            and h in actual["frame"]
            and actual["frame"][h]["kind"] in ("terminal", "duct")
            and h not in changed
            and actual["frame"][h]["fields"]["R27"] == v["before"]
            and v["before"] != v["after"],
            "只支持同版末端风量及其直管联改",
        )
        changed[h] = Decimal(str(v["after"]))
        fmt(changed[h])
    new = {h: changed.get(h, f) for h, f in q.items()}
    all_ducts = {h for h, r in actual["frame"].items() if r["kind"] == "duct"}
    require(len(all_ducts) == 52, "直段数变化")
    for h in sorted(all_ducts):
        total = sum(new[k] for k, (_, p) in m["paths"].items() if h in p)
        require(
            total == changed.get(h, Decimal(str(actual["frame"][h]["fields"]["R27"]))),
            "上游风量漏改或额外变化 " + h,
        )

    def one(layer, test):
        result = [v for v in texts if v["layer"] == "H10-" + layer and test(v)]
        require(len(result) == 1, "普通标签缺失或位置不唯一：" + layer)
        return result[0]

    def at(layer, x, y):
        return one(layer, lambda v: v["point"] == [x, y, 0.0])

    def record(item, role, ids, make):
        h = item["handle"]
        require(
            h not in entries and item["dxf_class"] == "TextEntity" and item["display"][4] == 0,
            "普通标签身份或方向冲突",
        )
        baseline, goal = make(q), make(new)
        require(item["text"] == baseline, "现有图面与原工况不一致 " + h)
        entries[h] = dict(
            handle=h,
            role=role,
            layer=item["layer"],
            wcs_mm=item["point"],
            depends=sorted(ids),
            before=baseline,
            suggested=goal,
            changed=baseline != goal,
            part_of_intent=False,
        )

    def sum_text(ids):
        return lambda flow: fmt(sum(flow[t] for t in ids))

    for n, ids in sorted(rooms.items()):
        mark = one("房号", lambda r: r["text"] == f"{n:02d}" + ("*" if n == 2 else ""))
        x, y, _ = mark["point"]
        record(at("室内风量", x, y - 540), "room", ids, sum_text(ids))
    for z, ids in sorted(zones.items()):
        label = one("机组", lambda v: v["text"] == z and v["point"][0] == 6051700)
        y = label["point"][1]
        record(at("风量", 6076100, y), "schedule", ids, sum_text(ids))
        unit = one("机组", lambda v: v["text"].startswith("FCU-" + z + " ") and v["point"][1] == -122150)
        record(unit, "zone", ids, lambda flow: "FCU-" + z + "     " + sum_text(ids)(flow))
        rr = sorted({m["paths"][t][0] for t in ids})
        require(set(ids) == {t for n in rr for t in rooms[n]}, "同室多区不自动合并")
        record(
            at("风量", unit["point"][0], -123630),
            "breakdown",
            ids,
            lambda flow: "     ".join(f"{n:02d}: " + sum_text(rooms[n])(flow) for n in rr),
        )
    record(
        at("表格", 6129300, -70370),
        "floor_total",
        sorted(terms),
        lambda flow: "7 台盘管服务 16 个供冷单元，循环送风合计 "
        + fmt(sum(flow.values()), True)
        + " m3/h。",
    )

    def meeting(flow):
        a, b = sorted(rooms[10], key=lambda t: points[t][0])
        require(points[a][0] < points[b][0], "风口横向顺序未核成")
        if flow[a] == flow[b]:
            return "10 会议室两点各 " + fmt(flow[a]) + " m3/h。"
        return "10 会议室按图面 X 递增：" + fmt(flow[a]) + " / " + fmt(flow[b]) + " m3/h。"

    record(at("表格", 6077400, -130510), "double_outlet_note", rooms[10], meeting)
    require(len(entries) == 39, "风量文字数量不符")
    delta = [v for h, v in sorted(entries.items()) if v["changed"]]
    sizes = sorted(t["handle"] for t in texts if t["layer"] == "H10-风管管径")
    require(len(sizes) == 21, "尺寸文字数量变化")
    return dict(
        basis="same_h10_layout_and_disk_tree",
        source_flow_m3h=float(sum(q.values())),
        proposed_flow_m3h=float(sum(new.values())),
        verified_by_role=dict(Counter(v["role"] for v in entries.values())),
        checked_count=len(entries),
        checked_sha256=fingerprint(entries),
        changes=delta,
        unbound_plain_size_handles=sizes,
        notes=[
            "仅评估原送风量文字。尺寸文字按原样保留，不能按邻近距离绑定。新风、水量与负荷不在本次变更中。",
            "改量不等于处理了设备、改径或排版；文字宽度、视口和纸面须另核。",
        ],
    )


def impact(ticket, plan_sha256, master=None):
    s, p = planner.rebuild(ticket, plan_sha256, master)
    book = store.load(s.source, s.sha)
    op = p["action"]["op"]
    changes = p["changes"]
    labels = []
    details = {}
    scope = "未建立普通文字映射，0 条已核文字不代表无影响。"
    known = False
    require(
        op in ("set_flow", "room_total", "room_each", "resize_network", "resize_duct", "rename_fcu"),
        "此入口只查风量、管网改径、单直管尺寸或盘管代号计划",
    )
    if s.source == H10:
        require(
            op in ("set_flow", "room_total", "room_each") and p["details"].get("new_per_outlet"),
            "H10 暂限末端联改，不套用试件绑定",
        )
        details = h10(versions.source(s.source, s.sha), s.disk, changes)
        labels = details.pop("changes")
        known = True
        scope = "已核本版 39 条送风量相关普通文字；建议项未纳入 R27 意图。"
    elif s.source in ("air-a", "air-b", "hydro", "s1-a", "s1-b") or s.source in versions.ALIAS:
        net = p["family"] == "network"
        bound = (p["details"].get("labels") if net else p["details"].get("label_review")) or {}
        known = True
        scope = "仅登记普通文字规则。只有精确联动意图中原有的文字事件才计入计划；其余仅供复核。"
        for h, x in sorted(bound.items()):
            r = s.top["rows"][h]
            require(r["kind"] == "text" and r["text"] == x["before"], "登记普通文字原值不一致")
            # Legacy label_map also changes the title prefix for network revisions.
            # A flow-only intent must not silently propose the H14 revision marker.
            text = x["after"]
            if not net and h == "4E" and "·" in x["before"] and "·" in text:
                text = x["before"].rsplit("·", 1)[0] + "·" + text.rsplit("·", 1)[1]
                if text == x["before"]:
                    continue
            labels.append(
                dict(
                    handle=h,
                    role="registered_text",
                    layer=r["layer"],
                    wcs_mm=r["point"],
                    before=x["before"],
                    suggested=text,
                    depends=x["depends"],
                    part_of_intent=net,
                )
            )
        require(
            {v["handle"]: v["after"] for v in changes if v["field"] == "text"}
            == {u["handle"]: u["suggested"] for u in labels if u["part_of_intent"]},
            "文字事件不符",
        )

    native = [v["handle"] for v in changes if v["field"] != "text"]
    intersect = sorted(
        {
            j
            for h in native
            for j in book["heads"].get(h, {}).get("incoming", [])
            if book["heads"].get(j, {}).get("dxf_class") == store.TAG
        }
    )
    report = dict(
        engine_version=VERSION,
        source=s.source,
        source_sha256=s.sha,
        action=op,
        plan_sha256=plan_sha256,
        backend_plan_sha256=p["backend_plan_sha256"],
        original_event_count=len(changes),
        normal_rules_available=known,
        ordinary_count=len(labels),
        included_in_original=sum(t["part_of_intent"] for t in labels),
        ordinary=labels,
        details=details,
        professional_count=book["coverage"]["dimensions"],
        incoming_dimension_references=intersect,
        scope=scope,
        executed=False,
        can_write=False,
        automatic_update_verified=False,
    )
    scene.current(s)
    store.current(s.source, s.sha)
    return report | dict(review_sha256=fingerprint(report))
