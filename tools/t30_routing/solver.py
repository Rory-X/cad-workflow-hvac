"""Bounded route alternatives. The first feasible strategy wins, not a claim of global optimality."""

from copy import deepcopy
import math
from eng import require
from hvac_stage.store import number
from t30_local.model import fingerprint, valid_hash, handle
from t30_disk import store
from . import geometry as geo, verify, clearance, VERSION


def modes(m, cfg, delta):
    mode = cfg.get("mode", "auto")
    water_mode = cfg.get("water_mode", "auto")
    routes = []
    if mode in ("auto", "slide"):
        routes.append(("slide", 0))
    if mode in ("auto", "post_reducer") and len(m["ducts"]) >= 2:
        routes.append(("post_reducer", 0))
    if mode in ("auto", "dogleg") and len(m["ducts"]) >= 2:
        routes.extend(("dogleg", n) for n in (0.5, 0.25, 0.75, 0.0, 1.0))
    water = []
    if water_mode in ("auto", "three_legs"):
        water.append(())
    if water_mode in ("auto", "detour"):
        possible = [s for s in ("2", "3") if abs(delta[m["chains"][s]["axes"][0]]) >= cfg["min_pipe_mm"]]
        if water_mode == "auto":
            water.extend((s,) for s in possible)
        if possible and (len(possible) > 1 or water_mode == "detour"):
            water.append(tuple(possible))
    for detours in water:
        for name, ratio in routes:
            yield name, ratio, detours


def solve(m, dx, dy, limits=None):
    for x in (dx, dy):
        number(x, "位移", -10000, 10000, True)
        require(round(x, 3) == x, "位移精度限制 0.001 mm")
    require(math.hypot(dx, dy) > 0.15, "位移不得小于或等于比对容差")
    delta = [float(dx) or 0.0, float(dy) or 0.0, 0.0]
    cfg = clearance.limits(m, limits)
    ctx = m["ctx"]
    z = m["z"]
    failed = []
    before = m["idx"]["rows"]
    fcu = m["fcu"]
    result = dict(
        version=VERSION,
        source_sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        zone=z,
        fcu=fcu,
        delta_mm=delta,
        limits=cfg,
        anchors_sha256=geo.anchors(m)["anchors_sha256"],
        can_write=False,
        native_reopened=False,
        execution_authorized=False,
        engineering_approved=False,
        scope="全层子网几何重算，仅限当前证据。未执行天正、未写图、未确认选集、流向箭头、结构、全部管件净距和检修面；普通文字及专业标注须另核。",
    )
    for mode, ratio, detours in modes(m, cfg, delta):
        rows = deepcopy(before)
        labels = {}
        dog = None
        strategy = dict(
            air=mode, bend_fraction=ratio if mode == "dogleg" else None, water_detours=list(detours)
        )
        try:
            if mode == "dogleg":
                dog = geo.dogleg(m, rows, delta, cfg["min_duct_mm"], ratio, labels)
            else:
                skip = set(m["ducts"][:1]) if mode == "post_reducer" else set()
                if skip:
                    require(
                        any(
                            rows[h]["kind"] == "reducer"
                            for h in m["common"][: m["common"].index(m["ducts"][1])]
                        ),
                        "缺中间变径",
                    )
                geo.propagate(m, rows, delta, skip, cfg["min_duct_mm"])
            arms = {
                s: geo.water(m, rows, delta, cfg["min_pipe_mm"], s, s in detours, labels)
                for s in ("2", "3")
            }
            trial, changed, screen = verify.validate(m, rows, labels, delta, cfg)
        except ValueError as ex:
            why = str(ex)[:175]
            for j, sym in labels.items():
                why = why.replace(j, sym)
            failed.append(dict(**strategy, reason=why))
            continue
        changes = verify.delta_record(m, rows, changed, labels)
        met = verify.metrics(m, trial)
        deltas = {}
        for h in sorted(changed):
            group = "ducts" if h in trial["ducts"] else "pipes" if h in trial["pipes"] else None
            if group is None:
                continue
            t = trial[group][h]
            old = ctx[group].get(h)
            a = round(old["length_m"] * 1000, 5) if old else None
            b = round(t["length_m"] * 1000, 5)
            deltas[h] = dict(
                before_mm=a,
                after_mm=b,
                delta_mm=round(b - a, 5) if a is not None else None,
                **(
                    {k: t[k] for k in ("inlet", "outlet", "service", "dn_label", "forward")}
                    if group == "pipes"
                    else {k: t[k] for k in ("width_mm", "height_mm", "flow_m3h", "terminals")}
                ),
            )
        air = {t: trial["outlets"][t]["route"] for t in ctx["zones"][z]["terminals"]}
        for s, v in arms.items():
            v["flow_order"] = trial["water_paths"][z][s]["path"]
            v["review_inherited"] = m["chains"][s]["flowdir_review"]
        result.update(
            status="geometry_only",
            strategy=strategy,
            alternatives_rejected=failed,
            base_wcs=before[fcu]["geometry"]["PT0"],
            proposed_wcs=rows[fcu]["geometry"]["PT0"],
            elbows=dog,
            air_paths=verify.substitute(air, labels),
            water=verify.substitute(arms, labels),
            rechecked=dict(
                zones=len(trial["zones"]),
                terminals=len(trial["outlets"]),
                ducts=len(trial["ducts"]),
                pipes=len(trial["pipes"]),
                water_issues=trial["topology"]["issues"],
                fixed_terminals=True,
                branch_flow_conserved=True,
                evidence="scratch_projection_only",
            ),
            segments=verify.substitute(deltas, labels),
            clearance=verify.substitute(screen, labels),
            metrics=met,
            ledger=changes,
            annotation_review=sorted(
                h
                for h in changed
                if h in before and rows[h]["kind"] in ("duct", "pipe", "tee", "elbow", "fcu", "reducer")
            ),
            direction_evidence="historical_flags_not_arrows"
            if ctx.get("crosscheck")
            else "service_only_no_flag",
        )
        result["plan_sha256"] = fingerprint(result)
        return result, rows, labels
    result.update(
        status="blocked",
        alternatives_rejected=failed,
        blocking=sorted({x["reason"] for x in failed}) or ["无适合当前构件族和约束的走管策略"],
        plan_sha256=None,
    )
    return result, None, None


