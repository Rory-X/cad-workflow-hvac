import os
# ruff: noqa: E402
"""Offline replay of eight registered versions. All requested changes are hypothetical checks, not jobs."""

from pathlib import Path
import sys
import json
from collections import Counter

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [
    str(HERE.parent if HERE.name == "tests" else E / "tools"),
    str(E / "tools"),
    str(E / "validation/t30_multizone"),
]
from t30_splice import reader, bridge, dependent, core, VERSION
from t30_multizone import bridge as joint
from t30_engine import air
from t30_systems import bind
from t30_local.model import fingerprint as fp
from test_handoff import ticket
from eng import require
from hvac_stage.store import sha

G = bind.H10
H9 = "gz-5f-h09"
TRIAL = dict(basis_id="SIM", main_ms=5, branch_ms=3, widths_mm=list(air.WIDTHS))
SOURCES = {
    "gz-5f-h10": "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397",
    "gz-5f-h09": "7e65499c1bf63c1f35569f375c5e136d0721c35800cbb83c69736806e8c6f65b",
    "air-a": "3919a7a042abb6eef47a86c41d13fc5cb42d32e95c230b170a1f2b0948e0d3d1",
    "h13-04": "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482",
    "air-b": "95c0657750092e068cddc6778fabdd03e171a4da26091ce3f67c192dc4754227",
    "hydro": "82b57ec60d02e44a9ebb475e2999b049e8dfb4fea7e0417bfd60cf2d962161ee",
    "h13-03": "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
    "west": "ff6f72765ab643cfddaefa9e0a32ac0c08e5f6ba3b35a3044c083eda952fbc63",
}


def request(handle, q):
    return dict(select=dict(kind="terminal", handle=handle), change=dict(op="set_flow", flow_m3h=q))


def args(source):
    return dict(source=source, expected_sha256=SOURCES[source])


def query(source, lines, **opt):
    base = args(source)
    v = dict(requests=[ticket(source, s) for s in lines])
    r = joint.t30_flow_review(
        **base, **v, **{k: opt[k] for k in ("step_m3h", "shrink", "options") if k in opt}
    )
    if source != G:
        v["criteria"] = TRIAL
    return base | dict(query=v | dict(review_sha256=r["review_sha256"]) | opt)


def pressures(plan):
    return dict(
        basis_id="SIM",
        operating_m3h=plan["throat"]["flow_m3h"],
        pressure_basis="external_total_loss_equivalent",
        parts={},
        ends={},
        plan_sha256=plan["plan_sha256"],
    )


def c2(left=None, right=None):
    return [
        f"把5F-10最{s}侧风口风量改为{q}m³/h" for s, q in [("左", left), ("右", right)] if q is not None
    ]


def w2(*numbers):
    return [f"把5F-{n}风口风量改为{q}m³/h" for n, q in zip(("04", "06", "07"), numbers, strict=True)]


def entries(src):
    if src == G:
        yield "left", c2(750), ["3BEB8"], {}
        yield "right", c2(None, 750), ["3BEB4"], {}
        yield "both", c2(720, 720), ["3BEB4", "3BEB8"], {}
        yield "edge", c2(765), ["3BEB8"], {}
        yield "over", c2(765.0001), "blocked", {}
        yield "balanced", c2(680, 670), "keep_original_topology", {}
        yield "last", ["把5F-18风口风量改为1500m³/h"], ["3BE8C"], {}
        yield "middle", w2(500, 1800, 450), ["3BF04"], {}
        yield "two", w2(200, 600, 2000), ["3BF00", "3BF04"], {}
        yield "retain", w2(600, 900, 1250), "keep_original_topology", {}
        yield "compact", w2(600, 900, 1250), ["3BF00"], dict(policy="compact")
    elif src == H9:
        for h, tag in [("C74", "BF9"), ("C73", "BF5")]:
            yield src + "-" + h, [request(h, 750)], [tag], {}
    elif src == "west":
        for tag, q in [("287", (400, 1450, 1000)), ("283", (1500, 700, 580))]:
            yield (
                "west-" + tag,
                [request(h, n) for h, n in zip(("29D", "2DF", "2E0"), q, strict=True)],
                [tag],
                {},
            )
    else:
        for label, q in [("small", (400, 900)), ("double", (250, 600, 900))]:
            expected = (
                (["1DB"] if label == "small" else ["1DB", "1DF"])
                if src != "air-b"
                else ("keep_original_topology" if label == "small" else ["1DF"])
            )
            yield (
                src + "-" + label,
                [request(h, n) for h, n in zip(("142", "143", "1F1"), q)],
                expected,
                {},
            )


