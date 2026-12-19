"""Explicit decisions for an isolated 32-family display or fan-coil flow discrepancy.
No operations on the source, no conversion to mm, no automatic delegation to a writer.
"""

import re
import unicodedata
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from eng import require
from hvac_stage.store import closed
from t30_local import model
from t30_labels import evaluate, store as labels, family
from t30_disk import codec, evidence, query as diskq
from . import query, store, geometry, VERSION

SCOPE = "标记 32 同版顶层；图名窗口只筛候选，不确认楼层或单位。R27 为同族存储值，S1 为目标显示，不是可写属性证明。无修图、无写入许可。"


def parse(request):
    if type(request) is dict:
        closed(request, ["kind"], ["system"])
        require(request["kind"] in ("flow", "dimension"), "只查风量或尺寸差异")
        svc = request.get("system")
        require(
            "system" not in request
            or request["kind"] == "dimension"
            and svc in ("送风", "新风", "排风", "回风", "加压送风"),
            "过滤系统无效",
        )
        return request.copy()
    require(
        type(request) is str
        and 0 < len(request) <= 50
        and all(unicodedata.category(v)[0] != "C" for v in request),
        "单句查询不含控制符",
    )
    text = request.strip().removesuffix("。")
    text = re.sub("^请?(查看|找出|查找|核对|查询)", "", text)
    if text in ("盘管风量差异", "盘管风量不一致", "风口合计与直管风量不一致", "盘管风量冲突"):
        return {"kind": "flow"}
    m = re.fullmatch(
        "(送风|新风|回风|排风|加压送风)?(?:管)?(?:专业)?(?:尺寸|断面)?标注(?:冲突|不一致|差异)", text
    )
    require(m, "仅查询标注或盘管风量冲突，图名及窗口另传；不接受改动指令")
    return {"kind": "dimension", **({"system": m.group(1)} if m.group(1) else {})}


def window(w, area):
    if area is None:
        return None
    d = closed(area, ["title", "relative_box"], ["title_handle"])
    name = d["title"]
    rect = d["relative_box"]
    require(
        store.name(name)
        and len(name) <= 90
        and type(rect) is list
        and len(rect) == 4
        and all(geometry.num(x, 1e8) for x in rect)
        and rect[0] < rect[2]
        and rect[1] < rect[3],
        "使用完整图名及相对矩形 [xmin,ymin,xmax,ymax]",
    )
    h = model.handle(d["title_handle"]) if "title_handle" in d else None
    ids = [
        k
        for k in w.groups[w.model]
        if w.objects.get(k, {}).get("kind") == "drawing_name"
        and w.objects[k]["fields"]["title"] == name
        and (h is None or k == h)
    ]
    require(len(ids) == 1, "顶层图名不存在或多义，先用 block_find 查 drawing_name 再按用户条件消歧")
    h = ids[0]
    x, y, _ = w.objects[h]["geometry"]["PT0"]
    return dict(
        handle=h,
        title=name,
        bounds=[x + rect[0], y + rect[1], x + rect[2], y + rect[3]],
        candidate_only=True,
    )


def frame(w, heads):
    require(w.version == "AC1032", "只支持 AC1032 中标记 32 的冲突核对")
    rows = {}
    bad = {}
    tch = 0
    for h in w.groups.get(w.model, ()):
        o, cl, layer, off = w.headers[h]
        if cl == "Line":
            continue
        tch += 1
        if cl not in codec.TYPES:
            continue
        if h in w.objects:
            require(w.objects[h]["layout_tag"] == 32, "不混合不同记录族")
            rows[h] = deepcopy(w.objects[h])
        else:
            bad[h] = dict(handle=h, dxf_class=cl, layer=layer, reason=w.rejected[h])
    require(rows, "没有标记 32 目标")
    evidence.connect(rows)
    data = dict(
        summary=dict(
            sha256=w.key,
            top=w.top,
            units=w.units,
            version=w.version,
            unmapped_selected=len(bad),
            other_classes={"unexamined": tch - len(rows) - len(bad)},
        ),
        rows=rows,
        unsupported=bad,
    )
    return labels.join(data, heads)


def book(w, source):
    labels.guard()
    path, key = store.check(source, w.key)
    payload = labels._read(path, key)
    out = join(w, key, payload)
    labels.current(source, w.key)
    return out


def join(w, key, payload):
    require(w.key == key, "文件更新")
    return frame(w, payload)


