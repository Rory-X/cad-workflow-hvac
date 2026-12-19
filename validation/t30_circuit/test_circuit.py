import os
# ruff: noqa: E402
"""Negative and positive cases against detached copies of verified H13-04 disk rows."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from math import nan, inf

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE), str(HERE.parent if HERE.name == "tests" else E / "tools"), str(E / "tools")]
from protocol import FIX
from t30_resave import store
from t30_local.model import fingerprint
from t30_circuit import views, graph, impact, reader


class TestCircuit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = store.load(FIX["source"], FIX["expected_sha256"])
        cls.raw = fingerprint(cls.s.top)

    @classmethod
    def tearDownClass(cls):
        if cls.raw != fingerprint(cls.s.top):
            raise ValueError("source mutation")
        store.stamp(FIX["source"], FIX["expected_sha256"])

    def setUp(self):
        self.r = deepcopy(self.s.top)

    def a(self):
        return views.Analysis(self.r, self.s.meta())

    def bad(self, code):
        a = self.a()
        v = a.trace("137")
        self.assertIn(code, v["summary"]["blocking"])
        self.assertIsNone(v["summary"]["conditional_terminal_sum"])
        self.assertFalse(v["summary"]["comparable"])
        self.assertFalse(a.trace("137", "orientation")["items"])
        with self.assertRaises(ValueError):
            a.impact("137", v["circuit_sha256"], "change_outlets", {"142": 600}, True)

    def clone(self, h, k):
        self.r[k] = deepcopy(self.r[h])
        self.r[k]["handle"] = k
        return self.r[k]

    def add_outlet(self, h, v):
        z = self.clone("142", h)
        z["fields"]["R27"] = v
        self.r["1E5"]["other_references"].append(h)

    def test_root(self):
        a = self.a()
        x = a.trace("137", "outlets")
        self.assertEqual(x["summary"]["conditional_terminal_sum"], 2000)
        self.assertEqual(x["summary"]["node_types"]["tee"], 2)
        self.assertEqual(a.trace("142")["circuit_sha256"], x["circuit_sha256"])
        self.assertEqual(a.index("fcus", tag="other")["matched"], 0)
        self.assertTrue(all(not o["physical_link_proved"] for o in x["items"]))
        self.assertEqual(a.trace("1D8", "ducts")["matched"], 9)

    def test_local_size(self):
        g = self.a().graph
        self.assertEqual(g.rigid_size("1D8")["peers"], ["1D6", "1E7"])
        self.assertEqual(g.rigid_size("1E5")["peers"], ["1E9"])
        self.assertEqual(
            graph.section(self.r["1EA"], "2")["basis"], "compact_tee_shared_height_candidate"
        )
        self.r["1EA"]["fields"]["R8"] = 160
        self.assertEqual(graph.section(self.r["1EA"], "2")["pair"], [500, 160])
        self.bad("rigid_section_difference")

    def test_split_balance(self):
        a = self.a()
        token = a.trace("142")["circuit_sha256"]
        x = a.impact("137", token, "change_outlets", {"142": 750, "143": 750})
        self.assertEqual(x["sum_before"], x["sum_after"])
        self.assertTrue(x["projection_only"])
        self.assertEqual(
            set(v["handle"] for v in x["fields"]), {"142", "143", "1E5", "1EB", "1E6", "1DC"}
        )
        self.assertIn("1D8", x["unchanged_ducts"])
        self.assertEqual([v["after"] for v in x["tees"]], [2000, 1250])
        for t in x["tees"]:
            self.assertEqual(sum(z["after"] for z in t["branches"]), t["after"])
        self.assertEqual(fingerprint(self.r), self.raw)

    def test_path_pagination(self):
        a = self.a()
        k = a.trace("1D8")["circuit_sha256"]
        x = a.route("142", "1F1", k, 0, 5)
        y = a.route("142", "1F1", k, 5, 32)
        z = a.route("1F1", "142", k, 0, 32)
        self.assertEqual(x["ordered_set_sha256"], y["ordered_set_sha256"])
        self.assertEqual(
            [q["handle"] for q in x["items"] + y["items"]], [q["handle"] for q in reversed(z["items"])]
        )
        self.assertFalse(x["entry"]["physical_link_proved"])
        self.assertEqual(x["next_offset"], 5)

    def test_wrong_ancestor_only(self):
        self.r["1E5"]["other_references"] = []
        self.bad("reference_disagrees_with_axis")

    def test_plane_candidate(self):
        self.r["1C5"]["other_references"].remove("142")
        self.r["1E5"]["other_references"] = []
        a = self.a()
        x = a.trace("142")
        tok = x["circuit_sha256"]
        self.assertEqual(x["focus_terminal"]["basis"], "xy_only")
        with self.assertRaises(ValueError):
            a.impact("137", tok, "change_outlets", {"142": 480})
        self.assertTrue(a.impact("137", tok, "change_outlets", {"142": 480}, True)["conditional_xy"])

    def test_projection_requires_unique_axis(self):
        self.clone("1E5", "ABC")["ports"] = {}
        self.bad("multiple_axes")
        v = self.a().trace("142")
        self.assertEqual(v["resolution"], "ambiguous")
        self.assertIsNone(v["circuit_sha256"])

    def test_repeated_outlet_reference(self):
        self.r["1E5"]["other_references"].append("142")
        self.bad("foreign_or_repeated_reference")

    def test_ancestor_not_additional_outlet(self):
        self.assertIn("142", self.r["1C5"]["other_references"])
        v = self.a().trace("142")
        self.assertEqual(v["focus_terminal"]["basis"], "one_axis_with_ancestor_refs")
        self.assertEqual(v["summary"]["conditional_terminal_sum"], 2000)
        self.r["1EB"]["other_references"].append("142")
        self.bad("extra_ref_not_upstream")

    def test_no_reference_or_axis(self):
        self.r["1C5"]["other_references"].remove("142")
        self.r["142"]["geometry"]["PT0"][0] += 700
        self.r["1E5"]["other_references"] = []
        self.assertEqual(self.a().trace("142")["resolution"], "unattached")
        self.bad("unassigned_leaf")

    def test_tap_on_trunk(self):
        self.r["142"]["geometry"]["PT0"] = [6500, 7000, 3000]
        self.r["1D8"]["other_references"] = ["142"]
        self.r["1E5"]["other_references"] = []
        self.bad("tap_on_nonleaf")

    def test_unknown_reference(self):
        self.r["1E5"]["other_references"].append("ABC")
        self.bad("unknown_extra_refs")

    def test_single_gap(self):
        del self.r["1E9"]["ports"]["2"]
        self.bad("port_one_way")
        a = self.a()
        with self.assertRaises(ValueError):
            a.route("137", "1E5", a.trace("137")["circuit_sha256"], 0, 5)

    def test_third_party_ref(self):
        self.clone("1E9", "ABC")["ports"] = {"2": "1E5"}
        self.bad("port_one_way")

    def test_repeated_peer(self):
        self.r["1E5"]["ports"]["1"] = "1E9"
        self.bad("port_repeated_peer")

    def test_two_roots(self):
        self.clone("137", "ABC")["ports"] = {"4": "1E5"}
        self.r["1E5"]["ports"]["1"] = "ABC"
        self.bad("multiple_fcu_roots")

    def test_cycle(self):
        self.r["1E5"]["ports"]["1"] = "1EB"
        self.r["1EB"]["ports"]["1"] = "1E5"
        self.bad("cycle")
        a = self.a()
        with self.assertRaises(ValueError):
            a.route("137", "1D8", a.trace("137")["circuit_sha256"], 0, 5)

    def test_service(self):
        self.r["1E5"]["fields"]["S3"] = "新风"
        self.bad("service_conflict")

    def test_z_gap(self):
        self.r["1E5"]["geometry"]["END"][2] += 20
        self.bad("rigid_gap")

    def test_disagree_inference(self):
        self.r["1E7"]["fields"]["R2"] = 499
        self.assertIsNone(self.a().graph.rigid_size("1D8"))
        self.bad("inconsistent_indirect_peers")

    def test_midpoint(self):
        self.r["1C4"]["geometry"]["PT0"][2] += 1
        self.bad("inline_midpoint_mismatch")

    def test_wrong_water_slot(self):
        self.r["137"]["ports"]["3"] = "1E5"
        self.bad("air_peer_on_water_slot")

    def test_unchecked_fcu(self):
        self.r["137"]["interface_hints"].pop("4")
        a = self.a()
        t = a.trace("137")
        self.assertIn("no_equipment_endpoint_check", t["summary"]["warnings"])
        with self.assertRaises(ValueError):
            a.impact("137", t["circuit_sha256"], "change_outlets", {"142": 700}, True)

    def test_terminal_invalid(self):
        self.r["142"]["fields"].pop("R27")
        self.bad("no_positive_terminal_R27")

    def test_missing_duct_flow(self):
        self.r["1E5"]["fields"]["R27"] = 0
        self.bad("no_positive_duct_R27")

    def test_invalid_ranges(self):
        for q in (0, -1, True, None, inf, nan, "5", 0.0000001, 1000001, 10**350):
            with self.subTest(q=str(q)[:20]), self.assertRaises(ValueError):
                impact.amount(q)
        self.assertEqual(impact.amount(0.000001), 1e-6)

    def test_amount_and_keys(self):
        a = self.a()
        key = a.trace("137")["circuit_sha256"]
        for x in (
            {},
            {"142": 800},
            {"1F1": 55, "1f1": 44},
            {"137": 70},
            {"143": 1000000},
            {"0142": 4},
            {"142": False},
            {"142": 5.6666667},
        ):
            with self.subTest(target=x), self.assertRaises(ValueError):
                a.impact("137", key, "change_outlets", x)

    def test_stale_digest(self):
        a = self.a()
        tok = a.trace("137")["circuit_sha256"]
        b = views.Analysis(deepcopy(self.r), self.s.meta() | dict(sha256="1" * 64))
        with self.assertRaises(ValueError):
            b.impact("137", tok, "change_outlets", {"142": 750})
        z = views.handoff(a, b, "137", tok)
        self.assertTrue(z["same_projection"])
        self.assertFalse(z["verified_equivalence"])
        self.assertNotEqual(z["candidate_circuit_sha256"], tok)
        other = deepcopy(self.r)
        other["1D8"]["fields"]["R27"] += 1
        c = views.Analysis(other, b.meta)
        self.assertFalse(views.handoff(a, c, "137", tok)["same_projection"])

    def test_mixed_split(self):
        self.add_outlet("ABC", 100)
        a = self.a()
        k = a.trace("137")["circuit_sha256"]
        with self.assertRaises(ValueError):
            a.impact("137", k, "retain_ducts")
        self.assertEqual(a.impact("137", k, "retain_outlets")["sum_after"], 2100)

    def test_undividable(self):
        for j in ["ABC", "ABD"]:
            self.add_outlet(j, 800)
        a = self.a()
        with self.assertRaisesRegex(ValueError, "尾差"):
            a.impact("137", a.trace("137")["circuit_sha256"], "retain_ducts")

    def test_split_same(self):
        self.add_outlet("ABC", 800)
        a = self.a()
        k = a.trace("137")["circuit_sha256"]
        v = a.impact("137", k, "retain_ducts")
        self.assertEqual([q["after"] for q in v["fields"]], [400, 400])
        self.assertEqual(v["sum_after"], 2000)
        self.r["1C5"]["fields"]["R27"] = 1999
        b = self.a()
        with self.assertRaisesRegex(ValueError, "不守恒"):
            b.impact("137", b.trace("137")["circuit_sha256"], "retain_ducts")

    def test_record_checks(self):
        for k, val in [
            ("handle", "ABC"),
            ("dxf_class", "unknown"),
            ("ports", None),
            ("geometry", {"PT0": [0, 0, nan]}),
        ]:
            with self.subTest(field=k), self.assertRaises(ValueError):
                views.Analysis(self.r | {"137": self.r["137"] | {k: val}}, self.s.meta())

    def test_cli_keys(self):
        with self.assertRaises(ValueError):
            reader.pairs([("a", 1), ("a", 2)])
        a = self.a()
        for off, lim in [(-1, 4), (0, False), (0, 33), (0, 0)]:
            with self.assertRaises(ValueError):
                a.index("fcus", off, lim)


if __name__ == "__main__":
    if not sys.flags.isolated or not sys.dont_write_bytecode or sys.flags.optimize:
        raise ValueError("isolated python only")
    unittest.main(verbosity=2)
