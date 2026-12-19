"""Replay resolved airflow tickets as one simultaneous change. No task staging, desktop or writes."""

from pathlib import Path
from copy import deepcopy
from collections import defaultdict
from decimal import Decimal
import math
import json
import re
from eng import require, BASE
from hvac_stage.store import closed
from t30_local import model
from t30_disk import store, evidence
from t30_recovery.store import checked
from t30_engine import air, resize, versions
from t30_intent import planner, audit, scene
from t30_labels import impact, store as label_store
from t30_project import records
from t30_systems import bind, study
from . import VERSION, analysis, reader

fp = model.fingerprint
NOTICE = "同源同版磁盘与登记证据，只读；合并的 R27 是要求本身，截面、几何和普通文字仅为复核建议。风口为末支平面定位；不代表真机联动、重开、选集或设计通过。"


def guard(source, key):
    reader.require_parent()
    model.valid_hash(key)
    require(
        type(source) is str
        and 0 < len(source) < 500
        and ".." not in Path(source).parts
        and (
            source in model.ALIASES
            or source in versions.ALIAS
            or any(Path(source).is_relative_to(BASE / k) for k in ("inbox", "runs"))
        ),
        "只允许已获准的同版副本及登记样件",
    )
    if Path(source).is_relative_to(BASE / "runs"):
        names = Path(source).relative_to(BASE / "runs").parts
        require(
            names and not names[0].lower().startswith(("branch-", "stretch-", "project-")),
            "试验工作区不用作通用读图源",
        )
    path, digest = store.disk_source(source, key)
    checked(path)
    require(
        digest == key
        and path.stat().st_size <= 64 * 1024**2
        and not any(path.with_suffix(ext).exists() for ext in (".dwl", ".dwl2")),
        "文件过大、已锁或摘要不同",
    )
    return path


def canonical(items, source, key):
    require(type(items) is list and 1 <= len(items) <= 12, "须有 1–12 份明确的风量意图")
    pairs = {}
    for item in items:
        closed(item, ["ticket", "plan_sha256"])
        t = item["ticket"]
        require(
            type(t) is dict and t.get("source") == source and t.get("source_sha256") == key,
            "来源或版次不同",
        )
        model.valid_hash(item["plan_sha256"])
        sig = model.valid_hash(t.get("ticket_sha256"))
        require(
            sig not in pairs and fp({k: v for k, v in t.items() if k != "ticket_sha256"}) == sig,
            "重复或已更改的交接单",
        )
        pairs[sig] = item
    return [pairs[k] for k in sorted(pairs)]


def joint_requests(source, key, items, master):
    items = canonical(items, source, key)
    chosen = {}
    units = []
    s = None
    root = None
    for item in items:
        t = item["ticket"]
        sc, p = planner.rebuild(t, item["plan_sha256"], master)
        require(
            p["family"] == "fields"
            and p["action"]["op"] in ("set_flow", "room_total", "room_each")
            and p["details"].get("new_per_outlet")
            and not p["blocking"]
            and not p["can_write"]
            and not p["executed"],
            "仅已接送风树的有效风口改量计划",
        )
        d = p["details"]
        ids = d["new_per_outlet"]
        if s is None:
            s = sc
            root = d["root"]
        require(
            len(d["new_per_outlet"]) == len(t["targets"]) and sc.master == master and sc.disk == s.disk,
            "交接单版本或台账漂移",
        )
        require(
            root == d["root"]
            and sc.sha == key
            and sc.source == source
            and set(ids) == set(t["targets"])
            and not chosen.keys() & ids.keys(),
            "不得跨盘管或重复指定同一风口",
        )
        require(
            all(sc.objects[h]["kind"] == "terminal" for h in ids)
            and all(e["field"] == "fields.R27" for e in p["changes"]),
            "只允许风量投影",
        )
        chosen.update(ids)
        units.append(
            dict(
                ticket_sha256=t["ticket_sha256"],
                plan_sha256=p["plan_sha256"],
                op=p["action"]["op"],
                requested=ids,
                paths=d["duct_paths"],
                single_changes=p["changes"],
            )
        )
    require(len(chosen) <= 32, "一次最多 32 口")
    return s, root, chosen, units


