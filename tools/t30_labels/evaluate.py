"""Additional family-32 evidence. Distinguish a one-way comparison from a mutual binding."""

from decimal import Decimal
import math
import re
from eng import require
from t30_local import model
from t30_disk import query, evidence, store as disk
from . import links, store, family


def load(source, key):
    data = family.load(source, key)
    p, k = disk.disk_source(source, key)
    store.guard()
    book = store.join(data, store._read(p, k))
    store.current(source, k)
    return book


def sizes(book, target=None):
    data = book["data"]
    r = data["rows"]
    heads = book["heads"]
    tags = [h for h, x in heads.items() if x["dxf_class"] == store.TAG]
    ducts = {h: v for h, v in r.items() if v["kind"] == "duct"}
    if target is not None:
        focus = links.focus_handle(book, target)
        tags = [k for k in tags if k == focus or focus in links.related(book, k)]
    require(len(tags) * max(1, len(ducts)) <= 1000000, "先指定一条标注或风管")
    result = []
    for h in sorted(tags):
        t = r.get(h)
        d, ref, issues = links.pair(book, h)
        incoming = heads[h]["incoming"]
        hint = None
        if not d and len(incoming) == 1 and not heads[h]["outgoing"]:
            j = incoming[0]
            x = heads[j]
            if (
                x["dxf_class"] == store.DUCT
                and x["outgoing"] == x["raw_set"] == [h]
                and x["resolved"] == {h: store.TAG}
                and not x["incoming"]
                and x["issues"] == ["one_way_or_conflicting"]
                and heads[h]["issues"] == ["one_way_or_conflicting"]
            ):
                hint = j
                ref = "duct_to_dimension_only"
        j = d or hint
        peer = ducts.get(j)
        f = t["fields"] if t else {}
        text = f.get("S1")
        listed = re.fullmatch(r"([1-9][0-9]{0,4})×([1-9][0-9]{0,4})mm\|\|\|", text or "")
        shown = [int(k) for k in listed.groups()] if listed else None
        base = [peer["fields"][k] for k in ("R2", "R3")] if peer else None
        status = (
            "not_compared"
            if not shown or not base
            else "values_agree"
            if shown == base
            else "value_conflict"
        )
        xy = []
        xyz = []
        point = None
        if t:
            point = t["geometry"]["PT7"]
            xy = [k for k, v in ducts.items() if query.distance(v["geometry"], point[:2]) <= 0.15]
            xyz = [k for k in xy if query.distance(ducts[k]["geometry"], point) <= 0.15]
        result.append(
            dict(
                dimension=h,
                reference=ref,
                issues=issues,
                linked_duct=d,
                one_way_candidate=hint,
                display=text,
                listed=shown,
                map_section=base,
                status=status,
                axis_xy_count=len(xy),
                axis_xyz_count=len(xyz),
                same_unique_xyz=bool(j and xyz == [j]),
                pt7=point,
                duct_layer=heads[j]["layer"] if j else None,
                label_layer=heads[h]["layer"],
                can_write=False,
            )
        )
    return result


