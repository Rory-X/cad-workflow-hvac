"""Fixed-tree planning with monotone section constraints and a post-projection topology check."""

from collections import defaultdict
from copy import deepcopy
from fractions import Fraction
import math
from eng import require
from hvac_stage.store import number
from hvac_stage import floor
from t30_local.model import fingerprint
from t30_engine import air, resize
from t30_systems import study, space


def neck(ctx, zone, flow):
    unit = ctx["zones"][zone]
    h = unit["first_duct"]
    duct = ctx["ducts"][h]
    w = duct["width_mm"]
    ht = duct["height_mm"]
    v = duct["limit_ms"]
    require(v and w > 0 and ht > 0 and duct["role"] == "connection", "喉口或限速缺证")
    limit = round(v * ht * w * 3600 / 1e6, 7)
    return dict(
        handle=h,
        width_mm=w,
        height_mm=ht,
        limit_ms=v,
        capacity_m3h=limit,
        flow_m3h=flow,
        velocity_ms=air.velocity(flow, w, ht),
        excess_m3h=round(max(0, flow - limit), 6),
        required_area_m2=round(flow / 3600 / v, 7),
        min_width_at_height_mm=air.required(flow, v, ht),
        min_height_at_width_mm=air.required(flow, v, w),
        resize_allowed=False,
    )


def assign(ctx, zone, flows):
    unit = ctx["zones"][zone]
    require(type(flows) is dict and flows.keys() == set(unit["room_ids"]), "目标须逐房完整给出")
    rooms = defaultdict(list)
    targets = {}
    for h in unit["terminals"]:
        rooms[ctx["outlets"][h]["room"]].append(h)
    require(rooms.keys() == flows.keys(), "风口与分区不一致")
    for rid, value in flows.items():
        number(value, "房间风量", 0, 100000)
        require(round(value, 4) == value, "风量超过四位小数")
        ids = sorted(rooms[rid])
        existing = {h: Fraction(str(ctx["outlets"][h]["flow_m3h"])) for h in ids}
        total = sum(existing.values())
        units = Fraction(str(value)) * 10000
        require(units.denominator == 1 and units >= len(ids) and total > 0, "拆分精度不足")
        ideals = {h: units * existing[h] / total for h in ids}
        rounded = {h: int(v) for h, v in ideals.items()}
        points = {h: tuple(ctx["outlets"][h]["terminal_wcs"]) for h in ids}
        require(len(set(points.values())) == len(ids), "同一房间同点风口不自动分配")
        order = sorted(ids, key=lambda h: (-(ideals[h] - rounded[h]), points[h]))
        for h in order[: int(units) - sum(rounded.values())]:
            rounded[h] += 1
        require(min(rounded.values()) > 0 and sum(rounded.values()) == units, "不允许形成空风口")
        targets.update({h: t / 10000 for h, t in rounded.items()})
    require(math.fsum(targets.values()) <= 100000 and len(targets) <= 64, "超出分区试算范围")
    return dict(sorted(targets.items()))


def catalog_minimum(catalog, floor_width, edges, locked):
    """Least fixed point. Edges: destination width >= origin (+1 for a strict step)."""
    require(catalog.keys() == floor_width.keys() and set(locked) <= catalog.keys(), "截面约束表有误")
    chosen = {}
    revisions = []
    blocked = []
    for h, dims in sorted(catalog.items()):
        require(
            dims and all(type(x) is int and 0 < x <= 10000 for x in dims) and sorted(set(dims)) == dims,
            "净宽档无效",
        )
        if h in locked:
            require(dims == [locked[h]], "固定截面不得调整")
        width = next((x for x in dims if x >= floor_width[h]), None)
        if width is None:
            blocked.append(
                dict(
                    handle=h,
                    reason="locked_below_minimum" if h in locked else "no_width_in_catalog",
                    minimum=floor_width[h],
                    available=dims[-1],
                )
            )
            if h not in locked:
                return None, blocked, revisions
            width = locked[h]
        chosen[h] = width
    for _ in range(1 + sum(len(v) for v in catalog.values())):
        changed = False
        for source, dest, strict, reason, connector in edges:
            threshold = chosen[source] + int(strict)
            if chosen[dest] >= threshold:
                continue
            nxt = next((w for w in catalog[dest] if w >= threshold), None)
            if nxt is None:
                blocked.append(
                    dict(
                        handle=dest,
                        reason="coupling_no_solution",
                        minimum=threshold,
                        available=catalog[dest][-1],
                        induced_by=source,
                        constraint=reason,
                        connector=connector,
                    )
                )
                return None, blocked, revisions
            revisions.append(
                dict(
                    handle=dest,
                    previous=chosen[dest],
                    width=nxt,
                    induced_by=source,
                    constraint=reason,
                    connector=connector,
                )
            )
            chosen[dest] = nxt
            changed = True
        if not changed:
            return chosen, blocked, revisions
    raise ValueError("宽度约束未收敛")


