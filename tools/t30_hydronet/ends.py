"""Fan-coil water-side hints, evidence levels and conservative walks. No guessed spatial joins."""

from collections import defaultdict
from copy import deepcopy
import math
from eng import require
from t30_resave.query import SERVICES
from t30_local.model import fingerprint as fp
from .piping import TOL, order, xyz, sub, axis


def tips(r, slot):
    a = r.get("interface_hints", {}).get(slot)
    if a and a.get("name") == SERVICES[slot][0]:
        xyz(a["xyz"])
        return a
    return None


def offset_pattern(r, slots):
    # Compare three distinct endpoints with the original interface hints. Never snap or change the hint.
    if not all(
        x["state"] == "far" and x["unique_nearest"] and x["nearest"][0]["single_cap"]
        for x in slots.values()
    ):
        return None
    points = [x["nearest"][0] for x in slots.values()]
    v = points[0]["delta"]
    L = r["fields"].get("R28")
    o = xyz(r["geometry"]["PT0"])
    if len({x["pipe"] for x in points}) != 3 or max(math.dist(x["delta"], v) for x in points) > TOL:
        return None
    if not (
        type(L) in (int, float) and L > TOL and abs(math.hypot(*v) - L) <= TOL and abs(v[2]) <= TOL
    ):
        return None
    # All three midpoints must be on the plane through PT0 normal to the observed displacement.
    residual = []
    for x in slots.values():
        hint = x["hint"]["xyz"]
        end = x["nearest"][0]["point"]
        residual.append(
            abs(math.fsum(((p + q) * 0.5 - a) * b for p, q, a, b in zip(hint, end, o, v, strict=True)))
            / L
        )
    if max(residual) > TOL:
        return None
    return dict(
        delta=v,
        R28=L,
        max_midplane_residual=round(max(residual), 6),
        nearest_pipes=[x["pipe"] for x in points],
        applied=False,
        note="三口最近端同向偏移，与 R28 数值相等，关于过 PT0 的平面对称。核对接口侧别及图纸版本，不能据此认定镜像、错接或修复。",
    )


