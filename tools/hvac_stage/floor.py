"""Typed data in; only SI quantities and declarative geometry out. No CAD input strings."""

import math
import re

from eng import ducts, require

from .store import case, closed, number, short_id, xyz

CASES = {"gz-5f-h10": "master.json", "gz-5f-legacy": "legacy.json"}


def parse(inp):
    if isinstance(inp, dict) and "case" in inp:
        closed(inp, ["case"])
        require(isinstance(inp["case"], str) and inp["case"] in CASES, "未知案例")
        inp = case(CASES[inp["case"]])
    closed(
        inp, ["schema", "project", "floor", "revision", "status", "zones"], ["source_sha256", "origin_mm"]
    )
    require(
        type(inp["schema"]) is int
        and inp["schema"] == 1
        and inp["status"] in ("draft", "prototype", "review"),
        "版本或状态不符",
    )
    for k in ("project", "floor", "revision"):
        short_id(inp[k], k)
    if "source_sha256" in inp:
        require(
            isinstance(inp["source_sha256"], str) and re.fullmatch("[a-f0-9]{64}", inp["source_sha256"]),
            "源图摘要应为小写 SHA256",
        )
    if "origin_mm" in inp:
        xyz(inp["origin_mm"])
    zones = inp["zones"]
    require(type(zones) is list and 1 <= len(zones) <= 50, "需要 1–50 个分区")
    ids = set()
    rooms = set()
    points = set()
    for z in zones:
        closed(
            z,
            ["id", "rooms"],
            [
                "main_ms",
                "branch_ms",
                "height_mm",
                "widths_mm",
                "equipment_mm",
                "water_dn",
                "design_m3h",
                "allowance_m3h",
                "available_pa",
                "throat_mm",
                "rated_m3h",
                "required_kw",
                "available_kw",
            ],
        )
        key = short_id(z["id"])
        require(key.casefold() not in ids, "分区编号重复")
        ids.add(key.casefold())
        for k in [
            "design_m3h",
            "allowance_m3h",
            "available_pa",
            "rated_m3h",
            "required_kw",
            "available_kw",
        ]:
            if k in z:
                number(z[k], k)
        for k in ["main_ms", "branch_ms"]:
            if k in z:
                number(z[k], k, 0, 50)
        for k in ["water_dn", "height_mm"]:
            if k in z:
                require(type(z[k]) is int and 0 < z[k] <= 3000, k + " 应为正整数")
        for k in ["throat_mm", "widths_mm"]:
            if k in z:
                require(
                    type(z[k]) is list
                    and (len(z[k]) == 2 if k == "throat_mm" else 1 <= len(z[k]) <= 100)
                    and all(type(t) is int and 0 < t <= 10000 for t in z[k]),
                    k + " 需整数毫米",
                )

        def point(v):
            p = xyz(v)
            require(p not in points, "重复定位点，检查叠画")
            points.add(p)

        if "equipment_mm" in z:
            point(z["equipment_mm"])
        require(
            type(z["rooms"]) is list and 1 <= len(z["rooms"]) <= 6,
            "单区 1–6 个顺序供风单元；更复杂的树需另审",
        )
        for r in z["rooms"]:
            closed(
                r,
                ["id", "flow_m3h"],
                ["fresh_m3h", "area_m2", "terminals", "path_pa", "exhaust_m3h", "hourly_kw"],
            )
            rid = short_id(r["id"])
            require(rid.casefold() not in rooms, "同一楼层房号重复：" + rid)
            rooms.add(rid.casefold())
            number(r["flow_m3h"], "flow_m3h", 0, 1e6)
            for k in ("fresh_m3h", "area_m2", "path_pa", "exhaust_m3h"):
                if k in r:
                    number(r[k], k, 0, 1e6, k in ["fresh_m3h", "exhaust_m3h"])
            if "terminals" in r:
                require(type(r["terminals"]) is list and 1 <= len(r["terminals"]) <= 16, "分风点数量")
                for t in r["terminals"]:
                    closed(t, ["point_mm", "flow_m3h"])
                    point(t["point_mm"])
                    number(t["flow_m3h"], "点位风量")
                require(
                    abs(math.fsum(t["flow_m3h"] for t in r["terminals"]) - r["flow_m3h"]) < 1e-4,
                    "分风点合计与房间不一致：" + rid,
                )
            if "hourly_kw" in r:
                require(
                    type(r["hourly_kw"]) is list and len(r["hourly_kw"]) == 24, "同一设计日需 24 小时"
                )
                for v in r["hourly_kw"]:
                    number(v, "hourly_kw", 0, 1e7, True)
        flow = math.fsum(t["flow_m3h"] for t in z["rooms"])
        require(abs(flow - z.get("design_m3h", flow)) < 1e-4, "房间合计与设备设计风量冲突：" + key)
    return inp


def total(rows, k):
    return round(math.fsum(t[k] for t in rows), 5) if all(k in t for t in rows) else None


