"""Scope-aware object lookup. A definition handle alone is never an occurrence."""

from collections import Counter
from eng import require
from t30_local import model
from hvac_stage.store import closed
from . import geometry as g, store, VERSION

SCOPES = ("model", "paper", "unplaced", "definition")


def paging(offset, limit):
    require(
        type(offset) is int and 0 <= offset <= 450000 and type(limit) is int and 1 <= limit <= 40,
        "偏移或页长超限",
    )


def page(rows, offset, limit):
    paging(offset, limit)
    return dict(
        matched=len(rows),
        items=rows[offset : offset + limit],
        next_offset=offset + limit if offset + limit < len(rows) else None,
    )


def catalog(w, filter="tch", offset=0, limit=12):
    paging(offset, limit)
    require(filter in ("all", "tch", "unplaced_tch", "reference_gaps"), "定义筛选无效")
    entries = []
    for h in sorted(w.blocks, key=store.number):
        if filter == "reference_gaps" and h not in w.unseen and h not in w.inverse_missing:
            continue
        if filter == "unplaced_tch" and h not in w.unplaced:
            continue
        b = w.entry(h)
        if filter in ("tch", "unplaced_tch") and not b["tch_records"]:
            continue
        entries.append(b)
    return dict(summary=w.summary, filter=filter, **page(entries, offset, limit))


def regions(w, o, scope):
    if scope in ("unplaced", "definition"):
        if o in w.spaces or (scope == "unplaced" and o not in w.unplaced):
            return
        yield (None, (), g.IDENTITY, None, ("local_definition_only",))
    else:
        for reg in w.regions.get(o, ()):
            if (reg[0] == w.model) == (scope == "model"):
                yield reg


def base(w, h, reg, scope):
    root, path, matrix, layer, flags = reg
    row = w.objects.get(h, {})
    o, cl, ly, hidden = w.headers[h]
    active_layer = ly if ly != "0" or not layer else layer
    marks = set(flags) | set(w.layer_flags(active_layer))
    if hidden:
        marks.add("invisible")
    if h in w.rejected:
        marks.add("field_rejected")
    if h not in w.objects:
        marks.add("unread_class")
    points = g.coords(matrix, row.get("geometry", {}))
    rel = dict(
        sha256=w.key,
        space=root,
        scope=scope,
        owner=o,
        handle=h,
        path=[dict(insert=z, row=i, column=j) for z, i, j in path],
    )
    key = model.fingerprint(rel)
    return dict(
        handle=h,
        kind=row.get("kind", "unread"),
        dxf_class=cl,
        owner=o,
        block=w.blocks[o][1],
        layer=ly,
        effective_layer=active_layer,
        scope=scope,
        space=w.spaces.get(root),
        path=rel["path"],
        coordinates="definition_local"
        if root is None
        else "model_wcs"
        if root == w.model
        else "paper_local",
        points=points,
        flags=sorted(marks),
        identity_sha256=key,
        fields={
            k: v
            for k, v in row.get("fields", {}).items()
            if k in ("S3", "S4", "S5", "S1", "R2", "R3", "R27", "title", "scale", "DN_LABEL", "SYSTYPE")
        },
    )


def filters(w, q, scope):
    require(scope in SCOPES, "必须明确选择模型、布局或局部定义")
    q = (
        {}
        if q is None
        else closed(
            q,
            [],
            [
                "kind",
                "dxf_class",
                "layer",
                "block",
                "owner",
                "handle",
                "root",
                "via",
                "system",
                "tag",
                "text",
                "point",
                "radius",
            ],
        )
    )
    q = dict(q)
    for k, v in q.items():
        if k in ("owner", "handle", "root", "via"):
            q[k] = model.handle(v)
        elif k not in ("point", "radius"):
            require(store.name(v) and len(v) <= 160, "需要有限的非空检索条件")
    if "owner" in q:
        require(q["owner"] in w.blocks, "未知块记录")
    if "via" in q:
        require(q["via"] in w.ins and scope in ("model", "paper"), "插入实例与范围不符")
    if "root" in q:
        require(
            q["root"] in w.spaces
            and (scope == "paper" and q["root"] != w.model or scope == "model" and q["root"] == w.model),
            "布局编号与范围不符",
        )
    if "point" in q or "radius" in q:
        pt = q.get("point")
        radius = q.get("radius")
        require(
            type(pt) is list
            and len(pt) in (2, 3)
            and all(g.num(x) for x in pt)
            and g.num(radius, 1e9)
            and radius >= 0,
            "图内 XY/XYZ 和非负半径须成对",
        )
        if scope == "paper":
            require("root" in q, "布局坐标需指定布局主块")
        if scope in ("definition", "unplaced"):
            require("owner" in q, "局部坐标需指定所属定义")
    return q