def protected(w, h):
    owner, cl, ly, hidden = w.headers[h]
    return owner != w.model or hidden or bool(w.layer_flags(ly))


def dimension(w, b, rec):
    r = b["data"]["rows"]
    h = rec["dimension"]
    j = rec["linked_duct"] or rec["one_way_candidate"]
    dev = r[j]
    t = r[h]
    blocked = []
    f = dev["fields"]
    service = f["S3"]
    ids = []
    if rec["reference"] != "reciprocal_pair" or not rec["same_unique_xyz"] or rec["axis_xy_count"] != 1:
        blocked.append("requires_unique_reciprocal_axis")
    if t["fields"]["S0"] != "DV_WIDTH0×DV_HEIGH0mm,DV_THICK02|||" or not re.fullmatch(
        r"[1-9]\d{0,4}×[1-9]\d{0,4}mm\|\|\|", t["fields"]["S1"]
    ):
        blocked.append("unknown_format")
    if t["layer"] != "DUCT-" + service + "标注" or dev["layer"] != "DUCT-" + service + "管":
        blocked.append("label_layer_review")
    value = rec["map_section"]
    if not all(0 < v <= 99999 and int(v) == v for v in value) or f.get("I0") != 0:
        blocked.append("unknown_shape")
    if set(dev["ports"]) != {"1", "2"} or len(dev["links"]) != 2:
        blocked.append("need_two_adjacent_flanges")
    for e in dev["links"]:
        k = e["handle"]
        v = r.get(k)
        ids.append(k)
        if (
            not v
            or v["kind"] != "flange"
            or e["basis"] != "reciprocal_xyz"
            or v["fields"].get("S3") != service
            or [v["fields"].get(x) for x in ("R2", "R3")] != value
        ):
            blocked.append("port_or_flange_review")
    if any(protected(w, x) for x in [h, j, *ids] if x in w.headers):
        blocked.append("protected_layer")
    return dict(
        target=h,
        duct=j,
        kind="dimension",
        system=service,
        point=rec["pt7"],
        label=rec["listed"],
        section=value,
        adjacent=sorted(ids),
        reference=rec["reference"],
        blocking=sorted(set(blocked)),
    )


def flow(w, b, t):
    rows = b["data"]["rows"]
    item = t["ducts"][0]
    j = item["duct"]
    taps = item["taps"]
    dev = rows[j]
    blocked = [e for e in t["blocking"] if e != "air_volume_review"]
    members = t["air_path_members"]
    items = [rows[k]["kind"] for k in members]
    if items != ["fcu", "flange", "flex", "flange", "duct"] or len(dev["ports"]) != 1:
        blocked.append("unknown_branch")
    elif not all(
        set(rows[k]["ports"].values()) == {members[i - 1], members[i + 1]}
        for i, k in enumerate(members[1:-1], 1)
    ):
        blocked.append("path_not_exclusive")
    else:
        if not all(
            [rows[k]["fields"].get(n) for n in ("R2", "R3")] == item["section"]
            for k in (members[1], members[3])
        ):
            blocked.append("flange_size")
        if not all(e["basis"] == "reciprocal_xyz" for e in dev["links"]):
            blocked.append("duct_port_not_confirmed")
    if dev["layer"] != "DUCT-送风管" or any(
        not rows[k]["layer"].startswith("DUCT-送风") for k in members[1:]
    ):
        blocked.append("service_layer_not_verified")
    if not 1 <= len(taps) <= 32 or len(taps) != len(dev["other_references"]):
        blocked.append("tap_coverage")
    quantities = [item["duct_R27"], item["sum_R27"]] + [p["R27"] for p in taps]
    if not all(geometry.num(n) and 0 < n <= 100000 and round(n, 4) == n for n in quantities):
        blocked.append("unsupported_quantity")
    if any(protected(w, x) for x in members + [p["handle"] for p in taps]):
        blocked.append("protected_layer")
    if len({tuple(rows[p["handle"]]["geometry"]["PT0"]) for p in taps}) != len(taps):
        blocked.append("coincident_outlets")
    for p in taps:
        outlet = rows[p["handle"]]
        xy = outlet["geometry"]["PT0"][:2]
        same = [
            k
            for k, v in rows.items()
            if v["kind"] == "duct"
            and v["fields"]["S3"] == "送风"
            and diskq.distance(v["geometry"], xy) <= 0.15
        ]
        if same != [j] or outlet["layer"] != "DUCT-送风风口" or outlet["ports"]:
            blocked.append("tap_not_unique_or_wrong_layer")
    return dict(
        kind="flow",
        target=j,
        duct=j,
        system=item["service"],
        point=t["point"],
        fcu=t["fcu"],
        tag=t["model"],
        members=members,
        taps=taps,
        sum_R27=item["sum_R27"],
        duct_R27=item["duct_R27"],
        delta=item["sum_minus_duct"],
        blocking=sorted(set(blocked)),
    )


