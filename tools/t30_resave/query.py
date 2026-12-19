"""Read projected records and geometry-bound warnings without ticket generation."""

import math
from collections import Counter
from eng import require
from t30_local.model import fingerprint
from t30_spot import plan
from t30_recovery.store import focus_key
from t30_placements import issues
from t30_disk import evidence
from t30_labels import evaluate
from t30_metric import survey
from .store import order, counts, paged, page


def describe(s, h, full=False):
    w = s.w
    require(h in s.frame.native, "句柄不是此版已核身份的天正对象：" + str(h))
    owner, cl, ly, hide = w.headers[h]
    v = s.rows.get(h)
    state = "decoded" if v else "rejected" if h in s.rejected else "unsupported"
    out = dict(
        handle=h,
        dxf_class=cl,
        layer=ly,
        hidden_flag=hide,
        flags=w.layer_flags(ly),
        owner=owner,
        scope=s.frame.location(h),
        kind=v["kind"] if v else None,
        status=state,
        reason=s.rejected.get(h, {}).get("reason"),
        object_sha256=s.frame.hashes[h],
        block=w.blocks[owner][1],
        coordinates="model_wcs"
        if owner == w.model
        else "paper_local"
        if owner in w.spaces
        else "definition_local",
    )
    if full:
        out.update(
            record=v,
            inferred_only=s.top[h]["inferred"]
            if h in s.top and v.get("storage_variant") == "indirect_section"
            else {},
            model_links=s.top[h]["links"] if h in s.top else None,
            reactor=s.book["heads"].get(h),
            explicit_instance_count=len(w.regions.get(owner, [])) if owner not in w.spaces else None,
        )
    return out


def inventory(s, view, offset, limit):
    page(offset, limit)
    require(view in ("summary", "rejected", "unsupported", "decoded", "all", "titles"), "未知盘点范围")
    require(view != "summary" or not offset, "摘要不可翻页")
    ids = order(s.frame.native)
    choices = {
        "summary": [],
        "rejected": s.rejected,
        "decoded": s.rows,
        "unsupported": s.frame.native - s.w.records.keys(),
        "titles": {h for h, v in s.rows.items() if v["kind"] == "drawing_name"},
        "all": s.frame.native,
    }
    selection = [h for h in ids if h in choices[view]]
    out = paged(selection, offset, limit)
    out["items"] = [describe(s, h, view == "titles") for h in out["items"]]
    return dict(summary=s.summary, view=view, ordered_set_sha256=fingerprint(selection), **out)


def read(s, handles, area, point, radius, filters, offset, limit):
    page(offset, limit)
    if handles is not None:
        require(
            all(v is None for v in (area, point, radius, filters)) and not offset,
            "按句柄读不可混合范围或分页",
        )
        ids = plan.explicit(handles)
        require(len(ids) <= limit, "不得截断明确目标")
        meta = dict(
            selection="stored_handles",
            total=len(ids),
            next_offset=None,
            ordered_set_sha256=fingerprint(ids),
        )
    else:
        require(
            area is not None or point is not None, "按位置查询需范围或点和半径。按分类浏览请用盘点。"
        )
        ids, meta = plan.pick(s.w, None, area, point, radius, filters, offset, limit)
    items = [describe(s, h, True) for h in ids]
    digest = fingerprint([s.key, s.profile, meta, items])
    return dict(
        **s.meta(),
        **meta,
        items=items,
        page_sha256=digest,
        scope="句柄查询为存储对象；块内给出局部值，不当作已插入实体。位置查询仅限模型顶层的可用锚点或有限轴线。",
    )


