import os
# ruff: noqa: E402
"""Detached numeric tests. H10 and H07 are immutable fixtures. No commercial equipment data."""

from pathlib import Path
from copy import deepcopy
from itertools import product
import random
import sys
import unittest

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [
    str(HERE),
    str(HERE.parent if HERE.name == "tests" else E / "tools"),
    str(E / "tools"),
    str(E / "validation/t30_systems"),
]
from t30_multizone import control as c, project as g, pressure as loss, analysis as api, bridge, reader
from t30_local.model import fingerprint
from t30_systems import bind, impact
from data import machines, returns, packet, hydro_ledger


def synthetic_loads(ctx):
    """Test-only deterministic bounded input. Never written to the design ledger."""
    rows = {}
    for z in ctx["master"]["zones"]:
        for r in z["rooms"]:
            rows[r["id"]] = [round(max(0, q * 0.51), 6) for q in r["hourly_kw"]]
    return dict(hourly=dict(basis_id="SIM", day_id="SIM-24", net_sensible_kw=rows))


def synthetic(plan):
    spec = plan["pressure_inventory"]
    return dict(
        plan_sha256=plan["plan_sha256"],
        basis_id="SIM",
        pressure_basis="external_total_loss_equivalent",
        operating_m3h=plan["throat"]["flow_m3h"],
        parts={k: dict(source_id="SIM-ONLY", pa=1.25) for k in spec["events"]},
        ends={
            t: dict(
                source_id="SIM-ONLY",
                operating_m3h=r["flow_m3h"],
                outlet_pa=12,
                return_path_pa=9,
                misc_external_pa=3,
            )
            for t, r in spec["paths"].items()
        },
    )


def fan(q, pa):
    return dict(model="FAKE", speed="M", source_id="SIM-ONLY", operating_m3h=q, equivalent_pa=pa)


def bands(profile):
    return {k: list(v) + [[0, 0]] * (24 - len(v)) for k, v in profile.items()}