def inspect(w, b, spec, area):
    bounds = window(w, area)
    data = b["data"]
    rows = data["rows"]
    findings = []
    skipped = Counter()
    total = 0
    if spec["kind"] == "dimension":
        for x in evaluate.sizes(b):
            total += 1
            if x["status"] == "not_compared":
                skipped["unverified"] += 1
            if x["status"] != "value_conflict":
                continue
            a = dimension(w, b, x)
            if "system" not in spec or a["system"] == spec["system"]:
                findings.append(a)
    else:
        units = [h for h, v in rows.items() if v["kind"] == "fcu"]
        require(len(units) * len(rows) <= 2500000, "风口核对超限")
        total = len(units)
        for h in units:
            t = evaluate.trace(b, h)
            if len(t["ducts"]) != 1 or t["ducts"][0]["sum_minus_duct"] is None:
                skipped["incomplete_or_not_single_duct"] += 1
                continue
            if t["ducts"][0]["sum_minus_duct"] != 0:
                findings.append(flow(w, b, t))
    if bounds:
        x, y, x2, y2 = bounds["bounds"]
        findings = [v for v in findings if x <= v["point"][0] <= x2 and y <= v["point"][1] <= y2]
    counts = Counter(v["target"] for v in findings)
    for z in findings:
        if counts[z["target"]] != 1:
            z["blocking"].append("multiple_sources")
        z["choice_sha256"] = model.fingerprint([w.key, bounds, spec, z])
    findings.sort(key=lambda v: (v["point"], v["target"]))
    return bounds, dict(inspected_before_window=total, skipped_before_window=dict(skipped)), findings


def locate(w, b, source, request, area=None, offset=0, limit=12):
    query.paging(offset, limit)
    spec = parse(request)
    area0, coverage, items = inspect(w, b, spec, area)
    q = dict(
        version=VERSION,
        source=source,
        source_sha256=w.key,
        select=spec,
        window=area,
        view_evidence=area0,
        matched=len(items),
        set_sha256=model.fingerprint(items),
    )
    ticket = q | dict(query_sha256=model.fingerprint(q)) if items else None
    return dict(
        **query.meta(w),
        ticket=ticket,
        scope=SCOPE,
        coverage=coverage,
        view=area0,
        selection="no_supported_match"
        if not items
        else "unique_issue"
        if len(items) == 1
        else "needs_choice",
        **query.page(items, offset, limit),
    )


def allocate(rows, taps, total):
    weights = [int(Decimal(str(t["R27"])) * 10000) for t in taps]
    q = int(Decimal(str(total)) * 10000)
    parts = [divmod(q * n, sum(weights)) for n in weights]
    res = [k for k, r in parts]
    left = q - sum(res)
    pts = [tuple(rows[t["handle"]]["geometry"]["PT0"]) for t in taps]
    require(len(set(pts)) == len(pts), "同点风口余数顺序不明")
    order = sorted(range(len(taps)), key=lambda i: (-parts[i][1], pts[i]))
    for i in order[:left]:
        res[i] += 1
    require(sum(res) == q and min(res) > 0, "分配有零值或合计不同")
    return {v["handle"]: n / 10000 for v, n in zip(taps, res)}


def edits(rows, t, policy):
    kind = t["kind"]
    h = t["target"]
    d = []
    if kind == "dimension":
        require(policy == "preserve_section", "尺寸仅提供以三处断面为准的显示目标，不改管道")
        text = "×".join(str(int(v)) for v in t["section"]) + "mm|||"
        d = [(h, "S1", text)]
    elif policy == "preserve_outlets":
        d = [(h, "R27", t["sum_R27"])]
    elif policy == "preserve_duct":
        d = [(k, "R27", v) for k, v in allocate(rows, t["taps"], t["duct_R27"]).items()]
    else:
        raise ValueError("风量请明确保留直管或风口数值")
    return [
        dict(handle=k, field=f, before=rows[k]["fields"][f], after=value, review_only=True)
        for k, f, value in d
        if rows[k]["fields"][f] != value
    ]


