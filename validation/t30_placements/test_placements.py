# ruff: noqa: E402
"""Mixed tests: mocked derivative scope, ordinary DWG and non-authorizing in-memory review plans."""

import sys
import unittest
import math
import struct
import base64
from copy import deepcopy as cp
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools", str(HERE)]
from t30_placements import geometry as g, store, query, align, issues, bridge
from check_real import FIX, DIGEST, fixture


def sample():
    return dict(
        sha256="a" * 64,
        units="Unitless",
        version="AC1032",
        top=2,
        model="1",
        total=5,
        spaces=[["1", "M", False], ["2", "P", True]],
        layers=[["0", 0, True, True], ["X", 0, True, True]],
        blocks=[
            ["1", "MODEL", [0, 0, 0], 0, False, False, 2, [], 2, 0, 0],
            ["2", "SHEET", [0, 0, 0], 0, False, False, 1, [], 1, 0, 0],
            ["3", "FCU", [1, 2, 3], 0, False, False, 1, ["A", "B", "C"], 1, 0, 0],
            ["4", "OTHER", [0, 0, 0], 0, False, False, 1, [], 1, 0, 0],
        ],
        inserts=[
            [h, o, "3", "X", [p, 5, 6], [1.0, 1.0, 1.0], 0.0, [0, 0, 1], 1, 1, 0, 0, False, False]
            for h, o, p in [("A", "1", 100), ("B", "1", 200), ("C", "2", 300)]
        ],
        lines=[],
        native=[["D", "3", "TCH_FUTURE", "0", False], ["E", "4", "TCH_OTHER", "X", False]],
        selected=[],
        unknown=0,
    )


def world(d):
    w = store.World(d)
    w.objects["D"] = dict(
        handle="D",
        kind="fcu",
        fields=dict(S5="AB"),
        geometry=dict(PT0=[2, 4, 6]),
        ports={},
        interface_hints={"4": dict(xyz=[1, 2, 3], name="test")},
    )
    return w