def summarize(m):
    rr = [r for z in m["zones"] for r in z["rooms"]]
    out = {key: m[key] for key in ["floor", "project", "revision", "status"]}
    hourly = (
        [round(math.fsum(v), 6) for v in zip(*(r["hourly_kw"] for r in rr))]
        if all("hourly_kw" in r for r in rr)
        else None
    )
    return dict(
        **out,
        zone_count=len(m["zones"]),
        room_count=len(rr),
        area_m2=total(rr, "area_m2"),
        supply_m3h=total(rr, "flow_m3h"),
        fresh_m3h=total(rr, "fresh_m3h"),
        allowance_m3h=total(m["zones"], "allowance_m3h"),
        peak_room_kw=max(hourly) if hourly else None,
        peak_hours=[i for i, v in enumerate(hourly) if v == max(hourly)] if hourly else None,
    )


def review_zone(z):
    rooms = z["rooms"]
    q = total(rooms, "flow_m3h")
    missing = []
    issues = []
    secs = []
    margin = None
    if all(k in z for k in ["main_ms", "branch_ms", "height_mm", "widths_mm"]):
        # Reuse the installed sizing kernel. Handle a single room without a fictitious branch.
        if len(rooms) > 1:
            a = ducts(
                dict(
                    rooms=[
                        dict(name="R" + str(i + 1), flow_m3h=r["flow_m3h"]) for i, r in enumerate(rooms)
                    ],
                    **{k: z[k] for k in ["main_ms", "branch_ms", "height_mm", "widths_mm"]},
                )
            )
            secs = a["segments"]
            issues += a["review"]
        else:
            v = min(z["main_ms"], z["branch_ms"])
            h = z["height_mm"]
            w = next((n for n in sorted(z["widths_mm"]) if n * h * 3600 * v >= q * 1e6), None)
            require(w is not None, "单室候选宽度不足")
            secs = [
                dict(
                    id="S1",
                    width_mm=w,
                    height_mm=h,
                    flow_m3h=q,
                    actual_ms=round(q * 1e6 / 3600 / w / h, 4),
                )
            ]
    else:
        missing.append("断面候选/限速/净高未齐")
    neck = None
    if "throat_mm" in z:
        x, y = z["throat_mm"]
        neck = q * 1e6 / (3600 * x * y)
        if "main_ms" in z and neck > z["main_ms"]:
            issues.append("设备短接超过本次干管试算限速，需重核实际接口")
        if "main_ms" not in z:
            missing.append("短接未给比较限速")
    else:
        missing.append("机组接管净尺寸")
    required = max(r["path_pa"] for r in rooms) if all("path_pa" in r for r in rooms) else None
    if required is not None and "available_pa" in z:
        margin = round(z["available_pa"] - required, 4)
        if margin < 0:
            issues.append("最不利路径静压不足")
    else:
        missing.append("各完整路径阻力或同档可用静压")
    for k, req, label in [
        ("rated_m3h", q, "额定风量"),
        ("available_kw", z.get("required_kw"), "同工况冷量"),
    ]:
        if k not in z or req is None:
            missing.append(label)
        elif z[k] < req:
            issues.append(label + "不足")
    missing_air = {
        field: [r["id"] for r in rooms if field not in r] for field in ("fresh_m3h", "exhaust_m3h")
    }
    if missing_air["fresh_m3h"]:
        missing.append("独立新风需求")
    if missing_air["exhaust_m3h"]:
        missing.append("排出及转移风量，回流平衡待核")
    for r in rooms:
        if "fresh_m3h" in r and "exhaust_m3h" in r and r["flow_m3h"] + r["fresh_m3h"] < r["exhaust_m3h"]:
            issues.append(r["id"] + " 需核转移补风")
    if not all("terminals" in r for r in rooms):
        missing.append("完整分风定位")
    if not all("hourly_kw" in r for r in rooms):
        missing.append("房间同日逐时负荷")
    if "allowance_m3h" not in z or "water_dn" not in z:
        missing.append("水侧预留量或管径")
    if "equipment_mm" not in z:
        missing.append("设备定位")
    return dict(
        zone=z["id"],
        room_order=[r["id"] for r in rooms],
        flow_m3h=q,
        fresh_m3h=total(rooms, "fresh_m3h"),
        missing_air_by_field=missing_air,
        water_dn=z.get("water_dn"),
        allowance_m3h=z.get("allowance_m3h"),
        throat_ms=round(neck, 4) if neck is not None else None,
        segments=secs,
        required_pa=required,
        margin_pa=margin,
        issues=issues,
        missing=missing,
    )


def review(master):
    m = parse(master)
    rows = [review_zone(z) for z in m["zones"]]
    out = summarize(m)
    out["zones"] = [
        {**r, "segments": [s["width_mm"] for s in r["segments"] if s["id"].startswith("S")]} for r in rows
    ]
    out["unresolved"] = [r["zone"] for r in rows if r["issues"] or r["missing"]]
    out["scope"] = (
        "输入校核，不是现场或设备批准。segments 为顺序主路径候选净宽 mm，不含短接；仅全层房间逐时数据齐备才返回房间合计峰值；回流、选型、消防、净空另核。"
    )
    return out


