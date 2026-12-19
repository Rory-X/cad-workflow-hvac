"""Tie the reconstructed topology to the ledger, actual pressure-event directions, and unverified labels."""

from copy import deepcopy
import math
import re
from eng import require
from hvac_stage import floor
from t30_local.model import fingerprint as fp
from t30_systems import bind, study, space
from t30_multizone import analysis, pressure, project, handoff
from t30_engine import versions, resize, air


def rebuild_context(s, net, frame, targets, plan, sections):
    root = plan["root"]
    zone = plan["zone"]
    ctx = s.floor
    if ctx is None:
        alt = dict(ducts={}, outlets={}, zones={zone: dict(handle=root, terminals=sorted(targets))})
    else:
        alt = deepcopy(ctx)
        alt.pop("crosscheck", None)
        alt["ducts"] = {k: v for k, v in alt["ducts"].items() if v["zone"] != zone or k in net["ducts"]}
    unit = alt["zones"][zone]
    unit.update(flow_m3h=net["report"]["total_m3h"], tees=net["report"]["tees"])
    for h in sorted(net["ducts"]):
        ref = sections[h]
        f = frame[h]["fields"]
        g = frame[h]["geometry"]
        a, b = g["START"], g["END"]
        role = ref["role"]
        users = sorted(net["loads"][h])
        limit = ref["limit_ms"]
        if ctx:
            d = ctx["ducts"][h]
            require(
                (d["role"], d["limit_ms"], d["terminals"]) == (role, limit, users),
                "角色、限速或下游房间变化",
            )
        segment = alt["ducts"].setdefault(h, {})
        segment.update(
            handle=h,
            zone=zone,
            role=role,
            terminals=users,
            limit_ms=limit,
            flow_m3h=f["R27"],
            width_mm=f["R2"],
            height_mm=f["R3"],
            start=a,
            end=b,
            length_m=math.dist(a, b) / 1000,
            section_basis="hypothetical_after_contraction",
        )
    for t, path in sorted(net["paths"].items()):
        d = alt["outlets"].setdefault(t, {})
        if not ctx:
            rooms = s.objects[t]["rooms"]
            d["room"] = rooms[0] if len(rooms) == 1 else None
        d.update(
            zone=zone,
            terminal=t,
            flow_m3h=targets[t],
            terminal_wcs=frame[t]["geometry"]["PT0"],
            ducts=[h for h in path if h in net["ducts"]],
            parts=[h for h in path if frame[h]["kind"] not in ("duct", "fcu")],
            route=path + [t],
        )
    if not ctx:
        return alt
    master = alt["master"]
    z = next(z for z in master["zones"] if z["id"] == zone)
    z["design_m3h"] = unit["flow_m3h"]
    flows = plan["room_flows"]
    project.exact(ctx, zone, flows, targets)
    seen = set()
    for r in z["rooms"]:
        rid = r["id"]
        r["flow_m3h"] = flows[rid]
        for point in r["terminals"]:
            pt = [a + b for a, b in zip(master["origin_mm"], point["point_mm"], strict=True)]
            choices = [
                t
                for t in targets
                if alt["outlets"][t]["room"] == rid
                and math.dist(alt["outlets"][t]["terminal_wcs"], pt) <= air.TOL
            ]
            require(len(choices) == 1 and choices[0] not in seen, "台账末端不唯一")
            seen.add(choices[0])
            point["flow_m3h"] = targets[choices[0]]
    require(seen == targets.keys(), "末端缺口")
    floor.parse(master)
    alt.update(summary=floor.summarize(master), master_sha256=fp(master))
    require(
        ctx["water_paths"] == alt["water_paths"]
        and ctx["pipes"] == alt["pipes"]
        and all(
            ctx["zones"][k]["allowance_m3h"] == v["allowance_m3h"] for k, v in alt["zones"].items()
        ),
        "水系统变化",
    )
    return alt


def paths(alt, zone, params):
    info = study.air_side(alt, dict(air=params.get("air"), fan={}, air_extra={}))
    trial = dict(
        ducts={h: r for h, r in info["ducts"].items() if r["zone"] == zone},
        paths={k: info["paths"][k] for k in alt["zones"][zone]["terminals"]},
        pressure=info["pressure"][zone],
        nearest_axis=None,
    )
    require(not any(a["velocity_exceeds"] for a in trial["ducts"].values()), "投影后仍超速")
    if "pipes" in alt:
        trial["nearest_axis"] = space.screen(alt, limit=1)["nearest_axis_per_zone"][zone]
    return trial, info["properties"]


def longest(items, ducts, throat):
    by_route = {}
    for h, p in sorted(items.items()):
        spans = [ducts[k] for k in p["ducts"] if k != throat]
        if not spans:
            return None
        seq = []
        for d in spans:
            size = [int(d["width_mm"]), int(d["height_mm"])]
            if not seq or seq[-1] != size:
                seq.append(size)
        by_route[h] = dict(length_m=round(math.fsum(r["length_m"] for r in spans), 6), sections=seq)
    maximum = max(p["length_m"] for p in by_route.values())
    tied = {h: p for h, p in by_route.items() if maximum - p["length_m"] <= 0.00015}
    seq = next(iter(tied.values()))["sections"]
    caption = None
    if all(v["sections"] == seq for v in tied.values()) and len({v[1] for v in seq}) == 1:
        caption = " / ".join(str(v[0]) for v in seq) + "  x " + str(seq[0][1])
    return dict(
        terminals=sorted(tied), length_m=maximum, caption=caption, sections=seq if caption else None
    )


