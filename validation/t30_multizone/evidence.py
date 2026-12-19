# ruff: noqa: E402
"""Rebuild H10; compare every room-hour, section, oriented face and route. No desktop or design edits."""

from pathlib import Path
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import combinations
import math
import sys
import json

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_multizone import api, bind, bridge, reader, hydro_ledger, fingerprint
from eng import require
from hvac_stage.store import case
from t30_engine import air
from t30_multizone import VERSION

STUDY = "e86d6d2b2ead9d07f3dd6ebbce5e8dd3fac86c41b805c902080e1e05135d70ed"
STORED = "3581d4f219fb408fae1e79903a742a1e08f00eb33e3b62181d7f4f8c889157fe"
LEDGER = "a7c6b5839a8245e28fb10e0c873ddb3f84fa4c8f78937989de41db91ae531a5a"


def close(x, y, limit=1e-8):
    require(math.isfinite(x) and math.isfinite(y) and abs(x - y) <= limit, (x, y, limit))


def grid_oracle(z, historical, control):
    # Independently enumerate all positive integer compositions of the existing room sum;
    # do not use the engine's ratios, its minimum vector or its cut pruning.
    rooms = sorted(control["rooms"])
    flows = {i: historical[i]["flow"] for i in rooms}
    cap = control["cap_kw_per_m3h"]
    bands = control["bands"]
    count = sum(flows.values()) / 50
    require(int(count) == count and len(rooms) <= 3, "fixture outside grid")
    count = int(count)
    n = 0
    success = []
    minimum = {}
    for i in rooms:
        info = historical[i]
        s = control["rooms"][i]
        credit = info["sensible"] - cap * s["point_target_m3h"]
        for h, q in enumerate(info["profile"]):
            lo, hi = bands[i][h]
            close(lo, max(0, q - info["latent"] - 0.0055 - credit))
            close(hi, min(q + 0.0005, info["sensible"] + 0.005))
        minimum[i] = max(s["point_target_m3h"], max(row[0] for row in bands[i]) / cap)

    def bad_hour(v):
        return [
            h
            for h in range(24)
            if max(bands[i][h][0] / v[i] for i in rooms)
            > min(bands[i][h][1] / v[i] for i in rooms) + 1e-12
        ]

    require(bad_hour(flows) == control["current"]["share_conflict_hours"], "hourly conflict drift " + z)
    for dividers in combinations(range(1, count), len(rooms) - 1):
        marks = [0, *dividers, count]
        n += 1
        vals = tuple(50 * (b - a) for a, b in zip(marks, marks[1:]))
        v = dict(zip(rooms, vals, strict=True))
        if any(v[i] + 1e-8 < minimum[i] for i in rooms) or bad_hour(v):
            continue
        dif = [abs(v[k] - flows[k]) for k in rooms]
        success.append((sum(dif), max(dif), vals, v))
    solution = min(success)[-1] if success else None
    require(
        n == math.comb(count - 1, len(rooms) - 1) and solution == control["grid"]["same_total"],
        "grid disagreement " + z,
    )
    return dict(positive_compositions=n, acceptable=len(success), closest=solution)


def independent_loss(segment, prop):
    # Compare a bisection solution for the measured turbulent fixtures to the engine's iteration.
    w = segment["width_mm"] / 1000
    ht = segment["height_mm"] / 1000
    d = 2 * w * ht / (w + ht)
    speed = segment["flow_m3h"] / (3600 * w * ht)
    rho = prop["density_kg_m3"]
    mu = prop["dynamic_viscosity_pa_s"]
    rough = prop["roughness_mm"] / 1000
    re = rho * d * speed / mu
    require(re >= 4000, "non-turbulent fixture")
    left, right = 0.001, 0.15
    for _ in range(75):
        f = (left + right) / 2
        t = f**-0.5
        if t + 2 * math.log10(rough / d / 3.7 + 2.51 * t / re) > 0:
            left = f
        else:
            right = f
    p = f * rho * speed**2 / 2 * segment["length_m"] / d
    close(segment["velocity_ms"], speed, 5.01e-8)
    close(segment["darcy_f"], f, 5.01e-11)
    close(segment["straight_pa"], p, 5.01e-8)
    return abs(segment["straight_pa"] - p)


