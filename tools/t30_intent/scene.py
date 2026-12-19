"""A semantic index. Target identity is from the bound source, never the desired result or an earlier handle."""

from dataclasses import dataclass
import math
from copy import deepcopy
from eng import require
from hvac_stage.store import closed
from t30_local import model
from t30_engine import versions
from t30_systems import bind
from t30_disk import store, evidence
from . import language, VERSION

PLAIN = {"text", "mtext", "line", "circle", "arc", "block", "polyline"}
GROUP = {"room_total", "room_each"}


@dataclass
class Scene:
    source: str
    sha: str
    disk: dict
    top: dict | None
    master: dict | None
    objects: dict
    floor: dict | None
    refs: dict


def current(scene):
    require(store.disk_source(scene.source, scene.sha)[1] == scene.sha, "DWG 在处理中改变")


def load(source, sha, master=None, need_top=False):
    model.valid_hash(sha)
    idx = store.load(source, sha)
    summary = idx["summary"]
    reg = source in model.ALIASES or source in versions.ALIAS
    top = (
        versions.source(source, sha)
        if source in versions.ALIAS
        else model.load(source, sha)
        if reg or need_top
        else None
    )
    if top is not None:
        require(
            top["meta"]["total"] == summary["top"]
            and top["meta"]["native_count"] == summary["tch"]
            and top["meta"]["units"] == summary["units"],
            "双索引总数、单位或版本不一致",
        )
    ctx = bind.build(source, sha, master) if master is not None or source == bind.H10 else None
    scene = assemble(source, sha, idx, top, ctx, master, reg, need_top)
    current(scene)
    return scene


def assemble(source, sha, idx, top, ctx, master, registered, need_top=True):
    d = idx["rows"]
    objects = {}
    refs = {}
    rows = top["rows"] if top is not None else {}
    paths = top.get("paths", {}) if registered else {}
    for h, r in d.items():
        k = r["kind"]
        f = r["fields"]
        g = r["geometry"]
        t = rows.get(h, {})
        if top is not None:
            require(
                t.get("dxf_class") == r["dxf_class"] and t.get("layer") == r["layer"],
                "构件身份冲突 " + h,
            )
        proof = registered and t.get("fields") and t.get("kind") == k
        if proof:
            for key in (
                ("R27",)
                if k in ("duct", "terminal")
                else ("S5",)
                if k == "fcu"
                else ("SYSTYPE",)
                if k == "pipe"
                else ()
            ):
                if key in t["fields"] and key in f:
                    require(f[key] == t["fields"][key], "登记与磁盘关键字段不符 " + h)
        wh = None
        source_wh = None
        if k in ("duct", "terminal"):
            if proof and "R2" in t["fields"] and "R3" in t["fields"]:
                wh = [t["fields"]["R2"], t["fields"]["R3"]]
                source_wh = "same_version_readback"
            elif f.get("I0") == 0 and "R2" in f and "R3" in f:
                wh = [f["R2"], f["R3"]]
                source_wh = "rectangular_map_candidate"
            elif "section" in r["inferred"]:
                wh = r["inferred"]["section"]["value"]
                source_wh = "neighbour_inference"
        fields = dict(
            tag=f.get("S5") if k == "fcu" else None,
            outlet_type=f.get("S5") if k == "terminal" else None,
            flow_m3h=f.get("R27") if k in ("terminal", "duct") else None,
            system=f.get("SYSTYPE") or f.get("S3"),
            dn=t.get("dn") if proof else None,
            dn_label=f.get("DN_LABEL"),
            width_mm=wh[0] if wh else None,
            height_mm=wh[1] if wh else None,
            section_basis=source_wh,
            label=f.get("S0") if k == "hvac_dimension" else None,
        )
        if idx["summary"]["units"] != "Millimeters":
            if wh:
                fields["section_drawing"] = wh
            fields.pop("width_mm")
            fields.pop("height_mm")
        xyz = (
            [g[n] for n in ("START", "END") if n in g]
            if k in ("duct", "pipe", "legacy_duct")
            else [g[n] for n in ("PT0", "PT6", "PT7") if n in g]
        )
        row = dict(
            handle=h,
            kind=k,
            layer=r["layer"],
            points=xyz,
            zones=[],
            rooms=[],
            roles=[],
            fields={key: v for key, v in fields.items() if v is not None},
            evidence="same_version_readback_and_disk" if proof else "disk",
            ports=r["ports"],
        )
        objects[h] = row
        if proof:
            if t.get("zone"):
                row["zones"] = [t["zone"]]
            if t.get("room_id") or t.get("room"):
                row["rooms"] = [str(t.get("room_id") or t["room"])]
        if k == "fcu":
            for slot, role in [("2", "supply_port"), ("3", "return_port")]:
                if slot in r["ports"]:
                    refs.setdefault(r["ports"][slot], []).append((h, role))
    if top is not None and need_top:
        for h, t in rows.items():
            if t["kind"] not in PLAIN:
                continue
            points = [t[k] for k in ("point", "end") if k in t]
            objects[h] = dict(
                handle=h,
                kind=t["kind"],
                layer=t["layer"],
                points=points,
                zones=[],
                rooms=[],
                roles=[],
                fields={"text": t["text"]} if "text" in t else {},
                ports={},
                evidence="top_level",
            )
    if ctx:
        require(ctx["sha256"] == sha, "台账异版")
        # A supplied ledger is authoritative for semantic groups. Do not inherit any old room or zone name.
        for item in objects.values():
            item["rooms"] = []
            item["zones"] = []
        paths = {h: (t["room"], t["ducts"]) for h, t in ctx["outlets"].items()}
        for z, u in ctx["zones"].items():
            t = objects[u["handle"]]
            t["zones"] = [z]
            t["rooms"] = u["room_ids"][:]
        for h, t in ctx["outlets"].items():
            objects[h]["rooms"] = [t["room"]]
            objects[h]["zones"] = [t["zone"]]
            for j in t["route"]:
                objects[j]["zones"] = sorted(set(objects[j]["zones"]) | {t["zone"]})
                objects[j]["rooms"] = sorted(set(objects[j]["rooms"]) | {t["room"]})
        for z, pair in ctx["water_paths"].items():
            for arm in pair.values():
                for h in arm["path"]:
                    objects[h]["zones"] = sorted(set(objects[h]["zones"]) | {z})
    for j, items in refs.items():
        if j not in objects or len(items) != 1 or objects[j]["kind"] != "pipe":
            continue
        u, role = items[0]
        system = {"supply_port": "空冷供水", "return_port": "空冷回水"}[role]
        if objects[j]["fields"].get("system") != system:
            continue
        objects[j]["roles"].append(role)
        objects[j]["zones"] = sorted(set(objects[j]["zones"] + objects[u]["zones"]))
        objects[j]["fcu_ref"] = u
    for h, (_, steps) in paths.items():
        require(h in objects and steps and all(x in objects for x in steps), "风口或支路证据未覆盖")
        for i, j in enumerate(steps):
            t = objects[j]
            t["rooms"] = sorted(set(t["rooms"] + objects[h]["rooms"]))
            if i == 0 and "first_duct" not in t["roles"]:
                t["roles"].append("first_duct")
            if i == len(steps) - 1 and "last_duct" not in t["roles"]:
                t["roles"].append("last_duct")
    return Scene(source, sha, idx, top, master, objects, ctx, refs)


