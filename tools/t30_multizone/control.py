"""Necessary tests for fixed room fractions, ideal common supply modulation and no reheat.

For each hour a common specific delivery x must lie in every [lo_i/Q_i,hi_i/Q_i]
and [0,x_max]. This screens a family of loads; an intersection is NOT a comfort result.
"""

from itertools import combinations, permutations
import math
from eng import require
from hvac_stage.store import closed, short_id, number
from t30_local.model import fingerprint
from t30_systems import bind

EPS = 1e-10


def check_input(ctx, options):
    cfg = closed({} if options is None else options, [], ["air", "climate", "hourly", "tolerance_kw"])
    require(all(v is not None for v in cfg.values()), "省略未知工况，不填空值")
    if "tolerance_kw" in cfg:
        number(cfg["tolerance_kw"], "负荷带扩展量", 0, 10, True)
    if "hourly" in cfg:
        x = closed(cfg["hourly"], ["basis_id", "day_id", "net_sensible_kw"])
        short_id(x["basis_id"])
        short_id(x["day_id"])
        table = x["net_sensible_kw"]
        ids = {r["id"] for z in ctx["master"]["zones"] for r in z["rooms"]}
        require(
            type(table) is dict and table.keys() == ids,
            "须提供同一设计日的全层净显热，房间不得遗漏或增加",
        )
        for rid, seq in table.items():
            require(type(seq) is list and len(seq) == 24, "逐时数据不满24项：" + rid)
            for v in seq:
                pair = v if type(v) is list else [v, v]
                require(
                    len(pair) == 2
                    and all(
                        type(t) in (float, int) and 0 <= t <= 1e5 and math.isfinite(t) for t in pair
                    )
                    and pair[0] <= pair[1],
                    "显热须为非负值或有序上下界：" + rid,
                )
        for zone in ctx["master"]["zones"]:
            for room in zone["rooms"]:
                if "hourly_kw" not in room:
                    continue
                for j, v in enumerate(table[room["id"]]):
                    low = v[0] if type(v) is list else v
                    require(
                        low <= room["hourly_kw"][j] + 0.0005 + EPS,
                        "净显热下界高于台账同刻房间总量，需先核设计日与负荷边界",
                    )
    return cfg