def replay(ctx, m, res, alt, p):
    require(
        alt and p["validated_geometry"] and not p["can_write"] and not p["design_clearance"],
        "projection state",
    )
    z = p["zone"]
    reg = p["pressure_inventory"]
    paths = p["trial_air"]["paths"]
    ducts = p["trial_air"]["ducts"]
    events = reg["events"]
    require(
        fingerprint({k: v for k, v in p.items() if k != "plan_sha256"}) == p["plan_sha256"],
        "bad fingerprint",
    )
    require(
        alt["pipes"] == ctx["pipes"]
        and alt["water_paths"] == ctx["water_paths"]
        and not p["water_change"],
        "water modified",
    )
    if not p["changes"]:
        require(p["projected_master_sha256"] == LEDGER, "no-op ledger drift")
    require(all(alt["zones"][k] == v for k, v in ctx["zones"].items() if k != z), "other zone affected")
    require(
        all(alt["ducts"][h] == v for h, v in ctx["ducts"].items() if v["zone"] != z),
        "other segment affected",
    )
    require(
        all(alt["outlets"][h] == v for h, v in ctx["outlets"].items() if v["zone"] != z),
        "other outlet affected",
    )
    fr = deepcopy(m["frame"])
    seen = set()
    for e in p["changes"]:
        h = e["handle"]
        field = e["field"]
        key = (h, field)
        part, k = field.split(".")
        require(
            key not in seen
            and m["rows"][h]["zone"] == p["fcu"]
            and fr[h][part][k] == e["before"]
            and e["before"] != e["after"],
            "bad delta",
        )
        require(
            field
            in {
                "fields.R2",
                "fields.R5",
                "fields.R7",
                "fields.R9",
                "fields.R27",
                "fields.R28",
                "geometry.START",
                "geometry.END",
                "geometry.PT0",
                "geometry.PT2",
                "geometry.PT3",
            },
            "not a sized duct field",
        )
        fr[h][part][k] = e["after"]
        seen.add(key)
    require(fingerprint(fr) == p["projected_frame_sha256"], "replay not identical")
    paths_by_part = defaultdict(set)
    q_by_port = defaultdict(list)
    q_by_room = defaultdict(list)
    q_by_event = defaultdict(list)
    edge = set()
    rigid = set()
    faces = set()
    props = res["air"]["properties"]

    def peer(a, b):
        matches = [k for k, r in fr[a]["ports"].items() if r == b]
        require(len(matches) == 1, "peer not unique")
        return matches[0]

    def xyz(a, s):
        return fr[a]["geometry"][
            (
                {"1": "START", "2": "END"}
                if fr[a]["kind"] == "duct"
                else {"1": "PT0", "2": "PT2", "3": "PT3"}
            )[s]
        ]

    for t, item in paths.items():
        q = item["flow_m3h"]
        seq = ctx["outlets"][t]["route"]
        q_by_room[item["room"]].append(q)
        require(
            seq == item["route"]
            and seq[0] == p["fcu"]
            and seq[-1] == t
            and q == fr[t]["fields"]["R27"],
            "terminal mismatch",
        )
        for a, b in zip(seq[:-2], seq[1:-1]):
            sa = peer(a, b)
            sb = peer(b, a)
            edge.add((a, b))
            kinds = {fr[a]["kind"], fr[b]["kind"]}
            if "fcu" not in kinds:
                require(air.section(fr[a], sa) == air.section(fr[b], sb), "section mismatch")
                faces.add((a, b))
                if "flex" not in kinds:
                    require(math.dist(xyz(a, sa), xyz(b, sb)) <= 0.15, "gap")
                    rigid.add((a, b))
        ordered = []
        for j, h in enumerate(seq[:-1]):
            q_by_port[h].append(q)
            if h in ducts or j == 0:
                continue
            ia, ib = peer(h, seq[j - 1]), peer(h, seq[j + 1])
            ident = f"{h}:{ia}>{ib}"
            sp = events[ident]
            require(
                sp["handle"] == h and sp["previous"] == seq[j - 1] and sp["following"] == seq[j + 1],
                "wrong traversal",
            )
            for face, slot in (("inlet", ia), ("outlet", ib)):
                row = sp[face]
                require(row["section_mm"] == list(air.section(fr[h], slot)), "stale reference area")
                speed = row["flow_m3h"] / 3600 * 1e6 / math.prod(row["section_mm"])
                close(speed, row["velocity_ms"], 5.01e-8)
                close(
                    0.5 * props["density_kg_m3"] * speed * speed, row["velocity_pressure_pa"], 5.01e-10
                )
            paths_by_part[ident].add(t)
            q_by_event[ident].append(q)
            ordered.append(ident)
        require(ordered == reg["paths"][t]["parts"] and item["full_pa"] is None, "part repetition")
        close(math.fsum(ducts[h]["straight_pa"] for h in item["ducts"]), item["straight_pa"], 5.01e-7)
    require(
        paths_by_part.keys() == events.keys()
        and all(set(v["paths"]) == paths_by_part[h] for h, v in events.items()),
        "missing traversals",
    )
    for key, v in events.items():
        close(v["inlet"]["flow_m3h"], math.fsum(q_by_port[v["handle"]]))
        close(v["outlet"]["flow_m3h"], math.fsum(q_by_event[key]))
    for room, q in p["room_flows"].items():
        close(q, math.fsum(q_by_room[room]))
    errs = []
    for h, v in ducts.items():
        close(math.fsum(q_by_port[h]), v["flow_m3h"])
        close(v["flow_m3h"], fr[h]["fields"]["R27"])
        require(air.section(fr[h], "1") == (v["width_mm"], v["height_mm"]), "duct size")
        close(math.dist(fr[h]["geometry"]["START"], fr[h]["geometry"]["END"]), v["length_m"] * 1000)
        errs.append(independent_loss(v, props))
    close(math.fsum(q_by_port[p["fcu"]]), p["throat"]["flow_m3h"])
    require(
        [len(edge), len(faces), len(rigid)]
        == [p["after"][tag] for tag in ("reciprocal_edges", "section_pairs", "xyz_pairs")],
        "edge count",
    )
    require(all(v["residual"] == 0 for v in p["after"]["tees"]), "tee balance")
    require(p["trial_air"]["pressure"]["full_max_pa"] is None, "invented pressure")
    return dict(
        reciprocal=len(edge),
        equal_faces=len(faces),
        rigid_points=len(rigid),
        events=len(events),
        by_kind=dict(Counter(r["kind"] for r in events.values())),
        physical_parts=len({r["handle"] for r in events.values()}),
        ducts=len(ducts),
        paths=len(paths),
        tee_count=len(p["after"]["tees"]),
        changed_objects=len({r["handle"] for r in p["changes"]}),
        changes=len(p["changes"]),
        max_recomputed_straight_diff_pa=max(errs),
    )