def sizing(net, z, targets, shrink):
    rows = net["rows"]
    ducts = net["ducts"]
    widths = z["widths_mm"]
    require(type(shrink) is bool and set(targets) == set(net["paths"]), "本区风口未全覆盖")
    air.check_inputs(z["main_ms"], z["branch_ms"], widths, targets)
    require(len(ducts) <= 128 and all(len(net["loads"][h]) > 0 for h in ducts), "管网范围不符")
    root = next(h for h in net["order"] if h in ducts)
    fixed = {root: "equipment_throat"}
    edges = []
    parts = []
    dims = {}
    catalog = {}
    minima = {}
    locks = {}
    for h in sorted(ducts):
        w, ht = air.section(rows[h], "1")
        users = sorted(net["loads"][h])
        flow = round(math.fsum(targets[t] for t in users), 4)
        require(w == int(w) and ht == int(ht) and 0 < w <= 4000 and 0 < ht <= 4000, "仅整数毫米净尺寸")
        role = "connection" if h == root else "main" if len(users) > 1 else "branch"
        cap = z["branch_ms"] if role == "branch" else z["main_ms"]
        minima[h] = air.required(flow, cap, ht)
        dims[h] = dict(
            role=role,
            downstream=users,
            before_width=int(w),
            height_mm=int(ht),
            flow_m3h=flow,
            limit_ms=cap,
            min_width_mm=minima[h],
        )

    def relation(a, b, strict, reason, h):
        edges.append((a, b, strict, reason, h))

    for h in net["order"]:
        r = rows[h]
        kind = r["kind"]
        if kind not in air.PARTS:
            continue
        adjacent = {i: air.across(rows, h, i) for i in r["ports"]}
        slot = air.slot_for(r, net["parent"][h])
        up = adjacent[slot]
        down = [v for i, v in adjacent.items() if i != slot]
        require(
            len(set(adjacent.values())) == len(adjacent) and all(v in ducts for v in adjacent.values()),
            "管件邻接不明",
        )
        parts.append(dict(handle=h, kind=kind, inlet_slot=slot, inlet=up, outlets=down))
        if kind in ("tee", "elbow"):
            require(len({dims[i]["height_mm"] for i in adjacent.values()}) == 1, "三通和弯头暂限等高")
            a, b = adjacent["1"], adjacent["2"]
            relation(a, b, False, "equal_run", h)
            relation(b, a, False, "equal_run", h)
            if kind == "tee":
                relation(adjacent["3"], a, False, "side_within_run", h)
                for v in down:
                    relation(v, up, False, "no_widen_after_split", h)
        else:
            other = down[0]
            a = dims[up]
            b = dims[other]
            g = r["geometry"]
            span = math.dist(g["PT0"], g["PT2"])
            check = max(200, abs(a["before_width"] - b["before_width"]) * math.sqrt(3) / 2)
            if a["height_mm"] != b["height_mm"] or abs(span - check) > air.TOL:
                fixed.setdefault(up, "transition_needs_confirmation")
                fixed.setdefault(other, "transition_needs_confirmation")
                parts[-1]["constraints"] = "fixed_transition_no_family_assumption"
            else:
                relation(other, up, True, "retain_strict_reducer", h)
    for h, r in dims.items():
        old = r["before_width"]
        if h in fixed:
            catalog[h] = [old]
            locks[h] = old
        else:
            catalog[h] = sorted(set([old] + [x for x in widths if shrink or x >= old]))
    selected, blocked, revisions = catalog_minimum(catalog, minima, edges, locks)
    for h, r in dims.items():
        r["lock"] = fixed.get(h)
        r["candidate_width_mm"] = selected[h] if selected else None
        if selected:
            r["candidate_speed_ms"] = air.velocity(r["flow_m3h"], selected[h], r["height_mm"])
    return dict(
        sections=dims,
        components=parts,
        solution=selected,
        blocked=blocked,
        iterations=revisions,
        valid_section_screen=bool(selected) and not blocked,
    )