def limits(ctx, study, zone, cfg):
    unit = ctx["zones"][zone]
    rooms = {r["id"]: r for z in ctx["master"]["zones"] if z["id"] == zone for r in z["rooms"]}
    require(sorted(rooms) == unit["room_ids"] and 1 <= len(rooms) <= 6, "分区房号集合不符")
    climate = study["climate"]
    reference = bool(
        ctx.get("crosscheck")
        and ctx["source"] == bind.H10
        and ctx["sha256"] == bind.H10_SHA
        and "climate" not in cfg
    )
    hourly = cfg.get("hourly")
    tolerance = cfg.get("tolerance_kw", 0)
    mode = (
        "explicit_net_sensible"
        if hourly
        else "historical_outer_bounds"
        if reference
        else "missing_hourly"
    )
    data = {}
    bounds = {}
    floor_temp = None
    coefficient = None
    cap = None
    if climate:
        cond = climate["conditions"]
        room = cond["room"]
        floor_temp = cond["fcu_supply_c"]
        coefficient = (1.006 + 1.86 * room["w"]) / (3600 * room["volume"])
        cap = coefficient * (room["t"] - floor_temp)
        require(cap > 0, "缺正温差")
    for i, r in rooms.items():
        item = climate["rooms"][i] if climate else None
        credit = target = latent = None
        if item:
            f = cond["treated"]
            credit = (
                r["fresh_m3h"]
                * (1.006 + 1.86 * f["w"])
                * (room["t"] - f["t"])
                / (3600 * room["volume"])
            )
            target = max(0, item["sensible_kw"] - credit) / cap
            latent = item["net_latent_kw"]
            require(
                abs(target - item["sensible_target_m3h"]) <= 0.00051
                and abs(item["net_sensible_kw"] - item["sensible_kw"] + credit) < 0.000001,
                "室内基准不一致",
            )
        bands = []
        if hourly:
            for val in hourly["net_sensible_kw"][i]:
                lo, hi = val if type(val) is list else (val, val)
                bands.append([max(0, lo - tolerance), hi + tolerance])
        elif reference:
            # H09 only has rounded totals and component peaks, not hourly splits or an OA schedule.
            # Treat declared peaks as hypothetical ceilings. Allow 0..full independent OA credit
            # and half a final displayed digit each way. Do not assert any chosen hourly split.
            require(
                "hourly_kw" in r and len(r["hourly_kw"]) == 24 and item and credit >= 0, "历史资料不齐"
            )
            for q in r["hourly_kw"]:
                lo = max(0, q - 0.0005 - item["latent_kw"] - 0.005 - credit - tolerance)
                hi = min(q + 0.0005, item["sensible_kw"] + 0.005) + tolerance
                require(
                    lo <= hi + EPS
                    and q - 0.0005 <= item["latent_kw"] + item["sensible_kw"] + 0.010 + EPS,
                    "历史峰值上界不能包住所给逐时总量",
                )
                bands.append([lo, hi])
        bounds[i] = bands
        hourly_lower = max(lo for lo, hi in bands) / cap if bands and cap else None
        minimum = max(target, hourly_lower) if target is not None and hourly_lower is not None else None
        data[i] = dict(
            flow_m3h=r["flow_m3h"],
            fresh_m3h=r.get("fresh_m3h"),
            point_net_sensible_kw=item["net_sensible_kw"] if item else None,
            point_net_latent_kw=latent,
            point_target_m3h=target,
            hourly_min_m3h=hourly_lower,
            minimum_m3h=minimum,
            point_supply_c=item["supply_temp_candidate_c"] if item else None,
        )
    return dict(
        zone=zone,
        mode=mode,
        basis_id=hourly["basis_id"] if hourly else "H09-H10-outer" if reference else None,
        day_id=hourly["day_id"] if hourly else None,
        tolerance_kw=tolerance,
        coefficient_kw_per_m3h_k=coefficient,
        cap_kw_per_m3h=cap,
        supply_comparison_c=floor_temp,
        rooms=data,
        bands=bounds,
        assumed_peak_caps=mode == "historical_outer_bounds",
        actual_hourly_sensible_confirmed=False,
        point_peaks_are_not_coincident=True,
    )


def ratio_matrix(bounds):
    # An inequality x Q_i >= L_i and x Q_j <= U_j implies Q_i/Q_j >= L_i/U_j.
    # A positive product cycle > 1 is a witness against ANY positive fixed split.
    keys = sorted(bounds)
    require(1 <= len(keys) <= 6 and all(len(bounds[k]) == 24 for k in keys), "需1–6室同日24段")
    ratios = {}
    zero = []
    for i, j in permutations(keys, 2):
        values = []
        for h in range(24):
            lo = bounds[i][h][0]
            hi = bounds[j][h][1]
            if hi == 0:
                if lo > 0:
                    zero.append(dict(demand=i, zero_room=j, hour=h))
            elif lo > 0:
                ratio = lo / hi
                require(0 < ratio <= 1e15 and math.isfinite(ratio), "负荷带比例精度不足")
                values.append((ratio, h))
        if values:
            t, h = max(values, key=lambda pair: pair[0])
            ratios[i, j] = dict(
                numerator=i,
                denominator=j,
                minimum_ratio=t,
                hour=h,
                lower_kw=bounds[i][h][0],
                upper_kw=bounds[j][h][1],
            )
    cycle = None
    for size in range(2, len(keys) + 1):
        for block in combinations(keys, size):
            for order in permutations(block[1:]):
                row = (block[0], *order, block[0])
                edges = [ratios.get(pair) for pair in zip(row, row[1:])]
                if not all(edges):
                    continue
                product = math.prod(x["minimum_ratio"] for x in edges)
                if product > 1 + EPS and (not cycle or product > cycle["product"]):
                    cycle = dict(product=product, edges=edges)
        if cycle:
            break
    return dict(
        any_fixed_split_excluded=bool(zero or cycle),
        zero_witnesses=zero,
        cycle=cycle,
        ratios=list(ratios.values()),
    )


