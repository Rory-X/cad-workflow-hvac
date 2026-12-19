"""Cross-check a floor ledger against measured handles and screen same-duty equipment data. Never auto-approve."""

import math
from eng import require
from hvac_stage.floor import parse, summarize, review_zone
from hvac_stage.store import short_id, closed, number
from t30_local.model import fingerprint
from .air import network, velocity, TOL


def verify_floor(m):
    require(m["source"] == "gz-5f-h10", "仅此登记图有配套同版楼层账")
    floor = parse({"case": "gz-5f-h10"})
    zones = []
    rows = m["rows"]
    fr = m["frame"]
    origin = floor["origin_mm"]

    def wcs(pt):
        return [round(t + d, 5) for t, d in zip(pt, origin, strict=True)]

    for z in floor["zones"]:
        key = z["id"]
        net = network(m, key)
        rep = net["report"]
        root = rep["root"]
        fcu = fr[root]
        problems = []
        matches = []
        design = review_zone(z)
        require(fcu["kind"] == "fcu", "缺盘管")
        refs = {}
        for h in rep["terminals"]:
            refs.setdefault(rows[h]["room_id"], set()).add(h)
        require(set(refs) == {r["id"] for r in z["rooms"]}, "房号或归区冲突")
        for r in z["rooms"]:
            keys = refs[r["id"]]
            require(len(keys) == len(r["terminals"]), "房间风口个数冲突 " + r["id"])
            actual = math.fsum(fr[k]["fields"]["R27"] for k in keys)
            if actual != r["flow_m3h"]:
                problems.append(r["id"] + " 房间风量合计不一致")
            for terminal in r["terminals"]:
                pos = wcs(terminal["point_mm"])
                near = [k for k in keys if math.dist(pos, fr[k]["geometry"]["PT0"]) <= TOL]
                require(len(near) == 1, "位置未唯一对应 " + r["id"])
                h = near[0]
                keys.remove(h)
                v = fr[h]
                distance = math.dist(pos, v["geometry"]["PT0"])
                if terminal["flow_m3h"] != v["fields"]["R27"]:
                    problems.append(r["id"] + " " + h + " 末端风量不一致")
                matches.append(
                    dict(
                        room=r["id"],
                        terminal=h,
                        flow_m3h=v["fields"]["R27"],
                        delta_xyz_mm=round(distance, 4),
                        last_duct=rep["terminals"][h]["ducts"][-1],
                    )
                )
        offset = round(math.dist(wcs(z["equipment_mm"]), fcu["geometry"]["PT0"]), 4)
        if offset > TOL:
            problems.append("盘管基点偏差，核几何中心与定位约定")
        neck = next(k for k in net["order"] if k in net["ducts"])
        duct = fr[neck]["fields"]
        air = rep["total_m3h"]
        if air != z["design_m3h"] or [duct["R2"], duct["R3"]] != z["throat_mm"]:
            problems.append("总风量或设备接口与台账不符")
        water = {
            s: dict(handle=fcu["ports"][s], dn=fr[fcu["ports"][s]]["fields"]["DNDIAMETER"])
            for s in ("2", "3")
        }
        if any(r["dn"] != z["water_dn"] for r in water.values()):
            problems.append("水口所指管径不同")
        curve = [
            round(math.fsum(row), 6) for row in zip(*(r["hourly_kw"] for r in z["rooms"]), strict=True)
        ]
        suggested_label = f"{fcu['fields']['S5']} | 送风 {air:g} m³/h | 供回 DN{water['2']['dn']:g}/DN{water['3']['dn']:g} | 未选型"
        zones.append(
            dict(
                zone=key,
                handle=root,
                base_delta_mm=offset,
                water=water,
                terminals=matches,
                flow_m3h=air,
                fresh_m3h=design["fresh_m3h"],
                room_peak_kw=max(curve),
                hours=[n for n, v in enumerate(curve) if v == max(curve)],
                neck=neck,
                throat_ms=velocity(air, duct["R2"], duct["R3"]),
                throat_screen_ms=z["main_ms"],
                label_candidate=suggested_label,
                mismatch=problems,
                issues=design["issues"],
                missing=design["missing"],
            )
        )
    return dict(
        source_sha256=m["sha256"],
        master_sha256=fingerprint(floor),
        summary=summarize(floor),
        zones=zones,
        engineering_clearance=False,
        scope="H10 房间逐时试算，不等于盘管选型冷量。设备代号为占位，文字仅为建议；不含地下车库、设备房防排烟或冷热源验算。",
    )