def analyze():
    reader.require_parent()
    args = bind.H10, bind.H10_SHA, None, None
    ctx, m, res, cfg = bridge.load(*args)
    require(
        fingerprint(res) == STORED and res["study_sha256"] == STUDY and ctx["master_sha256"] == LEDGER,
        "registered baseline mismatch",
    )
    original = fingerprint([ctx, m, res])
    history = case("H09/核验/房间逐时与分区试算.json")
    records = {r["id"]: r for r in history["rooms"].values() if r.get("zone")}
    profile = [math.fsum(r["profile"][h] for r in records.values()) for h in range(24)]
    close(max(profile), ctx["summary"]["peak_room_kw"])
    require([i for i, v in enumerate(profile) if v == max(profile)] == [14], "peak")
    plans = {}
    controls = {}
    sensitivity = {}
    grids = {}
    checks = {}
    summary = {}
    pressures = {}
    for z in sorted(ctx["zones"]):
        summary[z] = api.summary(ctx, res, cfg, z, 50)
        t = controls[z] = api.zone_control(ctx, res, cfg, z, 50)
        grids[z] = grid_oracle(z, records, t)
        require(summary[z]["control_sha256"] == t["control_sha256"], "unstable control fingerprint")
        sensitivity[z] = []
        for tol in [0, 0.01, 0.02, 0.05, 0.1, 0.11]:
            row = api.zone_control(ctx, res, dict(tolerance_kw=tol), z, 50)
            sensitivity[z].append(
                dict(
                    extra_per_room_kw=tol,
                    ratio_impossible=row["split_test"]["any_fixed_split_excluded"],
                    remaining_hours=row["current"]["share_conflict_hours"],
                    same_total=row["grid"]["same_total"],
                )
            )
        choices = [("existing", None)]
        if z in ("C1", "C3"):
            choices.append(("same_total", None))
        if z == "W2":
            choices.append(("manual", {"5F-04": 1100, "5F-06": 1000, "5F-07": 1000}))
        for policy, manual in choices:
            alt, p = api.preview(ctx, m, res, cfg, z, 50, policy, manual, True)
            name = z + "-" + policy
            plans[name] = p
            checks[name] = replay(ctx, m, res, alt, p)
            if policy == "existing":
                require(
                    not p["changes"] and p["trial_air"]["pressure"] == res["air"]["pressure"][z],
                    "baseline projection",
                )
            empty = dict(
                plan_sha256=p["plan_sha256"],
                basis_id="PENDING",
                operating_m3h=p["throat"]["flow_m3h"],
                pressure_basis="external_total_loss_equivalent",
                parts={},
                ends={},
            )
            r = api.rate(ctx, alt, p, res, empty)
            require(
                r["status"] == "missing_paths"
                and r["critical"] is None
                and r["margin_pa"] is None
                and r["available_pa"] is None
                and r["full_max_pa"] is None
                and r["known_max_pa"] == p["trial_air"]["pressure"]["straight_only_max_pa"]
                and set(r["missing_events"]) == set(p["pressure_inventory"]["events"]),
                "incomplete pressure state",
            )
            pressures[name] = dict(missing_packet=empty, result=r)
    base = [r for k, r in checks.items() if k.endswith("-existing")]
    tally = {
        k: sum(v[k] for v in base)
        for k in (
            "reciprocal",
            "equal_faces",
            "rigid_points",
            "events",
            "physical_parts",
            "ducts",
            "paths",
            "tee_count",
            "changes",
        )
    }
    tally.update(
        compositions=sum(v["positive_compositions"] for v in grids.values()),
        room_hours=len(records) * 24,
        zone_hours=24 * len(base),
    )
    require(
        tally["room_hours"] == 384
        and tally["zone_hours"] == 168
        and tally["events"] == 144
        and tally["paths"] == 17
        and tally["ducts"] == 52
        and tally["physical_parts"] == 134
        and tally["tee_count"] == 10
        and len(plans) == 10,
        "coverage",
    )
    require(
        all(
            checks[k]["changes"] == q
            for k, q in [("C1-same_total", 4), ("C3-same_total", 4), ("W2-manual", 27)]
        ),
        "change count",
    )
    require(
        all(
            r["any_fixed_split_excluded"] == (z == "W1")
            and r["volume_sensitivity"]["comparison_flips"] == (z == "E1")
            for z, r in summary.items()
        ),
        "diagnosis",
    )
    require(
        ctx["summary"]["supply_m3h"] == 15200
        and ctx["summary"]["fresh_m3h"] == 3090
        and len(ctx["pipes"]) == 54
        and len(records) == 16,
        "ledger counts",
    )
    require(fingerprint([ctx, m, res]) == original, "mutated inputs")
    ledger = hydro_ledger()
    a, b, c, d = bridge.load("hydro", ledger["source_sha256"], ledger, None)
    missing = api.summary(a, c, d, "Z", 50)
    _, n = api.preview(a, b, c, d, "Z", 50, "existing", None, False)
    require(
        missing["mode"] == "missing_hourly"
        and missing["share_conflict_hours"] is None
        and n["trial_air"]["pressure"]["straight_only_max_pa"] is None
        and n["volume_sensitivity"] is None,
        "historical leakage",
    )
    bridge.guard(bind.H10, bind.H10_SHA)
    bridge.guard("hydro", ledger["source_sha256"])
    reader.require_parent()
    return dict(
        passed=True,
        version=VERSION,
        source=bind.H10,
        source_sha256=ctx["sha256"],
        master_sha256=LEDGER,
        study_sha256=STUDY,
        entire_prior_study_canonical_sha256=STORED,
        profile_source_sha256=fingerprint(history),
        summary=ctx["summary"],
        profile_kw=profile,
        assumptions=res["assumptions"],
        completeness=res["completeness"],
        air_properties=res["air"]["properties"],
        coverage=tally,
        zones=summary,
        controls=controls,
        enumeration=grids,
        sensitivity=sensitivity,
        projections=plans,
        replay=checks,
        unknown_pressure=pressures,
        negative_fixture=dict(
            source="hydro",
            sha256=ledger["source_sha256"],
            ledger="synthetic",
            result=missing,
            blocked=n["screen_blocking"],
        ),
        can_write=False,
        actual_equipment_selected=None,
        desktop_used=False,
        engineering_clearance=False,
    )


if __name__ == "__main__":
    print(json.dumps(analyze(), allow_nan=False, ensure_ascii=False, indent=2, sort_keys=True))