class Control(unittest.TestCase):
    def test_common_interval(self):
        b = bands({"A": [[1, 2]], "B": [[2, 4]]})
        v = c.assess(b, {"A": 2, "B": 4}, 1)
        self.assertEqual(v["lower_bound_extra_kw"], 0)
        self.assertFalse(v["comfort_verified"])

    def test_separate_capacity_from_proportion(self):
        b = bands({"A": [[1, 1]], "B": [[2, 2]]})
        v = c.assess(b, {"A": 10, "B": 20}, 0.09)
        self.assertEqual(v["share_conflict_hours"], [])
        self.assertEqual(v["capacity_conflict_hours"], [0])
        self.assertAlmostEqual(v["lower_bound_extra_kw"], 0.2)

    def test_best_gap(self):
        b = bands({"A": [[1, 1]], "B": [[4, 4]]})
        v = c.assess(b, {"A": 1, "B": 2}, None)
        self.assertAlmostEqual(v["hours"][0]["fixed_share_gap_kw"], 2 / 3)
        self.assertIsNone(v["lower_bound_extra_kw"])

    def test_global_cycle(self):
        b = bands({"A": [[2, 2], [1, 1]], "B": [[1, 1], [2, 2]]})
        v = c.ratio_matrix(b)
        self.assertEqual(v["cycle"]["product"], 4)
        self.assertEqual({x["hour"] for x in v["cycle"]["edges"]}, {0, 1})

    def test_three_cycle(self):
        b = bands(
            {
                "A": [[2, 3], [0, 8], [0, 1]],
                "B": [[0, 1], [2, 3], [0, 8]],
                "C": [[0, 8], [0, 1], [2, 3]],
            }
        )
        v = c.ratio_matrix(b)
        self.assertEqual(len(v["cycle"]["edges"]), 3)
        self.assertEqual(v["cycle"]["product"], 8)

    def test_hard_zero(self):
        b = bands({"A": [[0, 0]], "B": [[0.5, 1]]})
        t = c.ratio_matrix(b)
        self.assertTrue(t["any_fixed_split_excluded"])
        self.assertEqual(len(t["zero_witnesses"]), 1)

    def test_no_zero_load_default(self):
        self.assertRaises(ValueError, c.ratio_matrix, {"A": [[0, 0]] * 23})

    def test_off_grid(self):
        v = c.grids({"a": 345}, dict(any_fixed_split_excluded=False, ratios=[]), {"a": 353}, 50)
        self.assertEqual(v["minimum"]["a"], 350)
        self.assertEqual(v["same_total_state"], "off_grid_total")

    def test_limit_not_no_solution(self):
        ids = list("ABCDEF")
        r = c.grids(
            dict.fromkeys(ids, 5),
            dict(any_fixed_split_excluded=False, ratios=[]),
            dict.fromkeys(ids, 600),
            1,
        )
        self.assertEqual(r["same_total_state"], "enumeration_limit")

    def test_integer_search_against_oracle(self):
        rng = random.Random(90412)
        names = ["A", "B", "C"]
        count = 0
        for _ in range(80):
            b = bands({i: [[rng.randint(0, 4), rng.randint(4, 8)] for _ in range(2)] for i in names})
            old = {k: rng.randint(1, 6) * 10 for k in names}
            mins = {k: rng.randint(1, 4) * 10 for k in names}
            current = c.grids(mins, c.ratio_matrix(b), old, 10)
            options = []
            for a in product(range(1, 19), repeat=3):
                if sum(a) * 10 != sum(old.values()):
                    continue
                q = dict(zip(names, [j * 10 for j in a], strict=True))
                if any(q[i] < mins[i] for i in names):
                    continue
                if not all(
                    max(b[i][t][0] / q[i] for i in names)
                    <= min(b[i][t][1] / q[i] for i in names) + 1e-10
                    for t in range(2)
                ):
                    continue
                dif = [abs(q[i] - old[i]) for i in names]
                options.append((sum(dif), max(dif), a, q))
            if options:
                count += 1
                self.assertEqual(min(options)[3], current["same_total"])
            else:
                self.assertIsNone(current["same_total"])
        self.assertGreater(count, 15)

    def test_partition_exhaustive(self):
        ids = "ABC"
        ok = {
            ("A",): True,
            ("B",): True,
            ("C",): True,
            ("A", "B"): True,
            ("B", "C"): True,
            ("A", "C"): False,
            ("A", "B", "C"): False,
        }
        r = c.partition(ids, ok)
        self.assertEqual(r["minimum_groups"], 2)
        self.assertEqual(len(r["options"]), 2)

    def test_fixed_transition(self):
        w, b, n = g.catalog_minimum(
            {"a": [100, 200], "b": [100]},
            dict(a=160, b=150),
            [("a", "b", False, "tee", "T")],
            dict(b=100),
        )
        self.assertIsNone(w)
        self.assertEqual([v["reason"] for v in b], ["locked_below_minimum", "coupling_no_solution"])

    def test_strict_step(self):
        w, b, n = g.catalog_minimum(
            {"a": [100, 200], "b": [100, 200]}, dict(a=100, b=100), [("b", "a", True, "step", "T")], {}
        )
        self.assertEqual(w, dict(a=200, b=100))
        self.assertEqual(len(n), 1)

    def test_no_widening_on_branches(self):
        e = [
            ("a", "b", False, "run", "T"),
            ("b", "a", False, "run", "T"),
            ("s", "a", False, "branch", "T"),
            ("a", "s", False, "side_inlet", "T"),
        ]
        v, b, _ = g.catalog_minimum(
            dict.fromkeys("abs", [400, 500, 800]), dict(a=400, b=500, s=630), e, {}
        )
        self.assertEqual(set(v.values()), {800})
        self.assertFalse(b)

    def test_fixed_point_independent_of_visit_order(self):
        constraints = [
            ("a", "b", True, "step", "1"),
            ("b", "c", False, "run", "2"),
            ("c", "d", True, "step", "3"),
        ]
        x = dict.fromkeys("abcd", [200, 300, 400])
        a = dict.fromkeys("abcd", 150)
        self.assertEqual(
            g.catalog_minimum(x, a, constraints, {})[0],
            g.catalog_minimum(x, a, constraints[::-1], {})[0],
        )
        self.assertEqual(g.catalog_minimum(x, a, constraints, {})[0]["d"], 400)


