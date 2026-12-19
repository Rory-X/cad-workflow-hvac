"""Build reference components and independently test what their port slots can prove."""

from collections import Counter, defaultdict
from math import dist, isfinite
import re
from eng import require
from t30_local.model import point_dist
from t30_resave.store import order

TOL = 0.15
RIGID = {
    "duct": ("START", "END"),
    "elbow": ("PT0", "PT2"),
    "flange": ("PT0", "PT2"),
    "reducer": ("PT0", "PT2"),
    "tee": ("PT0", "PT2", "PT3"),
}
INLINE = {"flex", "air_valve"}
KIND = set(RIGID) | INLINE | {"fcu", "air_equipment", "air_fitting", "air_part_7"}
LIMIT = 16000
MAX_PAIRS = 3_000_000


CLASS = {
    "duct": ("TCH_DBHVACDUCT", 1),
    "terminal": ("TCH_DBHEQUIPMENT", 11),
    "fcu": ("TCH_DBHEQUIPMENT", 8),
    "tee": ("TCH_DBHFITTING", 5),
    "reducer": ("TCH_DBHFITTING", 4),
    "flange": ("TCH_DBHFITTING", 9),
    "elbow": ("TCH_DBHFITTING", 2),
    "flex": ("TCH_DBHEQUIPMENT", 6),
    "air_valve": ("TCH_DBHEQUIPMENT", 6),
}


def pos(v):
    return type(v) in (int, float) and 0 < v <= 1e9 and isfinite(v)


def value(v):
    if type(v) is str and len(v) <= 24 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", v):
        num = float(v)
        if pos(num):
            return num
    return None


def service(row):
    return row["fields"].get("S3") if row["kind"] not in ("fcu", "air_equipment") else None


def portmap(row):
    if row["kind"] == "fcu":
        return {s: h for s, h in row["ports"].items() if s == "4"}
    return row["ports"]


def point(row, slot):
    names = RIGID.get(row["kind"], ())
    return row["geometry"].get(dict(zip(map(str, range(1, len(names) + 1)), names)).get(slot))


def section(row, slot):
    k = row["kind"]
    f = row["fields"]
    keys = None
    basis = "record_slots"
    if k == "fcu" and slot == "4":
        tip = row.get("interface_hints", {}).get(slot)
        if not tip or tip["name"] != "风管方接口":
            return None
        pair = [value(tip.get(key)) for key in ("width_raw", "height_raw")]
        if all(pos(v) for v in pair):
            return dict(pair=pair, basis="interface_hint", fields=["width_raw", "height_raw"])
    if k in ("flange", "duct") and slot in ("1", "2"):
        if k == "duct" and row.get("storage_variant") == "indirect_section":
            return None
        keys = ("R2", "R3")
    if k in ("tee", "reducer", "elbow"):
        keys = {"1": ("R5", "R6" if k == "reducer" else "R3"), "2": ("R7", "R8")}.get(slot)
        if k == "tee":
            if slot == "3":
                keys = ("R9", "R10")
            if slot == "2" and "R8" not in f:
                # Only a conditional hint in the compact tee form; never override an explicit R8.
                keys = ("R7", "R3")
                basis = "compact_tee_shared_height_candidate"
    if keys and all(pos(f.get(key)) for key in keys):
        return dict(pair=[f[key] for key in keys], basis=basis, fields=list(keys))
    return None


def edge(a, b, i, j):
    p = point(a, i)
    q = point(b, j)
    x = section(a, i)
    y = section(b, j)
    hint = False
    if a["kind"] == "fcu" or b["kind"] == "fcu":
        f = a if a["kind"] == "fcu" else b
        tip = f.get("interface_hints", {}).get("4")
        if tip and tip["name"] == "风管方接口":
            hint = True
            if a is f:
                p = tip.get("xyz")
            else:
                q = tip.get("xyz")
    gap = dist(p, q) if p is not None and q is not None else None
    u, v = service(a), service(b)
    return dict(
        a=a["handle"],
        b=b["handle"],
        slots=[i, j],
        services=[u, v],
        service_conflict=bool(u and v and u != v),
        location="ids_only" if gap is None else "equipment_hint" if hint else "rigid_endpoints",
        gap=round(gap, 7) if gap is not None else None,
        near=gap <= TOL if gap is not None else None,
        sections=[x, y],
        section_equal=None if not (x and y) else x["pair"] == y["pair"],
    )


