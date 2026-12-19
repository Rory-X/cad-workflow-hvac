import os
# ruff: noqa: E402
"""Fixtures use the actual saved H10/independent Hydro samples. All alterations are only on deep copies."""

from pathlib import Path
import sys
import json
import unittest
import math
from copy import deepcopy

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(E / "tools"), str(E / "validation/t30_systems")]
from t30_routing import geometry as g, solver as s, directions as d, verify as v, clearance as c
from t30_disk import store
from t30_systems import bind
from t30_local.model import fingerprint
from data import hydro_ledger
from pydantic import validate_call
from t30_routing import bridge

H = bind.H10_SHA
QA = dict(basis_id="TEST", min_pipe_mm=100, min_duct_mm=100)
B1 = dict(id="LAB", lo=[6129850, -97300, 2950], hi=[6130050, -97200, 3050])


def setUpModule():
    global base, idx, key, m, models
    idx = store.load(bind.H10, H)
    base = bind.build(bind.H10, H)
    key = fingerprint(idx)
    models = {z: g.model(base, idx, z) for z in base["zones"]}
    m = models["W2"]


def tearDownModule():
    if fingerprint(idx) != key:
        raise AssertionError("只读缓存被修改")


class Normal(unittest.TestCase):
    def test_01_anchors(self):
        a = g.anchors(m)
        self.assertEqual(a["unit"], "3BE2B")
        self.assertEqual([a["water"][s]["anchor"] for s in ("2", "3")], ["3BF1F", "3BF3F"])
        self.assertEqual([r["handle"] for r in a["stretchable"]], ["3BE27", "3BEFA"])
        self.assertEqual(a["water"]["2"]["flow_order"][0], "3BF1F")

    def test_02_axial(self):
        p = s.solve(m, 0, -50)[0]
        self.assertEqual(p["segments"]["3BE27"]["after_mm"], 250)
        self.assertEqual(p["metrics"]["water"]["W2"]["delta_m"], 0.1)
        self.assertEqual({t["delta_m"] for t in p["metrics"]["air"].values()}, {0.05})

    def test_03_post(self):
        a = s.solve(m, 0, 500)[0]
        self.assertEqual(a["strategy"]["air"], "post_reducer")
        self.assertEqual(a["segments"]["3BEFA"]["after_mm"], 2799.8)
        self.assertTrue(a["alternatives_rejected"])
        self.assertFalse(a["can_write"])

    def test_04_transverse(self):
        p = s.solve(m, 300, 0)[0]
        self.assertEqual(p["segments"]["3BEF9"]["delta_mm"], -300)
        self.assertEqual(p["segments"]["3BF07"]["delta_mm"], 300)
        self.assertEqual(p["ledger"]["changes"]["3BEF5"]["kind"], "tee")
        self.assertEqual(len(p["air_paths"]), 3)

    def test_05_combination(self):
        p, w, roles = s.solve(m, 300, 500)
        self.assertEqual((len(w), roles), (320, {}))
        self.assertEqual(p["ledger"]["preserved"], 293)
        self.assertEqual(p["metrics"]["water"]["W2"]["delta_m"], -0.4)
        self.assertEqual(p["segments"]["3BFE4"]["after_mm"], 600)
        self.assertIsNone(p["metrics"]["water"]["W2"]["new_straight_pa"])
        self.assertEqual(p["water"]["2"]["review_inherited"], ["3BFE4"])
        self.assertTrue(p["ledger"]["value_roundtrip"])

    def test_06_dogleg(self):
        p, w, roles = s.solve(models["E1"], 2300, 0)
        self.assertEqual(len(roles), 8)
        self.assertEqual(p["rechecked"]["ducts"], 54)
        self.assertEqual(p["elbows"]["takeoff_mm"], 850.4)
        self.assertAlmostEqual(p["segments"]["@DUCT1"]["after_mm"], 599.2)
        self.assertFalse(set(roles) & set(json.dumps(p).split('"')))
        self.assertIsNone(p["metrics"]["complete_pressure_pa"])
        self.assertEqual(
            sum(
                q["after"]["kind"] == "elbow"
                for q in p["ledger"]["changes"].values()
                if q["op"] == "proposed_new"
            ),
            2,
        )

    def test_07_replan(self):
        p = s.solve(models["E1"], 2300, 0, QA | dict(obstacles=[B1]))[0]
        self.assertEqual(p["strategy"]["bend_fraction"], 0.0)
        self.assertTrue(any("obstacle:LAB" in a["reason"] for a in p["alternatives_rejected"]))

    def test_08_water(self):
        p, w, roles = s.solve(m, -400, 0)
        self.assertEqual(p["strategy"]["water_detours"], ["2"])
        self.assertEqual(len(roles), 4)
        self.assertEqual(p["rechecked"]["pipes"], 56)
        self.assertEqual(p["segments"]["@WATER2_2"]["inlet"], "3BF1F")
        self.assertEqual(p["water"]["2"]["xyz"][-1], m["chains"]["2"]["xyz"][-1])
        self.assertEqual(p["rechecked"]["water_issues"], [])

    def test_09_branches(self):
        for z, x, y in [
            ("W1", 0, 150),
            ("W2", 150, 0),
            ("C1", 0, -500),
            ("C2", 150, 0),
            ("C3", 0, -500),
            ("E1", 150, 0),
            ("E2", 0, 150),
        ]:
            with self.subTest(zone=z):
                p, w, _ = s.solve(models[z], x, y)
                self.assertEqual(p["status"], "geometry_only")
                self.assertEqual(p["rechecked"]["terminals"], 17)
                self.assertTrue(p["metrics"]["other_zones_length_unchanged"])
                self.assertTrue(
                    all(w[t]["geometry"] == idx["rows"][t]["geometry"] for t in base["outlets"])
                )

    def test_10_e2_no_flange_before_short_duct(self):
        self.assertEqual(s.solve(models["E2"], 0, 200)[0]["ledger"]["changes"]["3BE90"]["kind"], "elbow")

    def test_11_immutable(self):
        a = s.solve(m, 300, 500)[0]
        b = s.solve(m, 300.0, 500.0)[0]
        self.assertEqual(a, b)
        self.assertEqual(fingerprint(idx), key)
        self.assertEqual(
            a["plan_sha256"], fingerprint({k: w for k, w in a.items() if k != "plan_sha256"})
        )

    def test_12_hash_limits(self):
        self.assertNotEqual(
            s.solve(m, 0, -50)[0]["plan_sha256"], s.solve(m, 0, -50, QA)[0]["plan_sha256"]
        )

    def test_13_no_hidden_defaults(self):
        led = hydro_ledger()
        model = g.route_model("hydro", led["source_sha256"], "Z", led)
        p = s.solve(model, -50, 0, QA | {"min_pipe_mm": 10})[0]
        self.assertEqual(p["metrics"]["assumptions"], {})
        self.assertIsNone(p["metrics"]["air"]["142"]["new_straight_pa"])
        self.assertEqual(p["direction_evidence"], "service_only_no_flag")
        self.assertEqual(p["metrics"]["water"]["Z"]["delta_m"], 0.1)
        self.assertEqual(s.solve(model, -50, 0)[0]["status"], "blocked")

    def test_14_envelopes(self):
        env = dict(
            air_buildout_mm=10,
            water_outer_mm={r["dn_label"]: 70 for r in base["pipes"].values()},
            gap_mm=5,
        )
        p = s.solve(m, 300, 500, QA | dict(envelopes=env))[0]
        self.assertTrue(p["clearance"]["external_sizes_declared"])
        self.assertEqual(p["clearance"]["closest"][0][0], 29.1185)
        self.assertFalse(p["clearance"]["engineering_clearance"])

    def test_15_incoming_reference(self):
        ref = s.solve(m, 300, 500)[0]["clearance"]["cross_references"]["3BF31>3BF42"]
        self.assertFalse(ref["after"]["connection"])
        self.assertEqual(ref["after"]["signed_z_gap"], -180)

    def test_16_body(self):
        body = dict(id="B", lo=[-800, -200, -50], hi=[800, 200, 50])
        p = s.solve(m, 0, -50, QA | dict(body_offsets=body))[0]
        self.assertTrue(p["clearance"]["body_declared"])