def aggregate(m, root, chosen, units):
    """Count each terminal once, each shared ancestor once. Verify against per-ticket signed increments."""
    net = air.network(m, root)
    base = m["frame"]
    frame = deepcopy(base)
    require(
        set(chosen) <= net["paths"].keys() and 0 < len(net["paths"]) <= 64 and len(net["ducts"]) <= 128,
        "供风范围不可复核",
    )
    values = {h: chosen.get(h, base[h]["fields"]["R27"]) for h in sorted(net["paths"])}
    increments = defaultdict(Decimal)
    for u in units:
        for h, route in u["paths"].items():
            require(route == [j for j in net["paths"][h] if j in net["ducts"]], "版本或路径冲突")
        for x in u["single_changes"]:
            h = x["handle"]
            require(
                h in net["ducts"] | set(values)
                and x["field"] == "fields.R27"
                and x["before"] == base[h]["fields"]["R27"],
                "变更原值或范围不符",
            )
            increments[h] += Decimal(str(x["after"])) - Decimal(str(x["before"]))
    segments = []
    cancelled = []
    touched = set()
    all_routes = {}
    for h in sorted(set(values) | net["ducts"]):
        served = [h] if h in values else sorted(t for t, path in net["paths"].items() if h in path)
        new = sum(Decimal(str(values[i])) for i in served)
        old = Decimal(str(base[h]["fields"]["R27"]))
        require(
            old + increments.get(h, 0) == new
            and 0 < new <= 100000
            and new == new.quantize(Decimal("0.0001")),
            "汇总与逐口增量不一致 " + h,
        )
        frame[h]["fields"]["R27"] = float(new)
        if h in net["ducts"] and set(served) & chosen.keys():
            distinct = [i for i in served if i in chosen and values[i] != base[i]["fields"]["R27"]]
            if new != old:
                touched.add(h)
            elif len(distinct) > 1:
                cancelled.append(h)
            segments.append(
                dict(
                    handle=h,
                    served=served,
                    affected=distinct,
                    before_m3h=float(old),
                    after_m3h=float(new),
                    changed=new != old,
                )
            )
    after = air.network(m, root, frame)
    edits = planner.order(resize.fields_delta(base, frame))
    require(
        edits
        and len(edits) <= 192
        and after["paths"] == net["paths"]
        and after["parent"] == net["parent"],
        "风路或范围改变",
    )
    for t, route in sorted(net["paths"].items()):
        all_routes[t] = dict(
            before_m3h=base[t]["fields"]["R27"],
            after_m3h=values[t],
            requested=t in chosen,
            ducts=[h for h in route if h in net["ducts"]],
            upstream_flow_changed=bool(touched.intersection(route)),
        )
    return dict(
        root=root,
        before_m3h=net["report"]["total_m3h"],
        after_m3h=after["report"]["total_m3h"],
        requested=sorted(chosen),
        preserved=sorted(values.keys() - chosen.keys()),
        terminals=all_routes,
        changes=edits,
        segments=segments,
        shared_cancelled=cancelled,
        tees=after["report"]["tees"],
        affected_pressure_paths=sorted(t for t, v in all_routes.items() if v["upstream_flow_changed"]),
        topology_preserved=True,
    ), values


def size_candidates(top, ctx, plan):
    """H10 layout-specific orthogonal projection, never a nearest match or an inferred association."""
    rows = [v for v in top["rows"].values() if v["kind"] == "text" and v["layer"] == "H10-风管管径"]
    require(len(rows) == 21 and ctx["sha256"] == top["sha256"] == bind.H10_SHA, "非登记尺寸层")
    changes = {e["handle"] for e in (plan or {}).get("changes", []) if e["field"] == "fields.R2"}
    out = []
    for r in sorted(rows, key=lambda v: v["handle"]):
        match = re.fullmatch(r"([1-9][0-9]{1,3})x([1-9][0-9]{1,3})", r["text"])
        require(match and r["display"][4] == 0, "尺寸图层格式不符")
        w, h = map(int, match.groups())
        x, y = r["point"][:2]
        c = []
        for j, d in sorted(ctx["ducts"].items()):
            if d["role"] == "connection" or (w, h) != (d["width_mm"], d["height_mm"]):
                continue
            a, b = d["start"], d["end"]
            u, v = b[0] - a[0], b[1] - a[1]
            if min(abs(u), abs(v)) > 0.15 or math.hypot(u, v) < 0.15:
                continue
            t = ((x - a[0]) * u + (y - a[1]) * v) / (u * u + v * v)
            offset = math.hypot(x - a[0] - t * u, y - a[1] - t * v)
            if -1e-9 <= t <= 1 + 1e-9 and offset <= 2600:
                c.append(
                    dict(duct=j, zone=d["zone"], offset_mm=round(offset, 4), changed_width=j in changes)
                )
        out.append(
            dict(
                handle=r["handle"],
                original=r["text"],
                anchor=r["point"],
                candidates=c,
                possibly_affected=any(v["changed_width"] for v in c),
                verified_binding=False,
                suggested=None,
            )
        )
    return dict(
        checked=len(out),
        changed_widths=sorted(changes),
        candidates=out,
        attention=[v["handle"] for v in out if v["possibly_affected"]],
        unlocated=[v["handle"] for v in out if not v["candidates"]],
        ambiguous=[v["handle"] for v in out if len(v["candidates"]) > 1],
        scope="仅 H10 同原截面、平面垂足在线段内、偏距不超过 2600 mm 的候选。未证明文字归属、未检查设备表尺寸栏、未生成改字动作。",
    )