def compare_rows(m, plan, expected, labels, actual, assignment):
    # No frame supplied by the caller is trusted. The public adapter only accepts a bound candidate DWG.
    require(
        type(assignment) is dict and set(assignment) == set(labels.values()),
        "须逐个映射 @ 角色到候选图实际新句柄",
    )
    origin = m["idx"]["rows"]
    require(
        all(handle(v) == v and v not in origin for v in assignment.values())
        and len(set(assignment.values())) == len(assignment),
        "新增句柄重复、未大写或复用已有对象",
    )
    mapping = {h: assignment[role] for h, role in labels.items()}
    want = verify.substitute({h: geo.core(v) for h, v in expected.items()}, mapping)
    got = {h: geo.core(v) for h, v in actual.items()}
    missing = sorted(set(want) - set(got))
    extra = sorted(set(got) - set(want))
    diff = {}
    protected = []
    no_change = []
    changes = plan["ledger"]["changes"]
    largest = 0
    for h in sorted(want.keys() & got.keys()):
        a, b = want[h], got[h]
        fields = []
        for k in sorted(a.keys() | b.keys()):
            if a.get(k) == b.get(k):
                continue
            if k == "geometry" and h in changes and set(a[k]) == set(b[k]):
                gap = max([math.dist(a[k][key], b[k][key]) for key in a[k]] or [0])
                largest = max(largest, gap)
                if gap <= 0.0001:
                    continue
            fields.append(k)
        if fields:
            diff[h] = fields
            if h in origin and h not in changes:
                protected.append(h)
            if h in changes and h in origin and b == geo.core(origin[h]):
                no_change.append(h)
    match = not (missing or extra or diff)
    rechecked = False
    if match:
        trial = verify.rebuild(m, deepcopy(actual), plan["delta_mm"])
        rechecked = not trial["topology"]["issues"]
    return dict(
        projected_fields_match=match,
        topology_rebuilt=rechecked,
        missing=missing[:60],
        unexpected=extra[:60],
        differences=dict(list(diff.items())[:60]),
        total_mismatches=len(missing) + len(extra) + len(diff),
        unchanged_targets=no_change[:60],
        protected_differences=protected[:60],
        coordinate_error_max_mm=round(largest, 7),
        can_write=False,
        native_verified=False,
        scope="仅本版公开可读的专业字段；未核普通图元、文件谱系、隐藏属性、流向箭头、专业标注和天正重开选集。不能据此授权或判定交付。",
    )


def compare(m, dx, dy, limits, plan_sha256, candidate, candidate_sha256, created):
    valid_hash(plan_sha256)
    valid_hash(candidate_sha256)
    p, rows, labels = solve(m, dx, dy, limits)
    require(p["status"] == "geometry_only" and p["plan_sha256"] == plan_sha256, "未得到同一版可比较投影")
    idx = store.load(candidate, candidate_sha256)
    s = idx["summary"]
    require(
        s["units"] == "Millimeters"
        and s["version"] == "AC1032"
        and not s["unmapped_selected"]
        and not s["other_classes"],
        "候选图非完整毫米同版族",
    )
    require(len(idx["rows"]) <= 2400, "候选量超过复核上限")
    result = compare_rows(m, p, rows, labels, idx["rows"], {} if created is None else created)
    return {
        **result,
        "plan_sha256": plan_sha256,
        "candidate_sha256": candidate_sha256,
        "source_sha256": m["ctx"]["sha256"],
        "same_file_hash": candidate_sha256 == m["ctx"]["sha256"],
        "other_top_count_delta": s["top"]
        - s["tch"]
        - (m["idx"]["summary"]["top"] - m["idx"]["summary"]["tch"]),
        "other_top_content_verified": False,
    }
