"""Finite axial segments only. Preserve uncertainty about outside diameters, insulation and installation space."""

import math
from eng import require
from hvac_stage.store import number, short_id, closed
from t30_local.model import fingerprint


def box(row, extra=0):
    a = row["start"]
    b = row["end"]
    active = [i for i in range(3) if abs(a[i] - b[i]) > 1e-4]
    require(len(active) == 1, "仅支持正交非退化直段 " + row["handle"])
    axis = active[0]
    pad = [0, 0, 0]
    if "width_mm" in row:
        require(axis != 2, "竖向风管需要方向和断面基准")
        pad[1 - axis] = row["width_mm"] / 2 + extra
        pad[2] = row["height_mm"] / 2 + extra
    return [(min(x, y) - p, max(x, y) + p) for x, y, p in zip(a, b, pad, strict=True)]


def separation(first, second):
    gap = [max(0, a - d, c - b) for (a, b), (c, d) in zip(first, second, strict=True)]
    return math.hypot(*gap), gap


def screen(ctx, options=None, limit=15):
    require(type(limit) is int and 1 <= limit <= 120, "记录数范围")
    cfg = (
        closed(options, ["basis_id", "air_buildout_mm", "water_envelope_mm", "min_gap_mm"])
        if options is not None
        else None
    )
    if cfg is not None:
        short_id(cfg["basis_id"], "净空依据")
        number(cfg["air_buildout_mm"], "风管单侧构造", 0, 500, True)
        number(cfg["min_gap_mm"], "净距", 0, 1000, True)
        diam = cfg["water_envelope_mm"]
        labels = {p["dn_label"] for p in ctx["pipes"].values()}
        require(
            type(diam) is dict and 0 < len(diam) <= 60 and set(diam) <= labels,
            "需按本图 DN 标签提供含保温总外径",
        )
        for key, d in diam.items():
            number(d, "总外径", 1, 6000)
    else:
        diam = {}
    air = ctx["ducts"]
    water = ctx["pipes"]
    pairs = []
    missing = []
    intersections = 0
    xycount = 0
    below = 0
    per = {}
    require(len(air) * len(water) <= 200000, "范围过大，请按独立系统复核")
    wp = {h: box(v) for h, v in water.items()}
    for h, r in air.items():
        base = box(r)
        expanded = box(r, cfg["air_buildout_mm"]) if cfg else base
        for j, p in water.items():
            d, gap = separation(base, wp[j])
            in_plan = gap[0] == gap[1] == 0
            xycount += int(in_plan)
            intersections += int(d == 0)
            if p["dn_label"] in diam:
                free = separation(expanded, wp[j])[0] - diam[p["dn_label"]] / 2
                status = "review" if free < cfg["min_gap_mm"] else "screen_only"
                below += int(status == "review")
            else:
                free = None
                status = "incomplete"
                missing.append(j)
            pair = dict(
                duct=h,
                zone=r["zone"],
                pipe=j,
                service=p["service"],
                dn_label=p["dn_label"],
                axis_vs_duct_mm=round(d, 4),
                axis_gaps_mm=[round(v, 4) for v in gap],
                xy_overlaps=in_plan,
                envelope_gap_mm=round(free, 4) if free is not None else None,
                state=status,
            )
            pairs.append(pair)
            z = r["zone"]
            if z not in per or pair["axis_vs_duct_mm"] < per[z]["axis_vs_duct_mm"]:
                per[z] = pair
    pairs.sort(
        key=lambda v: (
            v["state"] != "review",
            v["envelope_gap_mm"] if v["envelope_gap_mm"] is not None else v["axis_vs_duct_mm"],
            v["duct"],
            v["pipe"],
        )
    )
    return dict(
        source_sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        study_sha256=fingerprint([ctx["sha256"], ctx["master_sha256"], cfg]),
        basis=cfg,
        pairs=len(pairs),
        plan_overlaps=xycount,
        centerlines_touching_raw_duct=intersections,
        unknown_envelope_pairs=len(missing),
        below_given_gap_pairs=below if len(missing) != len(pairs) else None,
        nearest_axis_per_zone=per,
        items=pairs[:limit],
        truncated=len(pairs) > limit,
        can_write=False,
        engineering_clearance=False,
        scope="有限直段；矩形风管净断面至水管轴线的最短三维距离，不是实际净距。提供单侧构造和含保温外径时按盒体与胶囊包络筛查，未含管件、支架、阀件、机身、建筑结构、吊顶和检修面。",
    )