def gap_rows(s):
    rows = s.top
    seen = set()
    out = []
    for h in order(rows):
        x = rows[h]
        for e in x["links"]:
            if e["basis"] != "reciprocal_gap":
                continue
            k = e["handle"]
            pair = tuple(sorted([h, k]))
            a = evidence.endpoint(x, e["slot"])
            b = evidence.endpoint(rows[k], e["peer_slot"])
            require(a is not None and b is not None, "缺点位")
            if pair in seen:
                continue
            seen.add(pair)
            out.append(
                dict(
                    kind="gap",
                    target=h,
                    peer=k,
                    slots=[e["slot"], e["peer_slot"]],
                    classes=[x["kind"], rows[k]["kind"]],
                    point=a,
                    peer_point=b,
                    delta=[round(y - z, 6) for y, z in zip(b, a, strict=True)],
                    distance=round(math.dist(a, b), 6),
                    basis="reciprocal_references_not_coincident",
                    members=[h, k],
                )
            )
    return out


def inspect(s, request, area, focus, offset, limit):
    page(offset, limit)
    target = focus_key(focus)
    require(not target or target in s.top, "非本版可用的顶层焦点")
    w = s.w
    rows = s.top
    window = survey.window(w, area)
    skipped = Counter()
    stats = {}
    data = []
    total = 0
    if request in ("gap", "接口错位", "接口标高差异"):
        kind = "gap"
        data = gap_rows(s)
        if request == "接口标高差异":
            data = [q for q in data if abs(q["delta"][2]) > 0.15]
        total = sum(len(t["links"]) for t in rows.values())
        stats = dict(scope="定向引用条数，不是设施数量", tolerance_drawing_units=0.15)
    else:
        spec = issues.parse(request)
        require(
            not s.summary["indirect_ducts_top"],
            "本图有非直接截面，不能用于该差异筛查；单件查 record 和 inferred_only，不将推导值写入图纸",
        )
        kind = spec["kind"]
        if kind == "dimension":
            records = evaluate.sizes(s.book)
            total = len(records)
            stats = dict(
                states=counts(q["status"] for q in records),
                relations=counts(q["reference"] for q in records),
            )
            for rec in records:
                if rec["status"] == "not_compared":
                    skipped["not_compared"] += 1
                    continue
                if rec["status"] != "value_conflict":
                    continue
                q = issues.dimension(w, s.book, rec)
                if spec.get("system") and spec["system"] != q["system"]:
                    continue
                q["members"] = [q["target"], q["duct"], *q["adjacent"]]
                data.append(q)
        else:
            units = order(h for h, x in rows.items() if x["kind"] == "fcu")
            total = len(units)
            require(total * len(rows) <= 2500000, "风量核对范围过大")
            work = 0
            for h in units:
                result = evaluate.trace(s.book, h)
                if len(result["ducts"]) != 1 or result["ducts"][0]["sum_minus_duct"] is None:
                    skipped["not_comparable_single_run"] += 1
                    continue
                if result["ducts"][0]["sum_minus_duct"] == 0:
                    continue
                work += len(rows) * len(result["ducts"][0]["taps"])
                require(work <= 4000000, "风量引用审查超限")
                q = issues.flow(w, s.book, result)
                q["members"] = q["members"] + [x["handle"] for x in q["taps"]]
                data.append(q)
            stats = dict(
                comparable=total - sum(skipped.values()),
                scope="仅单直管且有附加风口数据的支路，风量差值为风口合计减 R27",
            )
    duplicates = Counter(q["target"] for q in data)
    for q in data:
        if duplicates[q["target"]] > 1:
            q.setdefault("blocking", []).append("multiple_sources")

    def match(q):
        return (not target or target in q["members"]) and (
            window is None
            or survey.inside(q["point"], window["bounds"])
            or (kind == "gap" and survey.inside(q["peer_point"], window["bounds"]))
        )

    hits = [q for q in data if match(q)]
    hits.sort(key=lambda v: (v["point"], v["target"]))
    return dict(
        **s.meta(),
        kind=kind,
        area=window,
        focus=target,
        inspected_before_filter=total,
        stats_before_filter=stats,
        skipped_before_filter=dict(skipped),
        ordered_set_sha256=fingerprint(hits),
        **paged(hits, offset, limit),
    )


