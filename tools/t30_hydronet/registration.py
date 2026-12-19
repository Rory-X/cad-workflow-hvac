"""Two independent alignment channels. Infer XY translation from reference lines, never from the title offset."""

from collections import Counter, defaultdict
from statistics import median
from itertools import product
from math import dist, hypot, floor
from eng import require
from t30_metric.survey import inside
from t30_local.model import fingerprint as fp
from .piping import TOL, sub, order, xyz


def lines(s, bounds, layer):
    w = s.w
    hits = {}
    cfg = w.layers.get(layer)
    require(cfg and cfg[1] and not (cfg[0] & (1 | 16 | 32)), "参考层不可见、冻结或外部依赖")
    for h in w.groups[w.model]:
        if w.headers[h] != (w.model, "Line", layer, False) or h in s.frame.issues:
            continue
        r = w.objects[h]
        a, b = [xyz(r["geometry"][k]) for k in ("START", "END")]
        if (
            not (inside(a, bounds) and inside(b, bounds))
            or dist(a[:2], b[:2]) < 10 * TOL
            or abs(a[2] - b[2]) > TOL
        ):
            continue
        v = sub(b, a)
        idx = int(abs(v[1]) > abs(v[0]))
        if v[idx] < 0:
            a, b = b, a
        hits[h] = (a, b)
    require(len(hits) <= 2500, "参考线过多，缩小图窗")
    return {k: hits[k] for k in order(hits)}


def bucket(u, w):
    return (floor(u[0] / w), floor(u[1] / w))


def adjacent(p):
    for dx, dy in product((-1, 0, 1), repeat=2):
        yield p[0] + dx, p[1] + dy


def fit(left, right):
    # Both endpoints, in opposite storage order if necessary; no snapping, scaling, mirroring or arbitrary Z offset.
    require(max(len(left), len(right)) <= 2500, "底图范围超限")
    small = min(len(left), len(right))
    large = max(len(left), len(right))
    threshold = max(8, (large * 2) // 3 + 1)
    info = dict(
        air_lines=len(left),
        water_lines=len(right),
        required_support=threshold,
        translation_xy=None,
        matched=0,
        method="independent_model_lines",
        reason=None,
    )
    if small < threshold:
        return info | dict(reason="line_coverage"), []
    lookup = defaultdict(list)
    votes = defaultdict(list)
    for j, (p, q) in right.items():
        lookup[bucket(sub(q, p), 2 * TOL + 0.00001)].append(j)
    trials = 0
    for i, (a, b) in left.items():
        for cell in adjacent(bucket(sub(b, a), 2 * TOL + 0.00001)):
            for j in lookup.get(cell, ()):
                trials += 1
                require(trials <= 400000, "参考线组合超限")
                p, q = right[j]
                da = sub(p, a)
                db = sub(q, b)
                if abs(da[2]) > TOL or abs(db[2]) > TOL or dist(da[:2], db[:2]) > 2 * TOL:
                    continue
                d = [(x + y) / 2 for x, y in zip(da[:2], db[:2], strict=True)]
                votes[bucket(d, TOL + 0.00001)].append((i, j, d, da, db))
    seeds = [c for c in votes if sum(len(votes.get(k, ())) for k in adjacent(c)) >= threshold]
    require(len(seeds) <= 64, "底图重复候选过多")
    choices = {}
    for cell in seeds:
        pool = [e for c in adjacent(cell) for e in votes.get(c, ())]
        amount = [round(median(v[2][k] for v in pool), 6) for k in range(2)]
        z = [*amount, 0]
        pool = [e for c in adjacent(bucket(amount, TOL + 0.00001)) for e in votes.get(c, ())]
        hits = [
            (i, j, max(dist(d, z), dist(e, z)))
            for i, j, _, d, e in pool
            if max(dist(d, z), dist(e, z)) <= TOL
        ]
        a = Counter(t[0] for t in hits)
        b = Counter(t[1] for t in hits)
        match = sorted((i, j, round(err, 6)) for i, j, err in hits if a[i] == b[j] == 1)
        if len(match) >= threshold:
            key = tuple((i, j) for i, j, v in match)
            c = (max(t[-1] for t in match), amount, match)
            if key not in choices or c < choices[key]:
                choices[key] = c
    if not choices:
        return info | dict(reason="insufficient_distinct_lines"), []
    if len(choices) > 1:
        return info | dict(reason="ambiguous_line_sets"), []
    worst, delta, rows = next(iter(choices.values()))
    pts = [pt[:2] for i, j, err in rows for pt in left[i]]
    a = pts[0]
    b = max(pts, key=lambda q: dist(q, a))
    u = sub(b, a)
    d = hypot(*u)
    if d <= 10 * TOL or max(abs(u[0] * (y - a[1]) - u[1] * (x - a[0])) / d for x, y in pts) <= 10 * TOL:
        return info | dict(reason="collinear_lines"), []
    out = [dict(air_line=i, water_line=j, max_endpoint_gap=err) for i, j, err in rows]
    return info | dict(
        matched=len(rows), translation_xy=delta, max_endpoint_gap=worst, links_sha256=fp(out)
    ), out
