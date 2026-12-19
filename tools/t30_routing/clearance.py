"""Finite shape bounds in WCS. Obstacles are declared rectangular exclusion volumes, not inferred buildings."""

import math
from eng import require
from hvac_stage.store import closed, number, short_id
from t30_systems.space import box, separation
from t30_engine.air import section, add
from t30_local.model import handle


def limits(m, values):
    v = dict(basis_id="QA-100mm", min_duct_mm=100, min_pipe_mm=100) if values is None else values
    closed(
        v,
        ["basis_id", "min_duct_mm", "min_pipe_mm"],
        ["fixed", "obstacles", "envelopes", "body_offsets", "mode", "water_mode"],
    )
    short_id(v["basis_id"])
    number(v["min_duct_mm"], "风管试算余长", 0, 3000)
    number(v["min_pipe_mm"], "水管试算余长", 0, 3000)
    fixed = v.get("fixed", [])
    require(
        type(fixed) is list
        and len(fixed) <= 240
        and all(handle(h) == h and h in m["idx"]["rows"] for h in fixed)
        and len(set(fixed)) == len(fixed),
        "固定件无效或重复",
    )
    require(v.get("mode", "auto") in ("auto", "slide", "post_reducer", "dogleg"), "未知风路策略")
    require(v.get("water_mode", "auto") in ("auto", "three_legs", "detour"), "未知水路策略")
    obstacles = v.get("obstacles", [])
    require(type(obstacles) is list and len(obstacles) <= 80, "障碍物数量超限")
    seen = set()
    for obj in obstacles + ([v["body_offsets"]] if "body_offsets" in v else []):
        closed(obj, ["id", "lo", "hi"])
        k = short_id(obj["id"])
        require(k not in seen, "障碍编号重复")
        seen.add(k)
        for key in ["lo", "hi"]:
            p = obj[key]
            require(type(p) is list and len(p) == 3, "包络点必须 XYZ")
            [number(x, "边界", -1e9, 1e9) for x in p]
        require(all(a < b for a, b in zip(obj["lo"], obj["hi"])), "包络反向或为零")
    if "body_offsets" in v:
        b = v["body_offsets"]
        require(
            all(-30000 <= a <= 0 <= c <= 30000 for a, c in zip(b["lo"], b["hi"])),
            "设备外包络须以基点为参照并包含基点",
        )
    if "envelopes" in v:
        env = closed(v["envelopes"], ["air_buildout_mm", "water_outer_mm", "gap_mm"])
        number(env["gap_mm"], "净距", 0, 1000, True)
        number(env["air_buildout_mm"], "外包", 0, 500, True)
        d = env["water_outer_mm"]
        require(
            type(d) is dict and set(d) == {p["dn_label"] for p in m["ctx"]["pipes"].values()},
            "须覆盖全层所有水管外包直径，不以 DN 补缺",
        )
        [number(n, "外包直径", 0, 5000) for n in d.values()]
    return v


def bounds(points, pad=(0, 0, 0)):
    return [
        (min(xs) - extra, max(xs) + extra)
        for xs, extra in zip(zip(*points, strict=True), pad, strict=True)
    ]


def straight_shapes(ctx, env):
    extra = env.get("air_buildout_mm", 0)
    diam = env.get("water_outer_mm", {})
    result = {h: box(s, extra) for h, s in ctx["ducts"].items()}
    for h, s in ctx["pipes"].items():
        result[h] = bounds([s["start"], s["end"]], [diam.get(s["dn_label"], 0) / 2] * 3)
    return result


