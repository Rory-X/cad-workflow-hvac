"""Turn a previously resolved ticket into a reproducible, field-level projection only."""

from copy import deepcopy
from decimal import Decimal
from eng import require
from t30_local import model, plan as local
from t30_disk import query
from t30_engine import air, versions, resize, bridge as assembly, jobs as branch
from t30_routing import solver, geometry
from . import VERSION, scene


def event(h, field, before, after):
    return dict(handle=h, field=field, before=before, after=after)


def order(events):
    result = sorted(
        [event(x["handle"], x["field"], x["before"], x["after"]) for x in events],
        key=lambda v: (v["handle"], v["field"]),
    )
    require(
        len({(x["handle"], x["field"]) for x in result}) == len(result)
        and all(x["before"] != x["after"] for x in result),
        "重复或空变化",
    )
    return result


def distribute(s, ids, change):
    vals = [Decimal(str(s.objects[h]["fields"]["flow_m3h"])) for h in ids]
    require(
        all(v > 0 and v < 100001 and v == v.quantize(Decimal("0.0001")) for v in vals),
        "原风量缺失或精度不符",
    )
    total = Decimal(str(change["flow_m3h"]))
    op = change["op"]
    if op == "set_flow":
        require(len(ids) == 1, "单口操作只允许唯一风口")
    if op != "room_total":
        return {h: float(total) for h in ids}
    # Largest remainders, deterministic WCS tie break. Never pick the first matching handle.
    points = [tuple(s.objects[h]["points"][0]) for h in ids]
    require(len(set(points)) == len(points), "同点风口不能分配余数")
    units = int(total * 10000)
    weights = [int(v * 10000) for v in vals]
    parts = [divmod(units * n, sum(weights)) for n in weights]
    remaining = units - sum(n for n, _ in parts)
    ranks = sorted(range(len(ids)), key=lambda i: (-parts[i][1], points[i]))
    out = [n for n, _ in parts]
    for i in ranks[:remaining]:
        out[i] += 1
    require(min(out) > 0 and sum(out) == units, "分配后有零风量或超出分辨率")
    return {h: n / 10000 for h, n in zip(ids, out, strict=True)}


def airflow(s, ids, change):
    goal = distribute(s, ids, change)
    m, trees = scene.tree(s)
    roots = [k for k, r in trees.items() if set(ids) <= set(r["terminals"])]
    require(len(roots) == 1, "跨风区或无法重建末端路径")
    root = roots[0]
    net = air.network(m, root)
    before = trees[root]
    frame = deepcopy(m["frame"])
    paths = {}
    flows = {t: p["flow_m3h"] for t, p in before["terminals"].items()}
    flows.update(goal)
    for h, q in goal.items():
        actual = before["terminals"][h]["ducts"]
        paths[h] = actual
        if s.top and h in s.top["paths"]:
            require(actual == s.top["paths"][h][1], "登记路径与文件推演不一致 " + h)
        frame[h]["fields"]["R27"] = q
    for h in sorted(net["ducts"]):
        q = sum(Decimal(str(flows[t])) for t in net["loads"][h])
        require(0 < q <= 100000, "干管总量超范围 " + h)
        frame[h]["fields"]["R27"] = float(q)
    after = air.network(m, root, frame)["report"]
    edits = order(resize.fields_delta(m["frame"], frame))
    require(edits, "没有实际改量")
    require(all(e["field"] == "fields.R27" for e in edits), "仅允许 R27 联动")
    return edits, dict(
        root=root,
        old_m3h=before["total_m3h"],
        new_m3h=after["total_m3h"],
        new_per_outlet=goal,
        duct_paths=paths,
        unmodified_outlets=sorted(set(flows) - set(goal)),
        balanced_tees=len(after["tees"]),
        recomputed_from_disk=True,
        water_changed=False,
        duct_size_changed=False,
    )


def label_review(s, changes):
    if s.source not in model.ALIASES and s.source not in versions.ALIAS:
        return None
    if not changes or any(c["field"] not in ("fields.R2", "fields.R27", "fields.S5") for c in changes):
        return None
    if s.source not in ("s1-a", "s1-b", "air-a", "air-b", "hydro") and s.source not in versions.ALIAS:
        return None
    m = versions.source(s.source, s.sha)
    frame = deepcopy(m["frame"])
    for e in changes:
        f = frame[e["handle"]]["fields"]
        k = e["field"].split(".")[1]
        require(f[k] == e["before"], "图面建议缺回读原值")
        f[k] = e["after"]
    hints = resize.label_map(m, frame)
    return {k: v for k, v in hints.items() if set(v["depends"]) & {e["handle"] for e in changes}}