def trace():
    reader.require_parent()
    before = {n: core.guard(n, key) for n, key in SOURCES.items()}
    log = {}
    runs = {}
    checks = {}
    tables = {}
    counts = Counter()
    scanned = Counter()
    for src in SOURCES:
        inv = bridge.t30_splice_inventory(**args(src))
        log[src] = inv
        data = inv["result"]
        scanned.update(
            dict(
                roots=data["roots_total"],
                eligible=data["eligible_count"],
                excluded=data["excluded_count"],
            )
        )
        for name, lines, expected, params in entries(src):
            kw = query(src, lines, **params)
            v = bridge.t30_splice_plan(**kw)
            plan = v["result"]
            counts[plan["state"]] += 1
            require(
                not v["executed"]
                and not v["can_write"]
                and not plan["topology_change_authorized"]
                and not plan["engineering_clearance"]
                and plan["registered_readback"]["historical_only"],
                "scope",
            )
            runs[name] = dict(input=kw, page=v)
            if type(expected) is str:
                require(
                    plan["state"] == expected
                    and plan["plan_sha256"] is None
                    and not plan["validated_geometry"],
                    name,
                )
                continue
            require(
                plan["state"] == "projected_only"
                and plan["sizing"]["selected"] == expected
                and plan["reversed_frame_sha256"] == plan["source_frame_sha256"]
                and plan["before"]["members"] - plan["after"]["members"]
                == len(plan["removed"])
                == 4 * len(expected)
                and plan["validated_geometry"]
                and plan["water_unchanged"]
                and plan["plan_sha256"] == fp({k: q for k, q in plan.items() if k != "plan_sha256"}),
                name,
            )
            require(
                not set(plan["removed"])
                & {i["handle"] for i in plan["pressure_inventory"]["events"].values()}
                and plan["trial_air"]["pressure"]["margin_pa"] is None
                and not plan["labels"]["automatic_changes"],
                "removed or missing",
            )
            if src == G:
                require(
                    plan["other_trees_unchanged"] == 6
                    and plan["labels"]["main_schedule"]["original_matches_rule"]
                    and plan["labels"]["ordinary_size_candidates"]["checked"] == 21,
                    name,
                )
            else:
                require(
                    plan["trial_air"]["pressure"]["straight_only_max_pa"] is None
                    and plan["trial_thermal"] is None
                    and plan["water_boundary"] is None,
                    "no unbound default",
                )
            if name in ("left", "middle", "air-a-small"):
                checks[name] = bridge.t30_splice_pressure(**kw, packet=pressures(plan))
                require(
                    checks[name]["result"]["status"] == "missing_paths"
                    and checks[name]["result"]["full_max_pa"] is None
                    and checks[name]["result"]["margin_pa"] is None,
                    "missing paths",
                )
            if name == "left":
                output = bridge.t30_splice_compare(
                    **kw,
                    plan_sha256=plan["plan_sha256"],
                    candidate=src,
                    candidate_sha256=SOURCES[src],
                    same_lineage=True,
                )
                require(
                    output["result"]["status"] == "unchanged_source"
                    and output["result"]["raw"]["issues"]["not_removed"]["count"] == 4,
                    "not edited",
                )
                checks["original"] = output
                _, ctx = core.context(src, SOURCES[src], kw["query"])
                s = ctx["s"]
                tables = {z: dependent.schedule(s, s.floor, z) for z in sorted(s.floor["zones"])}
                require(
                    len(tables) == 7
                    and all(
                        x["original_matches_rule"] and x["possible_revision"] is None
                        for x in tables.values()
                    ),
                    "original table",
                )
            if name == "h13-04-small":
                ref = runs["air-a-small"]
                orig = ref["page"]["result"]
                target = bridge.t30_splice_compare(
                    **ref["input"],
                    plan_sha256=orig["plan_sha256"],
                    candidate=src,
                    candidate_sha256=SOURCES[src],
                    same_lineage=True,
                )
                require(
                    target["result"]["status"] == "mismatch"
                    and not target["result"]["confirmed_output"]
                    and target["result"]["raw"]["issues"]["not_removed"]["count"] == 4,
                    "historical flow only",
                )
                checks["archived"] = target
    over = runs["over"]["page"]["result"]["sizing"]["unavoidable"]
    require(
        over[0]["handle"] == "3BEAE" and over[0]["minimum"] == 401 and over[0]["available"] == 400,
        "limit",
    )
    require(
        any(
            e["field"] == "fields.R28" and e["after"] == 346.410162
            for e in runs["middle"]["page"]["result"]["changes"]
        ),
        "retained reducer",
    )
    require(
        scanned == dict(roots=20, eligible=33, excluded=12)
        and sum(counts.values()) == 25
        and counts["projected_only"] == 21,
        "counts " + str((scanned, counts)),
    )
    reader.require_parent()
    require(
        all(
            sha(path) == SOURCES[n] and core.guard(n, SOURCES[n]) == path for n, path in before.items()
        ),
        "fixture changed",
    )
    return dict(
        version=VERSION,
        passed=True,
        fixture_hashes_unchanged=True,
        scanned=dict(scanned),
        counts=dict(counts),
        inventory=log,
        cases=runs,
        checks=checks,
        original_table=tables,
        executed=False,
        desktop_used=False,
        water_design_verified=False,
        engineering_clearance=False,
        scope="八个登记版次，含同源成果；不是八个独立工程。分风仅作回归输入。对照两份未完成删并的存图；没有正向改稿实测。",
    )


if __name__ == "__main__":
    require(len(sys.argv) == 1, "no arguments")
    print(json.dumps(trace(), ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True))