class Graph:
    """Local to one verified DWG snapshot. Never read paths/room numbers or a host frame."""

    def __init__(self, rows):
        require(0 < len(rows) <= LIMIT, "记录过多或缺失")
        self.rows = rows
        self.nodes = order(h for h, r in rows.items() if r["kind"] in KIND)
        self.ducts = [h for h in self.nodes if rows[h]["kind"] == "duct"]
        self.outlets = order(h for h, r in rows.items() if r["kind"] == "terminal")
        require(
            len(self.ducts) * len(self.outlets) <= MAX_PAIRS, "风口与直管候选对数量过多，停止不截断"
        )
        self.adj = {h: {} for h in self.nodes}
        self.edges = []
        self.breaks = []
        self.by_node = defaultdict(list)
        self.ref = defaultdict(list)
        self.xy = defaultdict(list)
        self.invalid = defaultdict(list)
        for h in self.nodes + self.outlets:
            r = rows[h]
            if r["kind"] in CLASS:
                require(
                    type(r["fields"].get("RUNTIME")) is int
                    and (r["dxf_class"], r["fields"]["RUNTIME"]) == CLASS[r["kind"]],
                    "对象类别不符",
                )
            require(len(r.get("other_references", [])) <= 64, "附加引用超限")
            require(
                r["handle"] == h and type(r["ports"]) is dict and len(r["ports"]) <= 16,
                "身份或槽位异常",
            )
            for pt in r["geometry"].values():
                require(
                    type(pt) is list
                    and len(pt) == 3
                    and all(type(x) in (int, float) and isfinite(x) for x in pt),
                    "坐标异常",
                )
            if r["kind"] == "duct":
                g = r["geometry"]
                require("START" in g and "END" in g, "缺直管端点")
                for j in r.get("other_references", []):
                    if rows.get(j, {}).get("kind") != "terminal":
                        self.invalid[h].append(j)
                    else:
                        self.ref[j].append(h)
        for h in self.nodes:
            a = rows[h]
            ports = portmap(a)
            for slot, j in sorted(ports.items()):
                peer = rows.get(j)
                kind = peer["kind"] if peer else None
                if kind in ("pipe", "pipe_fitting", "pipe_valve") and a["kind"] == "air_equipment":
                    continue
                back = [s for s, v in portmap(peer).items() if v == h] if j in self.adj else []
                if h == j or len(back) != 1 or list(ports.values()).count(j) != 1:
                    reason = (
                        "self"
                        if h == j
                        else "outside_air_scope"
                        if j not in self.adj
                        else "one_way"
                        if not back
                        else "repeated_peer"
                    )
                    item = dict(a=h, b=j, slot=slot, back_slots=back, reason=reason, peer_kind=kind)
                    self.breaks.append(item)
                    self.by_node[h].append(item)
                    if j in self.adj and j != h:
                        self.by_node[j].append(item)
                    continue
                if j in self.adj[h]:
                    continue
                v = edge(a, peer, slot, back[0])
                self.edges.append(v)
                self.adj[h][j] = (slot, back[0], v)
                self.adj[j][h] = (back[0], slot, v)
        self.group = {}
        self.components = {}
        for h in self.nodes:
            if h in self.group:
                continue
            q = [h]
            self.group[h] = h
            for j in q:
                for k in order(self.adj[j]):
                    if k not in self.group:
                        self.group[k] = h
                        q.append(k)
            self.components[h] = order(q)
        self.pairs = {}
        self.associations = defaultdict(list)
        self.related = defaultdict(set)
        self.taps = {}
        for k in self.outlets:
            z = rows[k]
            point0 = z["geometry"].get("PT0")
            require(point0 is not None, "缺风口基点")
            counts = Counter(self.ref[k])
            matches = []
            for h in self.ducts:
                t = rows[h]
                g = t["geometry"]
                a = g["START"]
                b = g["END"]
                if h not in counts and any(
                    point0[i] < min(a[i], b[i]) - TOL or point0[i] > max(a[i], b[i]) + TOL
                    for i in (0, 1)
                ):
                    continue
                gap = point_dist(point0[:2], a[:2], b[:2])
                near = gap <= TOL
                declared = counts[h] > 0
                if not near and not declared:
                    continue
                agree = bool(service(z) and service(z) == service(t))
                nonvertical = dist(a[:2], b[:2]) > 0.001
                row = dict(
                    duct=h,
                    terminal=k,
                    ref_count=counts[h],
                    duct_service=service(t),
                    terminal_service=service(z),
                    same_service=agree,
                    near_xy=near,
                    axis_xy=nonvertical,
                    xy_gap=round(gap, 7),
                    xyz_gap=round(point_dist(point0, a, b), 7),
                )
                self.pairs[h, k] = row
                self.associations[k].append(row)
                if declared or (near and agree):
                    self.related[self.group[h]].add(k)
                if near and agree:
                    self.xy[k].append(h)
                    if nonvertical:
                        matches.append(h)
            require(len(self.pairs) <= 120000, "过多候选，不能逐一判定")
            chosen = None
            basis = None
            require(
                len(self.ref[k]) <= 128 and len(self.xy[k]) <= 128,
                "单个风口所在候选数过多，不能自动判别",
            )
            if z["ports"]:
                problem = "unhandled_terminal_ports"
            elif len(self.xy[k]) > 1:
                problem = "multiple_axes"
            elif len(matches) != 1:
                problem = "no_matching_axis"
            elif not self.ref[k]:
                if len(self.adj[matches[0]]) != 1 or len(rows[matches[0]]["ports"]) != 1:
                    problem = "xy_without_end_duct"
                else:
                    chosen = matches[0]
                    basis = "xy_only"
                    problem = None
            elif counts[matches[0]] == 0:
                problem = "reference_disagrees_with_axis"
            elif any(
                counts[h] != 1
                or self.group[h] != self.group[matches[0]]
                or not self.pairs[h, k]["same_service"]
                for h in counts
            ):
                problem = "foreign_or_repeated_reference"
            else:
                chosen = matches[0]
                basis = "ref_and_xy" if len(counts) == 1 else "check_ancestor_refs"
                problem = None
            self.taps[k] = dict(
                terminal=k,
                point=point0,
                service=service(z),
                R27=z["fields"].get("R27"),
                refs=order(self.ref[k]),
                matching_xy=order(self.xy[k]),
                candidate=chosen,
                basis=basis,
                problem=problem,
            )

    def rigid_size(self, h):
        r = self.rows[h]
        require(r["kind"] == "duct", "不是直管")
        direct = section(r, "1")
        if direct:
            return direct | dict(peers=[])
        if r.get("storage_variant") != "indirect_section":
            return None
        evidence = []
        for j, (u, s, link) in self.adj[h].items():
            if link["location"] != "rigid_endpoints" or not link["near"] or link["service_conflict"]:
                continue
            sz = section(self.rows[j], s)
            if sz and sz["basis"] == "record_slots":
                evidence.append((j, sz["pair"]))
        if len({tuple(v) for j, v in evidence}) != 1:
            return None
        return dict(
            pair=evidence[0][1], basis="inferred_from_rigid_peers", peers=order(j for j, _ in evidence)
        )

    def candidates(self, h):
        if h in self.group:
            return [self.group[h]]
        require(h in self.taps, "仅接受当前模型顶层已解码风管、管件、设备或风口")
        return order({self.group[j] for j in self.ref[h] + self.xy[h]})