def local_reference(s, ids, a, events):
    if (
        len(ids) != 1
        or s.master is not None
        or s.source not in model.ALIASES
        or a["op"] not in ("set_flow", "rename_fcu", "resize_duct", "set_dn", "set_text", "move_xy")
    ):
        return None
    p = local.preview(s.source, s.sha, ids[0], a)
    require(order(p["changes"]) == order(events), "局部适配器与独立改动清单不一致")
    return dict(
        preview_tool="t30_preview_edit",
        preview_args=dict(source=s.source, expected_sha256=s.sha, handle=ids[0], change=a),
        backend=p["backend"],
        backend_plan_sha256=p["plan_sha256"],
        blocking=p["blocking"],
        notes=p["notes"],
        permission=False,
    )


def matches_archived_trial(s, zone, layout):
    """Does the projection equal the archived proposal? Not a stage, execution or approval flag."""
    presentation = {
        "can_stage",
        "execution_requires_explicit_approval",
        "execution_retired",
        "plan_sha256",
    }
    payload = {k: v for k, v in layout.items() if k not in presentation}
    require(
        layout.get("projection_only") is True
        and layout.get("engineering_clearance") is False
        and layout.get("source") == s.source
        and layout.get("source_sha256") == s.sha
        and layout.get("zone") == zone
        and model.fingerprint(payload) == layout.get("plan_sha256"),
        "风网预演来源、分区或内容摘要不符",
    )
    return (
        s.source == "h13-04"
        and s.sha == branch.SEED
        and zone == "air"
        and layout["plan_sha256"] == branch.PLAN
    )


