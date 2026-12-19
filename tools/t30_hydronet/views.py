"""Query projections over authenticated local snapshots. All network keys are bound to the drawing version."""

from pathlib import Path
from threading import RLock
import os
from eng import BASE, require
from t30_local.model import ALIASES, valid_hash
from t30_engine.versions import ALIAS
from t30_recovery import compare as lineage
from t30_recovery.store import focus_key
from t30_resave import store
from t30_notes import store as supplement
from t30_circuit.views import Analysis
from . import VERSION, reader
from t30_local.model import fingerprint as fp
from .piping import Piping, item, order, counts, by_handle, TOL
from .ends import Survey
from .pair import pair

POOL = []
LOCK = RLock()
SUPPLEMENT = {"TCH_EQUIPMENT", "TCH_PIPEMULTDIM"}


def guard(source, key):
    reader.require_parent()
    valid_hash(key)
    require(
        type(source) is str and 0 < len(source) < 500 and not any(ord(c) < 32 for c in source),
        "需要具体图纸",
    )
    p = Path(source)
    paths = ("branch-", "stretch-", "project-", "local-")

    def screened(q):
        return not any(part in (".", "..") or part.lower().startswith(paths) for part in q.parts)

    require(
        screened(p)
        and (
            source in ALIASES
            or source in ALIAS
            or any(p.is_relative_to(BASE / k) for k in ("inbox", "runs"))
        ),
        "仅登记版或获准的独立副本，不进入试验目录",
    )
    path = store.stamp(source, key)
    require(
        screened(path)
        and (source in ALIASES or source in ALIAS or path == p)
        and not any(os.path.lexists(path.with_suffix(x)) for x in (".dwl", ".dwl2")),
        "工作区、路径或锁不符",
    )
    return path


def page(rows, offset, limit):
    require((not rows and offset == 0) or 0 <= offset < len(rows), "分页起点超界")
    return store.paged(rows, offset, limit) | dict(ordered_set_sha256=fp(rows))


def read(source, key):
    path = guard(source, key)
    with LOCK:
        s = store.load(source, key)
        require(s.path == path and s.key == key, "版本不一致")
        notes = {}
        if (
            source not in ALIASES
            and source not in ALIAS
            and any(s.w.headers[h][1] in SUPPLEMENT for h in s.frame.native)
        ):
            n = supplement.load(source, key)
            require(n.s is s, "水管、附加标注或设备不是同一快照")
            notes = n.notes
        for old, with_notes, index in POOL:
            if old is s and with_notes == bool(notes):
                break
        else:
            index = Index(s, notes)
            POOL.append((s, bool(notes), index))
            if len(POOL) > 2:
                POOL.pop(0)
    require(guard(source, key) == path, "输入已变")
    return index


