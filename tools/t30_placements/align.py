"""Infer a translation of an uninserted definition for review, never as a placement or lineage proof."""

from collections import Counter, defaultdict
import itertools
import math
import statistics
from eng import require
from t30_local import model
from .query import meta, page
from .store import number

TOL = 0.15
OFFSETS = tuple(itertools.product((-1, 0, 1), repeat=3))


def keys(v):
    k = v["kind"]
    g = v["geometry"]
    if k in ("duct", "pipe", "line"):
        return ("START", "END")
    if k == "hvac_dimension":
        return ("PT6", "PT7")
    if k in ("tee", "elbow", "flange", "reducer"):
        return tuple(x for x in ("PT0", "PT2", "PT3") if x in g)
    return ("PT0",) if "PT0" in g else tuple(sorted(g))


def bucket(x):
    return tuple(math.floor(q / TOL) for q in x)


def near(b):
    return ((b[0] + x, b[1] + y, b[2] + z) for x, y, z in OFFSETS)


def delta(a, b):
    return tuple(y - x for x, y in zip(a, b))


def shift(x, d):
    return tuple(q + v for q, v in zip(x, d))


def vote(a, b):
    require(len(a) * len(b) <= 60000, "盘管候选过多，停止配准")
    # Require mutual uniqueness for every anchor. No matching on model, R27 or desired result.
    cells = defaultdict(list)
    for i, p in a.items():
        for j, q in b.items():
            d = delta(p, q)
            cells[bucket(d)].append((i, j, d))
    groups = {}
    spent = 0
    for key, events in cells.items():
        local = [e for k in near(key) for e in cells.get(k, ())]
        if len(local) < 3:
            continue
        spent += len(local) * len(events)
        require(spent <= 2000000, "配准重复模式过多，先分区")
        for _, _, trial in events:
            matches = [x for x in local if math.dist(x[2], trial) <= TOL]
            if len(matches) < 3:
                continue
            left = Counter(t[0] for t in matches)
            right = Counter(t[1] for t in matches)
            if max(left.values()) > 1 or max(right.values()) > 1:
                continue
            ref = tuple(sorted((i, j) for i, j, _ in matches))
            if ref in groups:
                continue
            d = tuple(statistics.median(row[2][k] for row in matches) for k in range(3))
            # Median refinement can cross a cell boundary. Re-query its own neighbourhood.
            exact = [
                (i, j)
                for nearby in near(bucket(d))
                for i, j, v in cells.get(nearby, ())
                if math.dist(v, d) <= TOL
            ]
            if sorted(exact) != list(ref):
                continue
            residual = max(math.dist(b[j], shift(a[i], d)) for i, j in ref)
            u = a[ref[0][0]]
            v = max((a[i] for i, j in ref), key=lambda z: math.dist(z[:2], u[:2]))
            span = math.dist(u[:2], v[:2])
            spread = (
                max(
                    abs((v[0] - u[0]) * (a[i][1] - u[1]) - (v[1] - u[1]) * (a[i][0] - u[0])) / span
                    for i, j in ref
                )
                if span
                else 0.0
            )
            groups[ref] = dict(
                count=len(ref),
                translation=[round(z, 9) for z in d],
                max_error=round(residual, 8),
                span=round(span, 6),
                spread=round(spread, 6),
                non_collinear=span > 10 * TOL and spread > 10 * TOL,
            )
    return sorted(groups.items(), key=lambda x: (-len(x[0]), x[0]))


def mapping(left, right, d):
    grid = defaultdict(list)
    issues = {}
    hits = {}
    reverse = defaultdict(list)
    cost = 0
    for j, v in right.items():
        k = keys(v)
        if k:
            grid[v["kind"], k, bucket(v["geometry"][k[0]])].append(j)
    for h, v in left.items():
        k = keys(v)
        if not k:
            issues[h] = "no_geometry"
            continue
        pts = [shift(v["geometry"][key], d) for key in k]
        candidates = []
        for cell in near(bucket(pts[0])):
            for j in grid.get((v["kind"], k, cell), ()):
                cost += 1
                require(cost <= 2000000, "重叠候选过多")
                g = right[j]["geometry"]
                err = max(math.dist(pt, g[n]) for pt, n in zip(pts, k))
                if err <= TOL:
                    candidates.append((j, err))
                    reverse[j].append(h)
        if len(candidates) == 1:
            hits[h] = candidates[0]
        else:
            issues[h] = "not_aligned" if not candidates else "ambiguous_geometry"
    unique = {}
    for h, (j, e) in hits.items():
        if len(reverse[j]) != 1:
            issues[h] = "shared_candidate"
        else:
            unique[h] = (j, e)
    return unique, issues