class Refusal(unittest.TestCase):
    def blocked(self, p):
        self.assertEqual(p["status"], "blocked")
        self.assertTrue(p["blocking"])
        self.assertIsNone(p["plan_sha256"])
        self.assertFalse("ledger" in p)

    def test_17_too_far(self):
        self.blocked(s.solve(m, 0, 6000)[0])

    def test_18_terminal_fixed(self):
        self.blocked(s.solve(models["C1"], 150, 0)[0])

    def test_19_locked(self):
        self.blocked(s.solve(m, 300, 500, QA | dict(fixed=["3BEF5"]))[0])

    def test_20_missing_bend_family(self):
        self.blocked(s.solve(models["C1"], 2100, 0, QA | dict(mode="dogleg"))[0])

    def test_57_different_height_must_choose_correct_template(self):
        p = s.solve(m, 2100, 0, QA | dict(mode="dogleg"))[0]
        self.assertEqual(p["elbows"]["template_elbow"], "3BEA5")
        self.assertEqual(p["elbows"]["section_mm"], [800, 250])

    def test_21_short_dogleg(self):
        self.blocked(s.solve(models["E1"], 1500, 0, QA | dict(mode="dogleg"))[0])

    def test_22_reject_water_reverse(self):
        self.blocked(s.solve(m, -400, 0, QA | dict(water_mode="three_legs"))[0])

    def test_23_envelope_obstacle(self):
        obj = dict(id="QA", lo=[6077000, -100100, 2700], hi=[6078000, -99000, 3100])
        self.blocked(s.solve(m, 300, 500, QA | dict(obstacles=[obj]))[0])

    def test_24_extra_fields(self):
        for f in [
            dict(extra=0),
            dict(obstacles=[dict(B1, extra=True)]),
            dict(obstacles=[B1, B1]),
            dict(fixed=["FACE"]),
            dict(fixed=["3BE2B"] * 2),
            dict(mode="other"),
            dict(water_mode="bypass"),
            dict(min_pipe_mm=0),
            dict(body_offsets=dict(B1)),
            dict(envelopes=dict(air_buildout_mm=10, water_outer_mm={"DN20": 30}, gap_mm=0)),
        ]:
            with self.assertRaises(ValueError):
                s.solve(m, 300, 500, QA | f)

    def test_25_invalid_delta(self):
        for q in [True, None, 0, 0.14, 1.0001, float("nan"), float("inf"), -11000, 10000.1, "50"]:
            with self.assertRaises(ValueError):
                s.solve(m, q, 0)

    def test_26_schema(self):
        with self.assertRaises(ValueError):
            validate_call(bridge.t30_route_plan)(bind.H10, H, "W2", True, 10)

    def test_27_unknown_zone(self):
        with self.assertRaises(ValueError):
            g.model(base, idx, "W9")

    def test_28_stale_hash(self):
        with self.assertRaises(ValueError):
            g.route_model(bind.H10, "a" * 64, "W2")

    def test_29_stale_plan(self):
        with self.assertRaises(ValueError):
            s.compare(m, 300, 500, None, "c" * 64, bind.H10, H, None)

    def test_30_duplicate_branch(self):
        m2 = deepcopy(base)
        m2["pipes"]["3BF22"]["zones"].append("W1")
        with self.assertRaises(ValueError):
            g.model(m2, idx, "W2")

    def test_31_invalid_cross_reference(self):
        r = deepcopy(idx["rows"])
        r["3BF42"]["other_references"] = ["3BF1F"]
        with self.assertRaises(ValueError):
            g.projected_crossings(r, {"3BF42"})

    def test_32_wrong_crossing(self):
        r = deepcopy(idx["rows"])
        r["3BF42"]["geometry"]["START"][1] = -95000
        with self.assertRaises(ValueError):
            g.projected_crossings(r, {"3BF42"})

    def test_33_wrong_service(self):
        p, w, _ = s.solve(m, 300, 500)
        w["3BFE4"]["fields"]["SYSTYPE"] = "空冷回水"
        with self.assertRaises(ValueError):
            v.validate(m, w, {}, p["delta_mm"], QA)

    def test_34_gap(self):
        p, w, _ = s.solve(m, 300, 500)
        w["3BEFA"]["geometry"]["END"][1] -= 1
        with self.assertRaises(ValueError):
            v.validate(m, w, {}, p["delta_mm"], QA)

    def test_35_rigid_distortion(self):
        p, w, _ = s.solve(m, 300, 500)
        w["3BEF5"]["geometry"]["PT3"][1] -= 0.01
        with self.assertRaises(ValueError):
            v.validate(m, w, {}, p["delta_mm"], QA)

    def test_58_desync_flex(self):
        p, w, _ = s.solve(m, 300, 500)
        w["3BE29"]["geometry"]["PT0"][0] += 1
        with self.assertRaises(ValueError):
            v.validate(m, w, {}, p["delta_mm"], QA)

    def test_36_rigid_foreign_fcu(self):
        p, w, _ = s.solve(m, 300, 500)
        w["3BE33"]["geometry"]["PT0"][1] += 1
        with self.assertRaises(ValueError):
            v.validate(m, w, {}, p["delta_mm"], QA)

    def test_37_missing_port(self):
        p, w, _ = s.solve(m, 300, 500)
        w["3BFED"]["ports"].pop("1")
        with self.assertRaises(ValueError):
            v.validate(m, w, {}, p["delta_mm"], QA)

    def test_38_short_step(self):
        with self.assertRaises(ValueError):
            g.axis([0, 0, 0], [1, 1, 0])

    def test_39_bbox(self):
        self.assertEqual(c.bounds([[10, 20, 30], [1, 3, 6]], [2, 3, 4]), [(-1, 12), (0, 23), (2, 34)])

    def test_40_nonfinite_constraints(self):
        for n in (math.inf, math.nan, False):
            with self.assertRaises(ValueError):
                s.solve(m, 100, 100, QA | dict(min_duct_mm=n))