class Index:
    def __init__(self, s, notes):
        self.s = s
        self.meta = s.meta()
        self.token = fp([VERSION, self.meta, bool(notes)])
        classes = {h: s.w.headers[h][1] for h in s.frame.native if s.w.headers[h][0] == s.w.model}
        self.g = g = Piping(
            s.top, classes, notes, [h for h in s.top if s.w.headers[h][3]], s.frame.issues
        )
        self.survey = z = Survey(g)
        self._air = None
        self.tokens = {}
        self.excluded = [
            dict(
                handle=h,
                dxf_class=classes[h],
                reason=s.rejected[h]["reason"] if h in s.rejected else "not_covered",
            )
            for h in order(classes)
            if h not in s.top
            and classes[h] in ("TCH_PIPE", "TCH_PIPEFITTING", "TCH_PIPEVALVE", "TCH_DBHEQUIPMENT")
        ]
        self.device_refs = []
        for h in order(s.top):
            r = s.top[h]
            if r["kind"] not in ("fcu", "air_equipment"):
                continue
            for j in order(
                (set(r["ports"].values()) | set(r.get("auxiliary", [])) | set(z.equipment.get(h, [])))
                & g.service.keys()
            ):
                d = dict(
                    handle=h,
                    peer=j,
                    device_class=r["kind"],
                    device_label=r["fields"].get("S5"),
                    service=g.service[j],
                    device_slots=sorted(slot for slot, v in r["ports"].items() if v == j),
                    device_auxiliary=j in r.get("auxiliary", []),
                    pipe_auxiliary=h in g.rows[j].get("auxiliary", []),
                    connected=False,
                )
                self.device_refs.append(d)
        self.overview = dict(
            pipe_count=len(g.pipes),
            fitting_count=len(g.fittings),
            service_counts=counts(g.service.values()),
            rigid_pairs=len(g.links),
            boundary_by_basis=counts(x["basis"] for x in g.boundary),
            reference_groups=len(g.groups),
            path_groups=sum(x["eligible_for_local_path"] for x in g.summaries.values()),
            mixed_fittings=len(g.mixed),
            valves=counts(v["basis"] for v in g.valve_evidence),
            nonvalve_other_references=len(g.others),
            pipe_to_pipe_other=sum(x["peer_service"] is not None for x in g.others),
            pipe_auxiliary_refs=sum(len(g.rows[h].get("auxiliary", [])) for h in g.pipes),
            device_pairs=len(self.device_refs),
            annotation_and_equipment_links=counts(
                r["kind"] + ":" + r["status"] for records in g.ann.values() for r in records
            ),
            fcu_records=len(z.units),
            fcu_slot_4=sum(bool(v["air_slot"]) for v in z.units.values()),
            water_tip_states={
                slot: counts(v["states"][slot] for v in z.units.values()) for slot in ("1", "2", "3")
            },
            common_offsets=sum(bool(v["offset_pattern"]) for v in z.units.values()),
            fcu_all_three_candidates=sum(
                all(not r["blocking"] for r in v["slots"].values()) for v in z.units.values()
            ),
            unmapped_water_or_equipment=len(self.excluded),
            not_traversed_top_classes=counts(cl for h, cl in classes.items() if h not in s.top),
            top_only=True,
            layer_issues=s.summary["layer_issues"],
            external_flags=s.summary["external_flags"],
            notes_supplement=bool(notes),
            tolerance_drawing_units=TOL,
        )

    def wind(self, h):
        if self._air is None:
            self._air = Analysis(self.s.top, self.meta)
        x = self._air
        cid = x.graph.group[h]
        r = x.circuit(cid)
        s = r["summary"]
        return dict(
            circuit_sha256=x.token(cid),
            state=s["state"],
            conditional_sum=s["conditional_terminal_sum"],
            blocking=s["blocking"],
            warnings=s["warnings"],
            outlets=[dict(handle=v["terminal"], R27=v["R27"]) for v in r["outlets"]],
            differences=r["discrepancies"],
        )

    def group_token(self, k):
        require(k in self.g.groups, "未找到管组")
        if k not in self.tokens:
            self.tokens[k] = fp(
                [
                    self.token,
                    self.g.summaries[k],
                    self.g.groups[k],
                    self.survey.group_members.get(k, []),
                ]
            )
        return self.tokens[k]

    def cluster(self, h):
        i = focus_key(h)
        require(i in self.g.group, "需要可读顶层水管或管件句柄")
        return self.g.group[i]

    def group_row(self, k):
        return self.g.summaries[k] | dict(
            component_sha256=self.group_token(k),
            fcu_tip_count=len(self.survey.group_members.get(k, [])),
        )

    def survey_page(self, view, offset, limit):
        g = self.g
        z = self.survey
        if view == "summary":
            require(offset == 0, "摘要不分页")
            rows = []
        elif view == "groups":
            rows = [self.group_row(k) for k in g.groups]
        elif view == "equipment":
            rows = g.external
        elif view == "mixed":
            rows = g.mixed
        elif view == "boundaries":
            rows = by_handle(g.boundary)
        elif view == "device_refs":
            rows = self.device_refs
        elif view == "other_refs":
            rows = g.others
        elif view == "valves":
            rows = g.valve_evidence
        elif view == "valve_review":
            rows = [v for v in g.valve_evidence if not v["axis_match"]]
        elif view == "fcus":
            rows = [z.brief(h) for h in z.fcus]
        elif view == "offsets":
            rows = [z.brief(h) for h in z.fcus if z.units[h]["offset_pattern"]]
        elif view == "unread":
            rows = self.excluded
        elif view == "titles":
            rows = [
                dict(handle=h, **self.s.rows[h]["fields"], point=self.s.rows[h]["geometry"]["PT0"])
                for h in order(self.s.rows)
                if self.s.rows[h]["kind"] == "drawing_name" and self.s.w.headers[h][0] == self.s.w.model
            ]
        elif view == "end_review":
            rows = []
            for h in z.fcus:
                for i, v in z.report(h)["slots"].items():
                    x = v["stop"]
                    if x and x["kind"] == "unclaimed_end":
                        rows.append(
                            dict(
                                handle=h,
                                slot=i,
                                service=v["service"],
                                evidence=v["evidence"],
                                start_cap=v["cap"],
                                end_cap=x["handle"],
                                coincident_xyz=sum(q["near_xyz"] for q in x["other_group_xy"]),
                                other_group_xy=x["other_group_xy"],
                                connection_proved=False,
                            )
                        )
        else:
            raise ValueError("未知盘点视图")
        return dict(summary=self.overview, view=view, **page(rows, offset, limit))

    def trace(self, h, view, offset, limit):
        k = self.cluster(h)
        g = self.g
        group = g.groups[k]
        members = set(group)
        if view == "members":
            rows = [
                item(g.rows[j])
                | dict(
                    hidden=j in g.hidden,
                    layer_issue=j in g.layer_issues,
                    mutual_xyz=order(g.adj[j]),
                    single_cap=g.cap(j),
                    repeat_points=g.rows[j].get("repeat_points"),
                )
                for j in group
            ]
        elif view == "links":
            rows = [v for v in g.links if v["handle"] in members]
        elif view == "issues":
            rows = by_handle([q for j in group for q in g.issues.get(j, [])])
        elif view == "fcus":
            rows = self.survey.group_members.get(k, [])
        elif view == "valves":
            rows = [
                v for v in g.valve_evidence if members.intersection(v["pipe_claim"] + v["owner_claim"])
            ]
        elif view == "auxiliary":
            rows = [v for v in g.others if v["handle"] in members or v["peer"] in members]
        elif view == "device_refs":
            rows = [v for v in self.device_refs if v["peer"] in members]
        elif view == "annotations":
            rows = [dict(pipe=j, **v) for j in group for v in g.ann.get(j, [])]
        elif view == "ends":
            rows = [
                dict(
                    handle=j,
                    point=g.rows[j]["geometry"]["PT0"],
                    near_fcus=[dict(handle=v[0], slot=v[1]) for v in self.survey.claims.get(j, [])],
                )
                for j in group
                if g.cap(j)
            ]
        else:
            raise ValueError("未知管组视图")
        return dict(summary=self.group_row(k), view=view, **page(rows, offset, limit))

    def route(self, start, end, digest):
        i, j = map(focus_key, (start, end))
        k = self.cluster(i)
        require(valid_hash(digest) == self.group_token(k), "管组指纹不同，须按本版重新追溯")
        return dict(component_sha256=digest, order="as_requested", **self.g.walk(i, j))

    def fcu(self, h):
        i = focus_key(h)
        result = self.survey.report(i)
        result.pop("fcu_sha256")
        for v in result["slots"].values():
            for e in v["nearest"]:
                e["component_sha256"] = self.group_token(e["group"])
        result["air"] = self.wind(i) if result["air_slot"] else None
        return result | dict(unit_sha256=fp([self.token, result]))

    def sheets(self, a, b, reference_layer, view, offset, limit):
        z = pair(self, a, b, reference_layer)
        require(view in ("pairs", "unassigned_candidates", "reference_lines"), "未知风水对照视图")
        return dict(
            summary=z["summary"],
            pair_sha256=z["pair_sha256"],
            view=view,
            **page(z[view], offset, limit),
        )

    def fields(self, h):
        g = self.g
        r = g.rows.get(h)
        if not r:
            return None
        raw = item(r) | dict(hidden=h in g.hidden, layer_issue=h in g.layer_issues)
        if h in g.group:
            raw["rigid_neighbors"] = order(g.adj[h])
            raw["issues"] = g.issues.get(h, [])
            raw["annotations"] = g.ann.get(h, [])
            raw["component_members_sha256"] = fp(g.groups[g.group[h]])
        if h in self.survey.units:
            raw["hints"] = r.get("interface_hints", {})
            raw["water"] = self.survey.brief(h)
            raw["wind"] = self.wind(h) if "4" in r["ports"] else None
            if raw["wind"]:
                raw["wind"].pop("circuit_sha256")
        return raw


