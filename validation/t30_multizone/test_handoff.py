import os
# ruff: noqa: E402
"""Intent replay and boundary checks: immutable fixtures and synthetic edge cases only."""

from pathlib import Path
from copy import deepcopy
from unittest.mock import patch
import unittest
import sys
import json

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE), str(E / "tools"), str(E / "validation/t30_multizone")]
from test_multizone import synthetic, hydro_ledger
from t30_multizone import bridge, reader, handoff as h, project, analysis
from t30_dimchain import reader as chain
from t30_notes import reader as notes
from t30_engine import jobs
from t30_intent import bridge as intent
from t30_systems import bind
from t30_local.model import fingerprint as fp
from t30_disk import store


def ticket(source, text, master=None):
    k = store.disk_source(source)[1]
    info = intent.t30_intent_resolve(source, text, k, master)
    if info["status"] != "resolved":
        raise ValueError(info["status"])
    t = info["ticket"]
    p = intent.t30_intent_plan(t, master)
    return dict(ticket=t, plan_sha256=p["plan_sha256"])


def args(*req):
    return dict(source=bind.H10, expected_sha256=bind.H10_SHA, requests=list(req))


class Dependency(unittest.TestCase):
    def test_readers_share_manifest(self):
        for mod, n in [(notes, 6), (reader, 7), (chain, 4)]:
            mod.require_parent()
            self.assertEqual(mod.PIN, notes.PIN)
            self.assertEqual(len(mod.PINS), n)
            table = json.loads(mod.RELEASE.read_bytes())
            self.assertEqual(len(mod.verified_core(table)), 169)

    def test_all_anchors(self):
        data = json.loads(reader.RELEASE.read_bytes())
        for mod in (notes, reader, chain):
            for n in (
                "tools/t30_engine/jobs.py",
                "tools/t30_circuit/reader.py",
                "tools/t30_notes/reader.py",
                "tools/t30_multizone/reader.py",
                "tools/t30_dimchain/reader.py",
                "tools/t30_multizone/handoff.py",
                "tools/t30_dimchain/primitive.py",
                "skills/tangent-hvac-modeler/references/flow.md",
            ):
                self.assertRaises(ValueError, mod.verified_core, data | {n: "f" * 64})

    def test_write_dependency(self):
        table = json.loads(reader.RELEASE.read_bytes())
        for n in ("tools/t30_multizone/handoff.py", "tools/t30_dimchain/primitive.py"):
            with (
                patch.object(jobs, "decode", return_value=table | {n: "0" * 64}),
                patch.object(jobs, "regular", side_effect=lambda p: p),
            ):
                self.assertRaisesRegex(ValueError, "执行依赖集合", jobs.validate_installation)

    def test_no_foreign_manifest_path(self):
        for mod in (chain, reader):
            table = json.loads(mod.RELEASE.read_bytes())
            table["tools/../x"] = table.pop("tools/t30_dimchain/primitive.py")
            with patch.object(mod, "check", wraps=mod.check) as log:
                self.assertRaises(ValueError, mod.verified_core, table)
                self.assertTrue(all(".." not in c.args[0].parts for c in log.call_args_list))

    def test_guard_before_and_after(self):
        with (
            patch.object(reader, "require_parent", side_effect=ValueError("bad guard")),
            patch.object(store, "disk_source", side_effect=AssertionError("file read")),
        ):
            self.assertRaisesRegex(ValueError, "bad guard", bridge.t30_flow_review, "x", "0" * 64, [])
            self.assertRaisesRegex(ValueError, "bad guard", h.result, {})

    def test_work_area(self):
        for n in [
            "SampleProject",
            "sample:空调水路.dwg",
            "CAD_WORKFLOW_ROOT/runs/branch-X/work.dwg",
            "CAD_WORKFLOW_ROOT/runs/project-T/work.dwg",
            "CAD_WORKFLOW_ROOT/runs/stretch-X/work.dwg",
            "CAD_WORKFLOW_ROOT/inbox/../unlisted.dwg",
        ]:
            with patch.object(store, "disk_source", side_effect=AssertionError("outside read")):
                self.assertRaises(ValueError, h.guard, n, "0" * 64)

    def test_tamper(self):
        for inp in (None, [], [{}], [{"ticket": {"source": bind.H10}, "plan_sha256": "a" * 64}] * 13):
            self.assertRaises(ValueError, h.canonical, inp, bind.H10, bind.H10_SHA)


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reader.require_parent()
        cls.small = ticket(bind.H10, "把5F-08风口风量改为375m³/h")
        cls.large = ticket(bind.H10, "把5F-09风口风量改为825m³/h")
        cls.one = ticket(bind.H10, "把5F-10最左侧风口风量改为750m³/h")
        cls.whole = ticket(bind.H10, "把5F-10风口合计风量改为1350.0001m³/h，按原比例分配")
        cls.west = ticket(bind.H10, "把 W2 区 5F-04 的风口风量改为1100 m³/h")
        cls.joined = bridge.t30_flow_review(**args(cls.small, cls.large))
        cls.w = bridge.t30_flow_review(**args(cls.west))
        cls.u, cls.m, cls.s, cls.c = analysis.load(bind.H10, bind.H10_SHA, None, None)
        cls.original = fp([cls.u, cls.m, cls.s])

    @classmethod
    def tearDownClass(cls):
        if fp([cls.u, cls.m, cls.s]) != cls.original:
            raise ValueError("base changed")
        h.guard(bind.H10, bind.H10_SHA)

    def test_single_outlet_not_redistributed(self):
        v = bridge.t30_flow_review(**args(self.one))
        p = v["advisory_plan"]
        self.assertEqual(p["terminal_flows"], {"3BE7C": 750, "3BE7B": 675})
        self.assertEqual(v["flow"]["preserved"], ["3BE7B"])
        self.assertFalse(p["validated_geometry"])
        self.assertEqual(p["layout"]["blocked"][0]["handle"], "3BEAE")
        self.assertFalse(v["can_stage"])
        self.assertEqual(v["as_drawn"]["above_velocity"], ["3BEBB", "3BEBF"])
        self.assertIsNone(v["as_drawn"]["full_max_pa"])

    def test_wcs_remainder(self):
        q = project.assign(self.u, "C2", {"5F-10": 1350.0001})
        r = bridge.t30_flow_review(**args(self.whole))
        self.assertEqual(q, {"3BE7C": 675.0001, "3BE7B": 675})
        self.assertEqual(q, r["advisory_plan"]["terminal_flows"])

    def test_exact_contract(self):
        for bad in (
            {"3BE7B": 1350},
            {"3BE7B": 600, "3BE7C": 600},
            {"3BE7B": True, "3BE7C": 1349},
            {"3BE7B": 700, "3BE7C": 650, "X": 1},
        ):
            self.assertRaises(ValueError, project.exact, self.u, "C2", {"5F-10": 1350}, bad)

    def test_overlap(self):
        for group in ((self.small, self.small), (self.one, self.whole), (self.large, self.west)):
            self.assertRaises(ValueError, bridge.t30_flow_review, **args(*group))

    def test_input_changes(self):
        a = deepcopy(self.large)
        a["ticket"]["targets"] = ["3BE81"]
        for v in (
            a,
            self.large | dict(plan_sha256="0" * 64),
            self.large | dict(approve=True),
            ticket(bind.H10, "查看W2区设备侧供水管"),
        ):
            self.assertRaises(ValueError, bridge.t30_flow_review, **args(v))

    def test_unrelated_claim(self):
        self.assertRaises(ValueError, bridge.t30_flow_review, **args(self.small), paths={})
        self.assertRaises(ValueError, bridge.t30_flow_review, **args(self.small), equipment={})

    def test_cancellation(self):
        j = self.joined
        self.assertEqual(j, bridge.t30_flow_review(**args(self.large, self.small)))
        self.assertEqual(j["flow"]["shared_cancelled"], ["3BE1F", "3BECD"])
        self.assertEqual(len(j["flow"]["changes"]), 4)
        self.assertEqual({e["role"] for e in j["labels"]["ordinary"]}, {"room", "breakdown"})
        self.assertEqual(j["labels"]["ordinary_count"], 3)
        self.assertFalse(any(e["part_of_intent"] for e in j["labels"]["ordinary"]))
        self.assertFalse(j["water_changed"])

    def test_dual_outlet_cancellation(self):
        x = ticket(bind.H10, "把5F-10最左侧风口风量改为680m³/h")
        y = ticket(bind.H10, "把5F-10最右侧风口风量改为670m³/h")
        v = bridge.t30_flow_review(**args(x, y))
        self.assertEqual(v["flow"]["shared_cancelled"], ["3BE17", "3BEAE"])
        self.assertEqual([r["role"] for r in v["labels"]["ordinary"]], ["double_outlet_note"])
        self.assertTrue(v["advisory_plan"]["validated_geometry"])

    def test_flow_only_vs_advisory(self):
        p = self.w["advisory_plan"]
        self.assertEqual(len(p["changes"]), 27)
        self.assertEqual(len(self.w["flow"]["changes"]), 6)
        self.assertEqual(self.w["field_scope"], "R27_only")
        self.assertEqual(self.w["labels"]["flow_binding"]["checked_count"], 39)
        self.assertEqual(self.w["as_drawn"]["above_velocity"], ["3BE27", "3BF0B", "3BF0F"])
        self.assertLess(
            p["trial_air"]["paths"]["3BE81"]["straight_pa"],
            self.w["as_drawn"]["paths"]["3BE81"]["after_pa"],
        )
        self.assertEqual(len(self.w["flow"]["affected_pressure_paths"]), 3)

    def test_text_not_binding(self):
        x = self.w["labels"]["plain_sizes"]
        self.assertEqual(x["checked"], 21)
        self.assertEqual(x["attention"], ["3C0E5", "3C12C"])
        self.assertTrue(
            all(not a["verified_binding"] and a["suggested"] is None for a in x["candidates"])
        )

    def test_pressure_gated(self):
        p = self.joined["advisory_plan"]
        args1 = args(self.small, self.large)
        rate = bridge.t30_flow_review(**args1, packet=synthetic(p))
        q = rate["operating_point"]
        self.assertEqual(rate["review_sha256"], self.joined["review_sha256"])
        self.assertNotEqual(rate["page_sha256"], self.joined["page_sha256"])
        self.assertIsNone(q["margin_pa"])
        self.assertEqual(q["paths_crosschecked"], 2)
        self.assertRaises(
            ValueError, bridge.t30_flow_review, **args1, packet=synthetic(self.w["advisory_plan"])
        )

    def test_reject_mixed_ledgers(self):
        self.assertRaises(ValueError, bridge.t30_flow_review, **args(self.west), master=hydro_ledger())

    def test_independent_increments(self):
        units = deepcopy(self.w["requests"])
        units[0]["single_changes"].pop()
        self.assertRaises(ValueError, h.aggregate, self.m, "3BE2B", {"3BE81": 1100}, units)

    def test_unreadable_protected(self):
        base = store.load(bind.H10, bind.H10_SHA)
        c = h.contrast(base, base, self.w["advisory_plan"]["changes"])
        self.assertEqual(c["unseen_count"], 2)
        self.assertFalse(c["verified_visible_only"])

    def test_wrong_preserved_outlet(self):
        base = store.load(bind.H10, bind.H10_SHA)
        flow = deepcopy(self.w["flow"])
        flow["after_m3h"] = 2950
        flow["terminals"]["3BE81"]["after_m3h"] = 950
        self.assertTrue(h.route_check(base, flow)["matches"])
        flow["terminals"]["3BE80"]["after_m3h"] = 999
        self.assertFalse(h.route_check(base, flow)["matches"])

    def test_reject_stale(self):
        kw = args(self.small, self.large) | dict(
            review_sha256=self.joined["review_sha256"],
            candidate=bind.H10,
            candidate_sha256=bind.H10_SHA,
            same_lineage=True,
        )
        for change in (
            dict(step_m3h=25),
            dict(shrink=True),
            dict(review_sha256="a" * 64),
            dict(same_lineage=False),
            dict(candidate_sha256="f" * 64),
        ):
            self.assertRaises(ValueError, bridge.t30_flow_compare, **(kw | change))

    def test_noop_not_proof(self):
        v = bridge.t30_flow_compare(
            **args(self.west),
            review_sha256=self.w["review_sha256"],
            candidate=bind.H10,
            candidate_sha256=bind.H10_SHA,
            same_lineage=True,
        )
        self.assertEqual(v["flow_only_status"], "unchanged_source")
        self.assertEqual(len(v["flow_only_native"]["missing"]), 6)
        self.assertEqual(v["sizing_hypothesis"]["native"]["unseen_count"], 2)
        self.assertFalse(v["combined_reopen_verified"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
