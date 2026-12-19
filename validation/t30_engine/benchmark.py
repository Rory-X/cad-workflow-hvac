"""Repeatable checks on historical readbacks and registered samples, with zero native actions."""

# ruff: noqa: E402
import sys
import json
import copy
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path[:0] = [str(W), "CAD_WORKFLOW_ROOT/tools", str(HERE)]
from t30_engine import (
    catalog,
    versions,
    checks,
    resize,
    desktop,
    design,
    jobs,
    identify,
    rebuild,
    move,
    air,
)
from test_engine import example
from eng import require, BASE
from hvac_stage.store import decode


def evidence():
    m, p, want = jobs.spec()
    old = versions.source("air-a")
    ref = versions.source("air-b")
    xcheck = checks.independent(m, p, want, ref)
    results = dict(
        versions=versions.catalog(),
        resize=p,
        reference=xcheck,
        allowed=desktop.write_sequence(p, m),
        examples={},
        reconstruction={},
        move={},
        review={},
        samples={},
    )
    for name in ("h13-01", "h13-02", "h13-03", "h13-04"):
        v = versions.source(name)
        results["examples"][name] = resize.label_map(v, v["frame"])
    frame = copy.deepcopy(m["frame"])
    del frame["1D8"]["ports"]["2"]
    del frame["1E7"]["ports"]["2"]
    results["repair"] = dict(simulation=True, **rebuild.reconcile(m, "air", frame))
    results["contraction"] = rebuild.contract(old, "air", "1DB", dict(changes={"142": 240}, shrink=True))
    for name in ("air-a", "air-b", "h13-04", "hydro", "h13-03", "west", "gz-5f-h09", "gz-5f-h10"):
        mm = versions.source(name)
        new, reports = identify.infer(mm["frame"])
        require(
            {k: p[1] for k, p in new["paths"].items()} == {k: p[1] for k, p in mm["paths"].items()},
            name + " 反推路径不同",
        )
        results["reconstruction"][name] = dict(
            sha256=mm["sha256"],
            networks=len(reports),
            terminal_paths=len(new["paths"]),
            same_as_archive=True,
            sources={h: r["source_type"] for h, r in reports.items()},
            native=len(mm["frame"]),
        )
        zones = sorted({r["zone"] for r in mm["rows"].values() if r.get("zone")})
        results["review"][name] = {}
        for z in zones:
            plan, _ = resize.draft(mm, z)
            results["review"][name][z] = dict(
                sha256=plan["plan_sha256"],
                network=plan["before"],
                projected=plan["after"],
                blocking=plan["blocking"],
                sizing=plan["sizing"],
            )
        for h, r in mm["rows"].items():
            if r["kind"] != "fcu" or set(r["ports"]) != {"2", "3", "4"}:
                continue
            z = r["zone"]
            net = air.network(mm, z)
            d = next(j for j in net["order"] if j in net["ducts"])
            g = mm["frame"][d]["geometry"]
            u = air.direction(g["START"], g["END"])
            plan = move.move(mm, h, *[-round(50 * v, 3) for v in u[:2]])
            require(plan["geometric_check"], "设备投影失败")
            results["move"][name + "-" + z] = plan
        if name == "gz-5f-h10":
            results["ledger"] = design.verify_floor(mm)
            results["crossed_anchor"] = move.move(mm, "3BE2B", 0, 500)
            require(not results["crossed_anchor"]["geometric_check"], "应阻止越过固定端")
        print(
            name, "networks", len(reports), "terminals", len(new["paths"]), file=sys.stderr, flush=True
        )
    results["screen_demo"] = dict(
        synthetic_not_selection=True, request=example(), answer=design.shortlist(**example())
    )
    for name in sorted(decode(BASE / "kb/source/dwg-hashes.json")):
        try:
            info = catalog.inventory("sample:" + name)
            results["samples"][name] = info
            print(name, info["native"], info["mapped_class_candidates"], file=sys.stderr, flush=True)
        except Exception as exc:
            results["samples"][name] = dict(
                incomplete=True, reason=type(exc).__name__ + ": " + str(exc)[:180]
            )
            print(name, "incomplete", file=sys.stderr, flush=True)
    results["scope"] = "归档读图与模拟，不是新天正桌面写入；派生版本与同项目分区不是独立跨项目样本。"
    return results


if __name__ == "__main__":
    print(json.dumps(evidence(), ensure_ascii=False, indent=2, allow_nan=False))
