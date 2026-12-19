# ruff: noqa: E402
"""Only in-memory failures. No modified drawings, application launches or writable calls."""

import base64
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools", str(HERE)]
from check_real import validate, B, K, G
from t30_resave import codec as c, store, query, compare, bridge
from t30_disk import evidence


class Disk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        validate()
        store.stamp(B.as_posix(), K)
        raw = store.raw_placement(B, K)
        store.stamp(B.as_posix(), K)
        cls.by = {r[0]: r for r in raw["selected"]}
        assert raw["sha256"] == K and len(cls.by) == 9092

    @classmethod
    def tearDownClass(cls):
        validate()

    def val(self, h):
        return c.decode(self.by[h])

    def bad(self, h, pos, bit):
        q = list(self.by[h])
        d = bytearray(base64.b64decode(q[pos]))
        d[bit // 8] ^= 128 >> (bit % 8)
        q[pos] = base64.b64encode(d).decode()
        self.assertRaises((ValueError, IndexError, KeyError), c.decode, q)

    def test_named_empty_slots(self):
        v = self.val("23AA8")
        self.assertEqual(v["ports"], {})
        self.assertEqual(v["fields"]["R2"], 400)

    def test_distinguish_hard_pointers(self):
        d = self.val("24CFC")
        self.assertEqual(d["other_references"], ["24ECB", "24ECC"])
        self.assertEqual(d["ports"], {"1": "24CF9"})

    def test_aux_not_port(self):
        v = self.val("56408")
        self.assertEqual(v["ports"], {})
        self.assertEqual(v["auxiliary"], ["4672F", "46735"])

    def test_preceding_zeros(self):
        v = self.val("64B5A")
        self.assertEqual(v["ports"], {"3": "64B5C"})
        self.assertEqual(v["auxiliary"], ["64B5C", "64BF8"])

    def test_duct_geometry(self):
        v = self.val("2446A")
        self.assertEqual(v["geometry"]["START"], [479461.882263, 438964.985699, 3500])
        self.assertEqual(v["fields"]["R27"], 848)

    def test_interface_identity(self):
        tips = self.val("56408")["interface_hints"]
        self.assertEqual(
            [x["name"] for x in tips.values()], ["冷凝水口", "冷水供水口", "冷水回水口", "风管方接口"]
        )
        self.assertEqual(tips["2"]["xyz"], [821338.4269, 427900.4791, 4067.2])

    def test_not_dn_value(self):
        p = self.val("4672F")
        self.assertEqual(p["fields"]["DN_LABEL"], "DN20")
        self.assertNotIn("DNDIAMETER", p["fields"])
        self.assertEqual(p["ports"], {"1": "46785", "2": "563FC"})

    def test_read_dimension(self):
        r = self.val("55E68")
        self.assertEqual(r["fields"]["S1"], "320×120mm|||")
        self.assertEqual(r["ports"], {})

    def test_ambiguous_new_class(self):
        row = deepcopy(self.by["24463"])
        row[1] = "TCH_DBHEQUIPMENT"
        self.assertRaises(ValueError, c.decode, row)

    def test_empty_map(self):
        v = deepcopy(self.by["55E68"])
        v[7:] = [0, ""]
        self.assertRaises(ValueError, c.decode, v)

    def test_bad_reference_prefix(self):
        self.assertRaises(
            ValueError,
            c.ports_for,
            c.EQUIP,
            "B",
            [("IdCNT1", 19)],
            [(5, "2"), (4, "1"), (5, "3"), (5, "4"), (4, "B")],
            8,
        )

    def test_invalid_water_count(self):
        self.bad("45A91", 4, 41)

    def test_duct_duplicate_axis(self):
        self.bad("2446A", 4, self.by["2446A"][3] - 468 + 36 + 55)

    def test_mixed_tag(self):
        v = list(self.by["55E68"])
        v[1] = "TCH_PIPE"
        self.assertRaises(ValueError, store.identify, v)

    def test_reused_slot(self):
        self.assertRaises(ValueError, c.ports_for, c.DUCT, "D", [("IdCNT1", 19)], [(4, "D")], 1)

    def test_missing_input(self):
        self.assertRaises(ValueError, c.decode, [])

    def test_invalid_handle(self):
        ob = list(self.by["24463"])
        ob[0] = "0"
        self.assertRaises(ValueError, c.decode, ob)


def case(h, which):
    def run(self):
        sample = self.by[h]
        if which == "rejected":
            self.assertRaises(ValueError, c.decode, sample)
        elif which == "tag":
            self.bad(h, 4, 0)
        elif which == "link":
            self.bad(h, 6, 0)
        elif which == "tail":
            self.bad(h, 4, sample[3] - 1)
        else:
            q = list(sample)
            q[int(which)] = q[int(which)][:-4]
            self.assertRaises(ValueError, c.decode, q)

    return run


for handle in ["55E68", "59E20", "2446A", "24467", "24CFC", "45A78", "45A91", "4C0EA", "56405"]:
    for which in ["tag", "link", "4", "6", "8"] + ([] if handle in ("59E20", "45A91") else ["tail"]):
        setattr(Disk, "test_fault_" + handle + "_" + which, case(handle, which))
for handle in ["2EDB4", "24235", "2F1A2", "251DF", "46F6B", "47D7C", "47D7D", "49803"]:
    setattr(Disk, "test_unknown_" + handle, case(handle, "rejected"))


def pipe(h, xyz, svc="空冷供水", slot="1"):
    return dict(
        handle=h,
        kind="pipe",
        fields=dict(SYSTYPE=svc, DN_LABEL="DN25"),
        geometry=dict(START=xyz, END=[0, 20, 0]),
        ports={slot: "D"},
        auxiliary=[],
        other_references=[],
    )


def sample(rows):
    return SimpleNamespace(top=rows, meta=lambda: dict(sha256=K))


class Behavior(unittest.TestCase):
    def setUp(self):
        self.device = dict(
            handle="B",
            kind="fcu",
            fields=dict(S5="TEST"),
            ports={},
            auxiliary=["A"],
            interface_hints={"2": dict(name="冷水供水口", xyz=[0, 0, 0])},
        )
        self.rows = {"A": pipe("A", [0, 0, 0]), "B": self.device}

    def water(self):
        return query.water(sample(self.rows), "B")

    def test_near_not_port(self):
        v = self.water()
        self.assertEqual(v["candidates"]["2"]["state"], "one_close")
        self.assertFalse(v["connection_proved"])
        self.assertFalse(v["relationships"][0]["pipe_auxiliary"])
        self.assertEqual(v["relationships"][0]["device_slots"], [])

    def test_multi_same_endpoint(self):
        self.rows["C"] = pipe("C", [0, 0, 0])
        o = self.water()["candidates"]["2"]
        self.assertEqual(o["state"], "multiple_close")
        self.assertEqual(len(o["nearest"]), 2)

    def test_far_wrong_service(self):
        self.rows["A"]["fields"]["SYSTYPE"] = "空冷回水"
        self.assertEqual(self.water()["candidates"]["2"]["state"], "no_pipe")

    def test_outside_set(self):
        self.device["auxiliary"].append("D")
        self.assertEqual(self.water()["unlinked_auxiliary"], ["D"])

    def test_reverse_only(self):
        self.device["auxiliary"] = []
        self.rows["A"]["auxiliary"] = ["B"]
        q = self.water()["relationships"][0]
        self.assertTrue(q["pipe_auxiliary"])
        self.assertFalse(q["device_auxiliary"])

    def test_refuse_duct(self):
        self.device["kind"] = "duct"
        self.assertRaises(ValueError, self.water)

    def test_endpoint_not_projection(self):
        self.rows["A"]["geometry"]["START"] = [0, -20, 0]
        o = self.water()["candidates"]["2"]
        self.assertEqual(o["state"], "not_close")
        self.assertEqual(o["nearest"][0]["gap"], 20)

    def test_gap_z_only(self):
        self.rows.pop("B")
        self.rows["D"] = dict(
            handle="D", kind="pipe_fitting", ports={"1": "A"}, geometry={"PT0": [0, 0, 4300]}
        )
        evidence.connect(self.rows)
        q = query.gap_rows(sample(self.rows))
        self.assertEqual(len(q), 1)
        self.assertEqual(q[0]["delta"], [0, 0, 4300])
        self.assertEqual(q[0]["members"], ["A", "D"])

    def test_no_reverse_no_gap_claim(self):
        self.rows.pop("B")
        self.rows["D"] = dict(handle="D", kind="pipe_fitting", ports={}, geometry={"PT0": [0, 0, 4300]})
        evidence.connect(self.rows)
        self.assertEqual(query.gap_rows(sample(self.rows)), [])

    def test_fields_diff(self):
        for key in compare.PARTS:
            self.assertIn(key, compare.changes({key: None}, {}))
            self.assertIn(key, compare.changes({key: {"x": 3}}, {key: {"x": 4}}))
            self.assertNotIn(key, compare.changes({key: [1]}, {key: [1]}))

    def test_unit_mismatch(self):
        x = SimpleNamespace(
            profile="map32", key=G, frame=SimpleNamespace(model="2", units="Millimeters")
        )
        y = SimpleNamespace(profile="resaved", key=K, frame=SimpleNamespace(model="2", units="Unitless"))
        self.assertRaises(ValueError, compare.compare, x, y, "summary", None, 0, 10)

    def test_family_mismatch(self):
        x = SimpleNamespace(
            profile="map32", key=G, frame=SimpleNamespace(model="2", units="Unitless", key=G, family="a")
        )
        y = SimpleNamespace(
            profile="resaved",
            key=K,
            frame=SimpleNamespace(model="2", units="Unitless", key=K, family="b"),
        )
        self.assertRaises(ValueError, compare.compare, x, y, "summary", None, 0, 10)

    def test_not_same_lineage(self):
        with patch.object(store, "stamp", side_effect=AssertionError("no file access")):
            self.assertRaises(ValueError, bridge.t30_resave_compare, "a", G, "b", K, False)

    def test_same_bytes_refused(self):
        self.assertRaises(ValueError, bridge.t30_resave_compare, "a", G, "b", G, True)

    def test_readback_race(self):
        s = SimpleNamespace(path=Path("a"), w=SimpleNamespace(key=K))
        with patch.object(store, "stamp", return_value=Path("b")):
            self.assertRaises(ValueError, store.finish, {}, ("test", s))

    def test_caller_cannot_mutate_cache(self):
        x = {"items": [{"before": 1}]}
        r = store.finish(x)
        r["items"][0]["before"] = 0
        self.assertEqual(x["items"][0]["before"], 1)

    def test_cost_limit(self):
        self.assertRaises(ValueError, store.finish, {"value": "x" * 480100})

    def test_zero_false_and_float_pages(self):
        for a, b in [(0, False), (True, 1), (0, 0), (0, 33), (-1, 2), (0, 3.5), (600001, 2)]:
            self.assertRaises(ValueError, store.page, a, b)

    def test_no_unscoped_match(self):
        self.assertRaises(ValueError, query.read, sample(self.rows), None, None, None, None, None, 0, 1)

    def test_empty_response_ambiguous(self):
        self.assertEqual(store.paged([], 0, 1), {"matched": 0, "next_offset": None, "items": []})

    def test_excess_scope(self):
        self.assertRaises(ValueError, query.plan.explicit, ["A"] * 33)

    def test_duplicate_handle(self):
        self.assertRaises(ValueError, query.plan.explicit, ["a", "A"])

    def test_no_control_fields(self):
        for func in bridge.READ:
            import inspect

            self.assertFalse(
                set(inspect.signature(func).parameters)
                & {"expected_pid", "confirmation", "operation", "command", "change", "save", "job_id"}
            )


if __name__ == "__main__":
    unittest.main(verbosity=1)
