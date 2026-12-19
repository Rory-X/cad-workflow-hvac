"""Local changes as pure overlays. Recompute dependent sections, paths, loads, and clearance; never edit the base."""

from copy import deepcopy
import math
from eng import require
from hvac_stage.store import number, short_id, closed
from hvac_stage import floor
from t30_local.model import fingerprint, handle
from t30_engine import resize
from t30_disk import evidence, store
from . import study, space, bind


def projected(ctx, delta, water_basis=None):
    closed(delta, ["basis_id"], ["terminal_flows", "room_hourly_kw", "shrink"])
    short_id(delta["basis_id"], "变更来源")
    before = deepcopy(ctx["master"])
    alt = deepcopy(ctx)
    flows = delta.get("terminal_flows", {})
    profiles = delta.get("room_hourly_kw", {})
    shrink = delta.get("shrink", False)
    require(
        type(flows) is dict and type(profiles) is dict and type(shrink) is bool and (flows or profiles),
        "至少给出一项末端风量或房间逐时变更",
    )
    newflows = {handle(t): v for t, v in flows.items()}
    require(len(newflows) == len(flows) and set(newflows) <= ctx["outlets"].keys(), "风口不在本版或重复")
    for t, q in newflows.items():
        number(q, "末端风量", 0, 100000)
        require(round(q, 4) == q and abs(ctx["outlets"][t]["flow_m3h"] - q) > 1e-4, "无变化或精度过高")
    changes = {}
    blocked = []
    profile_keys = set()
    tags = {}
    ledger_edits = []
    space_changes = False
    for z in alt["master"]["zones"]:
        key = z["id"]
        group = alt["zones"][key]
        selected = {h: v for h, v in newflows.items() if ctx["outlets"][h]["zone"] == key}
        for r in z["rooms"]:
            rid = r["id"]
            profile_keys.add(rid)
            if rid in profiles:
                values = profiles[rid]
                require(
                    type(values) is list and len(values) == 24 and values != r.get("hourly_kw"),
                    "需要不同于原值的完整 24 小时序列",
                )
                for val in values:
                    number(val, "负荷 kW", 0, 1e7, True)
                r["hourly_kw"] = list(values)
            for t in selected:
                if ctx["outlets"][t]["room"] != rid:
                    continue
                p = ctx["ducts"][ctx["outlets"][t]["ducts"][-1]]
                entries = [
                    v
                    for v in r["terminals"]
                    if math.dist(
                        [x + y for x, y in zip(v["point_mm"], alt["master"]["origin_mm"], strict=True)],
                        ctx["outlets"][t]["terminal_wcs"],
                    )
                    <= 0.15
                ]
                require(len(entries) == 1 and t in p["terminals"], "风口位置已变化")
                entry = entries[0]
                diff = selected[t] - entry["flow_m3h"]
                entry["flow_m3h"] = selected[t]
                r["flow_m3h"] += diff
                alt["outlets"][t]["flow_m3h"] = selected[t]
        if selected:
            z["design_m3h"] = math.fsum(v["flow_m3h"] for v in z["rooms"])
            group["flow_m3h"] = z["design_m3h"]
            group["profile"] = bind.series([v.get("hourly_kw") for v in z["rooms"]])
            require(all(k in z for k in ("main_ms", "branch_ms", "widths_mm")), "缺候选宽度和限速")
            root = group["handle"]
            m, _, _ = evidence.projection_basis(store.load(ctx["source"], ctx["sha256"]))
            plan, frame = resize.draft(
                m, root, z["main_ms"], z["branch_ms"], z["widths_mm"], selected, shrink
            )
            require(abs(plan["after"]["total_m3h"] - group["flow_m3h"]) < 1e-5, "设备总量与预演不符")
            group["tees"] = plan["after"]["tees"]
            affected = []
            for item in plan["sizing"]:
                h = item["handle"]
                r = alt["ducts"][h]
                g = frame[h]["geometry"]
                a, b = g["START"], g["END"]
                q = math.fsum(alt["outlets"][t]["flow_m3h"] for t in r["terminals"])
                require(abs(q - item["flow_after"]) < 1e-5, "逐段风量复算不符")
                if r["width_mm"] != item["width_after"] or r["start"] != a or r["end"] != b:
                    space_changes = True
                if (
                    r["flow_m3h"] != q
                    or r["width_mm"] != item["width_after"]
                    or r["start"] != a
                    or r["end"] != b
                ):
                    affected.append(h)
                r.update(
                    start=a,
                    end=b,
                    flow_m3h=q,
                    width_mm=item["width_after"],
                    length_m=math.dist(a, b) / 1000,
                    section_basis="trial_projection",
                )
            affected_paths = sorted(
                t for t, r in ctx["outlets"].items() if set(r["ducts"]) & set(affected)
            )
            tags[key] = dict(
                fcu=root,
                flow_before=ctx["zones"][key]["flow_m3h"],
                flow_after=z["design_m3h"],
                native_changes=plan["edits"],
                lengths=plan["derived_lengths"],
                changed_ducts=affected,
                pressure_paths_to_revisit=affected_paths,
                required_review=plan["blocking"],
            )
            blocked.extend(plan["blocking"])
        elif set(group["room_ids"]) & profiles.keys():
            group["profile"] = bind.series([v.get("hourly_kw") for v in z["rooms"]])
    require(set(profiles) <= profile_keys, "房号不在基准")
    k = study.water_conversion(water_basis)
    for z in alt["master"]["zones"]:
        key = z["id"]
        group = alt["zones"][key]
        old = ctx["zones"][key]
        touched = bool(set(group["room_ids"]) & profiles.keys())
        if not touched:
            continue
        require(k is not None, "未提供水量换算条件，不能从负荷调整预留")
        require(group["profile"] is not None, "本区不是完整逐时数据")
        q = max(group["profile"]) * k
        require(q > 0, "零负荷不得自动撤去盘管")
        oldpeak = bind.peak(old["profile"])
        newpeak = bind.peak(group["profile"])
        ledger_edits.append(
            dict(
                zone=key,
                before=oldpeak,
                after=newpeak,
                allowance_before=old["allowance_m3h"],
                proposed_m3h=q,
            )
        )
        group["allowance_m3h"] = q
        z["allowance_m3h"] = q
    floor.parse(alt["master"])
    alt["summary"] = floor.summarize(alt["master"])
    alt["master_sha256"] = fingerprint(alt["master"])
    if "crosscheck" in alt:
        del alt["crosscheck"]
    for p in alt["pipes"].values():
        load = bind.series([alt["zones"][key]["profile"] for key in p["zones"]])
        prior = bind.series([ctx["zones"][key]["profile"] for key in p["zones"]])
        oa = [ctx["zones"][key]["allowance_m3h"] for key in p["zones"]]
        na = [alt["zones"][key]["allowance_m3h"] for key in p["zones"]]
        if load != prior or oa != na:
            changes[p["handle"]] = dict(
                service=p["service"],
                zones=p["zones"],
                before_peak=bind.peak(prior),
                after_peak=bind.peak(load),
                before_reserve=lossless(oa),
                after_reserve=lossless(na),
                dn_label=p["dn_label"],
            )
    require(ctx["master"] == before, "基准被改动")
    if profiles:
        blocked.append("新显潜热与同档设备性能、供回水口和压损需另核；水量只作不抵扣新风的建议")
    if flows:
        blocked.append("重新核共同控制、末端噪声、回流与选型；风量变化不直接改变水量")
    return alt, dict(
        devices=tags,
        cooling=ledger_edits,
        water_segments=changes,
        space_changed=space_changes,
        blocking=sorted(set(blocked)),
    )