def exact(ctx, zone, flows, targets):
    # A single outlet edit is not an implicit request to redistribute its room total.
    unit = ctx["zones"][zone]
    require(
        type(flows) is dict
        and flows.keys() == set(unit["room_ids"])
        and type(targets) is dict
        and targets.keys() == set(unit["terminals"])
        and len(targets) <= 64,
        "房间或逐口量不全",
    )
    sums = defaultdict(Fraction)
    for h, q in targets.items():
        number(q, "风量", 0, 100000)
        require(round(q, 4) == q and ctx["outlets"][h]["zone"] == zone, "风量精度或分区不符")
        sums[ctx["outlets"][h]["room"]] += Fraction(str(q))
    for i, q in flows.items():
        number(q, "房间总量", 0, 100000)
        require(Fraction(str(q)) == sums[i], "逐室逐口不守恒")
    require(sum(sums.values()) <= 100000 and sums.keys() == flows.keys(), "分区风量超限")
    return dict(sorted(targets.items()))


def overlay(ctx, m, zone, flows, shrink, *, terminal_override=None):
    """Conserve room and terminal flows; never project a changed water or equipment connection."""
    unit = ctx["zones"][zone]
    root = unit["handle"]
    net = air.network(m, root)
    targets = (
        assign(ctx, zone, flows)
        if terminal_override is None
        else exact(ctx, zone, flows, terminal_override)
    )
    require(
        set(net["paths"]) == set(targets)
        and all(net["paths"][h] + [h] == ctx["outlets"][h]["route"] for h in targets),
        "台账到端口路径变化",
    )
    z = next(x for x in ctx["master"]["zones"] if x["id"] == zone)
    require({"main_ms", "branch_ms", "widths_mm"} <= z.keys(), "缺净宽档或限速")
    design = sizing(net, z, targets, shrink)
    total = math.fsum(targets.values())
    throat = neck(ctx, zone, total)
    base = dict(
        zone=zone,
        fcu=root,
        room_flows=flows,
        terminal_flows=targets,
        throat=throat,
        layout=design,
        geometry_blocking=[],
        validated_geometry=False,
        inferred_sections=True,
        water_change=False,
        labels_verified=False,
        can_write=False,
    )
    if not design["solution"]:
        return None, base, None
    frame = deepcopy(m["frame"])
    alerts = []
    for t, val in targets.items():
        frame[t]["fields"]["R27"] = val
    for h, r in design["sections"].items():
        frame[h]["fields"].update(R27=r["flow_m3h"], R2=float(r["candidate_width_mm"]))
    try:
        resize.project(net, frame, alerts)
        for comp in design["components"]:
            h = comp["handle"]
            r = frame[h]
            g = r["geometry"]
            if comp["kind"] == "reducer" and g != m["frame"][h]["geometry"]:
                g0 = m["frame"][h]["geometry"]
                oldspan = math.dist(g0["PT0"], g0["PT2"])
                current = r["fields"].get("R28")
                require(current is not None and abs(oldspan - current) < air.TOL, "变径长度字段不一致")
                r["fields"]["R28"] = round(math.dist(g["PT0"], g["PT2"]), 6)
        after = air.network(m, root, frame)
        require(
            after["paths"] == net["paths"]
            and after["loads"] == net["loads"]
            and after["parent"] == net["parent"]
            and abs(after["report"]["total_m3h"] - total) < 1e-5,
            "投影路径或风量变化异常",
        )
    except ValueError as exc:
        return None, base | dict(geometry_blocking=alerts + [str(exc)[:140]]), None
    if alerts:
        return None, base | dict(geometry_blocking=alerts), None
    delta = resize.fields_delta(m["frame"], frame)
    require(
        all(
            r["handle"] in net["rows"]
            and r["kind"] in ("duct", "tee", "elbow", "flange", "terminal", "reducer")
            for r in delta
        ),
        "越出分区、设备或水路被改变",
    )
    alt = deepcopy(ctx)
    alt.pop("crosscheck", None)
    u = alt["zones"][zone]
    u["flow_m3h"] = total
    u["tees"] = after["report"]["tees"]
    zn = next(v for v in alt["master"]["zones"] if v["id"] == zone)
    if zn["design_m3h"] != total:
        zn["design_m3h"] = float(total)
    origin = alt["master"]["origin_mm"]
    covered = set()
    for room in zn["rooms"]:
        rid = room["id"]
        if room["flow_m3h"] != flows[rid]:
            room["flow_m3h"] = float(flows[rid])
        for obj in room["terminals"]:
            pt = [a + b for a, b in zip(origin, obj["point_mm"], strict=True)]
            candidates = [
                h
                for h in targets
                if alt["outlets"][h]["room"] == rid
                and math.dist(alt["outlets"][h]["terminal_wcs"], pt) <= 0.15
            ]
            require(len(candidates) == 1 and candidates[0] not in covered, "末端坐标不唯一")
            h = candidates[0]
            covered.add(h)
            if obj["flow_m3h"] != targets[h]:
                obj["flow_m3h"] = float(targets[h])
            alt["outlets"][h]["flow_m3h"] = targets[h]
        require(abs(sum(o["flow_m3h"] for o in room["terminals"]) - flows[rid]) < 1e-5, "风量分配误差")
    require(covered == set(targets), "风口覆盖错误")
    for h, r in design["sections"].items():
        d = alt["ducts"][h]
        g = frame[h]["geometry"]
        a, b = g["START"], g["END"]
        require(
            d["zone"] == zone
            and d["role"] == r["role"]
            and d["terminals"] == r["downstream"]
            and d["height_mm"] == r["height_mm"],
            "分段下游或限速类别不一致",
        )
        d.update(
            start=a,
            end=b,
            length_m=math.dist(a, b) / 1000,
            width_mm=r["candidate_width_mm"],
            flow_m3h=r["flow_m3h"],
            section_basis="hypothesis_from_neighbours",
        )
    floor.parse(alt["master"])
    alt["summary"] = floor.summarize(alt["master"])
    alt["master_sha256"] = fingerprint(alt["master"])
    require(
        alt["pipes"] == ctx["pipes"]
        and alt["water_paths"] == ctx["water_paths"]
        and alt["zones"][zone]["allowance_m3h"] == unit["allowance_m3h"],
        "水系统被附带改变",
    )
    base.update(
        validated_geometry=True,
        changes=delta,
        projected_master_sha256=alt["master_sha256"],
        projected_frame_sha256=fingerprint(frame),
        after=after["report"],
    )
    return alt, base, after


def routes(alt, zone, params):
    air_info = study.air_side(alt, dict(air=params.get("air"), fan={}, air_extra={}))
    selected = alt["zones"][zone]["terminals"]
    return dict(
        ducts={h: v for h, v in air_info["ducts"].items() if v["zone"] == zone},
        paths={t: air_info["paths"][t] for t in selected},
        pressure=air_info["pressure"][zone],
        nearest_axis=space.screen(alt, limit=1)["nearest_axis_per_zone"][zone],
    )