def select(w, b, ticket, choices, policy):
    require(
        type(choices) is list
        and 1 <= len(choices) <= 40
        and len({model.valid_hash(k) for k in choices}) == len(choices),
        "需明确选定 1–40 个不同候选，不能默认全选",
    )
    spec = parse(ticket["select"])
    area = ticket["window"]
    box, counts, rows = inspect(w, b, spec, area)
    q = dict(
        version=VERSION,
        source=ticket["source"],
        source_sha256=w.key,
        select=spec,
        window=area,
        view_evidence=box,
        matched=len(rows),
        set_sha256=model.fingerprint(rows),
    )
    require(
        model.fingerprint(ticket) == model.fingerprint(q | dict(query_sha256=model.fingerprint(q))),
        "意图候选、文件、视图或查询摘要不符",
    )
    found = [v for v in rows if v["choice_sha256"] in choices]
    require(len(found) == len(choices), "存在无效或跨版选择")
    require(
        policy
        in (
            ("preserve_section",)
            if spec["kind"] == "dimension"
            else ("preserve_duct", "preserve_outlets")
        ),
        "请求与保留策略不一致",
    )
    blocked = [dict(target=t["target"], reasons=t["blocking"]) for t in found if t["blocking"]]
    delta = []
    changed = set()
    context = set()
    if not blocked:
        for t in found:
            if t["kind"] == "flow":
                seen = set(t["members"]) | {p["handle"] for p in t["taps"]}
            else:
                seen = {t["target"], t["duct"], *t["adjacent"]}
            require(not (context & seen), "多处共享对象，停止独立投影")
            context.update(seen)
            delta.extend(edits(b["data"]["rows"], t, policy))
    delta.sort(key=lambda v: v["handle"])
    changed = {v["handle"] for v in delta}
    require(len(changed) == len(delta) <= 160 and (blocked or delta), "重复目标、无实际差异或超出范围")
    # Recompute the local issue ledger on a private copy. No write-capable token is emitted.
    reverse = [v | dict(before=v["after"], after=v["before"]) for v in delta]
    after = None
    if not blocked:
        buf = deepcopy(b)
        d = buf["data"]["rows"]
        for z in delta:
            d[z["handle"]]["fields"][z["field"]] = z["after"]
        _, _, residual = inspect(w, buf, spec, area)
        left = [v for v in rows if v not in found]
        require(residual == left, "未消除所选差异或误改其他候选")
        after = [t["target"] for t in residual]
        for z in reverse:
            d[z["handle"]]["fields"][z["field"]] = z["after"]
        require(d == b["data"]["rows"], "投影反向复算失败")
    report = dict(
        version=VERSION,
        query_sha256=ticket["query_sha256"],
        source_sha256=w.key,
        selected=sorted(choices),
        policy=policy,
        items=found,
        projection=delta,
        reverse_fields=reverse,
        protected_context=sorted(context - changed),
        remaining_in_window=after,
        blocking=blocked,
        status="blocked" if blocked else "simulation_only",
        simulated_roundtrip=not blocked,
        can_write=False,
        can_stage=False,
        can_execute=False,
        executed=False,
        scope=SCOPE,
    )
    return report | dict(review_sha256=model.fingerprint(report) if not blocked else None)


def restore(ticket, choices, policy):
    closed(
        ticket,
        [
            "version",
            "source",
            "source_sha256",
            "select",
            "window",
            "view_evidence",
            "matched",
            "set_sha256",
            "query_sha256",
        ],
    )
    parse(ticket["select"])
    require(
        ticket["version"] == VERSION
        and model.valid_hash(ticket["query_sha256"])
        == model.fingerprint({k: v for k, v in ticket.items() if k != "query_sha256"}),
        "不是完整的查询票据",
    )
    source = ticket["source"]
    w = store.load(source, ticket["source_sha256"])
    b = book(w, source)
    p = select(w, b, ticket, choices, policy)
    store.check(source, w.key)
    labels.current(source, w.key)
    return w, b, p