def fitting(h, r, cfg, fcu):
    o = r[h]
    k = o["kind"]
    g = o["geometry"]
    env = cfg.get("envelopes", {})
    extra = env.get("air_buildout_mm", 0)
    if k == "fcu":
        if "body_offsets" in cfg and h == fcu:
            return bounds([add(g["PT0"], cfg["body_offsets"][p]) for p in ("lo", "hi")])
        return bounds([g["PT0"]])
    if k == "pipe_fitting":
        rad = (
            max(
                env.get("water_outer_mm", {}).get(r[j]["fields"]["DN_LABEL"], 0)
                for j in o["ports"].values()
            )
            / 2
        )
        return bounds([g["PT0"]], [rad] * 3)
    if k == "flex":
        dims = o["inferred"]["section"]["value"]
        pts = [g["PT0"]]
        for j in o["ports"].values():
            ends = r[j]["geometry"].values()
            pts.append(min(ends, key=lambda p: math.dist(p, g["PT0"])))
        return bounds(pts, [dims[0] / 2 + extra] * 2 + [dims[1] / 2 + extra])
    sizes = [section(o, s) for s in o["ports"]]
    w = max(a for a, b in sizes)
    height = max(b for a, b in sizes)
    pad = [w / 2 + extra] * 2 + [height / 2 + extra]
    if k in ("tee", "elbow"):
        # End faces bound the body along each run. Include half width normal to each face.
        a, b = g["PT0"], g["PT2"]
        points = []
        for slot, key in [("1", "PT0"), ("2", "PT2"), *([("3", "PT3")] if k == "tee" else [])]:
            if k == "elbow":
                other = g["PT1"]
            elif slot == "3":
                other = [(x + y) / 2 for x, y in zip(a, b)]
            else:
                other = b if slot == "1" else a
            p = g[key]
            i = max(range(2), key=lambda i: abs(p[i] - other[i]))
            ww, hh = section(o, slot)
            for sign in (-1, 1):
                q = p.copy()
                q[1 - i] += sign * ww / 2
                q[2] += sign * hh / 2
                points.append(q)
        return bounds(points, [extra] * 3)
    if k in ("flange", "reducer"):
        a, b = g["PT0"], g["PT2"]
        i = max(range(2), key=lambda i: abs(b[i] - a[i]))
        pad[i] = extra
    return bounds(list(g.values()), pad)


def screen(m, rows, new, changed, cfg):
    env = cfg.get("envelopes", {})
    gap = env.get("gap_mm", 0)
    shapes = straight_shapes(new, env)
    near = []
    count = 0
    tested = set()
    zones = m["ctx"]["zones"]
    fcu = m["fcu"]
    obstacles = [(o["id"], bounds([o["lo"], o["hi"]])) for o in cfg.get("obstacles", [])]

    def check(h, j, a, b):
        nonlocal count
        count += 1
        d = separation(a, b)[0]
        if d < 0.00001 or d + 1e-6 < gap:
            raise ValueError("包络相交或低于给定净距 " + h + " / " + j)
        near.append((round(d, 4), h, j))

    for h in sorted(changed):
        if h not in shapes:
            s = fitting(h, rows, cfg, fcu)
        else:
            s = shapes[h]
        for name, obj in obstacles:
            check(h, "obstacle:" + name, s, obj)
        if h not in shapes:
            continue
        for j, t in shapes.items():
            if h == j:
                continue
            key = tuple(sorted((h, j)))
            if key in tested:
                continue
            tested.add(key)
            if (
                h in new["pipes"]
                and j in new["pipes"]
                and set(rows[h]["ports"].values()) & set(rows[j]["ports"].values())
            ):
                continue
            check(h, j, s, t)
    # Recheck every moved main fitting against unrelated straights and other major fittings, including fixed ones.
    # Adjacent faces through their immediate flange are intentional, but a common zone alone is never exempt.
    parts = {
        h: fitting(h, rows, cfg, fcu)
        for h, r in rows.items()
        if r["kind"] in ("tee", "elbow", "reducer")
    }
    for h, shape in parts.items():
        direct = set(rows[h]["ports"].values())
        connected = set(direct)
        for j in direct:
            if rows[j]["kind"] == "flange":
                connected.update(rows[j]["ports"].values())
        for j, b in (shapes | parts).items():
            if h == j or j in connected or (j in parts and j < h) or not ({h, j} & changed):
                continue
            check(h, j, shape, b)
    # Add a separate body/service envelope check: non-local straights and other FCU base points only.
    if "body_offsets" in cfg:
        body = fitting(fcu, rows, cfg, fcu)
        joined = {s["pipes"][0] for s in m["chains"].values()}
        for k, t in shapes.items():
            if k not in joined:
                check(fcu, k, body, t)
        for z, obj in zones.items():
            if z != m["z"]:
                check(fcu, obj["handle"], body, bounds([rows[obj["handle"]]["geometry"]["PT0"]]))
    return dict(
        comparisons=count,
        closest=sorted(near)[:4],
        explicit_obstacles=len(obstacles),
        external_sizes_declared=bool(env),
        body_declared="body_offsets" in cfg,
        engineering_clearance=False,
        scope="变动直段、三通、变径与风弯头对全层直段及三类件包络，同水节点及相邻风管件端面豁免；变动件对外给禁入盒。无外包时仅裸风管与水轴，无机身资料仅参考点。有机身盒另查非直接接水直段及其他设备基点。非自动识别建筑与全部管件碰撞。",
    )