def compare(a, b, view, focus, offset, limit):
    x = a.s
    y = b.s
    require(
        x.key != y.key and (x.profile, y.profile) in (("map32", "resaved"), ("resaved", "resaved")),
        "须按已核实同源的独立版次比较",
    )
    top = lineage.same_scope(x.frame, y.frame)
    both = x.frame.native & y.frame.native
    native = sum(x.w.headers[h][:2] == y.w.headers[h][:2] for h in both)
    require(
        native > 0 and native >= 0.8 * max(len(x.frame.native), len(y.frame.native)),
        "非同版可比专业范围",
    )

    def keys(t):
        return (
            set(t.g.nodes)
            | set(t.g.valves)
            | set(t.survey.units)
            | {h for h, r in t.g.rows.items() if r["kind"] == "air_equipment"}
        )

    ids = keys(a) | keys(b)
    rows = []
    changed = []
    unavailable = []
    focus = focus_key(focus)
    require(
        not focus or (focus in ids and offset == 0 and view == "all"),
        "焦点须在比较范围内且不与分页或筛选叠加",
    )
    for h in order(ids):
        left, r = a.fields(h), b.fields(h)
        comparable = bool(
            left and r and left["kind"] == r["kind"] and x.w.headers[h][:2] == y.w.headers[h][:2]
        )
        diff = (
            sorted(k for k in left.keys() | r.keys() if left.get(k) != r.get(k)) if comparable else None
        )
        if diff:
            changed.append(h)
        if not comparable:
            unavailable.append(h)
        before = left.get("auxiliary") if left else None
        after = r.get("auxiliary") if r else None
        value = dict(
            handle=h,
            kind=(left or r)["kind"],
            comparable=comparable,
            differences=diff,
            before_aux=before if before != after else None,
            after_aux=after if before != after else None,
            record_bytes_equal=x.frame.hashes.get(h) == y.frame.hashes.get(h) if comparable else None,
        )
        if focus == h:
            value.update(before=left, after=r)
        rows.append(value)
    totals = dict(
        scope=len(ids),
        unpaired=len(unavailable),
        changed=len(changed),
        different_record_bytes=sum(v["record_bytes_equal"] is False for v in rows),
        fields=counts(key for v in rows for key in v["differences"] or []),
        auxiliary_removed=sum(
            len(set(v["before_aux"] or []) - set(v["after_aux"] or [])) for v in rows if v["comparable"]
        ),
        auxiliary_added=sum(
            len(set(v["after_aux"] or []) - set(v["before_aux"] or [])) for v in rows if v["comparable"]
        ),
    )
    if focus:
        out = [v for v in rows if v["handle"] == focus]
    elif view == "all":
        out = rows
    elif view == "changed":
        out = [v for v in rows if v["differences"]]
    elif view == "unpaired":
        out = [v for v in rows if not v["comparable"]]
    else:
        raise ValueError("未知比较视图")
    return dict(
        model_overlap=top,
        native_overlap=native,
        summary=totals,
        view=view,
        comparison_sha256=fp([a.token, b.token, totals, rows]),
        scope="已解码水管、管件、阀件、盘管和设备公共字段。未配对、层问题及空缺另核。排除存储标记、解析警示与跨族无共同证据的重复点。即使无变化不等价于整图或实机相同。",
        verified_equivalence=False,
        **page(out, offset, limit),
    )