def masked(record, field, expected):
    """Fingerprint captured bits outside one exact named value. Require identical length encodings.

    Accept only already decoded family-32 rows. Unread fragments outside these streams, including
    non-byte tails in the text or handle stream, are not part of this proof. No DWG serialization.
    """
    h, cl, layer, n, raw, hn, hr, tn, tr = record
    require(tn <= 65536 and cl in (family.DUCT, family.EQUIP, codec.DIM), "unavailable target stream")
    b = codec.Bits(raw, n, True)
    t = codec.Bits(tr, tn)
    require(b.data.startswith(family.HEADER) and t.string(True) == codec.BEGIN, "wrong map")
    b.pos = (
        102
        if cl == family.DUCT
        else 94
        if cl == family.EQUIP and b.data[74:86] == "100000001000"
        else 86
    )
    require(field == ("S1" if cl == codec.DIM else "R27"), "wrong map target")
    for _ in range(300):
        name = t.string(True)
        require(name != codec.END, "target not in map")
        k = b.bs()
        stream = t if k == 8 else b
        start = stream.pos
        if k == 3:
            v = b.bs()
        elif k == 5:
            v = b.bd()
        elif k == 8:
            v = t.string(True)
        elif k in (16389, 16391):
            require(b.num(16) == 0, "point prefix")
            v = b.point()
        else:
            require(k in (19, 21), "unknown property")
            v = None
        if name == field:
            require(k == (8 if field == "S1" else 5) and v == expected, "inexact target")
            if k == 8:
                # Keep the size marker; ignore only the text itself, not any padding.
                width = len(v.encode("utf-16le")) * 8
                require(width > 0 and stream.pos - start - width in (2, 10, 18), "unknown padding")
                start = stream.pos - width
            stop = stream.pos
            stream.data = stream.data[:start] + stream.data[stop:]
            return model.fingerprint([h, cl, layer, field, start, stop, n, b.data, hn, hr, tn, t.data])
    raise ValueError("map limit")


def verify_streams(a, z, changes):
    mismatch = []
    unavailable = []
    for h, e in sorted(changes.items()):
        try:
            before = masked(a.streams[h], e["field"], e["before"])
            after = masked(z.streams[h], e["field"], e["after"])
        except (KeyError, ValueError, IndexError, TypeError, OverflowError):
            unavailable.append(h)
            continue
        if before != after:
            mismatch.append(h)
    return mismatch, unavailable


def audit(a, ba, p, z, bz):
    require(
        p["source_sha256"] == a.key
        and p["status"] == "simulation_only"
        and p["projection"]
        and a.version == z.version
        and a.units == z.units,
        "预演、版本或单位不符",
    )
    changes = {v["handle"]: v for v in p["projection"]}
    actual = []
    bad = []
    unread = []
    for h in sorted(a.records.keys() | z.records.keys()):
        old = a.objects.get(h)
        new = z.objects.get(h)
        if a.records.get(h) != z.records.get(h):
            actual.append(h)
        if h not in changes:
            continue
        if not old or not new:
            unread.append(h)
            continue
        target = deepcopy(old)
        event = changes[h]
        require(target["fields"][event["field"]] == event["before"], "字段原值漂移")
        target["fields"][event["field"]] = event["after"]
        if target != new:
            bad.append(h)
    missing = sorted(changes.keys() - set(actual))
    outside = sorted(set(actual) - changes.keys())
    issues = []
    residue, unproved = verify_streams(a, z, changes)
    if residue:
        issues.append("extra_change_in_selected_stream")
    if unproved:
        issues.append("target_stream_not_verified")
    if a.key == z.key:
        issues.append("same_file")
    if ba["heads"] != bz["heads"]:
        issues.append("reactors_or_layers_changed")
    if a.structure_hash != z.structure_hash:
        issues.append("structure_or_line_changed")
    if bad or unread or missing:
        issues.append("missing_or_wrong_value")
    if outside:
        issues.append("changed_outside_projection")
    return dict(
        source_sha256=a.key,
        candidate_sha256=z.key,
        review_sha256=p["review_sha256"],
        changed_record_count=len(actual),
        changed_record_examples=actual[:40],
        unexpected_count=len(outside),
        unexpected_examples=outside[:40],
        missing=missing,
        unread=unread,
        mismatched_fields_or_geometry=bad,
        extra_in_selected_streams=residue,
        unconfirmed_target_streams=unproved,
        uncovered_includes=[
            "uncaptured_bits",
            "unselected_entity_payloads",
            "ordinary_text",
            "database_metadata",
        ],
        issues=issues,
        selected_projection_matches=not issues,
        can_write=False,
        verified_reopen=False,
        can_release=False,
        scope="限已明确同源图。比较已选专业数据流、已读字段、公共头和块/插入/直线清单。同目标按等长编码屏蔽指定值，核对其他已捕获位；普通文字、未读尾位和未覆盖属性未全核，不作数据库一致、血缘、实际执行、原生重开或撤销证明。",
    )
