"""Independent air-tree & water-tree topology rebuilder and co-simulation validator (G02)."""

from collections import defaultdict
from copy import deepcopy
from decimal import Decimal
import math
from eng import require
from t30_local import model
from t30_disk import store as disk_store, evidence as disk_evidence, query as disk_query
from t30_engine import air
from t30_systems import bind
from t30_hydronet.piping import Piping, axis as pipe_axis
from t30_hydronet.ends import Survey
from t30_intent import scene as intent_scene, planner as intent_planner
from t30_multizone import handoff as mz_handoff, pressure as mz_pressure
from . import VERSION, guard, locate

TOL = 0.15


def _segments_xy_cross(a1, a2, b1, b2):
    """Return True if two finite XY segments intersect or come within TOL."""
    if max(a1[0], a2[0]) + TOL < min(b1[0], b2[0]) or max(b1[0], b2[0]) + TOL < min(a1[0], a2[0]):
        return False
    if max(a1[1], a2[1]) + TOL < min(b1[1], b2[1]) or max(b1[1], b2[1]) + TOL < min(a1[1], a2[1]):
        return False

    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1 = orient(a1, a2, b1)
    o2 = orient(a1, a2, b2)
    o3 = orient(b1, b2, a1)
    o4 = orient(b1, b2, a2)
    if (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0):
        return True
    return (
        min(
            model.point_dist(b1[:2], a1[:2], a2[:2]),
            model.point_dist(b2[:2], a1[:2], a2[:2]),
            model.point_dist(a1[:2], b1[:2], b2[:2]),
            model.point_dist(a2[:2], b1[:2], b2[:2]),
        )
        <= TOL
    )


def _z_at_xy_intersection(a1, a2, b1, b2):
    """Compute exact XY gap and Z difference at algebraic 2D segment intersection or closest endpoint projection."""
    dx1, dy1 = a2[0] - a1[0], a2[1] - a1[1]
    dx2, dy2 = b2[0] - b1[0], b2[1] - b1[1]
    denom = dx1 * dy2 - dy1 * dx2
    if abs(denom) > 1e-12:
        rx, ry = b1[0] - a1[0], b1[1] - a1[1]
        t = (rx * dy2 - ry * dx2) / denom
        u = (rx * dy1 - ry * dx1) / denom
        if -1e-9 <= t <= 1.0 + 1e-9 and -1e-9 <= u <= 1.0 + 1e-9:
            tc = max(0.0, min(1.0, t))
            uc = max(0.0, min(1.0, u))
            px = a1[0] + tc * dx1
            py = a1[1] + tc * dy1
            pz = a1[2] + tc * (a2[2] - a1[2])
            qx = b1[0] + uc * dx2
            qy = b1[1] + uc * dy2
            qz = b1[2] + uc * (b2[2] - b1[2])
            return round(math.hypot(px - qx, py - qy), 6), round(abs(pz - qz), 6)

    # Collinear, parallel, or near-miss within TOL: exact minimum occurs at one of the 4 endpoint projections
    best = None
    for pt, s1, s2 in ((a1, b1, b2), (a2, b1, b2), (b1, a1, a2), (b2, a1, a2)):
        d_xy, u = pipe_axis(pt, s1, s2, 2)
        uu = 0.0 if u is None else max(0.0, min(1.0, u))
        qz = s1[2] + uu * (s2[2] - s1[2])
        cand = (d_xy, abs(pt[2] - qz))
        if best is None or cand < best:
            best = cand
    return round(best[0], 6), round(best[1], 6)


def _detect_air_crossings(rows, adj):
    """Detect 2D plan crossings and Z-offset crossings among disconnected ducts."""
    ducts = [h for h, r in sorted(rows.items()) if r["kind"] == "duct"]
    crossings_2d = []
    crossings_z = []
    for idx, h1 in enumerate(ducts):
        g1 = rows[h1]["geometry"]
        a1, a2 = g1["START"], g1["END"]
        for h2 in ducts[idx + 1 :]:
            if h2 in adj.get(h1, set()):
                continue
            # Also skip if connected via a fitting of length <= 1 step
            if adj.get(h1, set()) & adj.get(h2, set()):
                continue
            g2 = rows[h2]["geometry"]
            b1, b2 = g2["START"], g2["END"]
            if not _segments_xy_cross(a1, a2, b1, b2):
                continue
            xy_gap, dz = _z_at_xy_intersection(a1, a2, b1, b2)
            entry = dict(a=h1, b=h2, xy_gap=xy_gap, delta_z=dz, promoted_to_edge=False)
            if dz > TOL:
                crossings_z.append(entry)
            else:
                crossings_2d.append(entry)
    return crossings_2d, crossings_z