def differences(a, b, binding):
    f = a["fields"]
    t = b["fields"]
    edits = [
        dict(field=k, stored=f.get(k), model=t.get(k))
        for k in sorted(f.keys() | t.keys())
        if f.get(k) != t.get(k)
    ]
    links = []
    for k in sorted(a["ports"].keys() | b["ports"].keys()):
        x = a["ports"].get(k)
        y = b["ports"].get(k)
        expect = binding[x][0] if x in binding else None
        if x and expect is None:
            state = "unmapped_neighbor"
        elif expect == y:
            state = "same_slot"
        elif not x:
            state = "only_model"
        elif not y:
            state = "only_definition"
        else:
            state = "different_peer"
        links.append(
            dict(slot=k, definition_peer=x, expected_model_peer=expect, model_peer=y, state=state)
        )
    return edits, links


def align(w, definition, offset=0, limit=12, focus=None):
    bid = model.handle(definition)
    require(
        bid in w.unplaced and not w.blocks[bid][4] and not w.blocks[bid][5],
        "仅比较未插入的内部普通定义，不读取外参、动态块或布局根",
    )

    def local(b):
        return {
            h: w.objects[h]
            for h in w.groups.get(b, ())
            if h in w.objects and w.headers[h][1] != "Line" and w.objects[h]["kind"] != "drawing_name"
        }

    left, right = local(bid), local(w.model)

    def anchors(items):
        return {
            k: r["geometry"]["PT0"]
            for k, r in items.items()
            if r["kind"] == "fcu" and "PT0" in r["geometry"]
        }

    a, b = anchors(left), anchors(right)
    candidates = vote(a, b)
    strong = candidates[0][1]["count"] if candidates else 0
    ties = [q for q in candidates if q[1]["count"] == strong]
    out = dict(
        **meta(w),
        definition=w.entry(bid),
        direct_model_only=True,
        can_place=False,
        can_infer_lineage=False,
        method="同类盘管 PT0 三维平移投票；至少三对非共线、全数覆盖定义盘管且无同票。再按类型、局部锚点与端点双向唯一核字段和槽位。仅比较假设，非真实插入。",
        source_fcu=len(a),
        top_fcu=len(b),
        eligible=len(left),
        max_vote=strong,
        tied_maxima=len(ties),
        examples=[v for k, v in candidates[:5]],
    )
    if not candidates or len(ties) != 1 or not ties[0][1]["non_collinear"] or strong != len(a):
        return dict(
            **out, status="insufficient_or_ambiguous", projection=None, items=[], next_offset=None
        )
    ref, fit = ties[0]
    hits, unmapped = mapping(left, right, fit["translation"])
    require(all(h in hits and hits[h][0] == j for h, j in ref), "锚点与独立位置复核冲突")
    rows = []
    ports = Counter()
    changes = Counter()
    match_kind = Counter()
    for h in sorted(left, key=number):
        obj = left[h]
        r = dict(stored=h, kind=obj["kind"], model=None)
        if h not in hits:
            r.update(state=unmapped[h])
            rows.append(r)
            continue
        j, err = hits[h]
        peer = right[j]
        edit, edges = differences(obj, peer, hits)
        ports.update(e["state"] for e in edges)
        changes.update(e["field"] for e in edit)
        match_kind[obj["kind"]] += 1
        r.update(
            model=j,
            state="unique_geometry",
            max_error=round(err, 8),
            field_deltas=edit,
            port_comparisons=edges,
            layer_differs=obj["layer"] != peer["layer"],
        )
        rows.append(r)
    out.update(
        projection=fit,
        anchor_pairs=[list(t) for t in ref],
        unique_matches=len(hits),
        unmapped=dict(Counter(unmapped.values())),
        matched_types=dict(match_kind),
        changed_fields=dict(changes),
        port_totals=dict(ports),
        objects_with_port_differences=sum(
            any(e["state"] != "same_slot" for e in r.get("port_comparisons", [])) for r in rows
        ),
        layer_differences=sum(bool(r.get("layer_differs")) for r in rows),
        status="translation_hypothesis",
        mapping_sha256=model.fingerprint(rows),
    )
    if focus is not None:
        f = model.handle(focus)
        rows = [r for r in rows if f == r["stored"] or f == r["model"]]
        require(rows, "未在本次配准范围内发现目标")
    return out | page(rows, offset, limit)
