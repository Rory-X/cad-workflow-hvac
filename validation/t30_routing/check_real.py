import os
# ruff: noqa: E402
"""Recompute real saved-file trials. Never open the application or write a drawing."""

from pathlib import Path
import sys
import json

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(E / "tools"), str(E / "validation/t30_systems")]
from eng import require
from t30_routing import geometry, solver, directions
from t30_local.model import fingerprint
from t30_systems import bind
from t30_disk import store
from data import hydro_ledger


def run():
    idx = store.load(bind.H10, bind.H10_SHA)
    ctx = bind.build(bind.H10, bind.H10_SHA)
    before = fingerprint(idx)
    models = {z: geometry.model(ctx, idx, z) for z in ctx["zones"]}
    result = {}
    qa = dict(basis_id="SIM-only", min_pipe_mm=100, min_duct_mm=100)
    cases = [
        ("W2-xy", "W2", 300, 500, None),
        ("W2-water", "W2", -400, 0, None),
        ("W2-long", "W2", 0, 500, None),
        ("W2-axial", "W2", 0, -50, None),
        ("E1-double", "E1", 2300, 0, None),
        (
            "E1-avoid",
            "E1",
            2300,
            0,
            qa
            | dict(obstacles=[dict(id="SIM", lo=[6129850, -97300, 2950], hi=[6130050, -97200, 3050])]),
        ),
        ("C1-long", "C1", 0, -500, None),
        ("C2-side", "C2", 150, 0, None),
        ("C3-long", "C3", 0, -500, None),
        ("W1-side", "W1", 0, 150, None),
        ("E2-side", "E2", 0, 150, None),
        ("W2-excess", "W2", 0, 6000, None),
        ("W2-fixed", "W2", 300, 500, qa | dict(fixed=["3BEF5"])),
        ("C1-fixed-leaf", "C1", 150, 0, None),
    ]
    good = set()
    bad = []
    for name, z, x, y, cfg in cases:
        model = models[z]
        args = dict(source=bind.H10, expected_sha256=bind.H10_SHA, zone=z, dx_mm=x, dy_mm=y)
        if cfg:
            args["limits"] = cfg
        plan, rows, _ = solver.solve(model, x, y, cfg)
        require(not plan["can_write"] and not plan["native_reopened"], "禁止声称已实写")
        if rows:
            checks = plan["rechecked"]
            require(
                checks["terminals"] == 17
                and checks["zones"] == 7
                and not checks["water_issues"]
                and plan["ledger"]["value_roundtrip"]
                and plan["metrics"]["other_zones_length_unchanged"],
                "保护集或全层校验失败",
            )
            good.add(z)
        else:
            bad.append(name)
        result[name] = dict(request=args, plan=plan)
    require(
        bad == ["W2-excess", "W2-fixed", "C1-fixed-leaf"] and good == ctx["zones"].keys(),
        "算例边界发生变化",
    )
    main = result["W2-xy"]["plan"]
    ng = solver.compare(models["W2"], 300, 500, None, main["plan_sha256"], bind.H10, bind.H10_SHA, None)
    require(
        ng["total_mismatches"] == 27
        and not ng["protected_differences"]
        and not ng["projected_fields_match"],
        "未改原图应检出 27 处漏改",
    )
    ledger = hydro_ledger()
    hyd = geometry.route_model("hydro", ledger["source_sha256"], "Z", ledger)
    fixture = solver.solve(hyd, -50, 0, qa | dict(min_pipe_mm=10))[0]
    require(
        fixture["status"] == "geometry_only" and not fixture["metrics"]["assumptions"],
        "其他试件不带示例项目工况",
    )
    neg = solver.compare(
        hyd,
        -50,
        0,
        qa | dict(min_pipe_mm=10),
        fixture["plan_sha256"],
        "h13-03",
        "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
        None,
    )
    require(
        "fields" in neg["differences"]["137"] and not neg["projected_fields_match"], "改代号不是位移"
    )
    trace = directions.trace(bind.H10_SHA)
    require(
        len(trace["changed_and_review"]) == 4
        and len(trace["review"]) == 6
        and len(trace["details"]) == 8,
        "方向快照不符",
    )
    require(fingerprint(idx) == before, "原始数据发生变化")
    payload = dict(
        anchors={z: geometry.anchors(m) for z, m in models.items()},
        experiments=result,
        negative_unchanged=ng,
        negative_renamed=neg,
        hydro_qa=fixture,
        directions=trace,
        qualifying_zones=sorted(good),
        rejected=bad,
        desktop=False,
        source=bind.H10,
        sha256=bind.H10_SHA,
        raw_cache_unchanged=True,
    )
    return dict(**payload, review_sha256=fingerprint(payload))


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2, allow_nan=False))
