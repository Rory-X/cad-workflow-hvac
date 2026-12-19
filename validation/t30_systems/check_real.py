"""Independent reference computations for the real registered case. No live CAD, synthetic parameters only in a separate QA report."""

# ruff: noqa: E402
from pathlib import Path
import sys
import json

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools", str(HERE)]
from t30_systems import boundary, bind, study, impact, motion, space, equipment
from hvac_stage.store import case
from eng import require, thermo, peak
from data import hydro_ledger, packet, machines


def independent(ctx, t):
    ref = case("H09/核验/房间逐时与分区试算.json")
    old = case("H09/核验/选型条件与水路边表.json")["equipment"]
    peak_room = peak({r["id"]: r["hourly_kw"] for z in ctx["master"]["zones"] for r in z["rooms"]})
    require(
        peak_room["peak_kw"] == ctx["summary"]["peak_room_kw"] == ref["floor"]["floor"]["peak_kw"],
        "逐时峰值与历史不同",
    )
    c = t["climate"]
    differences = {
        k: abs(c[k] - ref["floor"][n])
        for k, n in [
            ("outdoor_to_room_kw", "outdoor_to_room"),
            ("oa_coil_kw", "oa_coil"),
            ("room_credit_kw", "oa_credit"),
            ("combined_at_room_peak_kw", "screen_combined"),
            ("fcu_at_room_peak_kw", "screen_fcu"),
        ]
    }
    require(max(differences.values()) < 1e-5, "热量边界不一致")
    require(
        abs(c["combined_at_room_peak_kw"] - c["fcu_at_room_peak_kw"] - c["oa_coil_kw"]) < 1e-5,
        "重计新风",
    )
    rows = []
    cfg = t["air"]["properties"]
    for h, d in t["air"]["ducts"].items():
        v = thermo(
            flow_m3h=d["flow_m3h"],
            width_mm=d["width_mm"],
            height_mm=d["height_mm"],
            length_m=d["length_m"],
            **{k: cfg[k] for k in ("temperature_c", "rh_pct", "pressure_pa", "roughness_mm")},
        )
        rows.append(
            dict(
                handle=h,
                engine=d["straight_pa"],
                python_hvac=v["friction_pa"],
                absolute_pa=abs(d["straight_pa"] - v["friction_pa"]),
                delta_ms=abs(d["velocity_ms"] - v["velocity_ms"]),
                dewpoint_delta=abs(v["dewpoint_c"] - cfg["air_dewpoint_c"]),
            )
        )
    largest = max(r["absolute_pa"] for r in rows)
    require(largest < 0.002 and max(r["delta_ms"] for r in rows) < 0.00001, "沿程对照超过测试限值")
    for k, v in t["water"]["zones"].items():
        require(
            abs(v["delta_m3h"]) < 1e-6 and abs(v["allowance_m3h"] - old[k]["water_nocredit"]) < 1e-6,
            "支管预留重算不同 " + k,
        )
        for slot in ("2", "3"):
            h = ctx["zones"][k]["water_pair"][slot]
            require(
                abs(
                    t["water"]["pipes"][h]["sizing"]["min_id_by_velocity_mm"] - old[k]["min_id_mm_if_v1"]
                )
                < 0.0001,
                "内径筛查不同",
            )
    return dict(
        air_comparison=rows,
        max_delta_pa=largest,
        max_velocity_delta_ms=max(r["delta_ms"] for r in rows),
        max_dewpoint_delta_c=max(r["dewpoint_delta"] for r in rows),
        historical_climate_deltas_kw=differences,
        room_peak=peak_room,
        water_tee_count=len(t["water"]["tees"]),
        water_tee_max_day_error=max(v["day_max_residual_m3h"] for v in t["water"]["tees"].values()),
        branch_peak_versus_allowance_max_error=max(
            abs(x["delta_m3h"]) for x in t["water"]["zones"].values()
        ),
        scope="直风管算式和 python-hvac 交叉核对，热湿点与 H09 相同来源；不证明实际物性、选机或合规。",
    )


def run():
    ctx = bind.build(bind.H10, bind.H10_SHA)
    result = study.evaluate(ctx)
    check = independent(ctx, result)
    s = space.screen(ctx, limit=48)
    room = next(r for z in ctx["master"]["zones"] for r in z["rooms"] if r["id"] == "5F-04")
    t = next(k for k, v in ctx["outlets"].items() if v["room"] == room["id"])
    q = impact.impact(ctx, dict(basis_id="SIM-FLOW", terminal_flows={t: 1100}))
    r = impact.impact(
        ctx, dict(basis_id="SIM-COOL", room_hourly_kw={room["id"]: [1.1 * x for x in room["hourly_kw"]]})
    )
    mv = motion.relocate(ctx, "W2", 0, -50)
    reject = motion.relocate(ctx, "W2", 0, 500)
    require(
        mv["comparison"]
        and not reject["comparison"]
        and len(q["devices"]["W2"]["changed_ducts"]) == 5
        and len(r["water_segments"]) == 12
        and not q["water_segments"],
        "影响域不符",
    )
    h = hydro_ledger()
    unrelated = bind.build("hydro", h["source_sha256"], h)
    secondary = study.evaluate(unrelated)
    require(
        secondary["summary"]["peak_room_kw"] is None and secondary["climate"] is None, "错误复用示例项目"
    )
    sim = packet(ctx, result)
    calc = study.evaluate(ctx, sim)
    duty = equipment.screen(ctx, calc, "C2", *machines(ctx))
    print("simulated candidate gate", duty["blocking"], duty["eligible"], file=sys.stderr, flush=True)
    require(duty["eligible"] == [("FAKE1", "M")], "合成同工况正例错误")
    return dict(
        bound=bind.describe(ctx),
        room_balance=boundary.balance(ctx),
        source_side=boundary.history(ctx),
        result=result,
        independent=check,
        clearance=s,
        experiments=dict(only_synthetic_inputs=True, air=q, cooling=r, move=mv, rejected=reject),
        qa=dict(
            synthetic_only=True,
            packet=sim,
            pressure_model=study.overview(calc),
            candidates=duty,
            secondary=study.overview(secondary),
        ),
        desktop=False,
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2, allow_nan=False))