def plan(master, zone):
    m = parse(master)
    key = short_id(zone)
    z = next((x for x in m["zones"] if x["id"] == key), None)
    require(z is not None, "分区不存在")
    r = review_zone(z)
    origin = xyz(m["origin_mm"]) if "origin_mm" in m else None

    def transform(p):
        return [round(a + b, 6) for a, b in zip(xyz(p), origin)] if p is not None and origin else None

    pts = [
        dict(room=x["id"], flow_m3h=t["flow_m3h"], point_wcs_mm=transform(t["point_mm"]))
        for x in z["rooms"]
        for t in x.get("terminals", [])
    ]
    blocked = []
    for v, label in [
        (origin, "原点"),
        (m.get("source_sha256"), "底图指纹"),
        (z.get("equipment_mm"), "设备基点"),
        (r["segments"], "断面"),
        (all("terminals" in x for x in z["rooms"]), "各房分风点"),
    ]:
        if not v:
            blocked.append(label)
    return dict(
        **r,
        revision=m["revision"],
        project=m["project"],
        floor=m["floor"],
        source_sha256=m.get("source_sha256"),
        equipment_wcs_mm=transform(z.get("equipment_mm")),
        terminals=pts,
        room_air=[
            dict(
                room=x["id"],
                circulation_m3h=x["flow_m3h"],
                fresh_m3h=x.get("fresh_m3h"),
                exhaust_m3h=x.get("exhaust_m3h"),
            )
            for x in z["rooms"]
        ],
        missing_for_layout=blocked,
        layout_inputs_complete=not blocked,
        engineering_clearance=False,
        execution=False,
        scope="定位输入齐备不代表允许实施或设计合格。仅纯平移毫米坐标与预选断面。点为设备基点和分风定位，不是端口或自动路由；旋转、比例、标高、梁底和回流另核。不含可执行命令。",
    )


def diff(before, after):
    a, b = parse(before), parse(after)
    require(
        (a["project"], a["floor"]) == (b["project"], b["floor"]), "不能把不同项目或不同楼层当成同版本"
    )

    def index(m):
        zones = {z["id"]: z for z in m["zones"]}
        sets = {g: frozenset(r["id"] for r in z["rooms"]) for g, z in zones.items()}
        rooms = {r["id"]: (g, r) for g, z in zones.items() for r in z["rooms"]}
        return zones, sets, rooms

    za, sa, ra = index(a)
    zb, sb, rb = index(b)
    changes = []
    zrows = []
    for rid in sorted(ra.keys() | rb.keys()):
        x, old = ra.get(rid, (None, {}))
        y, cur = rb.get(rid, (None, {}))
        fields = {}
        if sa.get(x) != sb.get(y):
            fields["served_group"] = [x, y]
        for k in sorted((old.keys() | cur.keys()) - {"id"}):
            if old.get(k) != cur.get(k):
                fields[k] = (
                    [old.get(k), cur.get(k)]
                    if k not in ("terminals", "hourly_kw")
                    else "changed_or_missing"
                )
        if fields:
            changes.append(dict(room=rid, fields=fields))
    for x, s in sa.items():
        targets = sorted(y for y, t in sb.items() if t & s)
        y = next((n for n in targets if s == sb[n]), None)
        left = za[x]
        right = zb.get(y, {})
        delta = (
            {
                k: [left.get(k), right.get(k)]
                for k in sorted((left.keys() | right.keys()) - {"id", "rooms"})
                if left.get(k) != right.get(k)
            }
            if y
            else None
        )
        zrows.append(
            dict(
                before=x,
                after=targets,
                match="same_rooms" if y else "repartitioned_or_removed",
                flow_m3h=[
                    total(left["rooms"], "flow_m3h"),
                    total(right["rooms"], "flow_m3h") if y else None,
                ],
                changed=delta,
                order_changed=([r["id"] for r in left["rooms"]] != [r["id"] for r in right["rooms"]])
                if y
                else None,
            )
        )
    return dict(
        before=summarize(a),
        after=summarize(b),
        basis={k: [a.get(k), b.get(k)] for k in ("source_sha256", "origin_mm") if a.get(k) != b.get(k)},
        added_rooms=sorted(rb.keys() - ra.keys()),
        removed_rooms=sorted(ra.keys() - rb.keys()),
        added_zones=sorted(z for z, t in sb.items() if not t & ra.keys()),
        zone_mapping=zrows,
        flow_changed_rooms=sorted(
            r for r in ra.keys() & rb.keys() if ra[r][1]["flow_m3h"] != rb[r][1]["flow_m3h"]
        ),
        changed_room_count=len(changes),
        room_changes=changes[:50],
        truncated=len(changes) > 50,
        scope="按同项目、同层的稳定房号集合比对。分拆不强配，缺值与零不同。先确认基准再同步，不回写原台账。",
    )