def meta(w):
    return dict(
        version=VERSION,
        sha256=w.key,
        units=w.units,
        can_write=False,
        can_purge=False,
        limits=w.summary["limitations"],
        scope_note=store.LIMITS,
    )


def find(w, scope="model", conditions=None, offset=0, limit=12):
    paging(offset, limit)
    q = filters(w, conditions, scope)
    hits = []
    dropped = 0
    types = Counter()
    keys = [q["handle"]] if "handle" in q else w.headers.keys()
    for h in keys:
        if h not in w.headers:
            continue
        o, cl, ly, hidden = w.headers[h]
        row = w.objects.get(h, {})
        fields = row.get("fields", {})
        kind = row.get("kind", "unread")
        if cl == "Line" and not (
            "handle" in q or q.get("kind") == "line" or q.get("dxf_class") == "Line"
        ):
            continue
        if any(
            k in q and q[k] != v
            for k, v in [
                ("owner", o),
                ("dxf_class", cl),
                ("block", w.blocks[o][1]),
                ("kind", kind),
                ("system", fields.get("S3", fields.get("SYSTYPE"))),
                ("tag", fields.get("S5")),
            ]
        ):
            continue
        if "text" in q and not any(
            q["text"].casefold() in v.casefold() for v in fields.values() if type(v) is str
        ):
            continue
        for reg in regions(w, o, scope):
            root, path, matrix, layer, flags = reg
            if "layer" in q and q["layer"] != (ly if ly != "0" or not layer else layer):
                continue
            if (
                "via" in q
                and not any(step[0] == q["via"] for step in path)
                or "root" in q
                and root != q["root"]
            ):
                continue
            dist = 0
            if "point" in q:
                points = g.coords(matrix, row.get("geometry", {}))
                dist = g.gap(points, q["point"])
                if dist is None:
                    dropped += 1
                    continue
                if dist > q["radius"]:
                    continue
            types[kind] += 1
            hits.append((round(dist, 8), int(h, 16), root or "", path, h, reg))
    hits.sort(key=lambda t: t[:4])
    out = []
    for dist, _, root, path, h, reg in hits[offset : offset + limit]:
        item = base(w, h, reg, scope)
        if "point" in q:
            item["distance"] = dist
        out.append(item)
    return dict(
        **meta(w),
        scope=scope,
        conditions=q,
        matched=len(hits),
        unlocated_excluded=dropped,
        by_kind=dict(types),
        items=out,
        next_offset=offset + len(out) if offset + len(out) < len(hits) else None,
    )


def read(w, handle, scope="model", identity_sha256=None):
    require(scope in SCOPES, "范围无效")
    h = model.handle(handle)
    require(h in w.headers, "此记录不是已收录的天正对象或直线")
    owner = w.headers[h][0]
    regs = list(regions(w, owner, scope))
    result = dict(
        **meta(w),
        handle=h,
        scope=scope,
        definition=w.entry(owner),
        matched=len(regs),
        placement_count_all_spaces=len(w.regions.get(owner, [])),
        object=None,
    )
    if identity_sha256 is None and not regs:
        return result | dict(status="not_in_selected_scope")
    if identity_sha256 is None and len(regs) > 1:
        return result | dict(
            status="needs_choice",
            candidates=[base(w, h, r, scope) for r in regs[:12]],
            truncated=len(regs) > 12,
        )
    if identity_sha256 is not None:
        model.valid_hash(identity_sha256)
        regs = [r for r in regs if base(w, h, r, scope)["identity_sha256"] == identity_sha256]
    require(len(regs) == 1, "实例标识与当前图纸或范围不符")
    reg = regs[0]
    item = base(w, h, reg, scope)
    root, path, matrix, ly, flags = reg
    obj = w.objects.get(h)
    proof = []
    for step, i, j in path:
        ins = w.ins[step]
        target = ins[2]
        proof.append(
            dict(
                insert=step,
                owner=ins[1],
                target=target,
                base=w.blocks[target][2],
                row=i,
                column=j,
                origin=ins[4],
                scales=ins[5],
                angle_rad=ins[6],
                normal=ins[7],
                array=ins[8:12],
                reverse_header=step in w.blocks[target][7],
            )
        )
    hints = {}
    if obj and root is not None:
        hints = {
            i: dict(name=t["name"], point=[round(v, 8) for v in g.transform(matrix, t["xyz"])])
            for i, t in obj.get("interface_hints", {}).items()
        }
    return result | dict(
        status="occurrence" if root else "definition_only",
        object=item,
        field_evidence=obj,
        unread_reason=w.rejected.get(h),
        insert_evidence=proof,
        projected_interface_hints=hints,
        owner_definition_shared=len(w.regions.get(owner, [])) > 1,
        approval=False,
    )