class Graph(unittest.TestCase):
    def setUp(self):
        self.d = sample()
        self.a = self.d["inserts"][0]
        self.z = self.d["blocks"][2]

    def bad(self):
        self.assertRaises(ValueError, store.World, self.d)

    def test_unplaced(self):
        s = store.World(self.d).summary
        self.assertEqual(
            [
                s["tch_stored"],
                s["tch_model_top"],
                s["tch_model_nested_placements"],
                s["tch_layout_placements"],
                s["tch_in_unplaced_definitions"],
            ],
            [2, 0, 2, 1, 1],
        )
        self.assertFalse(s["physical_quantity_verified"] or s["can_write"] or s["can_purge"])

    def test_reference(self):
        self.z[7].append("ED")
        w = store.World(self.d)
        self.assertEqual(w.summary["unconfirmed_reverse_count"], 1)
        self.assertEqual(query.catalog(w, "reference_gaps")["matched"], 1)

    def test_missing_reverse(self):
        self.z[7].remove("A")
        w = store.World(self.d)
        self.assertIn("inverse_missing", query.find(w)["items"][0]["flags"])
        self.assertNotIn("inverse_missing", query.find(w)["items"][1]["flags"])

    def test_double(self):
        self.z[7].append("C")
        self.bad()

    def test_unknown(self):
        self.a[2] = "F"
        self.bad()

    def test_hidden(self):
        self.a[-2] = True
        self.assertIn("hidden_insert", query.find(world(self.d))["items"][0]["flags"])

    def test_bad_name(self):
        self.z[1] = "BAD\nCMD"
        self.bad()

    def test_scope_cross(self):
        self.a[2] = "2"
        self.bad()

    def test_excess(self):
        self.a[8] = 50000
        self.bad()

    def test_zero_scale(self):
        self.a[5][0] = 0
        self.bad()

    def test_clip(self):
        self.a[-1] = True
        w = store.World(self.d)
        self.assertEqual(w.summary["suppressed_paths"], {"clipped": 1})
        self.assertEqual(query.find(w)["matched"], 1)

    def test_xref(self):
        self.z[4] = True
        w = store.World(self.d)
        self.assertEqual(query.find(w)["matched"], 0)
        self.assertNotIn("3", w.unplaced)

    def test_dynamic(self):
        self.z[5] = True
        self.assertEqual(query.find(world(self.d))["matched"], 0)

    def test_duplicate(self):
        self.a[0] = "B"
        self.bad()

    def test_invalid_marker(self):
        self.d["sha256"] = "a" * 63
        self.bad()

    def test_unsupported(self):
        self.d["version"] = "AC1200"
        self.bad()

    def test_invalid_normal(self):
        self.a[7] = [0, 1, 1]
        self.bad()

    def test_nan(self):
        self.a[4][0] = math.nan
        self.bad()

    def test_identity(self):
        self.d["blocks"][1][0] = "1"
        self.bad()

    def test_layout(self):
        self.d["spaces"][0][2] = True
        self.bad()

    def test_total(self):
        self.d["total"] = 0
        self.bad()

    def test_unexpected_slot(self):
        self.d["native"][1][2] = "TCH_PIPE"
        self.bad()

    def test_loop(self):
        z = cp(self.a)
        z[0] = "F"
        z[1] = "3"
        self.d["inserts"].append(z)
        self.z[6] = self.z[8] = 2
        self.d["total"] += 1
        self.bad()

    def test_max_depth(self):
        with patch.object(store, "MAX_HOPS", 0):
            self.bad()

    def test_limit(self):
        with patch.object(store, "MAX_INSTANCES", 2):
            self.bad()

    def test_no_cell_collapse(self):
        self.a[8] = 3
        self.bad()

    def test_cell_pitch(self):
        self.a[8] = 3
        self.a[10] = 20
        self.a[5] = [2, 3, 4]
        self.a[6] = math.pi / 2
        w = world(self.d)
        r = query.find(w, conditions=dict(via="A"))
        self.assertEqual(r["matched"], 3)
        self.assertEqual(r["items"][2]["points"]["PT0"], [54, 7, 18])
        self.assertEqual(len({t["identity_sha256"] for t in r["items"]}), 3)

    def test_inherited_layer(self):
        w = world(self.d)
        self.assertEqual(query.find(w, conditions={"layer": "X"})["matched"], 2)
        self.assertEqual(query.find(w, conditions={"layer": "0"})["matched"], 0)

    def test_lookup(self):
        w = world(self.d)
        r = query.find(w, "model", dict(tag="AB", point=[101.0, 7.0], radius=0.001))
        self.assertEqual(r["matched"], 1)
        self.assertEqual(r["items"][0]["path"][0]["insert"], "A")

    def test_point(self):
        self.assertRaises(
            ValueError, query.find, world(self.d), "paper", {"point": [0, 0], "radius": 1000}
        )

    def test_unknown_arg(self):
        self.assertRaises(ValueError, query.find, world(self.d), "model", {"write": True})

    def test_unknown_scope(self):
        self.assertRaises(ValueError, query.find, world(self.d), "all", {})

    def test_page(self):
        self.assertRaises(ValueError, query.find, world(self.d), "model", {}, False, 1)

    def test_selection(self):
        w = world(self.d)
        self.assertEqual(query.read(w, "d")["status"], "needs_choice")
        self.assertEqual(query.read(w, "e")["status"], "not_in_selected_scope")
        self.assertEqual(query.read(w, "e", "unplaced")["status"], "definition_only")

    def test_cross_domain(self):
        w = world(self.d)
        q = query.find(w, "model")["items"][0]
        self.assertRaises(ValueError, query.read, w, "D", "paper", q["identity_sha256"])

    def test_cross_version(self):
        w = world(self.d)
        q = query.find(w, "model")["items"][0]
        w.key = "c" * 64
        self.assertRaises(ValueError, query.read, w, "D", "model", q["identity_sha256"])

    def test_hints(self):
        w = world(self.d)
        q = query.find(w, "model")["items"][1]
        r = query.read(w, "D", "model", q["identity_sha256"])
        self.assertEqual(r["projected_interface_hints"]["4"]["point"], [200, 5, 6])
        self.assertTrue(r["owner_definition_shared"])

    def test_pin_bridge(self):
        with patch.object(store, "PIN", "e" * 64):
            self.assertRaises(ValueError, store.check, (FIX / "fixture.dwg").as_posix(), DIGEST)

    def test_input_file(self):
        self.assertRaises(ValueError, store.check, "CAD_WORKFLOW_ROOT/inbox/../bad.dwg", DIGEST)

    def test_bounds(self):
        self.assertRaises(ValueError, g.placement, self.a, self.z[2], 0, 1)

    def test_synthetic_cad(self):
        x = fixture()
        self.assertEqual(x["autocad_verified"], 6)
        self.assertEqual(x["independent_dxf"], 13)

    def test_count(self):
        self.assertEqual(len(bridge.READ), 7)