def annotation(s, flow, plan):
    details = None
    hints = []
    sizes = None
    if s.source == bind.H10 and s.master is None:
        details = impact.h10(versions.source(s.source, s.sha), s.disk, flow["changes"])
        hints = details.pop("changes")
        sizes = size_candidates(s.top, s.floor, plan)
        require(
            sorted(v["handle"] for v in sizes["candidates"]) == details["unbound_plain_size_handles"],
            "尺寸未全列出",
        )
    elif s.source in ("air-a", "air-b", "hydro") or s.source in versions.ALIAS:
        entries = planner.label_review(s, flow["changes"]) or {}
        for h, t in sorted(entries.items()):
            text = t["after"]
            b = t["before"]
            if h == "4E" and "·" in b and "·" in text:
                text = b.rsplit("·", 1)[0] + "·" + text.rsplit("·", 1)[1]
            if text != b:
                hints.append(
                    dict(
                        handle=h,
                        role="registered_text",
                        depends=t["depends"],
                        before=b,
                        suggested=text,
                        part_of_intent=False,
                    )
                )
    data = label_store.load(s.source, s.sha)
    heads = data["heads"]
    changed = {r["handle"] for r in flow["changes"] + (plan or {}).get("changes", [])}
    refs = []
    for h in sorted(changed):
        r = heads.get(h, {})
        for d in sorted(set(r.get("incoming", []) + r.get("outgoing", []))):
            if heads.get(d, {}).get("dxf_class") == label_store.TAG:
                refs.append(
                    dict(
                        handle=h, dimension=d, incoming=d in r["incoming"], outgoing=d in r["outgoing"]
                    )
                )
    return dict(
        ordinary=hints,
        ordinary_count=len(hints),
        flow_binding=details,
        plain_sizes=sizes,
        incoming_or_outgoing=refs,
        professional_count=data["coverage"]["dimensions"],
        professional_update_verified=False,
        part_of_intent=False,
        scope="没有命中不等于没有标注；仅已核登记文字按角色建议，新增和改字未授权。",
    )


def fixed_sections(ctx, res, zone, flow, values):
    # Compare pure flow edits, with every dimension left as drawn, even if a resize is blocked.
    alt = deepcopy(ctx)
    alt.pop("crosscheck", None)
    alt["zones"][zone]["flow_m3h"] = flow["after_m3h"]
    for h, v in values.items():
        alt["outlets"][h]["flow_m3h"] = v
    for d in flow["segments"]:
        alt["ducts"][d["handle"]]["flow_m3h"] = d["after_m3h"]
    air_data = study.air_side(alt, dict(air=res["assumptions"].get("air"), fan={}, air_extra={}))
    seg = {}
    for h, v in sorted(air_data["ducts"].items()):
        if v["zone"] != zone:
            continue
        close = math.fsum(values[t] for t in v["terminals"])
        require(abs(close - v["flow_m3h"]) < 1e-6, "固定几何逐段量不符")
        seg[h] = {
            k: v.get(k)
            for k in (
                "width_mm",
                "height_mm",
                "length_m",
                "flow_m3h",
                "limit_ms",
                "velocity_ms",
                "velocity_exceeds",
                "straight_pa",
            )
        }
    return dict(
        ducts=seg,
        above_velocity=sorted(h for h, v in seg.items() if v["velocity_exceeds"]),
        paths={
            h: dict(
                before_pa=res["air"]["paths"][h]["straight_pa"],
                after_pa=air_data["paths"][h]["straight_pa"],
            )
            for h in values
        },
        straight_max_pa=air_data["pressure"][zone]["straight_only_max_pa"],
        full_max_pa=None,
        section_changes=0,
        scope="只改风量、保留原截面及几何的沿程试算，不是改径后的阻力或可用静压。",
    )