def trace(book, h):
    rows = book["data"]["rows"]
    unit = query.object_for(book["data"], h)
    require(unit["kind"] == "fcu", "仅盘管")
    h = unit["handle"]
    ports = unit["ports"]
    points = unit.get("interface_hints", {})
    walk = []
    issues = []
    terminals = []
    sizes = []
    water = []
    named = {
        "1": ("冷凝水口", "空冷凝水"),
        "2": ("冷水供水口", "空冷供水"),
        "3": ("冷水回水口", "空冷回水"),
    }
    for slot, (name, service) in named.items():
        j = ports.get(slot)
        p = rows.get(j)
        tip = points.get(slot)
        gap = None
        ok = False
        value = None
        paired = False
        if p and p["kind"] == "pipe" and tip and tip["name"] == name:
            value = p["fields"]["SYSTYPE"]
            gap = min(math.dist(tip["xyz"], v) for v in p["geometry"].values())
            ok = gap <= 0.15 and value == service
            paired = h in p.get("auxiliary", [])
        water.append(
            dict(
                slot=slot,
                expected=name,
                peer=j,
                service=value,
                endpoint_gap=round(gap, 6) if gap is not None else None,
                peer_auxiliary=paired,
                service_and_point_match=ok,
            )
        )
    if "4" in ports:
        seen = {h}
        queue = [h]
        du = []
        while queue:
            j = queue.pop(0)
            v = rows[j]
            walk.append(j)
            if j != h and (
                v["kind"]
                not in ("duct", "flex", "flange", "air_valve", "elbow", "reducer", "tee", "air_part_7")
                or v["fields"].get("S3") != "送风"
            ):
                issues.append("service_or_kind_review:" + j)
            if v["kind"] == "duct":
                du.append(j)
            for e in v["links"]:
                if j == h and e.get("slot") != "4":
                    continue
                if e["basis"] not in ("reciprocal_xyz", "reciprocal_ids_only"):
                    issues.append("link_not_confirmed:" + j)
                    continue
                k = e["handle"]
                if k not in seen:
                    require(len(seen) < 240, "支路过大，停止扩展")
                    seen.add(k)
                    queue.append(k)
        if len(du) != 1:
            issues.append("requires_branched_review")
        for j in du:
            part = rows[j]
            f = part["fields"]
            g = part["geometry"]
            res = []
            for k in part["other_references"]:
                peer = rows.get(k)
                if (
                    not peer
                    or peer["kind"] != "terminal"
                    or peer["fields"].get("S3") != "送风"
                    or not peer["geometry"].get("PT0")
                ):
                    issues.append("unknown_auxiliary:" + k)
                    continue
                p = peer["geometry"]["PT0"]
                xy = query.distance(g, p[:2])
                n = sum(k in r.get("other_references", []) for r in rows.values() if r["kind"] == "duct")
                val = peer["fields"].get("R27")
                if n != 1 or xy > 0.15 or val is None or val <= 0 or k in terminals:
                    issues.append("unqualified_tap:" + k)
                terminals.append(k)
                res.append(dict(handle=k, xy_gap=round(xy, 6), references_from_ducts=n, R27=val))
            require(len(res) <= 64, "风口过多")
            value = f.get("R27")
            q = (
                sum((Decimal(str(e["R27"])) for e in res), Decimal("0"))
                if res and all(e["R27"] is not None for e in res)
                else None
            )
            delta = (
                round(float(q - Decimal(str(value))), 6) if q is not None and value is not None else None
            )
            sizes.append(
                dict(
                    duct=j,
                    service=f["S3"],
                    section=[f["R2"], f["R3"]],
                    duct_R27=value,
                    taps=res,
                    sum_R27=float(q) if q is not None else None,
                    sum_minus_duct=delta,
                )
            )
    flange = rows.get(ports.get("4"))
    ip = points.get("4")
    interface = None
    if flange and ip and ip["name"] == "风管方接口" and flange["kind"] == "flange":
        f = flange["fields"]
        back = [k for k, v in flange["ports"].items() if v == h]
        if len(back) == 1 and back[0] in ("1", "2") and {"R2", "R3"} <= f.keys():
            g = evidence.endpoint(flange, back[0])
            gap = math.dist(g, ip["xyz"]) if g else None
            interface = dict(
                flange=flange["handle"],
                gap=round(gap, 6) if gap is not None else None,
                section=[f["R2"], f["R3"]],
                width_hint=ip["width_raw"],
                height_hint=ip["height_raw"],
            )
    if not walk:
        issues.append("no_explicit_air_port")
    if any(e["sum_minus_duct"] != 0 for e in sizes):
        issues.append("air_volume_review")
    if interface and (interface["gap"] is None or interface["gap"] > 0.15):
        issues.append("interface_position_review")
    if interface and any(
        str(int(n)) != str(raw) or int(n) != n
        for n, raw in zip(
            interface["section"], [interface["width_hint"], interface["height_hint"]], strict=True
        )
    ):
        issues.append("interface_size_review")
    if walk and not interface:
        issues.append("no_adjacent_flange_measurement")
    return dict(
        fcu=h,
        model=unit["fields"].get("S5"),
        point=unit["geometry"]["PT0"],
        service_port_hints=points,
        air_path_members=walk,
        interface=interface,
        water=water,
        auxiliary_only_not_ports=unit["auxiliary"],
        ducts=sizes,
        blocking=sorted(set(issues)),
        can_write=False,
        scope="只按本图实存槽位和互指扩展。风口用管尾附加引用与投影对照；R27 同字段比较，不把辅助引用当设备接口。除水口点位外不核完整水路和流向。不是系统选集。",
    )


def lookup(book, focus=None, kind="", offset=0, limit=12):
    data = book["data"]
    r = data["rows"]
    require(
        type(offset) is int and 0 <= offset <= 10000 and type(limit) is int and 1 <= limit <= 40,
        "分页范围",
    )
    require(not kind or kind in data["summary"]["kinds"], "类别不存在或未覆盖")
    out = dict(
        summary=data["summary"],
        header_coverage=book["coverage"],
        can_write=False,
        executed=False,
        automatic_update_verified=False,
    )
    if focus is not None:
        require(not kind and not offset, "局部读取不可同时指定筛选或翻页")
        key = model.handle(focus)
        row = query.object_for(data, key)
        out.update(object=row)
        if row["kind"] == "fcu":
            out["fcu_check"] = trace(book, key)
        if row["kind"] in ("duct", "hvac_dimension"):
            out["label_check"] = sizes(book, key)
        return out
    ids = sorted((h for h, t in r.items() if not kind or t["kind"] == kind), key=lambda x: int(x, 16))
    items = []
    for h in ids[offset : offset + limit]:
        t = r[h]
        items.append({k: t[k] for k in ("handle", "layer", "kind", "geometry", "fields")})
    out.update(
        matched=len(ids),
        next_offset=offset + len(items) if offset + len(items) < len(ids) else None,
        items=items,
    )
    return out