def assess(bounds, flows, cap):
    require(
        set(bounds) == set(flows)
        and all(type(q) in (float, int) and math.isfinite(q) and q > 0 for q in flows.values()),
        "房间流量无效",
    )
    require(cap is None or math.isfinite(cap) and cap > 0, "显热系数无效")
    keys = sorted(flows)
    require(1 <= len(keys) <= 6 and all(len(bounds[k]) == 24 for k in keys), "房间或逐时不齐")
    result = []
    conflict = []
    small = []
    for h in range(24):
        lo = {i: bounds[i][h][0] for i in keys}
        hi = {i: bounds[i][h][1] for i in keys}
        a = max(keys, key=lambda i: lo[i] / flows[i])
        b = min(keys, key=lambda i: hi[i] / flows[i])
        low = lo[a] / flows[a]
        u = hi[b] / flows[b]
        # Minimum common enlargement in kW of every room band. Every pair and the
        # supply capacity constraint must be met simultaneously. No temperature band inferred.
        mismatch = max(
            [0.0]
            + [
                (lo[i] * flows[j] - hi[j] * flows[i]) / (flows[i] + flows[j])
                for i, j in permutations(keys, 2)
            ]
        )
        deficit = max([0.0] + [lo[i] - flows[i] * cap for i in keys]) if cap else None
        if mismatch > EPS:
            conflict.append(h)
        if deficit is not None and deficit > EPS:
            small.append(h)
        result.append(
            dict(
                hour=h,
                lower_by=a,
                upper_by=b,
                min_kw_per_m3h=low,
                max_kw_per_m3h=u,
                fixed_share_gap_kw=mismatch,
                capacity_gap_kw=deficit,
                necessary_extra_band_kw=max(mismatch, deficit) if deficit is not None else None,
            )
        )
    return dict(
        share_conflict_hours=conflict,
        capacity_conflict_hours=small if cap else None,
        lower_bound_extra_kw=max(v["necessary_extra_band_kw"] for v in result) if cap else None,
        hours=result,
        comfort_verified=False,
    )


def round_up(q, step):
    return max(1, math.ceil(q / step - 1e-11)) * step


def grids(minimum, ratios, existing, step):
    require(type(step) is int and 1 <= step <= 1000, "试算步长须为1–1000整数")
    require(
        set(minimum) == set(existing)
        and 1 <= len(existing) <= 6
        and all(math.isfinite(q) and q >= 0 for q in minimum.values()),
        "约束缺项",
    )
    if ratios["any_fixed_split_excluded"]:
        return dict(
            minimum=None,
            same_total=None,
            same_total_state="fixed_ratio_impossible",
            minimum_state="fixed_ratio_impossible",
        )
    ids = sorted(existing)
    base = {i: round_up(minimum[i], step) for i in ids}
    edges = ratios["ratios"]

    def meets(f):
        return all(f[e["numerator"]] + 1e-8 >= e["minimum_ratio"] * f[e["denominator"]] for e in edges)

    # Monotone lower-bound relaxation. Each increase is necessary for every grid solution.
    for _ in range(5000):
        if sum(base.values()) > 100000:
            return dict(
                minimum=None,
                same_total=None,
                minimum_state="flow_budget_exceeded",
                same_total_state="flow_budget_exceeded",
            )
        if meets(base):
            break
        old = base.copy()
        for e in edges:
            i, j = e["numerator"], e["denominator"]
            base[i] = max(base[i], round_up(e["minimum_ratio"] * base[j], step))
        require(base != old, "比例约束精度不足")
    else:
        return dict(
            minimum=None,
            same_total=None,
            minimum_state="iteration_limit",
            same_total_state="iteration_limit",
        )
    total = math.fsum(existing.values())
    out = dict(
        minimum=base,
        minimum_state="least_grid_vector",
        same_total=None,
        same_total_state="insufficient_sum",
        examined=0,
    )
    if abs(total - step * round(total / step)) > 1e-6:
        return out | dict(same_total_state="off_grid_total")
    surplus = round(total / step) - sum(base.values()) // step
    if surplus < 0:
        return out
    n = len(ids)
    count = math.comb(surplus + n - 1, n - 1)
    if count > 60000:
        return out | dict(same_total_state="enumeration_limit", candidate_count=count)
    best = None
    for cuts in combinations(range(1, surplus + n), n - 1):
        marks = [0, *cuts, surplus + n]
        trial = {i: base[i] + (marks[j + 1] - marks[j] - 1) * step for j, i in enumerate(ids)}
        out["examined"] += 1
        if not meets(trial):
            continue
        changes = [abs(trial[k] - existing[k]) for k in ids]
        score = (sum(changes), max(changes), tuple(trial.values()))
        if best is None or score < best:
            best = score
            out["same_total"] = trial
    require(out["examined"] == count, "风量组合数不一致")
    return out | dict(same_total_state="least_l1_change" if best else "no_grid_solution")