def review(source, key, requests, master=None, options=None, step_m3h=50, shrink=False):
    path = guard(source, key)
    require(
        type(shrink) is bool and type(step_m3h) is int and 1 <= step_m3h <= 1000, "步长或渐缩参数不符"
    )
    s, root, chosen, units = joint_requests(source, key, requests, master)
    m, _, _ = evidence.projection_basis(s.disk)
    flow, values = aggregate(m, root, chosen, units)
    zone = None
    projected = None
    alt = None
    res = None
    fixed = None
    if s.floor is not None:
        ctx = s.floor
        cfg, res = analysis.configuration(ctx, options)
        zone = ctx["units"][root]
        require(set(ctx["zones"][zone]["terminals"]) == set(values), "分区风口不一致")
        q = {
            rid: float(
                sum(Decimal(str(val)) for h, val in values.items() if ctx["outlets"][h]["room"] == rid)
            )
            for rid in ctx["zones"][zone]["room_ids"]
        }
        fixed = fixed_sections(ctx, res, zone, flow, values)
        alt, projected = analysis.preview(
            ctx, m, res, cfg, zone, step_m3h, "manual", q, shrink, terminal_override=values
        )
        require(
            projected["terminal_flows"] == values and projected["policy"] == "explicit_terminals",
            "改变未指定风口",
        )
        if projected["validated_geometry"]:
            require(
                planner.order([e for e in projected["changes"] if e["field"] == "fields.R27"])
                == flow["changes"],
                "尺寸投影与原风量意图不相符",
            )
            require(projected["after"]["total_m3h"] == flow["after_m3h"], "分区总量不一致")
    else:
        require(not shrink and options is None and step_m3h == 50, "没有同版台账时只能查原意图与标注")
    labels = annotation(s, flow, projected)
    result = dict(
        version=VERSION,
        source_sha256=key,
        master_sha256=s.floor["master_sha256"] if s.floor else None,
        submitted_master_sha256=scene.binding(s),
        zone=zone,
        requests=units,
        flow=flow,
        as_drawn=fixed,
        advisory_plan=projected,
        labels=labels,
        water_changed=False,
        field_scope="R27_only",
        scope=NOTICE,
        can_write=False,
        can_stage=False,
        executed=False,
        engineering_clearance=False,
        live_read=False,
    )
    result["advisory_affected_paths"] = (
        sorted(
            t
            for t, x in projected["trial_air"]["paths"].items()
            if any(e["handle"] in x["route"] for e in projected["changes"])
        )
        if projected and projected["validated_geometry"]
        else None
    )
    result["review_sha256"] = fp(result)
    require(guard(source, key) == path, "基准变化")
    return result, s, alt, res


def contrast(left, right, edits):
    visible = audit.disk_changes(left, right)
    unseen = set()
    for x in edits:
        h = x["handle"]
        bucket, k = x["field"].split(".")
        if not all(k in data["rows"].get(h, {}).get(bucket, {}) for data in (left, right)):
            unseen.add((h, x["field"]))
    return audit.contrast(edits, visible, unseen)


def route_check(disk, flow):
    try:
        m, trees, _ = evidence.projection_basis(disk)
        net = air.network(m, flow["root"])
        r = trees[flow["root"]]
        ok = (
            set(net["paths"]) == set(flow["terminals"])
            and r["total_m3h"] == flow["after_m3h"]
            and all(
                r["terminals"][h]["ducts"] == v["ducts"]
                and r["terminals"][h]["flow_m3h"] == v["after_m3h"]
                for h, v in flow["terminals"].items()
            )
        )
        return dict(rebuilt=True, matches=ok, total_m3h=r["total_m3h"], tees=len(r["tees"]))
    except (ValueError, KeyError):
        return dict(rebuilt=False, matches=False, total_m3h=None)


