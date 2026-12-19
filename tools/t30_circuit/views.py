"""Read-only views. No stable identities unless bound to the verified source digest."""

from collections import Counter
from eng import require
from t30_local.model import fingerprint
from t30_metric import survey
from t30_recovery.store import focus_key
from t30_resave.store import order, page, paged
from .graph import Graph
from .trace import group, brief, path
from .impact import bind, calculate

VIEWS = (
    "summary",
    "members",
    "links",
    "boundary",
    "outlets",
    "associations",
    "ducts",
    "tees",
    "orientation",
    "discrepancies",
    "blocking",
    "warnings",
)
INDEX = (
    "fcus",
    "components",
    "unresolved",
    "r27_difference",
    "boundary",
    "rigid_gap",
    "section_difference",
    "outlet_conflict",
    "service_conflict",
    "outlets",
)


def selected(rows, offset, limit):
    page(offset, limit)
    return paged(rows, offset, limit) | dict(ordered_set_sha256=fingerprint(rows))


def stats(seq):
    return dict(sorted(Counter(seq).items()))


class Analysis:
    def __init__(self, rows, meta):
        self.graph = Graph(rows)
        self.meta = meta
        self.cache = {}

    def circuit(self, cid):
        if cid not in self.cache:
            self.cache[cid] = group(self.graph, cid)
        return self.cache[cid]

    def token(self, cid):
        return bind(self.meta, self.circuit(cid))

    def index(self, view="fcus", offset=0, limit=12, tag=None, window=None):
        page(offset, limit)
        g = self.graph
        require(view in INDEX, "未知风路范围")
        require(
            tag is None
            or type(tag) is str
            and 0 < len(tag) <= 128
            and tag == tag.strip()
            and tag.isprintable(),
            "设备代号应为非空原文",
        )
        require(
            view in ("fcus", "unresolved", "r27_difference") or (window is None and tag is None),
            "图窗和代号只用于盘管，不能裁断关联图",
        )
        items = []
        nodes = []
        mapped = []
        for h in g.nodes:
            r = g.rows[h]
            if r["kind"] != "fcu":
                continue
            cid = g.group[h]
            ev = self.circuit(cid)
            c = ev["summary"]
            info = brief(r)
            t = dict(
                **info,
                component=cid,
                state=c["state"],
                has_slot4="4" in r["ports"],
                ducts=c["node_types"].get("duct", 0),
                terminal_candidates=c["candidate_terminals"],
                conditional_sum=c["conditional_terminal_sum"],
                difference_count=c["delta_count"],
                blocking=c["blocking"],
                warnings=c["warnings"],
                circuit_sha256=self.token(cid),
            )
            nodes.append(t)
            if t["has_slot4"]:
                mapped.append(t)
            if tag is not None and t["tag"] != tag:
                continue
            if window is not None and (
                not t["point"] or not survey.inside(t["point"], window["bounds"])
            ):
                continue
            if view == "fcus" or t["state"] == view:
                items.append(t)
        if view == "components":
            items = [
                self.circuit(cid)["summary"] | dict(circuit_sha256=self.token(cid))
                for cid in g.components
            ]
        if view == "boundary":
            items = g.breaks
        if view == "rigid_gap":
            items = [v for v in g.edges if v["location"] == "rigid_endpoints" and v["near"] is False]
        if view == "section_difference":
            items = [
                v for v in g.edges if v["location"] == "rigid_endpoints" and v["section_equal"] is False
            ]
        if view == "service_conflict":
            items = [v for v in g.edges if v["service_conflict"]]
        if view == "outlet_conflict":
            items = [
                v
                for v in g.pairs.values()
                if v["ref_count"] and (not v["same_service"] or not v["near_xy"])
            ]
        if view == "outlets":
            items = [
                dict(**g.taps[h], candidate_components=g.candidates(h), oriented=False)
                for h in g.outlets
            ]
        return dict(
            **self.meta,
            view=view,
            tag=tag,
            window=window,
            counts_before_filter=dict(
                reference_components=len(g.components),
                air_nodes=len(g.nodes),
                terminals=len(g.outlets),
                ducts=len(g.ducts),
                fcu=len(nodes),
                with_slot4=len(mapped),
                by_status_for_slot4=stats(t["state"] for t in mapped),
                reciprocal_pairs=len(g.edges),
                boundary_refs=len(g.breaks),
                pair_basis=stats(x["location"] for x in g.edges),
            ),
            **selected(items, offset, limit),
        )

    def trace(self, h, view="summary", offset=0, limit=12):
        page(offset, limit)
        h = focus_key(h)
        g = self.graph
        require(view in VIEWS and (view != "summary" or offset == 0), "未知范围或摘要不能翻页")
        cids = g.candidates(h)
        if len(cids) != 1:
            require(
                view in ("summary", "associations"),
                "风口未定位唯一引用组，先核所有直接引用与同服务投影候选",
            )
            return dict(
                **self.meta,
                focus=h,
                view=view,
                resolution="ambiguous" if cids else "unattached",
                candidate_count=len(cids),
                circuit_sha256=None,
                **selected(g.associations[h], offset, limit),
            )
        cid = cids[0]
        ev = self.circuit(cid)
        s = ev["summary"]
        entry = next((t for t in ev["outlets"] if t["terminal"] == h), None)
        return dict(
            **self.meta,
            focus=h,
            view=view,
            resolution="one_reference_component",
            focus_terminal=entry,
            summary=s,
            circuit_sha256=self.token(cid),
            **selected(ev[view] if view != "summary" else [], offset, limit),
        )

    def route(self, start, end, digest, offset, limit):
        page(offset, limit)
        first = focus_key(start)
        last = focus_key(end)
        g = self.graph
        require(first and last and first != last, "指定两个不同对象")
        cids = g.candidates(first)
        require(
            len(cids) == 1 and g.candidates(last) == cids,
            "两端不属于同一唯一引用组，不能跨空缺或单向边追踪",
        )
        cid = cids[0]
        ev = self.circuit(cid)
        info = ev["summary"]
        require(
            digest == self.token(cid)
            and info["is_tree_by_ids"]
            and "over_local_limit" not in info["blocking"],
            "树摘要不符、有环或超限",
        )

        def anchor(k):
            if k in g.group:
                return k, None
            term = next((x for x in ev["outlets"] if x["terminal"] == k), None)
            require(
                term and not term["problem"] and term["candidate"], "该风口的引用与投影不能唯一绑定"
            )
            return term["candidate"], dict(
                terminal=k, duct=term["candidate"], basis=term["basis"], physical_link_proved=False
            )

        x, entry = anchor(first)
        y, exit = anchor(last)
        todo = [x]
        parent = {x: None}
        for h in todo:
            if h == y:
                break
            for nxt in order(g.adj[h]):
                if nxt not in parent:
                    parent[nxt] = h
                    todo.append(nxt)
        require(y in parent, "无可核对的引用链")
        chain = path(parent, y)
        steps = []
        for i, h in enumerate(chain):
            peer = chain[i + 1] if i + 1 < len(chain) else None
            step = dict(index=i + 1, **brief(g.rows[h]), following=peer)
            if peer:
                one, two, v = g.adj[h][peer]
                step.update(exit_slot=one, following_slot=two, link=v)
            steps.append(step)
        problems = [x for x in ev["blocking"] if x["handle"] in chain or x.get("peer") in chain]
        return dict(
            **self.meta,
            from_handle=first,
            to_handle=last,
            entry=entry,
            exit=exit,
            circuit_sha256=digest,
            summary=info,
            order_basis="请求顺序，互指链不是风向。风口若存在只以候选挂接在两端。",
            path_blockers=stats(x["code"] for x in problems),
            path_check_required=bool(ev["blocking"] or ev["warnings"]),
            **selected(steps, offset, limit),
        )

    def impact(self, root, digest, policy, changes=None, include_xy=False):
        root = focus_key(root)
        g = self.graph
        require(root in g.group and g.rows[root]["kind"] == "fcu", "指定同版唯一盘管句柄")
        return self.meta | calculate(
            self.meta, self.circuit(g.group[root]), root, digest, policy, changes, include_xy
        )