class H10(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reader.require_parent()
        cls.u, cls.m, cls.s, cls.cfg = api.load(bind.H10, bind.H10_SHA, None, None)
        cls.before = fingerprint([cls.u, cls.m, cls.s])
        cls.path = returns(cls.u) | dict(basis_id="SIM")

    @classmethod
    def tearDownClass(cls):
        if cls.before != fingerprint([cls.u, cls.m, cls.s]):
            raise ValueError("base mutation")
        bridge.guard(bind.H10, bind.H10_SHA)

    def control(self, zone, options=None):
        return api.zone_control(self.u, self.s, c.check_input(self.u, options), zone, 50)

    def plan(self, k, policy="existing", manual=None, cfg=None, shrink=True):
        return api.preview(
            self.u, self.m, self.s, c.check_input(self.u, cfg), k, 50, policy, manual, shrink
        )

    def test_witness(self):
        z = self.control("W1")
        self.assertEqual(z["current"]["share_conflict_hours"], [10, 11, 12])
        self.assertEqual(z["grid"]["same_total_state"], "fixed_ratio_impossible")
        self.assertAlmostEqual(z["split_test"]["cycle"]["product"], 1.021704898, 7)
        self.assertRaises(ValueError, self.plan, "W1", "minimum")

    def test_tolerance_not_temperature(self):
        t = self.control("W1", {"tolerance_kw": 0.05})
        self.assertFalse(t["split_test"]["any_fixed_split_excluded"])
        self.assertEqual(t["current"]["share_conflict_hours"], [10, 11, 12])
        self.assertIsNone(t["grid"]["same_total"])

    def test_fixed_throat(self):
        for z, width in [("W1", 1505), ("W2", 1366), ("E1", 1320)]:
            _, p = self.plan(z)
            self.assertEqual(p["throat"]["capacity_m3h"], 2808)
            self.assertEqual(p["throat"]["min_width_at_height_mm"], width)
            self.assertIn("section_or_throat", p["screen_blocking"])
            self.assertFalse(p["throat"]["resize_allowed"])
            self.assertFalse(p["changes"])

    def test_side_inlet(self):
        for z in ("W2", "E1", "C2"):
            a, p = self.plan(z)
            self.assertTrue(p["validated_geometry"])
            self.assertEqual(p["changes"], [])
            self.assertEqual(p["after"]["tees"][0]["inlet_slot"], "3")
            self.assertFalse(p["water_change"])

    def test_static_tee_topology(self):
        _, r = self.plan("W2")
        self.assertEqual(r["layout"]["solution"]["3BF07"], 800)
        self.assertEqual(r["layout"]["solution"]["3BEF9"], 800)
        self.assertEqual(r["layout"]["solution"]["3BF03"], 500)
        self.assertEqual(r["layout"]["solution"]["3BEFB"], 400)

    def test_reallocation(self):
        for z in ("C1", "C3"):
            a, v = self.plan(z, "same_total")
            self.assertEqual(sorted(v["room_flows"].values()), [400, 800])
            self.assertEqual(len(v["changes"]), 4)
            self.assertTrue(all(x["field"] == "fields.R27" for x in v["changes"]))
            self.assertFalse(v["screen_blocking"])
            self.assertEqual(a["pipes"], self.u["pipes"])
            self.assertAlmostEqual(v["trial_air"]["pressure"]["straight_only_max_pa"], 3.427557)

    def test_projection_matches_system(self):
        alt, v = self.plan("C1", "same_total")
        trial, notes = impact.projected(
            self.u, dict(basis_id="QA", terminal_flows=v["terminal_flows"], shrink=False)
        )
        self.assertEqual(trial["master"], alt["master"])
        self.assertEqual(v["changes"], notes["devices"]["C1"]["native_changes"])

    def test_multiterminal_rounding(self):
        a, p = self.plan("C2", "manual", {"5F-10": 1350.0001})
        self.assertEqual(sorted(p["terminal_flows"].values()), [675, 675.0001])
        self.assertEqual(a["zones"]["C2"]["flow_m3h"], 1350.0001)

    def test_change_propagation(self):
        alt, v = self.plan("W2", "manual", {"5F-04": 1100, "5F-06": 1000, "5F-07": 1000})
        self.assertIsNotNone(alt)
        self.assertEqual(v["throat"]["flow_m3h"], 3100)
        self.assertEqual(v["layout"]["solution"]["3BF0F"], 500)
        self.assertEqual(alt["pipes"], self.u["pipes"])
        self.assertTrue(
            all(
                v["trial_air"]["paths"][t]["straight_pa"] != self.s["air"]["paths"][t]["straight_pa"]
                for t in v["terminal_flows"]
            )
        )

    def test_fail_locked_never_offer_execution(self):
        _, v = self.plan("C1", "manual", {"5F-08": 1700, "5F-09": 3600})
        self.assertIn("section_or_throat", v["screen_blocking"])
        self.assertFalse(v["can_write"])
        self.assertFalse(v["layout"]["valid_section_screen"])

    def test_flow_contract(self):
        for val in [
            None,
            {"5F-10": -1},
            {"5F-10": True},
            {"5F-10": 123.45678},
            {"X": 100},
            {"5F-10": float("nan")},
            {"5F-10": 0.0001},
        ]:
            self.assertRaises(ValueError, self.plan, "C2", "manual", val)
        self.assertRaises(ValueError, self.plan, "C2", "existing", {"5F-10": 100})

    def test_input_day(self):
        for x in (None, False, -1, float("nan"), [2, 1], [1], [1, 2, 3], 100.0):
            q = synthetic_loads(self.u)
            q["hourly"]["net_sensible_kw"]["5F-10"][0] = x
            self.assertRaises(ValueError, c.check_input, self.u, q)
        q = synthetic_loads(self.u)
        del q["hourly"]["net_sensible_kw"]["5F-10"]
        self.assertRaises(ValueError, c.check_input, self.u, q)

    def test_missing_options(self):
        for q in ({"hourly": None}, {"tolerance_kw": True}, {"execute": True}, {"air": None}):
            self.assertRaises(ValueError, c.check_input, self.u, q)
        self.assertRaises(
            ValueError,
            api.configuration,
            self.u,
            {"air": self.s["assumptions"]["air"] | dict(temperature_c=15)},
        )

    def test_nonregistered_hydro(self):
        ledger = hydro_ledger()
        ctx, m, s, cfg = api.load("hydro", ledger["source_sha256"], ledger, None)
        t = api.zone_control(ctx, s, cfg, "Z", 50)
        self.assertIsNone(t["current"])
        self.assertIsNone(t["grid"])
        self.assertRaises(ValueError, api.preview, ctx, m, s, cfg, "Z", 50, "minimum", None, False)
        a, v = api.preview(ctx, m, s, cfg, "Z", 50, "existing", None, False)
        self.assertIsNone(v["trial_air"]["pressure"]["straight_only_max_pa"])
        self.assertIn("missing_hourly_net_sensible_bounds", v["screen_blocking"])
        self.assertIn("missing_straight_losses", v["screen_blocking"])

    def test_coefficient_reference(self):
        _, p = self.plan("W2")
        ev = p["pressure_inventory"]["events"]["3BEF5:3>1"]
        self.assertEqual(ev["inlet"]["flow_m3h"], 2950)
        self.assertEqual(ev["outlet"]["flow_m3h"], 950)
        for name in ("inlet", "outlet"):
            d = loss.measure(ev, dict(coefficient=2, reference=name, source_id="SIM"))
            self.assertAlmostEqual(
                d, self.s["air"]["properties"]["density_kg_m3"] * ev[name]["velocity_ms"] ** 2, 5
            )

    def test_missing_losses_are_unknown(self):
        a, p = self.plan("W2")
        q = synthetic(p)
        q["ends"].pop("3BE81")
        q["available"] = fan(2950, 100)
        v = api.rate(self.u, a, p, self.s, q)
        self.assertIsNone(v["margin_pa"])
        self.assertIsNone(v["critical"])
        self.assertIsNone(v["full_max_pa"])
        self.assertIn("return_flow_unverified", v["blocking"])
        self.assertEqual(v["paths_crosschecked"], 2)
        q["available"] = fan(2950, 4)
        v = api.rate(self.u, a, p, self.s, q)
        self.assertEqual(v["status"], "insufficient_even_before_completion")
        self.assertIn("pressure_deficit", v["blocking"])

    def test_critical_not_longest(self):
        a, p = self.plan("W2")
        q = synthetic(p)
        q["ends"]["3BE81"]["outlet_pa"] = 70
        q["available"] = fan(2950, 100)
        v = api.rate(self.u, a, p, self.s, q, self.path)
        self.assertEqual(v["critical"], ["3BE81"])
        self.assertAlmostEqual(v["full_max_pa"], 4.467888 + 15 * 1.25 + 70 + 9 + 3)
        self.assertLess(v["margin_pa"], 0)
        self.assertIn("pressure_deficit", v["blocking"])

    def test_shared_loss(self):
        a, p = self.plan("W2")
        q = synthetic(p)
        q["parts"]["3BEF5:3>2"]["pa"] = 12.25
        v = api.rate(self.u, a, p, self.s, q, self.path)
        self.assertEqual(v["paths_crosschecked"], 3)
        for h, r in v["paths"].items():
            self.assertAlmostEqual(
                r["supplied_extra_pa"],
                24
                + 1.25 * len(p["pressure_inventory"]["paths"][h]["parts"])
                + (0 if h == "3BE81" else 11),
            )

    def test_old_packet_rejected(self):
        a, p = self.plan("C1", "same_total")
        _, original = self.plan("C1")
        self.assertRaises(ValueError, api.rate, self.u, a, p, self.s, synthetic(original))
        v = deepcopy(p)
        v["throat"]["flow_m3h"] += 1
        self.assertRaises(ValueError, api.rate, self.u, a, v, self.s, synthetic(v))
        a["master"]["revision"] = "BAD"
        self.assertRaises(ValueError, api.rate, self.u, a, p, self.s, synthetic(p))

    def test_invalid_losses(self):
        a, p = self.plan("W2")
        q = synthetic(p)
        for entry in [
            dict(source_id="SIM", pa=-1),
            dict(source_id="SIM", coefficient=2),
            dict(source_id="SIM", coefficient=2, reference="supply"),
            dict(source_id="SIM", pa=1, coefficient=1, reference="inlet"),
            dict(source_id="SIM", pa=True),
        ]:
            q["parts"]["3BEF5:3>1"] = entry
            self.assertRaises(ValueError, loss.inspect, p, q)
        for v in [
            dict(pressure_basis="raw_esp"),
            dict(available=fan(2800, 100)),
            dict(operating_m3h=3000),
            dict(parts={"FFFF:1>2": dict(source_id="SIM", pa=2)}),
        ]:
            self.assertRaises(ValueError, loss.inspect, p, synthetic(p) | v)

    def test_stale_return(self):
        a, p = self.plan("C1", "same_total")
        q = synthetic(p)
        v = api.rate(self.u, a, p, self.s, q, self.path)
        self.assertIn("return_flow_unverified", v["blocking"])
        self.assertRaises(
            ValueError, api.rate, self.u, a, p, self.s, q, self.path | dict(basis_id="OTHER")
        )

    def test_same_point_equipment(self):
        k = "C2"
        a, p = self.plan(k, cfg=synthetic_loads(self.u))
        q = synthetic(p)
        opt = packet(self.u, self.s)
        water = {n: opt[n] for n in ("water", "water_budget")}
        water["water_extra"] = {k: opt["water_extra"][k]}
        limits, candidates = machines(self.u)
        limits["day_id"] = "SIM-24"
        r = api.select(self.u, a, self.s, p, q, self.path, limits, candidates, water)
        self.assertEqual(r["screened_candidates"], [("FAKE1", "M")])
        self.assertIsNone(r["selected"])
        self.assertFalse(r["manufacturer_verified"])
        self.assertTrue(all(t["state"] != "candidate" for t in r["equipment_fields"][1:]))
        for packet_in, return_in, water_in in [
            (q, None, water),
            (q, self.path, {}),
            (q | dict(parts={}), self.path, water),
        ]:
            r = api.select(self.u, a, self.s, p, packet_in, return_in, limits, candidates, water_in)
            self.assertFalse(r["screened_candidates"])
            self.assertTrue(r["equipment_blocking"])
        self.assertRaises(
            ValueError,
            api.select,
            self.u,
            a,
            self.s,
            p,
            q | dict(available=fan(1350, 100)),
            self.path,
            limits,
            candidates,
            water,
        )

    def test_no_new_ledger_for_unchanged_flows(self):
        for k in self.u["zones"]:
            alt, p = self.plan(k)
            self.assertEqual(self.u["master_sha256"], p["projected_master_sha256"])
            self.assertEqual(self.before, fingerprint([self.u, self.m, self.s]))

    def test_missing_air_rh_not_defaulted(self):
        air = dict(self.s["assumptions"]["air"])
        air.pop("rh_pct")
        cfg, res = api.configuration(self.u, dict(air=air))
        self.assertIsNone(api.summary(self.u, res, cfg, "W1", 50)["volume_sensitivity"])

    def test_volume_sensitivity(self):
        for zone in self.u["zones"]:
            row = api.summary(self.u, self.s, {}, zone, 50)
            v = row["volume_sensitivity"]
            self.assertEqual(v["comparison_flips"], zone == "E1")
            self.assertAlmostEqual(
                v["if_room_basis_supply_m3h"] / v["supply_specific_m3_kgda"],
                row["registered_m3h"] / v["room_specific_m3_kgda"],
            )
            self.assertFalse(v["actual_basis_confirmed"] or v["used_for_projection"])

    def test_projected_faces(self):
        _, p = self.plan("W2", "manual", {"5F-04": 1100, "5F-06": 1000, "5F-07": 1000})
        ev = p["pressure_inventory"]["events"]
        self.assertTrue(
            any(
                r["kind"] == "reducer"
                and r["outlet"]["section_mm"] == [500, 250]
                and r["outlet"]["flow_m3h"] == 1100
                for r in ev.values()
            )
        )
        for row in ev.values():
            if row["kind"] == "flange":
                self.assertEqual(row["inlet"]["section_mm"], row["outlet"]["section_mm"])

    def test_equipment_input_even_when_blocked(self):
        a, p = self.plan("W1")
        q = synthetic(p)
        limits, cs = machines(self.u)
        for bad in [
            [cs[0], cs[0]],
            [cs[0] | dict(static_pa=-5)],
            [cs[0] | dict(extra=True)],
            [cs[0] | dict(water_m3h=False)],
            [cs[0] | dict(envelope_mm=[3, 4])],
        ]:
            self.assertRaises(ValueError, api.select, self.u, a, self.s, p, q, None, limits, bad, {})
        checked = api.select(self.u, a, self.s, p, q, None, limits, cs, {})
        self.assertFalse(checked["screened_candidates"])
        self.assertIsNone(checked["equipment_fields"])

    def test_different_day(self):
        a, p = self.plan("C2", cfg=synthetic_loads(self.u))
        q = synthetic(p)
        self.assertRaises(ValueError, api.rate, self.u, a, p, self.s, q | dict(basis_id="OTHER"))
        limits, cs = machines(self.u)
        for x in (limits, limits | dict(day_id="OTHER")):
            self.assertRaises(ValueError, api.select, self.u, a, self.s, p, q, self.path, x, cs, {})

    def test_zero_load_not_equipment_basis(self):
        cfg = synthetic_loads(self.u)
        cfg["hourly"]["net_sensible_kw"]["5F-10"] = [0] * 24
        a, p = self.plan("C2", cfg=cfg)
        limits, cs = machines(self.u)
        checked = api.select(
            self.u, a, self.s, p, synthetic(p), self.path, limits | dict(day_id="SIM-24"), cs, {}
        )
        self.assertIn("zero_hourly_sensible_not_equipment_basis", checked["equipment_blocking"])

    def test_limits_and_sources(self):
        for src in ["air-a", "sample:foo.dwg", "C:/test.dwg", "CAD_WORKFLOW_ROOT/runs/../inbox/a.dwg"]:
            self.assertRaises(ValueError, bridge.guard, src, "0" * 64)
        self.assertRaises(ValueError, bridge.guard, "gz-5f-h10", "0" * 64)
        self.assertRaises(ValueError, self.control, "bad-zone")
        self.assertRaises(ValueError, reader.pairs, [("n", 1), ("n", 2)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
