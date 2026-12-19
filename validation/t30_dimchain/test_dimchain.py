import os
# ruff: noqa: E402
"""Pure synthetic layout, ownership, orientation, ambiguity and source-only field tests."""

from pathlib import Path
from types import SimpleNamespace as NS
import base64
import struct
import math
import unittest
import sys

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent if HERE.name == "test" else E / "tools"), str(E / "tools")]
from t30_dimchain import core, primitive as p, reader, bridge
from t30_disk.codec import Bits


def encoded(s):
    n = len(s)
    blob = int(s + "0" * (-n % 8), 2).to_bytes((n + 7) // 8, "big")
    return Bits(base64.b64encode(blob).decode("ascii"), n, True)


def short(n):
    return "10" if n == 0 else "01" + format(n, "08b")


def real(x):
    return "".join(format(v, "08b") for v in struct.pack("<d", x))


def number(x):
    return "10" if x == 0 else "00" + real(x)


def chain(
    lengths=(2000, 3000),
    angle=0,
    offset=2,
    flag=128,
    indices=(),
    literals=(),
    ending="10",
    aux=(12, 34),
):
    s = (
        number(angle)
        + number(offset)
        + short(len(lengths))
        + "".join(number(n) for n in lengths)
        + short(flag)
    )
    if flag != 128:
        s += short(len(indices))
    for i in indices:
        s += short(i)
        if flag == 130:
            s += real(aux[0]) + real(aux[1])
    return p.source_chain(encoded(s + ending), [100.0, 200.0, 0.0], list(literals))


def stub(rows):
    props = {
        h: dict(kind="terminal", geometry=dict(PT0=pt), fields=dict(S3=service))
        for h, o, pt, service in rows
    }
    layers = {h: (o, "TCH_DBHEQUIPMENT", "风口", False) for h, o, pt, service in rows}
    return NS(rows=props, w=NS(headers=layers))


class Projection(unittest.TestCase):
    def test_direct_x(self):
        self.assertEqual(chain()["points_xy"], [[100, 200], [2100, 200], [5100, 200]])

    def test_negative_y(self):
        for angle in (-math.pi / 2, 1.5 * math.pi):
            self.assertEqual(chain(angle=angle)["points_xy"][-1], [100, -4800])

    def test_oblique_rejected(self):
        for angle in (math.pi, math.pi / 2, 0.001, 1.5 * math.pi + 1e-7):
            self.assertRaises(ValueError, chain, angle=angle)

    def test_sparse_indexes(self):
        r = chain(lengths=[400, 450, 500], flag=132, indices=[2, 0], literals=["550", "400"])
        self.assertEqual([v["literal"] for v in r["segments"]], ["400", None, "550"])
        self.assertEqual(r["segments"][2]["interval_minus_literal"], -50)

    def test_count_and_tail(self):
        for args in [
            dict(ending=""),
            dict(ending="1000"),
            dict(ending="01"),
            dict(lengths=[]),
            dict(lengths=[55] * 6),
            dict(lengths=[55] * 8),
            dict(offset=0),
            dict(flag=126),
        ]:
            self.assertRaises(ValueError, chain, **args)

    def test_invalid_real_input(self):
        for length in (0, -1, -30, math.inf, math.nan, 1e9):
            self.assertRaises(ValueError, chain, lengths=[length])

    def test_duplicate_indexes(self):
        for ix in [[1, 1], [1, 2], [2, 0]]:
            self.assertRaises(ValueError, chain, flag=132, indices=ix, literals=["40", "50"])

    def test_count_mismatch(self):
        for ix, txt in [([], []), ([1], []), ([1], ["4", "5"])]:
            self.assertRaises(ValueError, chain, flag=132, indices=ix, literals=txt)

    def test_auxiliary_not_length(self):
        obj = chain(flag=130, indices=[0], aux=(100.1, 350.2))
        self.assertEqual(obj["aux_xy"], [[100.1, 350.2]])
        self.assertIsNone(obj["segments"][0]["literal"])
        self.assertRaises(ValueError, chain, flag=130, indices=[0], aux=(math.nan, 10))

    def test_shifted_order(self):
        sig = format(int("0215", 16), "016b")
        head = encoded("000011100001010110" + sig + number(500.2) + number(0) + number(600.4))
        pt, f, k = p.header(head, p.DIM, True)
        self.assertEqual(pt, [600.4, 500.2, 0])
        self.assertIsNone(f)
        self.assertEqual(head.pos, 168)

    def test_source_header(self):
        m = (
            "0000100000"
            + real(100)
            + format(int("80201", 16), "020b")
            + number(33.4)
            + number(55.5)
            + number(0)
        )
        b = encoded(m)
        self.assertEqual(p.header(b, p.DIM, False), ([33.4, 55.5, 0], 100, 0))
        self.assertRaises(ValueError, p.header, encoded(m), p.TEXT, False)

    def test_source_unknown_factor(self):
        m = (
            "0000100000"
            + real(133.0)
            + format(int("80241541640D0102", 16), "064b")
            + number(33.4)
            + number(55.5)
            + number(0)
        )
        self.assertRaises(ValueError, p.header, encoded(m), p.MTEXT, False)

    def test_opaque_not_interpreted(self):
        b = encoded("0" * 168)
        b.pos = 168
        z = ["ÌÍ" * v for v in (3, 20, 21, 3, 23, 5, 3)]
        result = p.saved_shape(b, z, [])
        self.assertEqual(result["shape_count_hint"], 1)
        for k in ["angle_rad", "offset_raw", "segments", "points_xy", "attachment_indices", "flags"]:
            self.assertIsNone(result[k])
        z[-1] += "ÌÍ"
        self.assertRaises(ValueError, p.saved_shape, b, z, [])

    def test_ambiguous_extension(self):
        b = encoded("0" * 168 + real(10) + real(11))
        b.pos = 168
        self.assertRaises(ValueError, p.saved_shape, b, [], ["100"])

    def test_suffix_identity(self):
        self.assertRaises(ValueError, p.text, encoded("01"), p.TEXT, False, ["a"], True, 1, [(5, "A")])
        self.assertRaises(
            ValueError,
            p.text,
            encoded("01"),
            p.MTEXT,
            True,
            ["ÌÍ", "X"] + ["ÌÍ"] * 6,
            True,
            0,
            [(5, "A"), (4, "0"), (4, "0")],
        )


class Scope(unittest.TestCase):
    def setUp(self):
        self.terms = [
            ("1", "A", [10, 10, 4100], "送风"),
            ("2", "A", [510, 10, 4200], "回风"),
            ("3", "B", [10, 10, 4100], "送风"),
        ]
        self.grid = core.Grid(stub(self.terms))
        self.layer = "DUCT-送风标注"

    def test_distinct_owner(self):
        q = self.grid.test("B", [10, 10], self.layer)
        self.assertEqual(len(q["hits"]), 1)
        self.assertEqual(q["hits"][0]["handle"], "3")

    def test_distance_and_roundoff(self):
        self.assertEqual(self.grid.test("A", [9.99, 10.01], self.layer)["match"], "unique_xy")
        self.assertEqual(self.grid.test("A", [10.11, 10.11], self.layer)["match"], "no_xy")

    def test_no_crossing_bind(self):
        self.assertEqual(self.grid.test("A", [200, 10], self.layer)["match"], "no_xy")

    def test_xy_not_z(self):
        v = core.segment(
            dict(stored_interval=500),
            self.grid.test("A", [10, 10], self.layer),
            self.grid.test("A", [510, 10], self.layer),
        )
        self.assertEqual(v["terminal_pair"], ["1", "2"])
        self.assertEqual(v["terminal_xy_distance"], 500)
        self.assertFalse(v["terminal_z_equal"])
        self.assertFalse(v["service_match"])

    def test_do_not_pick_by_service(self):
        grid = core.Grid(stub(self.terms + [("4", "A", [10, 10, 1200], "回风")]))
        q = grid.test("A", [10, 10], self.layer)
        self.assertEqual(q["match"], "multiple_xy")
        self.assertIsNone(
            core.segment(dict(stored_interval=500), q, grid.test("A", [510, 10], self.layer))[
                "terminal_pair"
            ]
        )

    def test_same_terminal(self):
        v = self.grid.test("A", [10, 10], self.layer)
        self.assertIsNone(core.segment(dict(stored_interval=500), v, v)["terminal_pair"])

    def test_crowded(self):
        grid = core.Grid(stub([(format(i + 1, "X"), "A", [11, 20, 10], "回风") for i in range(65)]))
        self.assertRaises(ValueError, grid.test, "A", [11, 20], self.layer)

    def test_pair_coverage(self):
        x = dict(
            handle="B",
            dxf_class=p.DIM,
            anchor=[1, 2, 3],
            layer="A",
            owner="B",
            hidden=False,
            scope="model",
            supported=True,
            literals=["4"],
            reference_handle="C",
            alternate_header=False,
            aux_xy=[],
            segments=[99],
        )
        self.assertEqual(core.compare_one(x, x | dict(segments=None))["state"], "same_selected_fields")
        self.assertEqual(core.compare_one(x, x | dict(anchor=[1, 4, 3]))["keys"], ["anchor"])
        self.assertEqual(core.compare_one(x, x | dict(supported=False))["state"], "unverified")
        self.assertEqual(core.compare_one(x, x | dict(owner="D"))["state"], "identity_change")
        self.assertEqual(core.compare_one(None, x)["state"], "added")

    def test_pair_guard(self):
        self.assertRaises(ValueError, bridge.t30_dimchain_compare, "a", "a" * 64, "b", "b" * 64, 1)
        self.assertRaises(ValueError, bridge.t30_dimchain_compare, "a", "a" * 64, "b", "a" * 64, True)

    def test_integrity(self):
        reader.require_parent()
        self.assertEqual(len(bridge.READ), 4)
        self.assertRaises(ValueError, reader.check, reader.RELEASE, "1" * 64)
        self.assertRaises(ValueError, reader.pairs, [("n", 1), ("n", 2)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