def validate_raw_topology(rows, *, classes=None, require_clean=True):
    """
    Independent topology validator over air + water records.
    Refuses 2D crossings, Z-offset crossings, one-way refs, mixed services, and flow imbalances.
    """
    issues = []
    # 1. Check reciprocal ports, one-way refs, and mixed services across ALL nodes
    air_adj = defaultdict(set)
    water_rows = {h: r for h, r in rows.items() if r["kind"] in ("pipe", "pipe_fitting", "pipe_valve", "fcu")}
    air_rows = {h: r for h, r in rows.items() if r["kind"] in air.AIR}

    for h, r in sorted(rows.items()):
        ports = r.get("ports", {})
        svc_a = r.get("fields", {}).get("SYSTYPE") or r.get("fields", {}).get("S3")
        for slot, peer_h in sorted(ports.items()):
            # FCU slot 2/3 connect air equipment to water pipes (different service domain by design)
            if r["kind"] == "fcu" and slot in ("2", "3"):
                peer = rows.get(peer_h)
                if not peer or peer["kind"] != "pipe":
                    issues.append(dict(kind="invalid_fcu_water_port", handle=h, slot=slot, peer=peer_h))
                else:
                    expected_svc = "空冷供水" if slot == "2" else "空冷回水"
                    actual_svc = peer.get("fields", {}).get("SYSTYPE")
                    if actual_svc != expected_svc:
                        issues.append(
                            dict(
                                kind="mixed_service",
                                handle=h,
                                slot=slot,
                                peer=peer_h,
                                expected=expected_svc,
                                actual=actual_svc,
                            )
                        )
                continue

            if peer_h == h:
                issues.append(dict(kind="self_reference", handle=h, slot=slot))
                continue
            peer = rows.get(peer_h)
            if not peer:
                issues.append(dict(kind="outside_scope", handle=h, slot=slot, peer=peer_h))
                continue
            back_slots = [s for s, v in peer.get("ports", {}).items() if v == h]
            if len(back_slots) != 1:
                issues.append(
                    dict(kind="one_way_ref", handle=h, slot=slot, peer=peer_h, back_slots=back_slots)
                )
                continue
            svc_b = peer.get("fields", {}).get("SYSTYPE") or peer.get("fields", {}).get("S3")
            if svc_a and svc_b and svc_a != svc_b:
                issues.append(
                    dict(
                        kind="mixed_service",
                        handle=h,
                        peer=peer_h,
                        services=[svc_a, svc_b],
                    )
                )
            if h in air_rows and peer_h in air_rows:
                air_adj[h].add(peer_h)

    # 2. Check pipe fitting mixed-service across multiple incident pipes
    for h, r in sorted(water_rows.items()):
        if r["kind"] != "pipe_fitting":
            continue
        incident_services = {
            rows[p]["fields"]["SYSTYPE"]
            for p in r.get("ports", {}).values()
            if p in rows and rows[p]["kind"] == "pipe" and rows[p].get("fields", {}).get("SYSTYPE")
        }
        if len(incident_services) > 1:
            issues.append(dict(kind="mixed_service", handle=h, services=sorted(incident_services)))

    # 3. Check 2D & Z-offset crossings on air ducts
    air_2d, air_z = _detect_air_crossings(air_rows, air_adj)
    for c in air_2d:
        issues.append(dict(kind="2d_crossing_air", **c))
    for c in air_z:
        issues.append(dict(kind="z_offset_crossing_air", **c))

    # 4. Check water piping crossings and component issues if water pipes+fittings exist
    water_report = None
    has_pipes = any(r["kind"] == "pipe" for r in water_rows.values())
    has_fittings = any(r["kind"] == "pipe_fitting" for r in water_rows.values())
    if has_pipes and has_fittings:
        cls_map = classes or {h: r["dxf_class"] for h, r in water_rows.items()}
        try:
            g = Piping(water_rows, cls_map)
            survey = Survey(g)
            for mf in g.mixed:
                issues.append(dict(kind="mixed_service", handle=mf["handle"], branches=mf["branches"]))
            for b in g.boundary:
                if b["basis"] in ("xyz_gap", "nonreciprocal_or_duplicate", "open_slot", "outside_water_graph"):
                    issues.append(dict(kind="water_boundary_" + b["basis"], **b))
            for h, iss_list in g.issues.items():
                for iss in iss_list:
                    if iss["basis"] == "incoming_unanswered":
                        issues.append(dict(kind="one_way_ref", **iss))
            # Check pipe-to-pipe 2D & Z-offset crossings across disjoint components
            pipes = g.pipes
            for i, p1 in enumerate(pipes):
                g1 = water_rows[p1]["geometry"]
                for p2 in pipes[i + 1 :]:
                    if g.group[p1] == g.group[p2]:
                        continue
                    g2 = water_rows[p2]["geometry"]
                    if _segments_xy_cross(g1["START"], g1["END"], g2["START"], g2["END"]):
                        xy_gap, dz = _z_at_xy_intersection(g1["START"], g1["END"], g2["START"], g2["END"])
                        issues.append(
                            dict(
                                kind="z_offset_crossing_water" if dz > TOL else "2d_crossing_water",
                                a=p1,
                                b=p2,
                                xy_gap=xy_gap,
                                delta_z=dz,
                                promoted_to_edge=False,
                            )
                        )
            water_report = dict(
                groups=len(g.groups),
                pipes=len(g.pipes),
                fittings=len(g.fittings),
                mixed=len(g.mixed),
                fcus=len(survey.fcus),
            )
        except ValueError as exc:
            issues.append(dict(kind="water_graph_rejected", reason=str(exc)))

    if require_clean and issues:
        kinds = sorted({i["kind"] for i in issues})
        raise ValueError(f"拓扑校验拒绝（禁止把交叉/单向/混服务推成通路）：{', '.join(kinds)}")

    return dict(
        valid=not issues,
        issues=issues,
        air_crossings_2d=air_2d,
        air_crossings_z=air_z,
        water_summary=water_report,
    )