class Match(unittest.TestCase):
    def setUp(self):
        self.a = {"1": (0, 0, 3), "2": (2, 0, 3), "3": (0, 5, 3)}
        self.b = {str(int(k) + 3): align.shift(v, (300, 200, 0)) for k, v in self.a.items()}

    def test_unique(self):
        m = align.vote(self.a, self.b)
        self.assertEqual(m[0][1]["count"], 3)
        self.assertTrue(m[0][1]["non_collinear"])

    def test_collinear(self):
        self.a["3"] = (4, 0, 3)
        self.b["6"] = (304, 200, 3)
        self.assertFalse(align.vote(self.a, self.b)[0][1]["non_collinear"])

    def test_z_not_xy(self):
        self.b["6"] = (300, 205, 8)
        self.assertFalse(align.vote(self.a, self.b))

    def test_repeated(self):
        self.b["7"] = self.b["4"]
        self.assertFalse(align.vote(self.a, self.b))

    def test_tie(self):
        self.b.update({str(int(k) + 6): align.shift(v, (5000, 0, 0)) for k, v in self.a.items()})
        self.assertGreaterEqual(len(align.vote(self.a, self.b)), 2)

    def test_not_by_value(self):
        a = dict(
            kind="duct", geometry=dict(START=[0, 0, 0], END=[5, 4, 1]), ports={}, fields={"R2": 500}
        )
        b = cp(a)
        b["fields"]["R2"] = 200
        m, no = align.mapping({"A": a}, {"B": b}, [0, 0, 0])
        self.assertEqual(m["A"][0], "B")
        self.assertEqual(align.differences(a, b, m)[0][0]["model"], 200)
        self.assertFalse(no)

    def test_share(self):
        a = dict(kind="terminal", geometry=dict(PT0=[10, 10, 1]))
        m, no = align.mapping({"A": a, "C": a}, {"B": a}, [0, 0, 0])
        self.assertFalse(m)
        self.assertEqual(no["A"], "shared_candidate")

    def test_many(self):
        a = dict(kind="terminal", geometry=dict(PT0=[10, 10, 1]))
        m, no = align.mapping({"A": a}, {"B": a, "C": a}, [0, 0, 0])
        self.assertFalse(m)
        self.assertEqual(no["A"], "ambiguous_geometry")

    def test_port(self):
        a = dict(fields={}, ports={"1": "FD"})
        b = dict(fields={}, ports={"1": "FE", "2": "FF"})
        self.assertEqual(
            [v["state"] for v in align.differences(a, b, {})[1]], ["unmapped_neighbor", "only_model"]
        )