def schedule(s, alt, zone):
    require(s.source == bind.H10 and s.sha == bind.H10_SHA and s.master is None, "仅限冻结版")
    texts = [r for r in s.top["rows"].values() if r["kind"] == "text" and r["layer"].startswith("H10-")]
    marks = [
        r for r in texts if r["layer"] == "H10-机组" and r["point"][0] == 6051700 and r["text"] == zone
    ]
    require(len(marks) == 1, "设备表分区不唯一")
    rows = [
        r
        for r in texts
        if r["layer"] == "H10-表格"
        and r["point"] == [6094300, marks[0]["point"][1], 0]
        and re.fullmatch(r"\d+( / \d+)*  x \d+", r["text"])
    ]
    require(len(rows) == 1, "主路径栏不唯一")
    row = rows[0]
    before, after = [
        longest(
            {k: c["outlets"][k] for k in c["zones"][zone]["terminals"]},
            c["ducts"],
            c["zones"][zone]["first_duct"],
        )
        for c in (s.floor, alt)
    ]
    ok = bool(before and before["caption"] == row["text"])
    new = after["caption"] if ok and after else None
    return dict(
        handle=row["handle"],
        original=row["text"],
        before=before,
        after=after,
        original_matches_rule=ok,
        possible_revision=new if new != row["text"] else None,
        rule="按排除首短接后的直管合计长度取最长，连续等尺寸去重；并列且不同则不推。未核表格真实关联，不代表最不利压损路径。",
        verified=False,
    )


def annotation(s, review, plan, alt, frame):
    affected = set(plan["removed"]) | set(plan["changed"])
    raw = review["labels"]
    flow = raw["ordinary"]
    result = dict(
        flow_only=flow,
        reference_count=raw["professional_count"],
        ordinary_size_candidates=None,
        main_schedule=None,
        registered_combined=None,
        automatic_changes=[],
        verified=False,
        part_of_intent=False,
    )
    if s.source == bind.H10 and s.master is None:
        hints = handoff.size_candidates(s.top, s.floor, plan)
        rows = hints["candidates"]
        for row in rows:
            row["touched"] = [v["duct"] for v in row["candidates"] if v["duct"] in affected]
        result["ordinary_size_candidates"] = dict(
            checked=hints["checked"],
            attention=[r for r in rows if r["touched"]],
            unlocated=hints["unlocated"],
            ambiguous=hints["ambiguous"],
            scope=hints["scope"],
        )
        result["main_schedule"] = schedule(s, alt, plan["zone"])
    elif s.source in ("air-a", "air-b", "hydro") or s.source in versions.ALIAS:
        m = versions.source(s.source, s.sha)
        suggest = []
        for key, v in sorted(resize.label_map(m, frame).items()):
            require(not set(v["depends"]) & set(plan["removed"]), "已登记文字依赖删除段")
            old, new = v["before"], v["after"]
            if key == "4E" and "·" in old and "·" in new:
                new = old.rsplit("·", 1)[0] + "·" + new.rsplit("·", 1)[1]
            if old != new and set(v["depends"]) & affected:
                suggest.append(dict(handle=key, original=old, candidate=new, depends=v["depends"]))
        result["registered_combined"] = suggest
    result["scope"] = (
        "改量原建议与改接后尺寸建议不可叠加；无候选不说明没有普通字或尺寸。表格和图纸打印范围需独立复核。"
    )
    return result


def dependent(s, net, frame, review, res, plan):
    zone = plan["zone"]
    ctx = s.floor
    params = res["assumptions"] if ctx else plan["criteria"]
    targets = plan["terminal_flows"]
    alt = rebuild_context(s, net, frame, targets, plan, plan["layout"]["sections"])
    trial, properties = paths(alt, zone, params)
    plan["trial_air"] = trial
    plan["pressure_inventory"] = pressure.inventory(net, plan, trial["paths"], properties)
    plan["pressure_data_present"] = False
    plan["labels"] = annotation(s, review, plan, alt, frame)
    issues = ["not_reopened", "labels_pending", "product_pending"]
    if plan["obstacles"]["blocked"]:
        issues.append("obstacle_conflict")
    if not plan["obstacles"]["checked"]:
        issues.append("obstacles_missing")
    if trial["pressure"]["straight_only_max_pa"] is None:
        issues.append("missing_straight_losses")
    if ctx:
        plan.update(
            projected_master_sha256=alt["master_sha256"],
            baseline_master_sha256=ctx["master_sha256"],
            baseline_study_sha256=res["study_sha256"],
        )
        cfg = plan["analysis_options"]
        t = analysis.zone_control(ctx, res, cfg, zone, plan["step_m3h"])
        therm = analysis.thermal(alt, res, t, plan["room_flows"], zone)
        plan.update(
            thermal_input_mode=t["mode"],
            hourly_id=t["basis_id"],
            trial_thermal=therm,
            control_sha256=t["control_sha256"],
            water_boundary=review["advisory_plan"]["water_boundary"],
        )
        issues.extend(analysis.thermal_gaps(therm))
        if trial["nearest_axis"]["axis_vs_duct_mm"] <= 0:
            issues.append("water_axis_intersection")
        if plan["water_boundary"]["direction_review"]:
            issues.append("water_direction_unverified")
    else:
        issues.extend(["no_bound_load_or_hydronics", "return_not_checked"])
        plan.update(trial_thermal=None, water_boundary=None)
    plan["screen_blocking"] = sorted(set(issues))
    plan.pop("analysis_options", None)
    return alt