def locate_members(a, cid):
    g = a.graph
    return set(g.components[cid]) | set(g.related[cid])


def handoff(a, b, h, digest):
    h = focus_key(h)
    ids = a.graph.candidates(h)
    require(len(ids) == 1 and digest == a.token(ids[0]), "源选取不唯一或树指纹已变")
    cid = ids[0]
    left = a.circuit(cid)
    members = locate_members(a, cid)
    require("over_local_limit" not in left["summary"]["blocking"], "源引用组超出范围")
    cover = set(b.graph.group) | set(b.graph.taps)
    dest = b.graph.candidates(h) if h in cover else []
    base = dict(
        focus=h,
        source=a.meta,
        candidate=b.meta,
        source_circuit_sha256=digest,
        source_summary=left["summary"],
        target_candidates=len(dest),
        same_lineage_declared=True,
        verified_equivalence=False,
    )
    if len(dest) != 1:
        return base | dict(status="target_not_unique", same_projection=False)
    right = b.circuit(dest[0])
    other = locate_members(b, dest[0])
    require("over_local_limit" not in right["summary"]["blocking"], "目标引用组超出范围")
    diffviews = [name for name in VIEWS if fingerprint(left[name]) != fingerprint(right[name])]
    same = members == other and not diffviews
    return base | dict(
        candidate_summary=right["summary"],
        candidate_circuit_sha256=b.token(dest[0]),
        same_projection=same,
        status="same_local_projection" if same else "changed_local_projection",
        missing=order(members - other),
        added=order(other - members),
        different_views=diffviews,
        scope="只对应所选局部的互指图、风口候选、接口证据与风量投影，不保证整图、记录字节、全部原生属性或现场相同。",
    )