def compare(
    source,
    key,
    requests,
    review_sha256,
    candidate,
    candidate_sha256,
    same_lineage,
    master=None,
    options=None,
    step_m3h=50,
    shrink=False,
):
    require(same_lineage is True, "需另行确定两图同源")
    model.valid_hash(review_sha256)
    r, s, _, _ = review(source, key, requests, master, options, step_m3h, shrink)
    require(review_sha256 == r["review_sha256"], "交接摘要或输入已变")
    path = guard(candidate, candidate_sha256)
    if candidate in versions.ALIAS and key != candidate_sha256:
        _, spec, _, _, proof = versions.proof(versions.ALIAS[candidate])
        require(
            spec["source"] == source
            and spec["source_sha256"] == key
            and proof["result_sha256"] == candidate_sha256,
            "非该源归档",
        )
    c = store.load(candidate, candidate_sha256)
    summary = c["summary"]
    require(
        summary["version"] == "AC1032"
        and summary["units"] == "Millimeters"
        and not summary["other_classes"]
        and not summary["unmapped_selected"],
        "候选非同版完整覆盖",
    )
    a = s.top or model.load(source, key)
    b = (
        versions.source(candidate, candidate_sha256)
        if candidate in versions.ALIAS
        else model.load(candidate, candidate_sha256)
    )
    require(
        b["meta"]["total"] == summary["top"] and b["meta"]["native_count"] == summary["tch"],
        "双索引数不符",
    )
    edits = r["flow"]["changes"]
    plan = r["advisory_plan"]
    routes = route_check(c, r["flow"])
    plain = audit.contrast([], audit.top_changes(a, b))
    native = contrast(s.disk, c, edits)
    raw = records.compare_files(
        source, key, candidate, candidate_sha256, sorted({e["handle"] for e in edits})
    )
    shape = None
    if plan and plan["validated_geometry"]:
        ids = sorted({e["handle"] for e in plan["changes"]})
        shape = dict(
            plan_sha256=plan["plan_sha256"],
            native=contrast(s.disk, c, plan["changes"]),
            raw=records.compare_files(source, key, candidate, candidate_sha256, ids)
            if len(ids) <= 256
            else None,
            part_of_intent=False,
        )
    ordinary = []
    for hint in r["labels"]["ordinary"]:
        h = hint["handle"]
        new = b["rows"].get(h, {}).get("text")
        state = (
            "missing"
            if new is None
            else "original"
            if new == hint["before"]
            else "suggestion"
            if new == hint["suggested"]
            else "different"
        )
        ordinary.append(
            dict(
                handle=h,
                state=state,
                original=hint["before"],
                suggestion=hint["suggested"],
                observed=new,
            )
        )
    archive = None
    if candidate in versions.ALIAS and candidate_sha256 != key and len(requests) == 1:
        item = requests[0]
        v = audit.audit(item["ticket"], item["plan_sha256"], candidate, candidate_sha256, master)
        archive = {
            k: v[k]
            for k in (
                "status",
                "exact_reopen_confirmed",
                "plan_sha256",
                "reopen_comparison",
                "audit_sha256",
            )
        }
    status = (
        "unchanged_source"
        if candidate_sha256 == key
        else "mismatch"
        if native["mismatch_count"] or plain["mismatch_count"] or not routes["matches"]
        else "unconfirmed"
        if native["unseen_count"] or not raw["raw_change_set_matches"]
        else "disk_scope_matches"
    )
    report = dict(
        version=VERSION,
        review_sha256=review_sha256,
        source_sha256=key,
        candidate_sha256=candidate_sha256,
        flow_only_status=status,
        flow_only_native=native,
        protected_top=plain,
        flow_only_raw=raw,
        all_outlets=routes,
        labels=ordinary,
        sizing_hypothesis=shape,
        archived_single_intent=archive,
        combined_reopen_verified=False,
        executed=False,
        can_write=False,
        can_stage=False,
        live_read=False,
        engineering_clearance=False,
        scope="只比较磁盘可见字段、实体记录和风路。另列历史单意图重开及尺寸假设，不作为合并操作、标注或选集验收。",
    )
    scene.current(s)
    require(guard(candidate, candidate_sha256) == path, "候选变化")
    guard(source, key)
    return report


def result(data):
    reader.require_parent()
    out = deepcopy(data)
    out["page_sha256"] = fp(out)
    require(
        len(json.dumps(out, allow_nan=False, ensure_ascii=False).encode()) <= 480000,
        "交接过大，按单个分区缩小范围",
    )
    return out