def project(s, ticket, spec, limits=None):
    ids = ticket["targets"]
    a = spec["change"]
    op = a["op"]
    h = ids[0]
    r = s.objects[h]
    kind = r["kind"]
    summary = s.disk["summary"]
    prior = s.top["rows"] if s.top else {}
    require(limits is None or (op == "move_xy" and kind == "fcu"), "仅盘管三端重布允许额外约束")
    packet = dict(
        version=VERSION,
        source=s.source,
        source_sha256=s.sha,
        ticket_sha256=ticket["ticket_sha256"],
        targets=ids,
        action=a,
        limits=limits,
        master_sha256=ticket["master_sha256"],
        can_write=False,
        executed=False,
        engineering_approved=False,
        scope="移交单只复算意图与可读字段，不是执行许可或真实回执。不得以计划、选项、文件内容或旧审批自动触发 CAD。",
    )
    if op == "read":
        view = query.neighborhood(s.disk, h, 1, 12) if h in s.disk["rows"] else None
        packet.update(status="read_only", object=deepcopy(r), neighbourhood=view, plan_sha256=None)
        return packet
    require(
        not summary["unmapped_selected"]
        and not summary["other_classes"]
        and summary["units"] == "Millimeters"
        and not s.source.startswith("sample:"),
        "覆盖不完整、单位未证实或样图仅供读取",
    )
    require(len(ids) == 1 or op in scene.GROUP, "不支持未经明确指定的批量请求")
    changes = []
    blocked = []
    review = []
    adapter = None
    backend = None
    family = "fields"
    detail = {}
    protected = None
    if kind == "terminal" and op in ("set_flow", *scene.GROUP):
        changes, detail = airflow(s, ids, a)
        review.append("本次只改风量，不自动改径；需另行校核风速、设备、静压与标注。")
    elif kind == "fcu" and op == "move_xy":
        require(s.floor and h in s.floor["units"], "三端重布需要与本版绑定的楼层台账和完整风水网络")
        z = s.floor["units"][h]
        gm = geometry.model(s.floor, s.disk, z)
        route, _, _ = solver.solve(gm, a["dx_mm"], a["dy_mm"], limits)
        family = "route"
        detail = route
        blocked.extend(route.get("blocking", []))
        backend = route["plan_sha256"]
        adapter = dict(preview_tool="t30_route_plan", zone=z, permission=False)
        protected = route.get("ledger", {}).get("preserved")
        review.append("三端重布仅几何投影。需核实供回方向、机身检修、净空、局阻和标注。")
    elif kind == "fcu" and op == "resize_network":
        family = "network"
        require(
            s.source in assembly.SUPPORTED and len(r["zones"]) == 1,
            "改径及文字须使用完整登记网络和明确的普通标注绑定",
        )
        zone = r["zones"][0]
        layout = assembly.t30_network_resize(s.source, s.sha, zone, a.get("options"))
        require(layout["before"]["root"] == h, "设备与分区入口冲突")
        backend = layout["plan_sha256"]
        adapter = dict(
            preview_tool="t30_network_resize",
            zone=zone,
            exact_trial_plan=matches_archived_trial(s, zone, layout),
            permission=False,
        )
        changes = order(
            layout["edits"]
            + [event(k, "text", v["before"], v["after"]) for k, v in layout["labels"].items()]
            + [
                event(t["handle"], t["field"], t["before_mm"], t["after_mm"])
                for t in layout["derived_lengths"]
            ]
        )
        blocked.extend(layout["blocking"])
        detail = {
            k: layout[k] for k in ("derived_lengths", "labels", "sizing", "inputs", "projection_only")
        }
        review.append("变径长度是端面推算，需现场实值。普通标签并非原生专业标注。")
    elif op == "set_flow" and kind == "duct":
        require(
            not r["ports"] and summary["tch"] == 1 and "flow_m3h" in r["fields"],
            "已接网或未核验风管必须从末端追溯",
        )
        changes = [event(h, "fields.R27", r["fields"]["flow_m3h"], a["flow_m3h"])]
    elif op == "rename_fcu":
        require(
            r["fields"].get("tag")
            and not any(
                k != h
                and x["kind"] == "fcu"
                and x["fields"].get("tag", "").casefold() == a["tag"].casefold()
                for k, x in s.objects.items()
            ),
            "设备代号缺失或重复",
        )
        changes = [event(h, "fields.S5", r["fields"]["tag"], a["tag"])]
        review.append("只更改代号，不更换机型或改动设备接口。")
    elif op == "resize_duct":
        prop = r["fields"]
        require(
            prop.get("section_basis") == "same_version_readback",
            "截面只有邻件推断或没有重开证据，不能生成实值变更清单",
        )
        for k, field in [("width_mm", "fields.R2"), ("height_mm", "fields.R3")]:
            if prop[k] != a[k]:
                changes.append(event(h, field, prop[k], a[k]))
        if r["ports"] or summary["tch"] != 1:
            blocked.append("禁止孤立修改连接中的风管，请按全区联动复核")
        if a["height_mm"] != prop["height_mm"]:
            blocked.append("高度变化尚未实测")
    elif op == "set_dn":
        require("dn" in r["fields"], "不能把管径文字当作原生 DN")
        changes = [event(h, "fields.DNDIAMETER", r["fields"]["dn"], a["dn"])]
        blocked.append("未完成供回配对及水力、管件核验；不允许孤立写 DN")
    elif op in ("set_text", "move_xy"):
        require(s.source in model.ALIASES and h in prior, "无同版几何与局部适配器")
        q = local.preview(s.source, s.sha, h, a)
        changes = q["changes"]
        blocked.extend(q["blocking"])
        review.extend(q["notes"])
    else:
        raise ValueError("未注册该动作")
    if family == "fields":
        require(changes and all(t["before"] != t["after"] for t in changes), "操作未改变当前值")
        adapter = local_reference(s, ids, a, changes)
        if adapter:
            backend = adapter["backend_plan_sha256"]
            blocked.extend(adapter["blocking"])
        if adapter is None:
            review.append("未接入本版写入器；仅作投影与复核，不能将多个局部操作拼成写入。")
        hints = label_review(s, changes)
        if hints:
            review.append("普通说明文字可能已失配；此意图不包含改字。")
        detail = {**detail, "label_review": hints}
    changes = order(changes)
    targets = (
        sorted({e["handle"] for e in changes})
        if family != "route"
        else sorted(h for h in detail.get("ledger", {}).get("changes", {}) if not h.startswith("@"))
    )
    if protected is None:
        protected = summary["tch"] - sum(k in s.disk["rows"] for k in targets)
    require(len(changes) <= 500 and len(targets) <= 200, "超出可复核范围，请缩小目标")
    packet.update(
        family=family,
        status="blocked" if blocked else "projection",
        changes=changes,
        expected_top_existing=targets,
        protected_native_count=protected,
        adapter=adapter,
        backend_plan_sha256=backend,
        blocking=sorted(set(blocked)),
        review=sorted(set(review)),
        details=detail,
    )
    return {**packet, "plan_sha256": model.fingerprint(packet) if not blocked else None}


def plan(ticket, master=None, limits=None):
    s, spec = scene.reopen(ticket, master)
    out = project(s, ticket, spec, limits)
    scene.current(s)
    return out


def rebuild(ticket, digest, master=None, limits=None):
    model.valid_hash(digest)
    s, spec = scene.reopen(ticket, master)
    p = project(s, ticket, spec, limits)
    require(
        p["status"] == "projection" and p["plan_sha256"] == digest, "预演摘要与当前意图、版次或约束不符"
    )
    return s, p
