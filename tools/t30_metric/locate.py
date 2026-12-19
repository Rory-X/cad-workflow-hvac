"""Model-window geometry and reverse instance picks in unscaled drawing units."""

from collections import Counter
from eng import require
from t30_local import model
from t30_placements import store, geometry as g, query as q
from . import survey, VERSION


def intersect(a, z, b):
    # Inclusive finite XY segment vs box. Return full endpoints: never present clipped geometry as an actual endpoint.
    lo, hi = 0.0, 1.0
    for i in (0, 1):
        d = z[i] - a[i]
        if not d:
            if not b[i] <= a[i] <= b[i + 2]:
                return False
        else:
            r, t = sorted(((b[i] - a[i]) / d, (b[i + 2] - a[i]) / d))
            lo = max(lo, r)
            hi = min(hi, t)
            if hi < lo:
                return False
    return True


def entries(w, raw, area, category="all", layer=None):
    require(category in ("all", "outlines", "native", "lines"), "选项无效")
    if layer is not None:
        require(store.name(layer), "图层格式异常")
    win = survey.window(w, area)
    require(win, "必须显式限定范围")
    b = win["bounds"]
    out = []
    skip = Counter()

    def add(h, ly, kind, geom, flags, part=0, fields=None):
        if not geom:
            skip["no_anchor"] += 1
            return
        qualifies = (
            intersect(geom["START"], geom["END"], b)
            if {"START", "END"} <= geom.keys()
            else any(survey.inside(pt, b) for pt in geom.values())
        )
        if not qualifies:
            return
        require(len(out) < 30000, "候选范围太大，缩小视窗或限定类别")
        out.append(
            dict(
                handle=h,
                part=part,
                layer=ly,
                kind=kind,
                geometry=geom,
                fields=fields or {},
                flags=sorted(set(flags) | set(w.layer_flags(ly))),
            )
        )

    for h in w.groups.get(w.model, ()):
        _, cl, ly, hidden = w.headers[h]
        line = cl == "Line"
        if layer is not None and layer != ly or category not in ("all", "lines" if line else "native"):
            continue
        obj = w.objects.get(h)
        if not obj:
            skip["not_decoded"] += 1
            continue
        add(
            h,
            ly,
            obj["kind"],
            obj["geometry"],
            ["invisible"] if hidden else [],
            fields={
                k: r
                for k, r in obj["fields"].items()
                if k in ("S3", "S4", "S5", "R2", "R3", "R27", "SYSTYPE", "DN_LABEL", "title", "scale")
            },
        )
    if category in ("all", "outlines"):
        seen = set()
        for h, ly, normal, elevation, closed, vertices in raw["outlines"]:
            require(
                store.valid(h)
                and h not in seen
                and h not in w.headers
                and h not in w.ins
                and h not in w.blocks
                and ly in w.layers
                and g.vector(normal)
                and g.num(elevation)
                and type(closed) is bool
                and type(vertices) is list,
                "多段线范围异常",
            )
            seen.add(h)
            if layer and layer != ly:
                continue
            if normal != [0, 0, 1] or len(vertices) < 2:
                skip["polyline_not_planar_or_short"] += 1
                continue
            require(all(g.vector(p) for p in vertices), "多段线坐标无效")
            for idx, v in enumerate(vertices if closed else vertices[:-1]):
                if v[2] != 0:
                    skip["arc_segment"] += 1
                    continue
                z = vertices[(idx + 1) % len(vertices)]
                add(
                    h,
                    ly,
                    "outline",
                    dict(START=[v[0], v[1], elevation], END=[z[0], z[1], elevation]),
                    [],
                    idx,
                )
    out.sort(key=lambda x: (store.number(x["handle"]), x["part"]))
    return win, out, dict(skip)


def view(w, raw, area, category="all", layer=None, offset=0, limit=12):
    q.paging(offset, limit)
    win, rows, skip = entries(w, raw, area, category, layer)
    return dict(
        version=VERSION,
        sha256=w.key,
        units=w.units,
        area=win,
        category=category,
        layer=layer,
        by_kind=dict(Counter(v["kind"] for v in rows)),
        skip_before_window=skip,
        can_write=False,
        scope="模型顶层：有限轴线相交或已读锚点入窗，保留原始端点，可越出视窗。仅包含直线、非隐藏轻量多段线的平面直边和已读天正锚点。part 从 0 起。不等于成图或构件外轮廓，不含嵌套、视口、填充、其他曲线、文字或原生选集。",
        selection_sha256=model.fingerprint([w.key, win, category, layer, rows]),
        **q.page(rows, offset, limit),
    )


def pick(w, handle, point, radius, scope="model", root=None, parents=None):
    h = model.handle(handle)
    require(scope in ("model", "paper") and h in w.headers, "仅查模型或布局中已知的直线或专业件")
    require(scope != "paper" or root is not None, "布局须给出根块")
    cond = dict(handle=h, point=point, radius=radius)
    if root is not None:
        cond["root"] = root
    cond = q.filters(w, cond, scope)
    if parents is not None:
        require(type(parents) is list and len(parents) <= 24, "仅支持 0–24 级明确的容器链")
        parents = [model.handle(r) for r in parents]
        require(
            len(set(parents)) == len(parents) and all(r in w.ins for r in parents),
            "容器不是唯一的插入句柄",
        )
    owner = w.headers[h][0]
    regs = list(q.regions(w, owner, scope))
    hits = []
    unlocated = 0
    checked = 0
    for reg in regs:
        r, path, m, _, _ = reg
        if (
            root is not None
            and r != cond["root"]
            or parents is not None
            and [i for i, a, b in reversed(path)] != parents
        ):
            continue
        checked += 1
        d = g.gap(g.coords(m, w.objects.get(h, {}).get("geometry", {})), point)
        if d is None:
            unlocated += 1
            continue
        if d <= radius:
            hits.append((d, reg))
    hits.sort(key=lambda x: (x[0], x[1][0], x[1][1]))
    items = [q.base(w, h, r, scope) | dict(distance=d) for d, r in hits[:12]]
    if len(hits) > 1:
        state = "needs_choice"
    elif unlocated or not hits:
        state = "unlocated" if unlocated else "no_match"
    elif items[0]["flags"] or w.version == "AC1015" or w.missing_owners:
        state = "needs_review"
    else:
        state = "single_in_expanded_set"
    return dict(
        version=VERSION,
        sha256=w.key,
        units=w.units,
        handle=h,
        point=point,
        radius=radius,
        scope=scope,
        root=cond.get("root"),
        parents=parents,
        status=state,
        paths_in_scope=len(regs),
        paths_checked=checked,
        unlocated=unlocated,
        matched=len(hits),
        items=items,
        truncated=len(hits) > len(items),
        chosen_identity=items[0]["identity_sha256"] if state == "single_in_expanded_set" else None,
        limits=w.summary["limitations"],
        can_write=False,
        live_verified=False,
        note="既有句柄与显式容器链的磁盘反查。容器由内向外，返回路径从外向内；阵列必须按几何分辨行列。仅展开范围内的点或有限轴线，不是可见性、真实拾取或编辑证明。",
    )
