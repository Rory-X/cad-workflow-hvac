# ruff: noqa: E402
"""Host replay, containment, dimensions and ambiguity tests. No write or CAD command path."""

import sys
import math
import unittest
from pathlib import Path
from types import SimpleNamespace
from copy import deepcopy

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE), "CAD_WORKFLOW_ROOT/tools"]
from t30_metric import survey as s, locate as l, bridge
from t30_placements import store
from check_real import FIX, KEY, fixture


def base():
    return dict(
        id="A",
        layer="0",
        a=[0, 0, 3],
        b=[3, 4, 3],
        normal=[0, 0, 1],
        angle=None,
        display=[["C", "\\A1;5"]],
        block="B",
        override=False,
        custom="",
        style="plain",
        base_factor=1.0,
        rounding=0.0,
        precision=0,
        format="Decimal",
        hidden=False,
        **{"class": "DimensionAligned"},
    )


def fake():
    return SimpleNamespace(
        key="a" * 64,
        units="Unitless",
        headers={},
        ins={},
        blocks={},
        layers={"0": 1},
        groups={},
        model="1",
        layer_flags=lambda k: [],
    )


class Dimension(unittest.TestCase):
    def setUp(self):
        self.x = base()
        self.w = fake()
        self.raw = dict(header_measurement="Metric", dimensions=[self.x])

    def state(self, **changes):
        return s.metric(self.x | changes)["state"]

    def ledger(self, **kwargs):
        return s.audit(self.w, self.raw, **kwargs)

    def test_valid(self):
        self.assertEqual(self.state(), "automatic_agrees")

    def test_explicit(self):
        self.assertEqual(self.state(custom="5"), "explicit_agrees")

    def test_discrepancy(self):
        self.assertEqual(self.state(display=[["C", "8"]]), "automatic_differs")

    def test_override(self):
        self.assertEqual(self.state(display=[["C", "8"]], custom="8"), "explicit_differs")

    def test_edited_elsewhere(self):
        self.assertEqual(self.state(custom="7"), "not_compared")

    def test_template(self):
        self.assertEqual(self.state(custom="<>"), "not_compared")

    def test_zero(self):
        self.assertEqual(self.state(b=[0, 0, 3]), "not_compared")

    def test_z(self):
        self.assertEqual(self.state(b=[3, 4, 4]), "not_compared")

    def test_precision(self):
        self.assertEqual(self.state(precision=3), "not_compared")

    def test_rounded(self):
        self.assertEqual(self.state(rounding=5), "not_compared")

    def test_scaled(self):
        self.assertEqual(self.state(base_factor=2), "not_compared")

    def test_style(self):
        self.assertEqual(self.state(override=True), "not_compared")

    def test_hidden(self):
        self.assertEqual(self.state(hidden=True), "not_compared")

    def test_missing_text(self):
        self.assertEqual(self.state(display=[]), "not_compared")

    def test_ambiguous(self):
        self.assertEqual(self.state(display=[["C", "5"], ["D", "5"]]), "not_compared")

    def test_no_block(self):
        self.assertEqual(self.state(block=None), "not_compared")

    def test_not_numeric(self):
        self.assertEqual(self.state(display=[["C", "5\nQUIT"]]), "not_compared")

    def test_nonascii(self):
        self.assertEqual(self.state(display=[["C", "５"]]), "not_compared")

    def test_normal(self):
        self.assertEqual(self.state(normal=[0, 0, -1]), "not_compared")

    def test_midpoint(self):
        self.assertEqual(self.state(b=[5.5, 0, 3]), "rounding_boundary")

    def test_negative_angle(self):
        self.x.update({"class": "DimensionLinear", "angle": -math.pi / 2, "b": [300, 5, -10]})
        self.assertEqual(self.state(), "automatic_agrees")
        self.assertEqual(s.metric(self.x)["delta_z"], -13)

    def test_nan(self):
        self.assertRaises(ValueError, self.state, b=[math.nan, 1, 2])

    def test_wrong_type(self):
        self.assertRaises(ValueError, self.state, angle=0)

    def test_invalid_angle(self):
        self.assertRaises(ValueError, self.state, **{"class": "DimensionLinear", "angle": True})

    def test_bool(self):
        self.assertRaises(ValueError, self.state, a=[1, True, 3])

    def test_repeat(self):
        self.raw["dimensions"] *= 2
        self.assertRaises(ValueError, self.ledger)

    def test_key_conflict(self):
        self.w.ins["A"] = 1
        self.assertRaises(ValueError, self.ledger)

    def test_dual(self):
        self.assertEqual(self.ledger(filter="all")["matched"], 1)
        self.assertEqual(self.ledger()["matched"], 0)

    def test_no_invented_scale(self):
        self.assertFalse(self.ledger()["physical_scale_verified"])

    def test_crop(self):
        self.assertEqual(self.ledger(area=dict(bounds=[-1, -1, 2, 3]), filter="all")["matched"], 0)

    def test_version(self):
        self.assertEqual(self.ledger(filter="all")["ledger_sha256"], self.ledger()["ledger_sha256"])

    def test_layer(self):
        self.w.layer_flags = lambda k: ["off"]
        self.assertEqual(self.ledger()["matched"], 1)

    def test_unsafe_filter(self):
        self.assertRaises(ValueError, self.ledger, filter="archive")

    def test_none(self):
        self.raw["dimensions"] = []
        self.assertIsNone(self.ledger()["summary"]["median_ratio"])

    def test_page(self):
        self.assertRaises(ValueError, self.ledger, offset=-2)


