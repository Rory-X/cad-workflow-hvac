"""Separate the raw reciprocal component from a direction hypothesis and a conditional R27 sum."""

from collections import Counter, defaultdict
from math import dist
from decimal import Decimal
from eng import require
from t30_local.model import fingerprint
from t30_resave.store import order
from .graph import TOL, pos, service, point, portmap, RIGID, INLINE, section

MAX_NODES = 512
MAX_TAPS = 160


def path(parent, node):
    out = []
    while node is not None:
        out.append(node)
        node = parent[node]
    return out[::-1]


def total(values):
    seq = list(values)
    if not seq or not all(pos(x) for x in seq):
        return None
    return float(sum(Decimal(str(x)) for x in seq))


def diff(a, b):
    return float(Decimal(str(a)) - Decimal(str(b))) if a is not None and b is not None else None


def specific(t):
    # Air evidence only, including finite geometry. Exclude DWG binary family and unrelated water fields.
    return fingerprint(
        [
            t["handle"],
            t["dxf_class"],
            t["kind"],
            t["layer"],
            t["fields"],
            t["geometry"],
            portmap(t),
            t.get("other_references", []),
            t.get("interface_hints", {}).get("4"),
        ]
    )


def brief(t):
    return dict(
        handle=t["handle"],
        kind=t["kind"],
        class_name=t["dxf_class"],
        air_record_sha256=specific(t),
        layer=t["layer"],
        service=service(t),
        ports=portmap(t),
        tag=t["fields"].get("S5"),
        point=t["geometry"].get("PT0", t["geometry"].get("START")),
    )