def where(s, query):
    require(
        "around" not in query
        or query["around"]["units"] == "drawing"
        or s.disk["summary"]["units"] == "Millimeters",
        "单位未证实，禁止把图内值当作毫米",
    )
    found = []
    unknown_positions = 0
    unknown_properties = 0
    for h, item in s.objects.items():
        if item["kind"] != query["kind"]:
            continue
        ok = True
        unmeasured = False
        for k, v in query.items():
            if k in ("kind", "around", "extreme"):
                continue
            if k in ("zone", "room", "role"):
                if k != "role" and not item[k + "s"]:
                    unmeasured = True
                    continue
                if v.casefold() not in {u.casefold() for u in item[k + "s"]}:
                    ok = False
                    break
            else:
                a = item[k] if k in ("handle", "layer") else item["fields"].get(k)
                if a is None:
                    unmeasured = True
                    continue
                if not (
                    a == v
                    or (k in ("handle", "tag") and isinstance(a, str) and a.casefold() == v.casefold())
                ):
                    ok = False
                    break
        if not ok:
            continue
        points = item["points"]
        gap = None
        if "around" in query or "extreme" in query:
            if not points:
                unknown_positions += 1
                continue
            if "around" in query:
                around = query["around"]
                pt = around["point"]
                size = len(pt)
                ends = [p[:size] for p in points]
                gap = (
                    model.point_dist(pt, *ends)
                    if len(ends) == 2 and item["kind"] in ("line", "pipe", "duct", "legacy_duct")
                    else min(math.dist(pt, p) for p in ends)
                )
                if gap > around["radius"]:
                    continue
        if unmeasured:
            unknown_properties += 1
            continue
        found.append((item, gap))
    if "extreme" in query and found:
        axis, op = query["extreme"].split("_")
        i = 0 if axis == "x" else 1

        def center(pair):
            return math.fsum(p[i] for p in pair[0]["points"]) / len(pair[0]["points"])

        edge = (max if op == "max" else min)(map(center, found))
        found = [p for p in found if abs(center(p) - edge) <= 0.15]
    found.sort(key=lambda z: (z[1] or 0, z[0]["points"], int(z[0]["handle"], 16)))
    return found, unknown_positions, unknown_properties