def partition(ids, allowed):
    answers = []
    best = len(ids) + 1

    def search(remaining, built):
        nonlocal best
        if not remaining:
            if len(built) < best:
                answers.clear()
                best = len(built)
            if len(built) == best:
                answers.append(built)
            return
        if len(built) >= best:
            return
        for n in range(len(remaining) - 1, -1, -1):
            for extra in combinations(remaining[1:], n):
                part = (remaining[0], *extra)
                if allowed[part]:
                    search([k for k in remaining if k not in part], built + [list(part)])

    search(sorted(ids), [])
    return dict(
        minimum_groups=best if answers else None,
        options=answers,
        rerouting_required=best > 1 if answers else None,
    )


def analyze(t, capacity, step):
    require(type(step) is int and 1 <= step <= 1000, "风量步长异常")
    flows = {i: v["flow_m3h"] for i, v in t["rooms"].items()}
    mins = {i: v["minimum_m3h"] for i, v in t["rooms"].items()}
    cap = t["cap_kw_per_m3h"]
    bands = t["bands"]
    out = dict(
        **t,
        step_m3h=step,
        registered_total_m3h=math.fsum(flows.values()),
        neck_screen_m3h=capacity,
        current=None,
        split_test=None,
        grid=None,
        partition_current=None,
        partition_with_neck=None,
        preliminary=True,
    )
    if t["mode"] != "missing_hourly":
        out.update(current=assess(bands, flows, cap), split_test=ratio_matrix(bands))
        if cap:
            opt = grids(mins, out["split_test"], flows, step)
            for name in ("minimum", "same_total"):
                vec = opt[name]
                if not vec:
                    continue
                checked = assess(bands, vec, cap)
                require(
                    not checked["share_conflict_hours"]
                    and not checked["capacity_conflict_hours"]
                    and all(vec[i] + 1e-8 >= mins[i] for i in vec),
                    "离散解未通过逐时复核",
                )
            out["grid"] = opt
            ids = sorted(flows)
            ok = {}
            both = {}
            for n in range(1, len(ids) + 1):
                for group in combinations(ids, n):
                    x = assess({i: bands[i] for i in group}, {i: flows[i] for i in group}, cap)
                    ok[group] = (
                        not x["share_conflict_hours"]
                        and not x["capacity_conflict_hours"]
                        and all(flows[i] + 1e-8 >= mins[i] for i in group)
                    )
                    both[group] = ok[group] and math.fsum(flows[i] for i in group) <= capacity + 1e-8
            out["partition_current"] = partition(ids, ok)
            out["partition_with_neck"] = partition(ids, both)
    out["control_sha256"] = fingerprint(out)
    return out