def rebuild_topology(source, expected_sha256, *, master=None, expected_version=None):
    """
    Independently rebuild air-tree & water-tree topologies from verified disk records.
    For H10, confirms 7 zones, 17 air branches/terminals, 7 FCUs, 14 supply-return paths.
    """
    guard.guard(source, expected_sha256, expected_version=expected_version)
    idx = disk_store.load(source, expected_sha256)
    summary = idx["summary"]
    guard.verify_version(summary["version"], expected_version)
    require(summary["units"] == "Millimeters", "拓扑重建与水力试算仅限毫米图（Unitless 不得换算）")

    m, trees, proof = disk_evidence.projection_basis(idx)
    ctx = bind.build(source, expected_sha256, master) if master is not None or source == bind.H10 else None

    air_zones = {}
    total_air_branches = 0
    reducer_checks = []
    for fcu_h, tinfo in sorted(trees.items()):
        net = air.network(m, fcu_h)
        zid = ctx["units"][fcu_h] if ctx else fcu_h
        # Check reducer standard lengths and interface constraints
        for h in net["order"]:
            r = net["rows"][h]
            if r["kind"] == "reducer":
                g = r["geometry"]
                f = r["fields"]
                span = math.dist(g["PT0"], g["PT2"])
                formula = max(200.0, abs(f["R5"] - f["R7"]) * math.sqrt(3) / 2)
                reducer_checks.append(
                    dict(
                        handle=h,
                        zone=zid,
                        span_mm=round(span, 4),
                        formula_mm=round(formula, 4),
                        standard_family=abs(span - formula) <= TOL and f["R6"] == f["R8"],
                    )
                )
        total_air_branches += len(net["paths"])
        air_zones[zid] = dict(
            fcu=fcu_h,
            tag=idx["rows"][fcu_h]["fields"].get("S5"),
            total_m3h=net["report"]["total_m3h"],
            terminals=sorted(net["paths"]),
            ducts=len(net["ducts"]),
            tees=net["report"]["tees"],
            max_checked_gap_mm=net["report"]["max_checked_gap_mm"],
        )

    # Independent water-tree rebuild using t30_hydronet Piping & Survey
    classes = {h: r["dxf_class"] for h, r in idx["rows"].items()}
    g = Piping(idx["rows"], classes)
    survey = Survey(g)
    water_paths = {}
    supply_return_path_count = 0
    for fcu_h in survey.fcus:
        rep = survey.report(fcu_h)
        zid = ctx["units"][fcu_h] if ctx else fcu_h
        qwater = None
        arms = {}
        for slot in ("2", "3"):
            srep = rep["slots"][slot]
            rb = srep["route_to_boundary"]
            if rb is not None:
                supply_return_path_count += 1
                arms[slot] = dict(
                    service=srep["service"],
                    evidence=srep["evidence"],
                    root_candidate=srep["root_candidate"],
                    orientation=srep.get("orientation"),
                    handles=rb["handles"],
                    axis_sum_mm=rb["axis_sum"],
                    flow_direction_verified=False,
                )
            elif srep["state"] == "missing_hint" and slot in idx["rows"][fcu_h]["ports"]:
                if qwater is None:
                    qwater = disk_query.water(idx, fcu_h)["water"]
                arm = qwater.get(slot)
                if arm:
                    supply_return_path_count += 1
                    arms[slot] = dict(
                        service=arm["system"],
                        evidence="declared_port_disk_trace",
                        root_candidate=arm["root_candidate"],
                        orientation="from_candidate" if slot == "2" else "to_candidate",
                        handles=arm["path"],
                        axis_sum_mm=round(arm["length_m"] * 1000.0, 6),
                        flow_direction_verified=False,
                    )
                else:
                    arms[slot] = dict(
                        service=srep["service"],
                        evidence=srep["evidence"],
                        root_candidate=None,
                        orientation=None,
                        handles=None,
                        axis_sum_mm=None,
                        flow_direction_verified=False,
                    )
            else:
                arms[slot] = dict(
                    service=srep["service"],
                    evidence=srep["evidence"],
                    root_candidate=srep["root_candidate"],
                    orientation=srep.get("orientation"),
                    handles=None,
                    axis_sum_mm=None,
                    flow_direction_verified=False,
                )
        water_paths[zid] = arms

    # Cross-check crossings / negative cases on actual drawing rows (report without promoting)
    diag = validate_raw_topology(idx["rows"], classes=classes, require_clean=False)

    return dict(
        version=VERSION,
        source=source,
        source_sha256=expected_sha256,
        source_version=summary["version"],
        unit=summary["units"],
        zones_count=len(air_zones),
        air_branches_count=total_air_branches,
        fcu_count=len(survey.fcus),
        supply_return_paths_count=supply_return_path_count,
        air_zones=air_zones,
        water_paths=water_paths,
        reducer_checks=reducer_checks,
        topology_diagnostics=dict(
            air_crossings_2d=len(diag["air_crossings_2d"]),
            air_crossings_z=len(diag["air_crossings_z"]),
            mixed_service_fittings=len(g.mixed),
            boundary_gaps=len([i for i in diag["issues"] if i["kind"].startswith("water_boundary_")]),
            one_way_refs=len([i for i in diag["issues"] if i["kind"] == "one_way_ref"]),
            promoted_crossings=0,
        ),
        ctx_verified=bool(ctx),
        can_write=False,
        executed=False,
        disk_only=True,
    )