class Survey:
    def __init__(self, g):
        self.g = g
        self.fcus = order(h for h, v in g.rows.items() if v["kind"] == "fcu")
        self.units = {}
        self.ends = defaultdict(list)
        self.claims = defaultdict(list)
        self.equipment = defaultdict(list)
        self.conflicts = defaultdict(list)
        self.matched = defaultdict(list)
        self.other_devices = defaultdict(set)
        self.crossings = {}
        require(len(self.fcus) * len(g.pipes) <= 2_000_000, "盘管水口与管端组合超出核验预算")
        for h in g.pipes:
            p = g.rows[h]
            for slot, k in [("1", "START"), ("2", "END")]:
                self.ends[g.service[h]].append((h, slot, p["geometry"][k]))
            for u in p.get("auxiliary", []):
                self.equipment[u].append(h)
        for h, r in g.rows.items():
            if r["kind"] != "air_equipment":
                continue
            for j in [*r["ports"].values(), *r.get("auxiliary", []), *self.equipment.get(h, [])]:
                if j in g.service:
                    self.other_devices[g.group[j]].add(h)
        for h in self.fcus:
            r = g.rows[h]
            require(
                r["dxf_class"] == "TCH_DBHEQUIPMENT"
                and r["fields"]["RUNTIME"] == 8
                and h == r["handle"],
                "盘管身份异常",
            )
            slots = {slot: self.inspect(h, r, slot, service) for slot, (_, service) in SERVICES.items()}
            self.units[h] = dict(
                handle=h,
                point=xyz(r["geometry"]["PT0"]),
                tag=r["fields"].get("S5"),
                air_slot=r["ports"].get("4"),
                slots=slots,
                offset_pattern=offset_pattern(r, slots),
                unresolved_auxiliary=[v for v in r.get("auxiliary", []) if v not in g.service],
            )
        for h, u in self.units.items():
            for slot, rec in u["slots"].items():
                cap = rec["cap"]
                issues = []
                if cap and len(self.claims[cap]) != 1:
                    issues.append("competing_cap_candidates")
                if rec["contradictions"]:
                    issues.append("device_evidence_conflict")
                if h in g.hidden or h in g.layer_issues:
                    issues.append("device_record_visibility")
                if rec["state"] != "single_cap":
                    issues.append(rec["state"])
                if cap and g.summaries[g.group[cap]]["blocking"]:
                    issues.append("blocked_component")
                rec["blocking"] = issues
                if not issues:
                    self.matched[g.group[cap]].append((cap, h, slot))
                else:
                    refs = {q["group"] for q in rec["nearest"] if q["near"]} | {
                        g.group[k] for k in rec["referenced_pipes"] if k in g.group
                    }
                    for cid in refs:
                        self.conflicts[cid].append((h, slot))
        for h, u in self.units.items():
            u["states"] = {k: self.state(v) for k, v in u["slots"].items()}
            u["source_hypothesis_slots"] = [slot for slot, v in u["slots"].items() if self.root(v)]
        self.group_members = defaultdict(list)
        for h, u in self.units.items():
            for slot, v in u["slots"].items():
                for cid in sorted(
                    {z["group"] for z in v["nearest"] if z["near"]}
                    | {self.g.group[j] for j in v["referenced_pipes"] if j in self.g.group}
                ):
                    self.group_members[cid].append(
                        dict(fcu=h, slot=slot, state=u["states"][slot], cap=v["cap"])
                    )

    def inspect(self, h, r, slot, service):
        g = self.g
        hint = tips(r, slot)
        direct = r["ports"].get(slot)
        a = [j for j in r.get("auxiliary", []) if g.service.get(j) == service]
        b = [j for j in self.equipment.get(h, []) if g.service[j] == service]
        refs = order(set(a + b + ([direct] if direct else [])))
        ranked = (
            sorted((math.dist(hint["xyz"], q), j, i, q) for j, i, q in self.ends[service])
            if hint
            else []
        )
        hits = [x for x in ranked if x[0] <= TOL]
        require(len(hits) <= 64 and len(refs) <= 64, "同点候选或水口引用过多，不截断")
        nearest = []
        for gap, j, i, q in ranked[: max(2, len(hits))]:
            p = g.rows[j]
            peer = p["ports"].get(i)
            cap = peer in g.adj[j] and g.cap(peer)
            d = dict(
                pipe=j,
                pipe_slot=i,
                point=q,
                delta=sub(q, hint["xyz"]),
                gap=round(gap, 6),
                near=gap <= TOL,
                endpoint_ref=peer,
                single_cap=cap,
                group=g.group[j],
                dn_text=p["fields"]["DN_LABEL"],
                device_slot_ref=direct == j,
                device_auxiliary=j in a,
                pipe_auxiliary=j in b,
            )
            nearest.append(d)
            if cap and gap <= TOL:
                self.claims[peer].append((h, slot, j))
        selected = nearest[0] if len(hits) == 1 else None
        cap = selected["endpoint_ref"] if selected and selected["single_cap"] else None
        reasons = []
        if direct and g.service.get(direct) != service:
            reasons.append("declared_service_or_class")
        if len(a) != len(set(a)) or len(b) != len(set(b)):
            reasons.append("duplicate_auxiliary")
        if refs and (not selected or refs != [selected["pipe"]]):
            reasons.append("reference_not_at_unique_endpoint")
        kind = (
            "missing_hint"
            if not hint
            else "no_service_pipe"
            if not ranked
            else "far"
            if not hits
            else "ambiguous"
            if not selected
            else "not_single_cap"
            if not cap
            else "single_cap"
        )
        return dict(
            slot=slot,
            service=service,
            hint=hint,
            declared=direct,
            device_auxiliary=a,
            pipe_auxiliary=b,
            referenced_pipes=refs,
            nearest=nearest,
            unique_nearest=bool(ranked and (len(ranked) == 1 or ranked[1][0] - ranked[0][0] > TOL)),
            close_endpoints=len(hits),
            state=kind,
            cap=cap,
            contradictions=reasons,
        )

    def state(self, v):
        if v["state"] != "single_cap":
            return v["state"]
        if v["blocking"]:
            return "conflict"
        if v["declared"]:
            return "declared_plus_xyz"
        if v["device_auxiliary"] and v["pipe_auxiliary"]:
            return "both_aux_plus_xyz"
        if v["device_auxiliary"] or v["pipe_auxiliary"]:
            return "one_aux_plus_xyz"
        return "xyz_only"

    def root(self, v):
        # No root inference from proximity alone, undeclared terminals, ambiguous/floating caps or condensate.
        if v["slot"] not in ("2", "3") or self.state(v) != "declared_plus_xyz":
            return None
        g = self.g
        k = g.group[v["cap"]]
        members = g.groups[k]
        claims = self.matched[k]
        slot = v["slot"]
        if (
            self.conflicts.get(k)
            or not claims
            or any(
                i != slot or self.state(self.units[h]["slots"][i]) != "declared_plus_xyz"
                for c, h, i in claims
            )
        ):
            return None
        if g.summaries[k]["four_port_records"] or g.summaries[k]["inline_axis_misses"]:
            return None
        if self.other_devices.get(k):
            return None
        for j in members:
            for t in g.rows[j].get("auxiliary", []):
                if t not in self.units:
                    return None
                v0 = self.units[t]["slots"][slot]
                if j != v0["declared"] or (v0["cap"], t, slot) not in claims:
                    return None
        free = {x for x in members if g.cap(x)} - {c for c, h, i in claims}
        return next(iter(free)) if len(free) == 1 else None

    def stop_context(self, cap, service):
        # Axis intersections never become graph edges. Keep all tied hits, including two legs of a fitting.
        if cap in self.crossings:
            return self.crossings[cap]
        g = self.g
        pt = g.rows[cap]["geometry"]["PT0"]
        out = []
        for h in g.pipes:
            if g.service[h] != service or g.group[h] == g.group[cap]:
                continue
            a, b = (g.rows[h]["geometry"][k] for k in ("START", "END"))
            d, u = axis(pt, a, b, 2)
            if d > TOL:
                continue
            d3, _ = axis(pt, a, b, 3)
            along = None if u is None else max(0, min(1, u))
            dz = None if along is None else round(a[2] + along * (b[2] - a[2]) - pt[2], 6)
            out.append(
                dict(
                    peer=h,
                    group=g.group[h],
                    dn_text=g.rows[h]["fields"]["DN_LABEL"],
                    gap_xy=round(d, 6),
                    gap_3d=round(d3, 6),
                    near_xyz=d3 <= TOL,
                    delta_z_at_projection=dz,
                    fraction=round(along, 9) if along is not None else None,
                    connected_by_this_test=False,
                )
            )
        require(len(out) <= 64, "同系统平面重合项过多，停止而不截断")
        self.crossings[cap] = out
        return out

    def report(self, h):
        require(h in self.units, "仅顶层已解码盘管")
        result = deepcopy(self.units[h])
        g = self.g
        for slot, v in result["slots"].items():
            v.update(
                local_span=None,
                route_to_boundary=None,
                root_candidate=None,
                stop=None,
                evidence=result["states"][slot],
            )
            cap = v["cap"]
            if v["blocking"]:
                continue
            span = g.first_span(cap)
            last = span["handles"][-1]
            k = span["group"]
            arity = len(g.adj[last])
            claim = self.claims.get(last, [])
            v["local_span"] = span
            v["stop"] = dict(
                handle=last,
                arity=arity,
                kind="branch" if arity > 2 else "other_fcu_hint" if claim else "unclaimed_end",
                other_candidates=[dict(handle=i, slot=s) for i, s, _ in claim],
                source_proved=False,
            )
            if v["stop"]["kind"] == "unclaimed_end":
                v["stop"]["other_group_xy"] = self.stop_context(last, v["service"])
            target = self.root(v)
            if target:
                path = g.walk(target, cap) if slot == "2" else g.walk(cap, target)
                v.update(
                    root_candidate=target,
                    route_to_boundary=path,
                    orientation="from_candidate" if slot == "2" else "to_candidate",
                    assigned_fcus=order(x for c, x, i in self.matched[k]),
                )
        result["fcu_sha256"] = fp(result)
        return result

    def brief(self, h):
        z = self.units[h]
        return {
            k: z[k]
            for k in (
                "handle",
                "point",
                "tag",
                "air_slot",
                "states",
                "source_hypothesis_slots",
                "offset_pattern",
            )
        } | dict(
            pipes={
                i: (v["nearest"][0]["pipe"] if not v["blocking"] else None)
                for i, v in z["slots"].items()
            },
            matched_slots=[i for i, v in z["slots"].items() if not v["blocking"]],
            water_connection_proved=False,
        )