def shortlist(zone, duty, candidates):
    """Every performance rating must be supplied at the same condition, fan speed and operating point."""
    short_id(zone, "分区")
    closed(
        duty,
        [
            "condition",
            "air_m3h",
            "static_pa",
            "total_kw",
            "sensible_kw",
            "max_noise_db",
            "max_water_m3h",
            "max_water_pa",
            "space_mm",
        ],
    )
    short_id(duty["condition"], "工况编号")
    for k in (
        "air_m3h",
        "static_pa",
        "total_kw",
        "sensible_kw",
        "max_noise_db",
        "max_water_m3h",
        "max_water_pa",
    ):
        number(duty[k], k)
    require(duty["sensible_kw"] <= duty["total_kw"], "显冷量大于总冷量")

    def sizes(vec):
        require(type(vec) is list and len(vec) == 3, "需给含检修面的净长宽高")
        return [number(x, "净尺寸", 0, 100000) for x in vec]

    envelope = sizes(duty["space_mm"])
    require(type(candidates) is list and 1 <= len(candidates) <= 60, "逐档提供 1–60 条工况")
    seen = set()
    out = []
    for c in candidates:
        closed(
            c,
            ["model", "speed", "condition", "source_id"],
            [
                "air_m3h",
                "static_pa",
                "total_kw",
                "sensible_kw",
                "noise_db",
                "water_m3h",
                "water_pa",
                "envelope_mm",
                "power_w",
            ],
        )
        for k in ("model", "speed", "condition", "source_id"):
            short_id(c[k], k)
        key = tuple(c[k].casefold() for k in ("model", "speed", "condition"))
        require(key not in seen, "同机同档工况重复")
        seen.add(key)
        gap = []
        missing = []
        margin = {}
        same = c["condition"] == duty["condition"]
        for k in (
            "air_m3h",
            "static_pa",
            "total_kw",
            "sensible_kw",
            "noise_db",
            "water_m3h",
            "water_pa",
            "power_w",
        ):
            if k not in c:
                if k != "power_w":
                    missing.append(k)
                continue
            number(c[k], k)
            if not same or k == "power_w":
                continue
            diff = c[k] - duty[k] if k in duty else duty["max_" + k] - c[k]
            margin[k] = round(diff, 6)
            if diff < 0:
                gap.append(k)
        if "sensible_kw" in c and "total_kw" in c:
            require(c["sensible_kw"] <= c["total_kw"], "候选显冷量不合理")
        if "envelope_mm" not in c:
            missing.append("envelope_mm")
        elif any(x > y for x, y in zip(sizes(c["envelope_mm"]), envelope)):
            gap.append("envelope_mm")
        state = (
            "different_condition"
            if not same
            else "insufficient"
            if gap
            else "missing"
            if missing
            else "candidate"
        )
        out.append(
            dict(
                model=c["model"],
                speed=c["speed"],
                source_id=c["source_id"],
                condition=c["condition"],
                state=state,
                missing=missing,
                failed=gap,
                margin=margin,
                power_w=c.get("power_w"),
            )
        )
    eligible = [r for r in out if r["state"] == "candidate"]
    ranked = bool(eligible) and all(r["power_w"] is not None for r in eligible)
    if ranked:
        eligible.sort(key=lambda r: (r["power_w"], r["model"], r["speed"]))
    return dict(
        zone=zone,
        duty=duty,
        input_sha256=fingerprint([zone, duty, candidates]),
        comparison=out,
        shortlist=[(r["model"], r["speed"]) for r in eligible],
        ranked_by_w=ranked,
        engineering_clearance=False,
        scope="同工况同档实测或厂家数据由提供者核实；只有全部候选功率齐备才按同工况功率排序，不混用最大风量和最大静压。未判定风路平衡、声学、冷源、消防和签审。",
    )