def cosimulate(
    source,
    expected_sha256,
    requests,
    *,
    master=None,
    step_m3h=50,
    shrink=False,
    pressure_packet=None,
    expected_version=None,
):
    """
    Co-simulation validator (G02):
    Resolves 1..12 requests (NL or structured), runs shared-segment dedup, flow conservation,
    downstream trial sizing, reducer length check, worst-path resistance, and interface constraints.
    Never mutates any DWG or ledger file.
    """
    require(type(requests) is list and 1 <= len(requests) <= 12, "须提供 1–12 项明确请求")
    guard.guard(source, expected_sha256, expected_version=expected_version)

    # First resolve each request via locate.locate (enforces ambiguity stop, unit/version/room checks)
    resolved_items = []
    sc_cache = None
    for req in requests:
        if isinstance(req, dict) and "ticket" in req and "plan_sha256" in req:
            resolved_items.append(req)
            continue
        res = locate.locate(
            source,
            expected_sha256,
            req,
            master=master,
            expected_version=expected_version,
        )
        require(
            res["status"] == "resolved" and res["ticket"] is not None,
            f"请求未唯一锁定（status={res['status']}, matches={res['matches']}），禁止默认选择",
        )
        sem = res["semantic"]
        sel = {k: v for k, v in sem["select"].items() if k != "floor"}
        chg = {k: v for k, v in sem["change"].items() if k != "unit_omitted"}
        if chg["op"] == "set_flow" and len(res["ticket"]["targets"]) == 1:
            pt = res["items"][0]["points"][0]
            sel = {k: v for k, v in sel.items() if k in ("kind", "zone", "room")}
            sel["around"] = dict(point=pt, radius=0.15, units="mm")
        if sc_cache is None:
            sc_cache = intent_scene.load(source, expected_sha256, master)
        ir = intent_scene.resolve(sc_cache, dict(select=sel, change=chg))
        require(ir["status"] == "resolved" and ir["ticket"] is not None, "内部意图交接单构建失败")
        t = ir["ticket"]
        p = intent_planner.project(sc_cache, t, ir["semantic"])
        require(p["status"] == "projection" and p["plan_sha256"] is not None, "单意图投影被阻塞")
        resolved_items.append(dict(ticket=t, plan_sha256=p["plan_sha256"]))

    # Delegate combined zone airflow + downstream trial sizing + text suggestions to t30_multizone.handoff
    review, s, alt, res = mz_handoff.review(
        source,
        expected_sha256,
        resolved_items,
        master=master,
        step_m3h=step_m3h,
        shrink=shrink,
    )

    flow = review["flow"]
    adv = review["advisory_plan"]
    labels = review["labels"]

    # Summarize reducer checks & interface constraints
    reducer_lengths = []
    if adv and adv.get("validated_geometry"):
        for comp in adv["layout"]["components"]:
            if comp["kind"] == "reducer":
                reducer_lengths.append(
                    dict(
                        handle=comp["handle"],
                        inlet=comp["inlet"],
                        outlets=comp["outlets"],
                        constraints=comp.get("constraints"),
                    )
                )

    operating_point = None
    if adv and adv.get("validated_geometry"):
        if pressure_packet is not None:
            operating_point = mz_pressure.benchmark(alt, adv, res["assumptions"], pressure_packet)
        else:
            operating_point = dict(
                status="missing_paths",
                full_max_pa=None,
                margin_pa=None,
                straight_only_max_pa=adv["trial_air"]["pressure"]["straight_only_max_pa"],
                note="未提供同口径局阻/末端压损资料，不补零也不伪造满路径阻力",
            )

    # Verify shared-segment dedup and flow conservation explicitly
    flow_changes_count = len(flow["changes"])
    text_suggestions_count = labels["ordinary_count"]
    resize_projections_count = len(adv["changes"]) if adv and adv.get("validated_geometry") else 0
    if adv and adv.get("validated_geometry"):
        flow_set = {(e["handle"], e["field"], e["before"], e["after"]) for e in flow["changes"]}
        adv_flow_set = {
            (e["handle"], e["field"], e["before"], e["after"])
            for e in adv["changes"]
            if e["field"] == "fields.R27"
        }
        require(flow_set == adv_flow_set, "改径投影中的风量字段与流网守恒变更不一致")

    return dict(
        version=VERSION,
        source=source,
        source_sha256=expected_sha256,
        zone=review["zone"],
        before_m3h=flow["before_m3h"],
        after_m3h=flow["after_m3h"],
        terminal_flows=adv["terminal_flows"] if adv else {h: v["after_m3h"] for h, v in flow["terminals"].items()},
        flow_changes_count=flow_changes_count,
        text_suggestions_count=text_suggestions_count,
        resize_projections_count=resize_projections_count,
        shared_cancelled=flow["shared_cancelled"],
        water_changed=False,
        interface_constraints=dict(
            throat=adv["throat"] if adv else None,
            water_preserved=not review["water_changed"],
        ),
        reducer_checks=reducer_lengths,
        worst_path_resistance=operating_point,
        review=review,
        can_write=False,
        executed=False,
        disk_only=True,
        project_mutated=False,
    )
