"""Offline, read-only H17 regression. All intentional changes are to private in-memory data."""

# ruff: noqa: E402
from copy import deepcopy as cp
from pathlib import Path
import math
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools", str(HERE)]
from t30_systems import bind, study, climate, motion, impact, space, loss, equipment, bridge
from t30_disk import store
from t30_local.model import fingerprint
from t30_systems import boundary
from data import returns, plant_day
from data import water_input, packet, hydro_ledger, machines


def setUpModule():
    global ctx, raw, baseline, scenario, conditions, complete, master, unit
    raw = store.load(bind.H10, bind.H10_SHA)
    master = bind.case("master.json")
    ctx = bind.bind(raw, master, bind.H10, True)
    baseline = study.evaluate(ctx)
    conditions = baseline["assumptions"]
    scenario = packet(ctx, baseline)
    complete = study.evaluate(ctx, scenario)
    unit = ctx["zones"]["W2"]


class TestSystems(unittest.TestCase):
    def test_integrity(self):
        self.assertEqual(ctx["summary"]["room_count"], 16)
        self.assertEqual(len(ctx["outlets"]), 17)
        self.assertEqual(len(ctx["ducts"]), 52)
        self.assertEqual(len(ctx["pipes"]), 54)
        self.assertEqual(set(ctx["units"].values()), set(ctx["zones"]))
        self.assertFalse(ctx["topology"]["issues"])

    def test_bound_direction_semantics(self):
        check = ctx["crosscheck"]
        self.assertEqual(check["matched_if_disk_order"], 48)
        self.assertEqual(
            {r["handle"] for r in check["flowdir_ambiguities"]},
            {"3BFE4", "3BFF1", "3C009", "3BFE0", "3BFEE", "3C006"},
        )
        self.assertEqual(ctx["pipes"]["3BFE4"]["flowdir_recorded"], "起点->终点")
        self.assertEqual(ctx["pipes"]["3BFE4"]["flowdir_if_disk_order"], "终点->起点")

    def test_source_pin(self):
        self.assertRaises(ValueError, bind.build, bind.H10, "0" * 64)
        self.assertRaises(ValueError, bind.build, "hydro", bind.H10_SHA)
        self.assertRaises(ValueError, bind.build, "hydro", bind.H10_SHA, dict(case=bind.H10))

    def test_terminal_and_fcu_identity(self):
        for what in ("origin", "equipment", "flow", "placement"):
            r = cp(master)
            z = r["zones"][0]
            a = z["rooms"][0]
            if what == "origin":
                r["origin_mm"][0] += 1
            if what == "equipment":
                z["equipment_mm"][1] += 5
            if what == "flow":
                a["flow_m3h"] += 50
                a["terminals"][0]["flow_m3h"] += 50
                z["design_m3h"] += 50
            if what == "placement":
                a["terminals"][0]["point_mm"][1] += 2
            self.assertRaises(ValueError, bind.bind, raw, r, "custom")

    def test_broken_fcu(self):
        d = cp(raw)
        d["rows"]["3BE2B"]["ports"]["2"] = "3BFE0"
        self.assertRaises(ValueError, bind.bind, d, master, "custom")

    def test_label_conflict(self):
        d = cp(raw)
        d["rows"]["3BF29"]["fields"]["DN_LABEL"] = "DN80"
        self.assertRaises(ValueError, bind.bind, d, master, bind.H10, True)

    def test_other_layout(self):
        ledger = hydro_ledger()
        s = bind.build("hydro", ledger["source_sha256"], ledger)
        t = study.evaluate(s)
        self.assertEqual(len(s["ducts"]), 9)
        self.assertIsNone(t["air"]["properties"])
        self.assertIsNone(t["water"]["conversion"])
        self.assertIsNone(t["climate"])
        self.assertIsNone(t["summary"]["peak_room_kw"])
        self.assertIsNone(t["water"]["totals"]["2"]["room_peak_water_m3h"])
        self.assertEqual(t["water"]["totals"]["2"]["allowance_m3h"], 1.2)
        self.assertIsNone(t["completeness"]["directions_requiring_review"])

    def test_no_fictitious_zero(self):
        s = cp(ctx)
        s.pop("crosscheck")
        s["zones"]["C1"]["profile"] = None
        s["zones"]["C1"]["allowance_m3h"] = None
        w = study.water_side(s, dict(coolant=conditions["coolant"], water_extra={}))
        self.assertIsNone(w["totals"]["2"]["allowance_m3h"])
        self.assertIsNone(w["pipes"]["3BF29"]["room_peak_water_m3h"])
        self.assertIsNotNone(w["pipes"]["3BF21"]["room_peak_water_m3h"])
        self.assertIsNone(w["pressure"]["largest_known_partial_pa"])

    def test_peaks(self):
        self.assertEqual(baseline["summary"]["peak_room_kw"], 61.323)
        self.assertAlmostEqual(sum(max(z["profile"]) for z in ctx["zones"].values()), 62.691)
        self.assertEqual(bind.peak(ctx["zones"]["W1"]["profile"])["hours"], [15])
        self.assertEqual(bind.peak(ctx["zones"]["E2"]["profile"])["hours"], [9])
        self.assertEqual(baseline["summary"]["peak_hours"], [14])
        self.assertEqual(bind.peak([1] * 24)["hours"], list(range(24)))

    def test_sensible_screens(self):
        t = baseline["climate"]
        self.assertAlmostEqual(t["oa_coil_kw"], 39.089257, 5)
        self.assertAlmostEqual(t["room_credit_kw"], 11.98713, 5)
        self.assertAlmostEqual(t["combined_at_room_peak_kw"], 88.42512787, 5)
        self.assertAlmostEqual(t["fcu_at_room_peak_kw"] + t["oa_coil_kw"], t["combined_at_room_peak_kw"])
        self.assertAlmostEqual(t["room_dewpoint_c"], 18.91408, 4)
        self.assertTrue(t["zones"]["W2"]["common_control_review"])

    def test_rh_and_wb(self):
        for bad in [
            dict(outdoor_wb_c=40),
            dict(room_rh_pct=130),
            dict(treated_c=28),
            dict(fcu_supply_c=28),
            dict(pressure_pa=90),
            dict(fcu_supply_c=True),
            dict(return_face_ms=0),
            dict(extra=5),
        ]:
            self.assertRaises(ValueError, climate.conditions, conditions["climate"] | bad)

    def test_missing_sensible(self):
        c = cp(conditions["climate"])
        del c["sensible_kw"]["5F-04"]
        self.assertRaises(ValueError, climate.scenario, ctx, c)

    def test_temp_shortage(self):
        r = climate.scenario(ctx, conditions["climate"] | {"fcu_supply_c": 22})
        self.assertIn("5F-04", r["zones"]["W2"]["sensible_short"])

    def test_dual_outlet(self):
        x = study.zone_result(ctx, baseline, "C2")
        self.assertEqual(len(x["air_routes"]), 2)
        self.assertEqual(sorted(v["flow_m3h"] for v in x["air_routes"].values()), [675, 675])
        self.assertEqual(len(x["rooms"]), 1)

    def test_friction_models(self):
        self.assertEqual(loss.friction(1000, 0.0001, True)[0], 0.064)
        self.assertEqual(loss.friction(3150, 0, True)[0], None)
        self.assertIsNone(loss.friction(1500, 0, False)[0])
        self.assertAlmostEqual(loss.friction(1e5, 0, True)[0], 0.01798977, 7)
        self.assertRaises(ValueError, loss.friction, 10000, 0.06, True)

    def test_analytical_laminar(self):
        q = 0.006
        diam = 0.02
        L = 2.0
        mu = 0.001
        calc = loss.straight(q, L, [diam * 1000], (1000.0, mu), 0)
        self.assertAlmostEqual(calc["straight_pa"], 128 * mu * L * q / 3600 / (math.pi * diam**4), 6)

    def test_air_pressure(self):
        a = baseline["air"]
        self.assertEqual(a["above_velocity"], ["3BE07", "3BE27", "3BE2F"])
        self.assertEqual(a["ducts"]["3BE27"]["min_width_by_velocity_mm"], 1366)
        self.assertAlmostEqual(a["pressure"]["E1"]["straight_only_max_pa"], 12.014978, 5)
        self.assertIsNone(a["pressure"]["E1"]["margin_pa"])
        self.assertFalse(a["pressure"]["E1"]["critical"])
        self.assertAlmostEqual(a["length_m"], 142.229507, 5)

    def test_shared_lengths(self):
        w = baseline["water"]
        self.assertEqual(w["totals"]["2"]["unique_segments"], 27)
        self.assertAlmostEqual(
            w["totals"]["2"]["unique_length_m"] + w["totals"]["3"]["unique_length_m"], 207.054949
        )
        self.assertTrue(sum(r["length_m"] for r in w["circuits"].values()) > 207.054949)
        self.assertEqual(w["pipes"]["3BF21"]["zones"], ["W1", "W2"])

    def test_hydro_reservation(self):
        w = baseline["water"]
        u = w["totals"]["2"]
        self.assertAlmostEqual(u["allowance_m3h"], 10.78297181)
        self.assertAlmostEqual(u["room_peak_water_m3h"], 10.5476732)
        self.assertAlmostEqual(u["velocity_min_inner_mm"], 61.7551)
        self.assertEqual(w["totals"]["3"]["room_peak_water_m3h"], u["room_peak_water_m3h"])
        self.assertTrue(all(p["straight_pa"] is None for p in w["pipes"].values()))
        self.assertIsNone(w["pressure"]["margin_pa"])
        self.assertEqual(len(w["tees"]), 12)

    def test_junction_invalid(self):
        pipes = cp(baseline["water"]["pipes"])
        pipes["3BF25"]["hourly_m3h"][9] += 1
        self.assertRaises(ValueError, study.junctions, pipes, ctx)
        pipes = cp(baseline["water"]["pipes"])
        pipes["3BF25"]["zones"].append("C2")
        self.assertRaises(ValueError, study.junctions, pipes, ctx)

    def test_change_deltaT(self):
        a = study.evaluate(ctx, {"coolant": conditions["coolant"] | dict(delta_k=4.0)})
        self.assertEqual(len(a["water"]["allowance_exceeded"]), 7)
        self.assertAlmostEqual(a["water"]["totals"]["2"]["room_peak_water_m3h"], 10.547673196 * 1.25, 6)
        self.assertEqual(
            a["water"]["totals"]["2"]["allowance_m3h"], baseline["water"]["totals"]["2"]["allowance_m3h"]
        )

    def test_incomplete_bore(self):
        opts = water_input()
        del opts["inner_mm"]["DN65"]
        res = study.evaluate(ctx, {"water": opts})
        self.assertEqual(set(res["water"]["unresolved_straights"]), {"3BF29", "3BF49"})
        self.assertTrue(all(p["straight_pa"] is None for p in res["water"]["circuits"].values()))

    def test_actual_bore(self):
        root = complete["water"]["pipes"]["3BF29"]
        self.assertEqual(root["sizing"]["inner_mm"], 66)
        self.assertAlmostEqual(
            root["sizing"]["velocity_ms"], root["allowance_m3h"] / 3600 * 4 / (math.pi * 0.066**2), 6
        )
        self.assertIsNotNone(root["sizing"]["candidate"])
        self.assertEqual(complete["completeness"]["unconfirmed_bore_count"], 0)

    def test_pressure_gate(self):
        a = complete["air"]
        w = complete["water"]
        self.assertEqual(complete["completeness"]["air_paths_with_loss"], 17)
        self.assertEqual(complete["completeness"]["water_circuits_with_loss"], 7)
        self.assertAlmostEqual(
            w["pressure"]["full_max_pa"], max(x["full_pa"] for x in w["circuits"].values())
        )
        self.assertGreater(a["pressure"]["W2"]["margin_pa"], 0)
        self.assertAlmostEqual(
            max(y["balance_target_pa"] for y in w["circuits"].values()),
            w["pressure"]["full_max_pa"] - min(y["full_pa"] for y in w["circuits"].values()),
            4,
        )

    def test_missing_one_branch(self):
        cfg = cp(scenario)
        cfg["water_extra"].pop("C2")
        cfg["air_extra"].pop("3BE81")
        x = study.evaluate(ctx, cfg)
        self.assertIsNone(x["water"]["pressure"]["margin_pa"])
        self.assertIsNone(x["air"]["pressure"]["W2"]["margin_pa"])
        self.assertIsNotNone(x["air"]["pressure"]["C2"]["margin_pa"])
        self.assertIsNone(x["air"]["pressure"]["W2"]["already_insufficient"])

    def test_pressure_negative(self):
        cfg = cp(scenario)
        cfg["fan"]["W2"]["available_pa"] = 5
        cfg["water_budget"]["available_pa"] = 100
        cfg["air_extra"]["3BE81"]["outlet_pa"] = 180
        v = study.evaluate(ctx, cfg)
        self.assertLess(v["water"]["pressure"]["margin_pa"], 0)
        w = v["air"]["pressure"]["W2"]
        self.assertEqual(w["critical"], ["3BE81"])
        self.assertLess(w["margin_pa"], 0)
        self.assertTrue(w["already_insufficient"])
        self.assertNotEqual(w["critical"], w["straight_max_at"])

    def test_wrong_flow_or_loss_scope(self):
        for k in ["flow", "part", "extra", "source", "valve", "budget"]:
            c = cp(scenario)
            t = c["air_extra"]["3BE81"]
            if k == "flow":
                t["operating_m3h"] += 100
            if k == "part":
                t["parts_pa"].pop(next(iter(t["parts_pa"])))
            if k == "extra":
                t["parts_pa"]["FFFF"] = 2
            if k == "source":
                del c["loss_case_id"]
            if k == "valve":
                c["water_extra"]["W1"]["valves_pa"] = -2
            if k == "budget":
                c["water_budget"]["operating_m3h"] += 1
            self.assertRaises(ValueError, study.evaluate, ctx, c)

    def test_forbidden_options(self):
        for cfg in [
            dict(command="x"),
            dict(air=None),
            dict(water_velocity_screen_ms=0),
            dict(water_velocity_screen_ms=3, water=water_input()),
            dict(water=water_input() | dict(inner_mm={"DN20": True})),
            dict(water=water_input() | dict(inner_mm={"DN20": 20, "DN27": 20})),
            dict(water=water_input() | dict(inner_mm={"DN87": 70})),
            dict(air=conditions["air"] | dict(temperature_c=float("nan"))),
        ]:
            self.assertRaises(ValueError, study.evaluate, ctx, cfg)

    def test_equipment(self):
        req, candidates = machines(ctx)
        v = equipment.screen(ctx, complete, "C2", req, candidates)
        self.assertEqual(v["eligible"], [("FAKE1", "M")])
        self.assertEqual(
            [c["state"] for c in v["comparison"]],
            ["candidate", "different_operating_point", "insufficient", "different_condition"],
        )
        self.assertFalse(equipment.screen(ctx, baseline, "C2", req, candidates)["eligible"])
        self.assertAlmostEqual(
            v["max_coil_water_pa"], 150000 - (complete["water"]["circuits"]["C2"]["full_pa"] - 12500), 4
        )

    def test_geometry(self):
        s = space.screen(ctx)
        self.assertEqual(s["pairs"], 2808)
        self.assertEqual(s["plan_overlaps"], 6)
        self.assertEqual(s["unknown_envelope_pairs"], 2808)
        self.assertIsNone(s["below_given_gap_pairs"])
        self.assertEqual(s["items"][0]["axis_vs_duct_mm"], 195)

    def test_partial_clearance(self):
        s = space.screen(
            ctx,
            dict(basis_id="TEST", air_buildout_mm=50, water_envelope_mm={"DN40": 120}, min_gap_mm=100),
        )
        self.assertGreater(s["unknown_envelope_pairs"], 0)
        self.assertGreater(s["below_given_gap_pairs"], 0)
        self.assertEqual(s["items"][0]["envelope_gap_mm"], 85)
        self.assertRaises(ValueError, space.box, dict(start=[1, 2, 3], end=[10, 2, 8], handle="AA"))

    def test_flow_impact(self):
        r = impact.impact(ctx, dict(basis_id="TEST", terminal_flows={"3BE81": 1100}))
        self.assertEqual(len(r["devices"]["W2"]["changed_ducts"]), 5)
        self.assertEqual(len(r["air_routes"]["W2"]), 3)
        self.assertFalse(r["water_segments"])
        self.assertTrue(r["blocking"])
        self.assertFalse(r["can_write"])
        self.assertAlmostEqual(r["projected_summary"]["supply_m3h"], 15350)

    def test_water_impact(self):
        r = impact.impact(
            ctx,
            dict(
                basis_id="TEST",
                room_hourly_kw={"5F-04": [x * 1.1 for x in master["zones"][1]["rooms"][0]["hourly_kw"]]},
            ),
        )
        self.assertFalse(r["air_routes"])
        self.assertEqual(len(r["water_segments"]), 12)
        self.assertAlmostEqual(r["cooling"][0]["after"]["kw"], 12.6409)
        self.assertEqual(r["projected_summary"]["supply_m3h"], 15200)

    def test_invalid_impact(self):
        for delta in [
            dict(terminal_flows={"3BE2B": 1200}),
            dict(terminal_flows={"3be7f": 1200, "3BE7F": 1350}),
            dict(room_hourly_kw={"5F-04": [1] * 23}),
            dict(room_hourly_kw={"5F-05": [1] * 24}),
            dict(shrink=True),
            dict(room_hourly_kw={"5F-04": [-1] * 24}),
            dict(terminal_flows={"3BE81": 950}),
        ]:
            self.assertRaises(ValueError, impact.impact, ctx, dict(basis_id="TEST", **delta))

    def test_projected_move(self):
        r = motion.relocate(ctx, "W2", 0, -50)
        o = r["comparison"]
        self.assertTrue(o["other_route_lengths_unchanged"])
        self.assertAlmostEqual(o["new_water_m"] - o["old_water_m"], 0.1)
        self.assertAlmostEqual(
            o["air"]["3BE81"]["new_length_m"] - o["air"]["3BE81"]["old_length_m"], 0.05
        )
        self.assertIsNone(motion.relocate(ctx, "W2", 0, 500)["comparison"])

    def test_source_immutable(self):
        self.assertEqual(fingerprint(ctx["master"]), fingerprint(master))
        self.assertEqual(len(bridge.READ), 10)
        self.assertFalse(baseline["engineering_clearance"])
        self.assertFalse(baseline["can_write"])
        self.assertTrue(all(not f.__name__.endswith("apply") for f in bridge.READ))