def lossless(values):
    return math.fsum(values) if None not in values else None


def impact(ctx, delta, options=None):
    # Reject a partial use of old operating-point losses in a new scenario.
    params = study.prepare(ctx, options)
    before = study.evaluate(ctx, options)
    alt, notes = projected(ctx, delta, params.get("coolant"))
    after_options = {
        k: v for k, v in params.items() if k in ("coolant", "water", "air", "water_velocity_screen_ms")
    }
    after = study.evaluate(alt, after_options)

    def route_diff(t):
        a = before["air"]["paths"][t]
        b = after["air"]["paths"][t]
        return dict(
            terminal=t,
            room=b["room"],
            before_m3h=a["flow_m3h"],
            after_m3h=b["flow_m3h"],
            straight_before_pa=a["straight_pa"],
            straight_after_pa=b["straight_pa"],
        )

    traces = {
        z: [route_diff(t) for t in data["pressure_paths_to_revisit"]]
        for z, data in notes["devices"].items()
    }
    clearance = None
    if notes["space_changed"]:
        clearance = dict(
            before=space.screen(ctx, limit=3)["nearest_axis_per_zone"],
            after=space.screen(alt, limit=3)["nearest_axis_per_zone"],
        )
    return dict(
        source_sha256=ctx["sha256"],
        input_sha256=fingerprint(delta),
        before=before["study_sha256"],
        projected=after["study_sha256"],
        base=before["summary"],
        projected_summary=after["summary"],
        air_routes=traces,
        water_totals=after["water"]["totals"],
        clearance=clearance,
        **notes,
        can_write=False,
        scope="不改变原图与台账的条件预演；旧机组曲线与局部损失不自动迁移，未定型、未出图。",
    )