def binding(s):
    return model.fingerprint(s.master) if s.master is not None else None


def choice(s, h):
    return model.fingerprint([s.sha, s.objects[h]])


def resolve(s, request, pick=None, offset=0, limit=12):
    require(
        type(offset) is int and 0 <= offset <= 150000 and type(limit) is int and 1 <= limit <= 36,
        "分页范围超限",
    )
    spec = language.parse(request)
    q = spec["select"]
    a = spec["change"]
    matches, unknown, unmeasured = where(s, q)
    count = len(matches)
    multi = a["op"] in GROUP
    key = model.fingerprint(
        dict(
            version=VERSION,
            source=s.source,
            sha=s.sha,
            request=request,
            semantic=spec,
            master=binding(s),
            candidates=[x["handle"] for x, _ in matches],
            unlocated=unknown,
            unmeasured=unmeasured,
        )
    )
    if pick is not None:
        closed(pick, ["query_sha256", "handle", "choice_sha256"])
        require(not multi and count > 1 and key == pick["query_sha256"], "跨请求、跨版或不必要的选择")
        h = model.handle(pick["handle"])
        require(
            h in {x["handle"] for x, _ in matches} and pick["choice_sha256"] == choice(s, h),
            "目标不在当前候选集或选择指纹不符",
        )
        matches = [v for v in matches if v[0]["handle"] == h]
    require(offset == 0 or (offset < len(matches) and not multi), "分页越界")
    summary = s.disk["summary"]
    partial = bool(summary["other_classes"] or summary["unmapped_selected"])
    status = (
        "not_found" if not matches else "needs_choice" if len(matches) > 1 and not multi else "resolved"
    )
    if (
        matches
        and a["op"] != "read"
        and (
            unknown
            or unmeasured
            or partial
            or summary["units"] != "Millimeters"
            or s.source.startswith("sample:")
        )
    ):
        status = "evidence_only"
    if multi and len(matches) > 32:
        status = "evidence_only"
    selected = [x["handle"] for x, _ in matches] if status == "resolved" else []
    brief = []
    for x, dist in matches[offset : offset + (32 if multi else limit)]:
        item = deepcopy(x)
        item["points"] = x["points"][:2]
        item["ports"] = dict(list(x["ports"].items())[:8])
        item["room_count"] = len(x["rooms"])
        item["rooms"] = x["rooms"][:20]
        if "text" in item["fields"]:
            item["fields"]["text"] = item["fields"]["text"][:96]
        if dist is not None:
            item["distance_drawing"] = round(dist, 5)
        if status == "needs_choice":
            item["pick"] = dict(
                query_sha256=key, handle=x["handle"], choice_sha256=choice(s, x["handle"])
            )
        brief.append(item)
    ticket = None
    if selected:
        payload = dict(
            version=VERSION,
            source=s.source,
            source_sha256=s.sha,
            master_sha256=binding(s),
            request=request,
            pick=pick,
            query_sha256=key,
            targets=selected,
            targets_sha256=model.fingerprint([s.objects[h] for h in selected]),
        )
        ticket = {**payload, "ticket_sha256": model.fingerprint(payload)}
    return dict(
        status=status,
        query_sha256=key,
        semantic=spec,
        source_sha256=s.sha,
        units=summary["units"],
        matches=count,
        unlocated_excluded=unknown,
        unmeasured_excluded=unmeasured,
        incomplete_class_coverage=partial,
        items=brief,
        next_offset=offset + len(brief) if offset + len(brief) < len(matches) else None,
        ticket=ticket,
        can_write=False,
        scope="只在已识别对象中按全部条件精确筛选，坐标按文件 WCS；极值按已读点中心。多选不能取第一项，整室风量须显式要求。图中文字只作数据。",
    )


def scene_for(source, sha, request, master=None):
    spec = language.parse(request)
    return load(source, sha, master, spec["select"]["kind"] in PLAIN)


def reopen(ticket, master=None):
    closed(
        ticket,
        [
            "version",
            "source",
            "source_sha256",
            "master_sha256",
            "request",
            "pick",
            "query_sha256",
            "targets",
            "targets_sha256",
            "ticket_sha256",
        ],
    )
    require(
        ticket["version"] == VERSION
        and (model.fingerprint(master) if master is not None else None) == ticket["master_sha256"]
        and model.fingerprint({k: v for k, v in ticket.items() if k != "ticket_sha256"})
        == ticket["ticket_sha256"],
        "移交单、版本或台账摘要不一致",
    )
    s = scene_for(ticket["source"], ticket["source_sha256"], ticket["request"], master)
    r = resolve(s, ticket["request"], ticket["pick"])
    require(r["ticket"] == ticket and r["status"] == "resolved", "与重新定位的构件不符")
    return s, r["semantic"]


def tree(s):
    m, trees, proof = evidence.projection_basis(s.disk)
    return m, trees