class Excerpt(unittest.TestCase):
    def setUp(self):
        self.f = fake()
        self.r = {"outlines": [["A", "0", [0, 0, 1], 0, True, [[-1, 1, 0], [3, 1, 0], [1, 1.5, 0]]]]}
        self.area = {"bounds": [0, 0, 2, 2]}

    def draw(self, **kw):
        return l.view(self.f, self.r, self.area, **kw)

    def test_clip(self):
        row = self.draw()
        self.assertEqual(row["matched"], 3)
        self.assertEqual(row["items"][0]["geometry"]["START"][0], -1)

    def test_open(self):
        self.r["outlines"][0][4] = False
        self.assertEqual(self.draw()["matched"], 2)

    def test_arc(self):
        self.r["outlines"][0][-1][0][2] = 0.5
        self.assertEqual(self.draw()["skip_before_window"], {"arc_segment": 1})

    def test_blocked(self):
        self.r["outlines"][0][2] = [1, 0, 0]
        self.assertFalse(self.draw()["matched"])

    def test_explicit(self):
        self.area = None
        self.assertRaises(ValueError, self.draw)

    def test_unsafe(self):
        self.area["action"] = "_.QUIT"
        self.assertRaises(ValueError, self.draw)

    def test_halfbox(self):
        self.area["bounds"] = [0, 0, 1]
        self.assertRaises(ValueError, self.draw)

    def test_diagonal(self):
        self.assertTrue(l.intersect([0, 1], [1, 0], [0, 0, 0.5, 0.5]))
        self.assertFalse(l.intersect([0, 1], [1, 0], [0, 0, 0.4, 0.4]))

    def test_outside(self):
        self.assertFalse(l.intersect([2, 0], [2, 1], [0, 0, 1, 1]))

    def test_vertical(self):
        self.assertTrue(l.intersect([1, 1], [1, 1], [0, 0, 1, 1]))

    def test_paging(self):
        self.assertEqual(self.draw(offset=1, limit=1)["items"][0]["part"], 1)

    def test_readonly(self):
        self.assertFalse(self.draw()["can_write"])
        self.assertEqual(len(bridge.READ), 3)

    def test_mutation(self):
        a = deepcopy(self.r)
        self.draw()
        self.assertEqual(self.r, a)

    def test_handles(self):
        self.r["outlines"] *= 2
        self.assertRaises(ValueError, self.draw)

    def test_layer(self):
        self.assertFalse(self.draw(layer="B")["matched"])

    def test_select(self):
        self.assertFalse(self.draw(category="lines")["matched"])


class Pick(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = store.load((FIX / "fixture.dwg").as_posix(), KEY)

    def test_verified_samples(self):
        r = fixture()
        self.assertEqual(r["autocad_matrix_confirms"], 8)
        self.assertEqual(r["counts"], dict(positive=30, negative=36))

    def ask(self, p=[1509.1171716981, 10039.7593988053], r=0.001, **kw):
        return l.pick(self.w, "3A", p, r, **kw)

    def test_chain(self):
        self.assertIsNotNone(self.ask(parents=["43", "47"])["chosen_identity"])

    def test_reverse(self):
        self.assertFalse(self.ask(parents=["47", "43"])["matched"])

    def test_incomplete(self):
        self.assertFalse(self.ask(parents=["47"])["matched"])

    def test_array(self):
        z = self.ask(r=50000, parents=["51"])
        self.assertEqual(z["matched"], 6)
        self.assertIsNone(z["chosen_identity"])
        self.assertEqual(z["status"], "needs_choice")

    def test_wrong_dimension(self):
        self.assertFalse(self.ask(p=[1509.1171716981, 10039.7593988053, 0])["matched"])

    def test_bad_choice(self):
        self.assertRaises(ValueError, self.ask, parents=["0"])

    def test_bad_paper(self):
        self.assertRaises(ValueError, self.ask, scope="paper")

    def test_scope(self):
        self.assertRaises(ValueError, self.ask, scope="definition")

    def test_nan(self):
        self.assertRaises(ValueError, self.ask, r=math.nan)

    def test_no_layers(self):
        self.assertFalse(self.ask(parents=[])["matched"])

    def test_duplicate(self):
        self.assertRaises(ValueError, self.ask, parents=["47", "47"])

    def test_wrong_root(self):
        self.assertRaises(ValueError, self.ask, root="1B")


if __name__ == "__main__":
    unittest.main()