def group(graph, cid):
    rows = graph.rows
    members = graph.components[cid]
    kinds = Counter(rows[h]["kind"] for h in members)
    roots = [h for h in members if rows[h]["kind"] == "fcu"]
    acts = [h for h in roots if "4" in rows[h]["ports"]]
    links = [link for h in members for _, _, link in graph.adj[h].values() if h == link["a"]]
    issues = []
    warnings = []

    def put(code, h, **info):
        issues.append(dict(code=code, handle=h, **info))

    def note(code, h, **info):
        warnings.append(dict(code=code, handle=h, **info))

    core = dict(
        component=cid,
        reference_members=len(members),
        node_types=dict(sorted(kinds.items())),
        reciprocal_pairs=len(links),
        candidate_terminals=len(graph.related[cid]),
        fcu_count=len(roots),
        declared_slot4_count=len(acts),
        fcu=roots[:32],
        services=sorted({service(rows[h]) for h in members if service(rows[h])}),
        id_only=sum(v["location"] == "ids_only" for v in links),
        rigid_endpoints=sum(v["location"] == "rigid_endpoints" for v in links),
        equipment_hints=sum(v["location"] == "equipment_hint" for v in links),
        is_tree_by_ids=len(links) == len(members) - 1,
    )
    if (
        len(members) > MAX_NODES
        or len(graph.related[cid]) > MAX_TAPS
        or sum(len(graph.ref[j]) + len(graph.xy[j]) for j in graph.related[cid]) > 4000
    ):
        put("over_local_limit", cid)
        return result(core, issues, warnings, [], [], [], [], [], [], [], [], None, None)
    services = core["services"]
    bounded = set(members)
    if not roots:
        put("no_fcu_root", cid)
    elif len(roots) > 1:
        put("multiple_fcu_roots", cid)
    if not core["is_tree_by_ids"]:
        put("cycle", cid)
    if len(roots) == 1 and not acts:
        put("no_slot4", roots[0])
    if not services or services != ["送风"]:
        put("not_single_supply_service", cid, services=services)
    boundary = []
    for h in members:
        z = rows[h]
        k = z["kind"]
        p = portmap(z)
        slots = set(p)
        neighbors = graph.adj[h]
        for item in graph.by_node[h]:
            if h != item["a"] and item["a"] in bounded:
                continue
            boundary.append(item)
            put("port_" + item["reason"], h, peer=item["b"] if h == item["a"] else item["a"])
        if k == "fcu":
            if z["fields"].get("S4") != "风机盘管":
                put("unconfirmed_fcu_type", h)
            if p and (len(neighbors) != 1 or next(iter(neighbors)) != p.get("4")):
                put("missing_inlet_link", h)
            if p and len(neighbors) == 1 and rows[next(iter(neighbors))]["kind"] != "flange":
                put("no_entry_flange", h)
            if any(s not in ("1", "2", "3", "4") for s in z["ports"]):
                put("unknown_equipment_slot", h)
            if any(
                s != "4" and graph.rows.get(j, {}).get("kind") in RIGID.keys() | INLINE
                for s, j in z["ports"].items()
            ):
                put("air_peer_on_water_slot", h)
            continue
        if k not in set(RIGID) | INLINE:
            put("unmapped_air_role", h, kind=k)
        if not service(z):
            put("service_unknown", h)
        if k in set(RIGID) | INLINE:
            if k in RIGID and any(p not in z["geometry"] for p in RIGID[k]):
                put("incomplete_geometry", h)
            if (
                k in RIGID
                and k != "duct"
                and all(p in z["geometry"] for p in RIGID[k])
                and dist(z["geometry"][RIGID[k][0]], z["geometry"][RIGID[k][1]]) <= 0.001
            ):
                put("degenerate_fitting", h)
            allowed = {"1", "2", "3"} if k == "tee" else {"1", "2"}
            if not (slots == allowed or (k == "duct" and len(slots) == 1 and slots < allowed)):
                put("slot_coverage", h, observed=sorted(slots))
            if k in RIGID and any(point(z, s) is None for s in slots):
                put("endpoint_missing", h)
        if k in ("flange", "elbow", "tee", "reducer"):
            if any(not section(z, s) for s in slots):
                put("incomplete_port_sizes", h)
        if k == "duct":
            if graph.invalid[h]:
                put("unknown_extra_refs", h, peers=order(graph.invalid[h]))
            if not pos(z["fields"].get("R27")):
                put("no_positive_duct_R27", h)
            if dist(z["geometry"]["START"], z["geometry"]["END"]) <= 0.001:
                put("zero_length", h)
            if z.get("storage_variant") == "indirect_section":
                neighbors = []
                for neighbor, (_mine, slot, ln) in graph.adj[h].items():
                    candidate = section(rows[neighbor], slot)
                    if ln["location"] == "rigid_endpoints" and ln["near"] and candidate:
                        neighbors.append(tuple(candidate["pair"]))
                if len(set(neighbors)) > 1:
                    put("inconsistent_indirect_peers", h, sections=[list(pair) for pair in neighbors])
            if graph.rigid_size(h) is None:
                if z.get("storage_variant") == "indirect_section":
                    note("duct_section_unresolved", h)
                else:
                    put("missing_direct_section", h)
        if k in INLINE:
            neighbors_xyz = [point(rows[j], slot) for j, (mine, slot, link) in neighbors.items()]
            if (
                len(neighbors_xyz) != 2
                or any(p is None for p in neighbors_xyz)
                or not z["geometry"].get("PT0")
            ):
                put("inline_midpoint_not_comparable", h)
            else:
                midpoint = [(a + b) / 2 for a, b in zip(*neighbors_xyz, strict=True)]
                gap = dist(midpoint, z["geometry"]["PT0"])
                if gap > TOL or dist(*neighbors_xyz) <= 0.001:
                    put("inline_midpoint_mismatch", h, gap=round(gap, 7))
                else:
                    note("inline_midpoint_not_endpoint_proof", h, gap=round(gap, 7))
                sizes = []
                for j, (_, slot, link) in neighbors.items():
                    data = (
                        graph.rigid_size(j)
                        if rows[j]["kind"] == "duct"
                        else link["sections"][int(j == link["b"])]
                    )
                    if data:
                        sizes.append(data["pair"])
                if len(sizes) == 2 and sizes[0] != sizes[1]:
                    put("inline_peer_sections_differ", h, pairs=sizes)
    for link in links:
        a, b = link["a"], link["b"]
        frame = link["location"]
        near = link["near"]
        size_equal = link["section_equal"]
        if link["service_conflict"]:
            put("service_conflict", a, peer=b)
        if near is False:
            put(
                "interface_hint_gap" if frame == "equipment_hint" else "rigid_gap",
                a,
                peer=b,
                gap=link["gap"],
            )
        if rows[a]["kind"] == "fcu" or rows[b]["kind"] == "fcu":
            if frame == "equipment_hint" and size_equal is None:
                note("hint_section_missing", a, peer=b)
            if frame != "equipment_hint":
                note("no_equipment_endpoint_check", a, peer=b)
            if size_equal is False:
                note("hint_section_difference", a, peer=b, pairs=[s["pair"] for s in link["sections"]])
        elif size_equal is False:
            put("rigid_section_difference", a, peer=b, pairs=[s["pair"] for s in link["sections"]])
        if any(sz and sz["basis"] == "compact_tee_shared_height_candidate" for sz in link["sections"]):
            note("shared_height_candidate", a, peer=b)
    root = roots[0] if len(roots) == 1 and core["is_tree_by_ids"] and acts else None
    parent = {}
    bfs = []
    children = defaultdict(list)
    routes = {}
    if root:
        parent[root] = None
        bfs = [root]
        for h in bfs:
            for j in order(graph.adj[h]):
                if j in parent:
                    continue
                parent[j] = h
                bfs.append(j)
                children[h].append(j)
        for h in bfs:
            k = rows[h]["kind"]
            leaf = not children[h]
            if leaf and k != "duct":
                put("non_duct_end", h)
            if not leaf and len(children[h]) != (2 if k == "tee" else 1):
                put("unexpected_branches", h)
            routes[h] = path(parent, h)
    owned = defaultdict(list)
    res = []
    taps = []
    for j in order(graph.related[cid]):
        t = graph.taps[j].copy()
        duct = t["candidate"]
        why = t["problem"]
        for h in order(set(t["refs"] + t["matching_xy"])):
            taps.append(graph.pairs[h, j])
        if duct not in bounded:
            why = why or "candidate_outside_component"
        if not pos(t["R27"]):
            why = "no_positive_terminal_R27"
        if t["basis"] == "check_ancestor_refs" and not why:
            if not root or not set(t["refs"]) <= set(routes[duct]):
                why = "extra_ref_not_upstream"
            else:
                t["basis"] = "one_axis_with_ancestor_refs"
                note("ancestor_refs_not_counted", j, suppressed=order(set(t["refs"]) - {duct}))
        if t["basis"] == "xy_only":
            note("plane_only_no_reference", j)
        if not why and root and children[duct]:
            why = "tap_on_nonleaf"
        if not why and root:
            owned[duct].append(j)
            t["duct_path"] = [i for i in routes[duct] if rows[i]["kind"] == "duct"]
        elif why:
            put(why, j, refs=t["refs"])
        t["problem"] = why
        t["air_record_sha256"] = specific(rows[j])
        t["physical_link_proved"] = False
        res.append(t)
    if not res and kinds["duct"]:
        put("no_terminal_evidence", cid)
    if root:
        for h in bfs:
            if not children[h] and rows[h]["kind"] == "duct" and not owned[h]:
                put("unassigned_leaf", h)
    amounts = {}
    leaves = {}
    ducts = []
    tees = []
    errors = []
    eligible = bool(root and not issues and owned)
    if eligible:
        for h in reversed(bfs):
            leaves[h] = order(owned[h] + [k for j in children[h] for k in leaves[j]])
            require(len(leaves[h]) == len(set(leaves[h])), "一个末端被重复计入")
            amounts[h] = total(graph.taps[k]["R27"] for k in leaves[h])
            require(amounts[h] is not None, "风量缺失")
    for h in bfs or members:
        z = rows[h]
        k = z["kind"]
        f = z["fields"]
        if k == "duct":
            assigned = leaves.get(h)
            q = amounts.get(h)
            raw = f.get("R27")
            delta = diff(q, raw)
            data = dict(
                duct=h,
                raw_R27=raw,
                terminal_sum=q,
                sum_minus_duct=delta,
                terminal_handles=assigned,
                section=graph.rigid_size(h),
                direct_outlets=order(owned[h]) if eligible else None,
            )
            ducts.append(data)
            if delta not in (None, 0):
                errors.append(dict(duct=h, sum_minus_duct=delta, raw_R27=raw, terminal_sum=q))
        elif k == "tee":
            direction = None
            if eligible:
                direction = dict(
                    inlet_slot=graph.adj[h][parent[h]][0],
                    terminal_sum=amounts[h],
                    branches=[
                        dict(
                            peer=j, slot=graph.adj[h][j][0], terminal_sum=amounts[j], outlets=leaves[j]
                        )
                        for j in children[h]
                    ],
                )
            tees.append(dict(tee=h, split_candidate=direction))
    paths = (
        [dict(handle=h, upstream=parent[h], downstream=children[h]) for h in bfs] if eligible else []
    )
    for t in res:
        if not eligible:
            t.pop("duct_path", None)
    return result(
        core,
        issues,
        warnings,
        [brief(rows[h]) for h in members],
        links,
        boundary,
        res,
        taps,
        ducts,
        tees,
        paths,
        amounts.get(root),
        errors,
    )


def result(
    info, issues, warnings, members, links, boundary, outlets, taps, ducts, tees, paths, q, errors
):
    state = "unresolved" if q is None else "r27_difference" if errors else "r27_equal"
    summary = dict(
        **info,
        state=state,
        conditional_terminal_sum=q,
        comparable=q is not None,
        delta_count=len(errors) if errors is not None and q is not None else None,
        blocking=dict(sorted(Counter(x["code"] for x in issues).items())),
        warnings=dict(sorted(Counter(x["code"] for x in warnings).items())),
    )
    result = dict(
        summary=summary,
        members=members,
        links=links,
        boundary=boundary,
        outlets=outlets,
        associations=taps,
        ducts=ducts,
        tees=tees,
        orientation=paths,
        discrepancies=errors or [],
        blocking=issues,
        warnings=warnings,
    )
    summary["evidence_sha256"] = fingerprint(result)
    return result