class TestBoundaries(unittest.TestCase):
    def test_default_no_return_claim(self):
        result = boundary.balance(ctx)
        self.assertIsNone(result["floor_residual_m3h"])
        self.assertEqual(result["comparison"]["unassigned_if_only_wc_m3h"], 890)
        self.assertEqual(result["status"], "missing_paths")

    def test_ventilation_closed(self):
        r = boundary.balance(ctx, returns(ctx))
        self.assertEqual(r["floor_residual_m3h"], 0)
        self.assertEqual(r["status"], "arithmetic_only")
        self.assertEqual(len(r["rooms"]), 18)
        self.assertTrue(all(x["residual_m3h"] == 0 for x in r["rooms"].values()))
        self.assertEqual(len(r["openings"]), 33)
        self.assertFalse(r["engineering_clearance"])

    def test_unassigned_relief(self):
        p = returns(ctx)
        p["spaces"]["HALL"]["relief_m3h"] = 0
        r = boundary.balance(ctx, p)
        self.assertEqual(r["floor_residual_m3h"], 890)
        self.assertEqual(r["status"], "needs_review")

    def test_local_imbalance_even_if_global_zero(self):
        p = returns(ctx)
        p["transfers"][0]["flow_m3h"] += 40
        r = boundary.balance(ctx, p)
        self.assertEqual(r["floor_residual_m3h"], 0)
        self.assertEqual(r["status"], "needs_review")
        self.assertEqual(len(r["issues"]), 2)

    def test_transfer_errors(self):
        for k in ("repeat", "opposite", "room", "destination", "pressure_area", "wrong_zone", "source"):
            p = returns(ctx)
            leg = p["transfers"][0]
            first = leg["from"]
            if k == "repeat":
                p["transfers"].append(leg)
            elif k == "opposite":
                p["transfers"].append({**leg, "from": leg["to"], "to": leg["from"]})
            elif k == "room":
                del p["spaces"][first]
            elif k == "destination":
                leg["to"] = "outside"
            elif k == "pressure_area":
                del leg["max_ms"]
            elif k == "wrong_zone":
                p["spaces"][first]["return_zone"] = "C3"
            elif k == "source":
                del p["basis_id"]
            self.assertRaises(ValueError, boundary.balance, ctx, p)

    def test_opening_too_small(self):
        p = returns(ctx)
        p["transfers"][2]["net_area_m2"] = 0.0001
        v = boundary.balance(ctx, p)
        self.assertEqual(v["status"], "needs_review")
        self.assertEqual(sum(x["screen"] is False for x in v["openings"]), 1)

    def test_no_shared_area(self):
        p = returns(ctx)
        p["transfers"][0]["route_id"] = p["transfers"][1]["route_id"]
        self.assertRaises(ValueError, boundary.balance, ctx, p)

    def test_different_model_digest(self):
        h = hydro_ledger()
        digest = h["source_sha256"]
        h["source_sha256"] = "a" * 64
        self.assertRaises(ValueError, bind.build, "hydro", digest, h)
        self.assertRaises(ValueError, bind.build, "hydro", digest, dict(ledger=h, model_sha256="b" * 64))
        self.assertEqual(
            bind.build("hydro", digest, dict(ledger=h, model_sha256=digest))["summary"]["supply_m3h"],
            1800,
        )
        self.assertRaises(
            ValueError, bind.build, bind.H10, bind.H10_SHA, master | dict(source_sha256="b" * 64)
        )

    def test_plant_day(self):
        v = boundary.plant(plant_day())
        self.assertEqual(v["central_end_kw"]["values"][:2], [15, 18])
        self.assertEqual(v["separate_split_kw"]["maximum"], 55)
        self.assertEqual(v["chiller_kw"]["maximum"], 20)
        self.assertEqual(v["heat_rejection_kw"]["maximum"], 26)
        self.assertEqual(v["heat_rejection_kw"]["hours"], [0])
        self.assertEqual(v["chiller_kw"]["hours"], [1])
        self.assertAlmostEqual(v["chilled_flow_m3h"]["maximum"], 20 * 3.6 / (4.18 * 5), 5)
        self.assertAlmostEqual(v["condenser_flow_m3h"]["maximum"], 26 * 3.6 / (4.18 * 4), 5)

    def test_unknown_cold_addition(self):
        v = plant_day()
        del v["additional_cooling_kw"]
        r = boundary.plant(v)
        self.assertIsNone(r["chiller_kw"])
        self.assertIsNone(r["heat_rejection_kw"])
        self.assertIsNone(r["chilled_flow_m3h"])
        self.assertIsNone(r["condenser_flow_m3h"])

    def test_missing_heat_rejection(self):
        v = plant_day()
        del v["rejection_add_kw"]
        r = boundary.plant(v)
        self.assertIsNotNone(r["chiller_kw"])
        self.assertIsNone(r["heat_rejection_kw"])

    def test_no_double_count(self):
        for key in (
            "overcredit",
            "room",
            "day",
            "duplicate",
            "hour",
            "conflict",
            "partial",
            "unknown_id",
            "numerical",
            "nofresh",
            "missing_dT",
        ):
            s = plant_day()
            a, b = s["groups"]
            if key == "overcredit":
                a["room_credit_kw"][2] = 4
            if key == "room":
                b["rooms"] = a["rooms"]
            if key == "day":
                b["day_id"] = "OTHER"
            if key == "duplicate":
                b["id"] = a["id"]
            if key == "hour":
                a["room_kw"].pop()
            if key == "conflict":
                a["net_oa_kw"] = a["room_kw"]
            if key == "partial":
                s["groups"].pop()
            if key == "unknown_id":
                a["id"] = "ghost"
            if key == "numerical":
                s["rejection_add_kw"][1] = True
            if key == "nofresh":
                del b["net_oa_kw"]
            if key == "missing_dT":
                del s["condenser_water"]["delta_k"]
            self.assertRaises(ValueError, boundary.plant, s)

    def test_history_boundary(self):
        b = boundary.history(ctx)
        self.assertEqual(b["central_end_kw"]["maximum"], 87.402)
        self.assertEqual(b["central_end_kw"]["hours"], [14])
        self.assertIsNone(b["chiller_kw"])
        self.assertIsNone(b["separate_split_kw"])
        self.assertNotEqual(
            b["central_end_kw"]["maximum"], baseline["climate"]["combined_at_room_peak_kw"]
        )

    def test_bound_all_zones(self):
        p = plant_day()
        a = p["groups"][0]
        a["bound_zone"] = "C2"
        del a["rooms"]
        del a["room_kw"]
        a["room_credit_kw"] = [0] * 24
        self.assertRaises(ValueError, boundary.plant, p, ctx)
        self.assertRaises(ValueError, boundary.plant, p)

    def test_loss_shared_part(self):
        v = cp(scenario)
        t = ctx["zones"]["W2"]["terminals"][0]
        part = ctx["outlets"][t]["parts"][0]
        v["air_extra"][t]["parts_pa"][part] = 999
        self.assertRaises(ValueError, study.evaluate, ctx, v)
        v = cp(scenario)
        fitting = complete["water"]["circuits"]["W1"]["fittings"][0]
        v["water_extra"]["W1"]["fittings_pa"][fitting] = 1000
        self.assertRaises(ValueError, study.evaluate, ctx, v)

    def test_evidence_point_id(self):
        v = cp(scenario)
        v["fan"]["C1"]["basis_id"] = "SIM-B"
        self.assertRaises(ValueError, study.evaluate, ctx, v)

    def test_heat_capacity_limit(self):
        limits, candidates = machines(ctx)
        limits["total_kw"] = 8
        d = equipment.screen(ctx, complete, "C2", limits, candidates)
        self.assertTrue(d["blocking"])
        self.assertFalse(d["eligible"])
        self.assertAlmostEqual(d["branch_capacity_at_given_delta_kw"], 7.296)
        limits, candidates = machines(ctx)
        candidates[0]["total_kw"] = 9
        d = equipment.screen(ctx, complete, "C2", limits, candidates)
        self.assertFalse(d["eligible"])
        self.assertEqual(d["comparison"][0]["state"], "different_water_temperature_rise")

    def test_credit_boundary(self):
        limits, candidates = machines(ctx)
        limits.update(total_kw=4, sensible_kw=3, cooling_boundary="after_independent_air")
        d = equipment.screen(ctx, complete, "C2", limits, candidates)
        self.assertTrue(d["blocking"])
        self.assertFalse(d["eligible"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