SERVICES = {
    "1": ("冷凝水口", "空冷凝水"),
    "2": ("冷水供水口", "空冷供水"),
    "3": ("冷水回水口", "空冷回水"),
}


def water(s, h):
    h = focus_key(h)
    rows = s.top
    u = rows.get(h)
    require(u and u["kind"] in ("pipe", "fcu", "air_equipment"), "仅支持已解码顶层水管、盘管或设备")
    pipes = {j: x for j, x in rows.items() if x["kind"] == "pipe"}
    devs = {j: x for j, x in rows.items() if x["kind"] in ("fcu", "air_equipment")}
    direction = u["kind"] == "pipe"
    peers = devs if direction else pipes
    relations = []
    slots = {}
    for j, peer in peers.items():
        p, d = (u, peer) if direction else (peer, u)
        ph, dh = p["handle"], d["handle"]
        declared = [slot for slot, v in d["ports"].items() if v == ph]
        pa = dh in p.get("auxiliary", [])
        da = ph in d.get("auxiliary", [])
        if not (pa or da or declared):
            continue
        require(len(relations) < 128, "跨管线索超过上限")
        relations.append(
            dict(
                device=dh,
                pipe=ph,
                system=p["fields"]["SYSTYPE"],
                linked_dn=p["fields"]["DN_LABEL"],
                pipe_auxiliary=pa,
                device_auxiliary=da,
                device_slots=declared,
                device_label=d["fields"].get("S5"),
                matched_port_verified=False,
            )
        )
    if u["kind"] == "fcu":
        for slot, (name, svc) in SERVICES.items():
            hint = u.get("interface_hints", {}).get(slot)
            fields = u.get("ports", {})
            slots[slot] = dict(port_target=fields.get(slot), role=name, service=svc, hint=hint)
            if not hint or hint["name"] != name:
                slots[slot]["state"] = "no_confirmed_hint"
                continue
            ranked = []
            for ph, p in pipes.items():
                if p["fields"]["SYSTYPE"] != svc:
                    continue
                dist, at = min(
                    (math.dist(hint["xyz"], q), tag)
                    for tag, q in p["geometry"].items()
                    if tag in ("START", "END")
                )
                ranked.append((dist, ph, at))
            ranked.sort()
            count = sum(v[0] <= 0.15 for v in ranked)
            out = []
            for dist, ph, at in ranked[:3]:
                p = pipes[ph]
                slotid = "1" if at == "START" else "2"
                endpoint = p["geometry"][at]
                out.append(
                    dict(
                        pipe=ph,
                        which=at,
                        point=endpoint,
                        gap=round(dist, 6),
                        near=dist <= 0.15,
                        endpoint_peer=p["ports"].get(slotid),
                        device_slot_points_here=fields.get(slot) == ph,
                        pipe_auxiliary=h in p.get("auxiliary", []),
                        device_auxiliary=ph in u.get("auxiliary", []),
                    )
                )
            slots[slot].update(
                state="no_pipe"
                if not ranked
                else "multiple_close"
                if count > 1
                else "one_close"
                if count
                else "not_close",
                same_service_count=len(ranked),
                close_count=count,
                nearest=out,
            )
    relations.sort(key=lambda q: (q["pipe"], q["device"]))
    return dict(
        **s.meta(),
        handle=h,
        kind=u["kind"],
        ports=u["ports"],
        auxiliary=u.get("auxiliary", []),
        unlinked_auxiliary=[key for key in u.get("auxiliary", []) if key not in peers],
        relationships=relations,
        candidates=slots,
        connection_proved=False,
        selection_proved=False,
        threshold=0.15,
        note="只核同版模型顶层已解码记录。非空槽、双边辅助引用、同服务最近端分别列出。阈值仅为图内试筛，绝不据此接管、判断流向或换算 DN。",
    )