class Compare(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p, cls.w, cls.roles = s.solve(m, 300, 500)

    def check(self, w):
        return s.compare_rows(m, self.p, self.w, self.roles, w, {})

    def test_41_original_not_a_match(self):
        r = self.check(idx["rows"])
        self.assertFalse(r["projected_fields_match"])
        self.assertEqual(len(r["unchanged_targets"]), 27)
        self.assertEqual(r["total_mismatches"], 27)

    def test_42_scratch_positive(self):
        t = self.check(self.w)
        self.assertTrue(t["topology_rebuilt"])
        self.assertFalse(t["native_verified"])

    def test_43_unknown_modification(self):
        q = deepcopy(self.w)
        q["3BE33"]["fields"]["S5"] = "TEST"
        r = self.check(q)
        self.assertEqual(r["protected_differences"], ["3BE33"])

    def test_44_omission(self):
        q = deepcopy(self.w)
        del q["3BF22"]
        self.assertEqual(self.check(q)["missing"], ["3BF22"])

    def test_45_dead_ref(self):
        q = deepcopy(self.w)
        q["3BE25"]["ports"]["1"] = "FADE"
        self.assertEqual(self.check(q)["differences"]["3BE25"], ["ports"])

    def test_46_can_rename_virtual_roles(self):
        for t, x in [(m, -400), (models["E1"], 2300)]:
            p, w, roles = s.solve(t, x, 0)
            new = {key: format(0xB000 + i, "X") for i, key in enumerate(roles)}
            assign = {role: new[k] for k, role in roles.items()}
            actual = v.substitute(w, new)
            r = s.compare_rows(t, p, w, roles, actual, assign)
            self.assertTrue(r["projected_fields_match"])
            self.assertTrue(r["topology_rebuilt"])
            self.assertFalse(r["native_verified"])

    def test_47_no_implicit_mapping(self):
        p, w, roles = s.solve(m, -400, 0)
        for q in [{}, {k: "3BE2B" for k in roles.values()}, {k: "FEED" for k in roles.values()}]:
            with self.assertRaises(ValueError):
                s.compare_rows(m, p, w, roles, w, q)

    def test_48_missing_geometry(self):
        q = deepcopy(self.w)
        q["3BE25"]["geometry"].pop("PT2")
        self.assertFalse(self.check(q)["projected_fields_match"])


class Direction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = d.trace(H)
        cls.a = cls.r["details"]["3BFE4"]
        a, b = cls.a["disk_order"]
        cls.test_input = dict(
            evidence_id="SIM", native_start=b, native_end=a, flowdir=d.FWD, arrow_from=b, arrow_to=a
        )

    def test_49_trace(self):
        r = self.r
        self.assertEqual(r["pipes"], 54)
        self.assertEqual(r["vertical_elevation_order_matches"], 14)
        self.assertEqual(r["geometry_and_refs_stable"], 52)
        self.assertEqual(r["sorted_bbox_matches"], 54)
        self.assertEqual(len(r["details"]), 8)
        self.assertEqual(r["verified_arrow_count"], 0)

    def test_50_difference(self):
        self.assertEqual(self.r["changed_not_review"], ["3C008", "3C00B"])
        self.assertEqual(self.r["review_without_change"], ["3C006", "3C009"])
        self.assertEqual(len(self.r["changed_and_review"]), 4)

    def test_51_consistent_report_is_not_verification(self):
        a = d.observe(self.a, self.test_input)
        self.assertEqual(a["conflicts"], [])
        self.assertFalse(a["independently_verified"])
        self.assertFalse(a["native_start_is_first"])

    def test_52_conflicting_arrow(self):
        a, b = self.a["disk_order"]
        v = d.observe(self.a, self.test_input | dict(arrow_from=a, arrow_to=b))
        self.assertEqual(len(v["conflicts"]), 2)

    def test_53_unbound_arrow(self):
        with self.assertRaises(ValueError):
            d.observe(self.a, self.test_input | dict(arrow_from=[0, 0, 0]))

    def test_54_stale_flag(self):
        self.assertTrue(d.observe(self.a, self.test_input | dict(flowdir=d.REV))["conflicts"])

    def test_55_endpoint_alias(self):
        with self.assertRaises(ValueError):
            d.observe(self.a, self.test_input | dict(native_start=self.test_input["native_end"]))

    def test_56_wrong_direction(self):
        with self.assertRaises(ValueError):
            d.observe(self.a, self.test_input | dict(flowdir="auto"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
