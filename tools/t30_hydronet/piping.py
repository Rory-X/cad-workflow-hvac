"""Water end evidence graph: never promote plan intersections, reactor or equipment links to an edge."""

from collections import Counter, defaultdict
import math
from eng import require
from t30_resave.store import order, counts
from t30_recovery.store import valid
from t30_disk.evidence import endpoint

TOL = 0.15
MAX_LOCAL = 512
NODES = {"pipe": "TCH_PIPE", "pipe_fitting": "TCH_PIPEFITTING"}


def xyz(p):
    require(
        type(p) is list
        and len(p) == 3
        and all(type(q) in (int, float) and math.isfinite(q) and abs(q) < 1e10 for q in p),
        "不完整的三维点",
    )
    return p


def sub(a, b):
    return [round(x - y, 6) for x, y in zip(a, b, strict=True)]


def incident(row, peer):
    return sorted(k for k, j in row["ports"].items() if j == peer)


def axis(q, a, b, dim):
    u = [b[i] - a[i] for i in range(dim)]
    size = math.fsum(v * v for v in u)
    ratio = math.fsum((q[i] - a[i]) * u[i] for i in range(dim)) / size if size else None
    f = min(1, max(0, ratio)) if ratio is not None else 0
    return math.dist(q[:dim], [a[i] + v * f for i, v in enumerate(u)]), ratio


def by_handle(rows):
    return sorted(
        rows,
        key=lambda x: (
            int(x["handle"], 16),
            x.get("slot", ""),
            x.get("basis", ""),
            x.get("peer") or "",
        ),
    )


def item(r):
    return {k: r[k] for k in ("handle", "kind", "layer", "fields", "ports", "geometry")} | {
        k: r.get(k, []) for k in ("auxiliary", "other_references")
    }


def edge(a, b, slot):
    h = a["handle"]
    j = b["handle"]
    other = incident(b, h)
    if h == j or len(other) != 1 or len(incident(a, j)) != 1:
        return dict(basis="nonreciprocal_or_duplicate", back_slots=other)
    if a["kind"] == b["kind"]:
        return dict(basis="not_alternating", back_slots=other)
    back = other[0]
    p = xyz(endpoint(a, slot))
    q = xyz(endpoint(b, back))
    gap = math.dist(p, q)
    return dict(
        basis="mutual_xyz" if gap <= TOL else "xyz_gap",
        back_slot=back,
        gap=round(gap, 6),
        delta=sub(q, p),
    )