def synthetic(value=120.0, label=False, extra=False):
    # Minimal bit fragments for the mask only; never serialized into a DWG.
    def enc(bits):
        padded = bits.ljust((len(bits) + 7) // 8 * 8, "0")
        return base64.b64encode(int(padded, 2).to_bytes(len(padded) // 8, "big")).decode()

    def text(s):
        return "01" + format(len(s), "08b") + "".join(format(x, "08b") for x in s.encode("utf-16le"))

    b = issues.family.HEADER.ljust(86 if label else 102, "0")
    t = text(issues.codec.BEGIN) + text("S1" if label else "R27")
    if label:
        b += "01" + format(8, "08b")
        t += text(value)
    else:
        b += "01" + format(5, "08b") + "00" + "".join(format(x, "08b") for x in struct.pack("<d", value))
    b += ("1" if extra else "0") + "0010100"
    t += text(issues.codec.END)
    t = t.ljust((len(t) + 7) // 8 * 8, "0")
    return (
        "A",
        issues.codec.DIM if label else issues.family.DUCT,
        "X",
        len(b),
        enc(b),
        0,
        "",
        len(t),
        enc(t),
    )


class Projection(unittest.TestCase):
    def test_policy(self):
        self.assertEqual(issues.parse("核对新风尺寸标注冲突"), dict(kind="dimension", system="新风"))

    def test_unsupported(self):
        self.assertRaises(ValueError, issues.parse, "请永久清理旧图")

    def test_no_command(self):
        self.assertRaises(ValueError, issues.parse, "查询盘管风量差异\n_.QUIT")

    def test_extra(self):
        self.assertRaises(ValueError, issues.parse, dict(kind="flow", action="save"))

    def test_wrong_system(self):
        self.assertRaises(ValueError, issues.parse, dict(kind="flow", system="回风"))

    def test_bad_box(self):
        self.assertRaises(ValueError, issues.window, None, {"title": "X", "relative_box": [1, 2, 2, 1]})

    def test_ambiguous_title(self):
        w = world(sample())
        w.model = "3"
        w.groups["3"] = ["D", "E"]
        w.objects["D"]["kind"] = "drawing_name"
        w.objects["D"]["fields"]["title"] = "X"
        w.objects["E"] = cp(w.objects["D"])
        self.assertRaises(ValueError, issues.window, w, dict(title="X", relative_box=[0, 0, 50, 50]))

    def test_allocation(self):
        t = [dict(handle=k, R27=1) for k in "BAC"]
        r = {h: dict(geometry=dict(PT0=[n, 0, 0])) for n, h in enumerate("ABC")}
        a = issues.allocate(r, t, 1.0)
        self.assertEqual(a, {"A": 0.3334, "B": 0.3333, "C": 0.3333})

    def test_invalid_tie(self):
        v = dict(geometry={"PT0": [1, 2, 0]})
        self.assertRaises(
            ValueError, issues.allocate, {"A": v, "B": v}, [dict(handle=h, R27=1) for h in "AB"], 1.0
        )

    def test_wrong_ticket(self):
        self.assertRaises(ValueError, issues.restore, {}, [], "preserve_section")

    def test_duplicate_choice(self):
        self.assertRaises(
            ValueError, issues.select, None, None, None, ["0" * 64] * 2, "preserve_section"
        )

    def test_no_choice(self):
        self.assertRaises(ValueError, issues.select, None, None, None, [], "preserve_section")

    def setUp(self):
        self.a = SimpleNamespace(
            key="a" * 64,
            version="AC1032",
            units="Unitless",
            structure_hash="test",
            streams={"A": synthetic()},
            records={"A": "x", "B": "y"},
            objects={"A": dict(fields={"R27": 120}), "B": dict(fields={"R27": 30})},
        )
        self.b = cp(self.a)
        self.b.key = "b" * 64
        self.b.records["A"] = "new"
        self.b.streams["A"] = synthetic(130.0)
        self.b.objects["A"]["fields"]["R27"] = 130
        self.hs = {"heads": {"A": "B"}}
        self.plan = dict(
            source_sha256=self.a.key,
            status="simulation_only",
            projection=[dict(handle="A", field="R27", before=120, after=130)],
            review_sha256="d" * 64,
        )

    def audit(self):
        return issues.audit(self.a, self.hs, self.plan, self.b, self.hs)

    def test_positive_in_memory(self):
        r = self.audit()
        self.assertTrue(r["selected_projection_matches"])
        self.assertFalse(r["can_release"] or r["verified_reopen"])

    def test_target_unmapped(self):
        self.b.streams["A"] = synthetic(130.0, extra=True)
        r = self.audit()
        self.assertFalse(r["selected_projection_matches"])
        self.assertEqual(r["extra_in_selected_streams"], ["A"])

    def test_unrounded(self):
        self.b.streams["A"] = synthetic(130.0000001)
        self.assertEqual(self.audit()["unconfirmed_target_streams"], ["A"])

    def test_missing_stream(self):
        del self.b.streams["A"]
        self.assertFalse(self.audit()["selected_projection_matches"])

    def test_raw_text(self):
        a, b = "320×120mm|||", "320×250mm|||"
        self.assertEqual(
            issues.masked(synthetic(a, True), "S1", a), issues.masked(synthetic(b, True), "S1", b)
        )
        self.assertNotEqual(
            issues.masked(synthetic(a, True), "S1", a), issues.masked(synthetic(b, True, True), "S1", b)
        )

    def test_target_type(self):
        self.assertRaises(ValueError, issues.masked, synthetic(), "S1", "120")

    def test_shortened(self):
        self.assertNotEqual(
            issues.masked(synthetic("A", True), "S1", "A"),
            issues.masked(synthetic("AA", True), "S1", "AA"),
        )

    def test_skipped(self):
        self.b.records["A"] = "x"
        self.assertFalse(self.audit()["selected_projection_matches"])

    def test_other(self):
        self.b.records["B"] = "changed"
        self.assertEqual(self.audit()["unexpected_count"], 1)

    def test_other_field(self):
        self.b.objects["A"]["fields"]["S5"] = "new"
        self.assertFalse(self.audit()["selected_projection_matches"])

    def test_geometry(self):
        self.b.structure_hash = "moved"
        self.assertIn("structure_or_line_changed", self.audit()["issues"])

    def test_links(self):
        r = issues.audit(self.a, self.hs, self.plan, self.b, {"heads": {}})
        self.assertFalse(r["selected_projection_matches"])

    def test_scope(self):
        self.b.units = "Millimeters"
        self.assertRaises(ValueError, self.audit)

    def test_unread(self):
        del self.b.objects["A"]
        self.assertEqual(self.audit()["unread"], ["A"])

    def test_unknown(self):
        self.plan["status"] = "blocked"
        self.assertRaises(ValueError, self.audit)


if __name__ == "__main__":
    unittest.main()