class Piping:
    def __init__(self, rows, classes, notes=None, hidden=(), layer_issues=()):
        self.rows = rows
        self.classes = classes
        self.notes = notes or {}
        self.hidden = set(hidden)
        self.layer_issues = set(layer_issues)
        require(0 < len(rows) <= 16000 and len(classes) <= 65000, "记录超出核对范围")
        self.nodes = order(h for h, r in rows.items() if r["kind"] in NODES)
        self.pipes = [h for h in self.nodes if rows[h]["kind"] == "pipe"]
        self.fittings = [h for h in self.nodes if rows[h]["kind"] == "pipe_fitting"]
        self.valves = order(h for h, r in rows.items() if r["kind"] == "pipe_valve")
        require(self.pipes and self.fittings, "没有可读水管与管件")
        self.adj = {h: {} for h in self.nodes}
        self.links = []
        self.boundary = []
        self.issues = defaultdict(list)
        self.ann = defaultdict(list)
        self.mixed = []
        self.external = []
        self.inline = defaultdict(list)
        self.others = []
        self.valve_evidence = []
        self.service = {h: rows[h]["fields"]["SYSTYPE"] for h in self.pipes}
        self.validate()
        self.index_notes()
        self.join()
        self.auxiliary()
        self.components()
        self.summaries = {k: self.describe(k) for k in self.groups}

    def validate(self):
        for h in self.nodes + self.valves:
            r = self.rows[h]
            k = r["kind"]
            c = NODES.get(k, "TCH_PIPEVALVE")
            a = r["ports"]
            require(
                valid(h) and r["handle"] == h and self.classes.get(h) == r["dxf_class"] == c,
                "水侧类别、归属或句柄不符",
            )
            require(type(a) is dict and all(valid(v) for v in a.values()), "端口字段不明")
            if k == "pipe":
                require(
                    a.keys() <= {"1", "2"}
                    and self.service[h]
                    and r["fields"].get("DN_LABEL")
                    and math.dist(xyz(r["geometry"]["START"]), xyz(r["geometry"]["END"])) > 0.001,
                    "水管无效",
                )
            elif k == "pipe_fitting":
                require(
                    1 <= len(a) <= 4 and a.keys() == {str(i + 1) for i in range(len(a))}, "管件槽号异常"
                )
                q = xyz(r["geometry"]["PT0"])
                points = r.get("repeat_points")
                if points is not None:
                    require(len(points) == len(a), "管件重复点数量不同")
                    if any(math.dist(q, xyz(p)) > TOL for p in points):
                        self.issue(h, "fitting_points_disagree")
            else:
                xyz(r["geometry"]["PT0"])
                require(not a, "未覆盖的阀件端口")
            if h in self.layer_issues:
                self.issue(h, "layer_pointer_issue")
            if h in self.hidden:
                self.issue(h, "hidden_record")

    def issue(self, h, basis, **info):
        self.issues[h].append(dict(handle=h, basis=basis, **info))

    def index_notes(self):
        for h in order(self.notes):
            n = self.notes[h]
            c = n["dxf_class"]
            if n["scope"] != "model" or c not in ("TCH_EQUIPMENT", "TCH_PIPEMULTDIM"):
                continue
            require(h in self.classes and self.classes[h] == c, "附加引用类别错位")
            for pos, e in enumerate(n["links"], 1):
                j = e["target"]
                ok = e["status"] == "port_backref"
                if j in self.service:
                    r = self.rows[j]
                    require(
                        e["dn_text"] == r["fields"]["DN_LABEL"]
                        and e["system"] == self.service[j]
                        and e["pipe_port_slots"] == incident(r, h)
                        and e["pipe_points"] == r["geometry"],
                        "水管引用与磁盘原值冲突",
                    )
                self.ann[j].append(
                    dict(
                        handle=h,
                        kind=c,
                        sequence=pos,
                        status=e["status"],
                        slot=e["pipe_port_slots"][0] if ok else None,
                        hidden=n["hidden"],
                    )
                )

    def join(self):
        rows = self.rows
        for h in self.nodes:
            r = rows[h]
            pipe = h in self.service
            for slot in ["1", "2"] if pipe else sorted(r["ports"]):
                j = r["ports"].get(slot)
                d = dict(handle=h, slot=slot, peer=j, point=endpoint(r, slot))
                if not j:
                    rel = dict(basis="open_slot")
                elif j in self.adj:
                    rel = edge(r, rows[j], slot)
                    if rel["basis"] == "mutual_xyz":
                        require(j not in self.adj[h], "重复互指")
                        self.adj[h][j] = (slot, rel["back_slot"])
                        if pipe:
                            self.links.append(d | rel | dict(service=self.service[h]))
                        continue
                else:
                    c = self.classes.get(j)
                    hits = [a for a in self.ann.get(h, []) if a["handle"] == j and a["slot"] == slot]
                    if c == "TCH_EQUIPMENT" and pipe:
                        rel = dict(
                            basis="equipment_id_only"
                            if len(hits) == 1
                            else "equipment_missing_backref",
                            peer_class=c,
                        )
                        self.external.append(d | rel)
                    else:
                        rel = dict(basis="outside_water_graph", peer_class=c)
                self.boundary.append(d | rel)
                self.issue(h, rel["basis"], slot=slot, peer=j)
                if j in self.adj and h not in rows[j]["ports"].values():
                    self.issue(j, "incoming_unanswered", peer=h)
        for h in self.nodes:
            for j, (a, b) in self.adj[h].items():
                require(self.adj[j].get(h) == (b, a), "双边独立比对失败")
        for h in self.fittings:
            system = {self.service[k] for k in self.adj[h]}
            r = rows[h]
            if len(system) > 1:
                refs = [
                    dict(
                        pipe=k,
                        system=self.service[k],
                        dn_text=rows[k]["fields"]["DN_LABEL"],
                        slot=self.adj[h][k][0],
                    )
                    for k in order(self.adj[h])
                ]
                self.mixed.append(
                    dict(handle=h, layer=r["layer"], point=r["geometry"]["PT0"], branches=refs)
                )
                self.issue(h, "mixed_service")
        require(len(self.links) * 2 == sum(map(len, self.adj.values())), "互指计数异常")

    def auxiliary(self):
        byvalve = defaultdict(list)
        rows = self.rows
        for h in self.pipes:
            r = rows[h]
            for j in r.get("other_references", []):
                if self.classes.get(j) == "TCH_PIPEVALVE":
                    byvalve[j].append(h)
                    continue
                b = self.service.get(j)
                self.others.append(
                    dict(
                        handle=h,
                        peer=j,
                        system=self.service[h],
                        peer_service=b,
                        peer_class=self.classes.get(j),
                        same_system=self.service[h] == b if b else None,
                        usable_edge=False,
                    )
                )
        for h in order(set(self.valves) | set(byvalve)):
            o = rows.get(h, {})
            claimed = o.get("auxiliary", [])
            back = byvalve[h]
            asserted = order(set(claimed + back))
            q = o.get("geometry", {}).get("PT0")
            on = None
            host = None
            along = None
            gap = None
            plan_gap = None
            if not claimed and not back:
                basis = "no_reference"
            elif len(claimed) != 1 or claimed != back or claimed[0] not in self.service:
                basis = "one_way_or_ambiguous"
            else:
                host = claimed[0]
                g = rows[host]["geometry"]
                distance, f = axis(q, g["START"], g["END"], 3)
                xy, _ = axis(q, g["START"], g["END"], 2)
                gap = round(distance, 6)
                plan_gap = round(xy, 6)
                along = round(f, 9)
                on = distance <= TOL and 0 <= f <= 1
                basis = "axis_candidate" if on else "axis_miss"
            record = dict(
                handle=h,
                basis=basis,
                pipe=host,
                service=self.service.get(host),
                owner_claim=claimed,
                pipe_claim=back,
                point=q,
                station_fraction=along,
                gap=gap,
                gap_xy=plan_gap,
                axis_match=on,
                usable_edge=False,
            )
            for j in asserted:
                if j in self.service:
                    self.inline[j].append(record)
            self.valve_evidence.append(record)
        require(len(self.valve_evidence) <= 16000 and len(self.others) <= 150000, "附加引用过多")

    def components(self):
        self.group = {}
        self.groups = {}
        for h in self.nodes:
            if h in self.group:
                continue
            self.group[h] = h
            todo = [h]
            for u in todo:
                for j in order(self.adj[u]):
                    if j not in self.group:
                        self.group[j] = h
                        todo.append(j)
            self.groups[h] = order(todo)
        require(set(self.group) == set(self.nodes), "遗漏孤立件")

    def describe(self, k):
        nodes = self.groups[k]
        edges = sum(len(self.adj[h]) for h in nodes) // 2
        systems = sorted({self.service[h] for h in nodes if h in self.service})
        bad = counts(e["basis"] for h in nodes for e in self.issues.get(h, []))
        acyclic = edges == len(nodes) - 1
        caps = order(h for h in nodes if self.cap(h))
        pipes = [h for h in nodes if h in self.service]
        joint = Counter(len(self.rows[h]["ports"]) for h in nodes if h not in self.service)
        reason = list(bad)
        if len(systems) != 1:
            reason.append("service_not_unique")
        if not acyclic:
            reason.append("cyclic")
        if len(nodes) > MAX_LOCAL:
            reason.append("local_limit")
        if not pipes or len(caps) < 2:
            reason.append("insufficient_ends")
        return dict(
            group=k,
            members=len(nodes),
            pipes=len(pipes),
            fittings=len(nodes) - len(pipes),
            mutual_edges=edges,
            systems=systems,
            acyclic=acyclic,
            cap_count=len(caps),
            three_port_records=joint[3],
            four_port_records=joint[4],
            issues=bad,
            blocking=sorted(set(reason)),
            eligible_for_local_path=not reason,
            axis_total=round(math.fsum(self.length(h) for h in pipes), 6),
            layer_service_spelling=sum(
                self.rows[h]["layer"].removeprefix("V") != "PIPE-" + self.service[h] for h in pipes
            ),
            inline_axis_misses=sum(
                r["basis"] != "axis_candidate" for h in pipes for r in self.inline.get(h, [])
            ),
        )

    def cap(self, h):
        return (
            h not in self.service
            and h in self.adj
            and len(self.adj[h]) == len(self.rows[h]["ports"]) == 1
        )

    def length(self, h):
        g = self.rows[h]["geometry"]
        return math.dist(g["START"], g["END"])

    def walk(self, start, end):
        require(
            start != end and start in self.group and self.group[start] == self.group.get(end),
            "只允许同一互指组的两个不同端件",
        )
        k = self.group[start]
        require(
            self.summaries[k]["eligible_for_local_path"],
            "混合服务、环、缺口、遮蔽或限额，不能据此给出完整组内路径",
        )
        require(
            start not in self.service and end not in self.service,
            "必须明确两端管件，不能把直段中点当节点",
        )
        prev = {start: None}
        q = [start]
        for i in q:
            for j in order(self.adj[i]):
                if j == prev[i]:
                    continue
                require(j not in prev, "出现环")
                prev[j] = i
                q.append(j)
        path = [end]
        while path[-1] != start:
            path.append(prev[path[-1]])
        return self.route(path[::-1])

    def route(self, seq):
        require(
            3 <= len(seq) <= MAX_LOCAL and len(seq) % 2 == 1 and len(seq) == len(set(seq)),
            "路径过大或重复",
        )
        k = self.group[seq[0]]
        require(self.summaries[k]["eligible_for_local_path"], "不合格引用组")
        seg = []
        branches = []
        for i, h in enumerate(seq):
            require(self.group[h] == k and (h in self.service) == bool(i % 2), "水管、管件交替失败")
            if not i % 2:
                if len(self.adj[h]) >= 3:
                    branches.append(
                        dict(
                            handle=h,
                            arity=len(self.adj[h]),
                            off_path=order(self.adj[h].keys() - set(seq)),
                        )
                    )
                continue
            a, b = seq[i - 1], seq[i + 1]
            r = self.rows[h]
            require(self.adj[h].keys() == {a, b}, "路径引用不连贯")
            along = r["ports"]["1"] == a
            taps = sorted(
                [x for x in self.inline.get(h, []) if x["axis_match"]],
                key=lambda x: (x["station_fraction"] if along else -x["station_fraction"], x["handle"]),
            )
            seg.append(
                dict(
                    pipe=h,
                    service=self.service[h],
                    from_node=a,
                    to_node=b,
                    start_to_end=along,
                    dn_text=r["fields"]["DN_LABEL"],
                    axis=round(self.length(h), 6),
                    valve_candidates=[v["handle"] for v in taps],
                    valves_to_review=[
                        v["handle"] for v in self.inline.get(h, []) if not v["axis_match"]
                    ],
                    annotation_refs=[
                        v["handle"] for v in self.ann.get(h, []) if v["kind"] == "TCH_PIPEMULTDIM"
                    ],
                )
            )
        return dict(
            group=k,
            handles=seq,
            segments=seg,
            branches=branches,
            axis_sum=round(math.fsum(self.length(x["pipe"]) for x in seg), 6),
            flow_direction_verified=False,
        )

    def first_span(self, cap):
        require(self.cap(cap), "非单端管件")
        seq = [cap]
        while True:
            more = self.adj[seq[-1]].keys() - set(seq)
            if len(more) != 1:
                break
            seq.append(next(iter(more)))
            require(len(seq) <= MAX_LOCAL, "超过局部上限")
        return self.route(seq)
