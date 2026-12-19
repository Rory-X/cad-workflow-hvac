# ruff: noqa: E402
"""Controlled synthetic faults and read-only DWG fixtures; no installed action called."""

from pathlib import Path
from copy import deepcopy as cp
import sys
import unittest
import math
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools"]
from t30_labels import links, store, check, impact, schedule, bridge, family, evaluate
from t30_local.model import fingerprint
from t30_engine import versions
from t30_disk import store as disk


def pair():
    a = ["AA", store.TAG, "DUCT-送风标注", 64, True, True, ["BB"], [["BB", store.DUCT]]]
    b = ["BB", store.DUCT, "DUCT-送风管", 64, True, True, ["AA"], [["AA", store.TAG]]]
    rows = {}
    for item, kind, fields, geometry in [
        (
            a,
            "hvac_dimension",
            dict(S0="DV_WIDTH0×DV_HEIGH0|||", S1="500×200|||"),
            dict(PT6=[500.0, 400.0, 0.0], PT7=[600.0, 0.0, 0.0]),
        ),
        (
            b,
            "duct",
            dict(I0=0, R2=500, R3=200, S3="送风", R27=700),
            dict(START=[0.0, 0.0, 0.0], END=[2000.0, 0.0, 0.0]),
        ),
    ]:
        h, cl, layer = item[:3]
        rows[h] = dict(
            handle=h,
            dxf_class=cl,
            layer=layer,
            kind=kind,
            geometry=geometry,
            fields=fields,
            layout_tag=20,
            ports={},
            links=[],
            warnings=[],
            inferred={},
        )
    s = dict(
        sha256="a" * 64,
        units="Unitless",
        version="AC1015",
        top=10,
        other_classes={},
        unmapped_selected=0,
    )
    return dict(summary=s, rows=rows, unsupported={}), dict(s, items=[a, b])


class Pairs(unittest.TestCase):
    def setUp(self):
        self.d, self.p = pair()
        self.a, self.b = self.p["items"]
        self.f = self.d["rows"]["AA"]
        self.duct = self.d["rows"]["BB"]

    def book(self):
        return store.join(self.d, self.p)

    def one(self):
        return links.details(self.book(), "AA")

    def proposal(self):
        return links.preview(self.book(), "AA", [630, 200])

    def blocked(self):
        self.assertIsNone(self.proposal()["proposal"])

    def test_known(self):
        self.assertTrue(self.one()["preview_supported"])
        self.assertEqual(self.proposal()["proposal"]["S1_after"], "630×200|||")

    def test_reverse(self):
        self.assertEqual(links.links(self.book(), "bb")["items"], [self.one()])

    def test_unknown(self):
        self.assertRaises(ValueError, links.links, self.book(), "cc")

    def test_no_affinity(self):
        self.b[6:] = [[], []]
        self.a[6:] = [[], []]
        self.assertEqual(self.one()["axis_only"]["state"], "values_agree")
        self.assertEqual(self.one()["reference"], "no_reactor")
        self.blocked()

    def test_oneway(self):
        self.b[6:] = [[], []]
        self.blocked()

    def test_reverse_oneway(self):
        self.a[6:] = [[], []]
        self.blocked()
        self.assertEqual(evaluate.sizes(self.book())[0]["one_way_candidate"], "BB")
        self.assertIsNone(evaluate.sizes(self.book())[0]["linked_duct"])

    def test_resolver_omission(self):
        self.b[7] = []
        self.blocked()

    def test_extra_foreign(self):
        self.p["items"].append(["CC", "Line", "0", 0, True, True, ["BB"], [["BB", store.DUCT]]])
        self.blocked()

    def test_ambiguous(self):
        self.b[6].append("C1")
        self.blocked()

    def test_peer_type(self):
        self.a[7][0][1] = "Line"
        self.blocked()

    def test_wrong_map(self):
        self.b[1] = "Line"
        self.assertRaises(ValueError, self.book)

    def test_outside(self):
        self.a[6:] = [["CC"], [["CC", store.DUCT]]]
        self.blocked()

    def test_loop(self):
        self.b[6:] = [["BB"], [["BB", store.DUCT]]]
        self.blocked()

    def test_repeat_handle(self):
        self.p["items"].append(self.a)
        self.assertRaises(ValueError, self.book)

    def test_repeat_peer(self):
        self.a[7] *= 2
        self.assertRaises(ValueError, self.book)

    def test_repeat_set(self):
        self.a[6] *= 2
        self.assertRaises(ValueError, self.book)

    def test_missing_header(self):
        self.p["items"].pop()
        self.assertRaises(ValueError, self.book)

    def test_wrong_sha(self):
        self.p["sha256"] = "f" * 64
        self.assertRaises(ValueError, self.book)

    def test_wrong_units(self):
        self.p["units"] = "Millimeters"
        self.assertRaises(ValueError, self.book)

    def test_wrong_layer(self):
        self.b[2] = "0"
        self.assertRaises(ValueError, self.book)

    def test_off(self):
        self.a[4] = False
        self.blocked()

    def test_noplot(self):
        self.b[5] = False
        self.blocked()

    def test_locked(self):
        self.b[3] = 4
        self.blocked()

    def test_frozen(self):
        self.a[3] = 1
        self.blocked()

    def test_stale(self):
        self.duct["fields"]["R3"] = 225
        self.assertEqual(self.one()["agreement"], "value_conflict")
        self.blocked()

    def test_round(self):
        self.duct["fields"]["I0"] = 1
        self.f["fields"]["S1"] = "%%C500|||"
        p = links.preview(self.book(), "BB", [560])
        self.assertEqual(p["proposal"]["S1_after"], "%%C560|||")

    def test_unsupported_template(self):
        self.f["fields"]["S0"] = "DV_WIDTH0×DV_HEIGH0mm,DV_THICK02|||"
        self.blocked()

    def test_text_not_command(self):
        self.f["fields"]["S1"] = "500×200|||_.SAVE"
        self.blocked()

    def test_missing_duct(self):
        self.d["unsupported"]["BB"] = self.d["rows"].pop("BB")
        self.blocked()

    def test_missing_dim(self):
        self.d["unsupported"]["AA"] = self.d["rows"].pop("AA")
        self.blocked()

    def test_vertical(self):
        self.duct["geometry"]["END"] = [0.0, 0.0, 2000.0]
        self.blocked()

    def test_wrong_z(self):
        self.f["geometry"]["PT7"][2] = 2
        self.blocked()

    def test_beyond_endpoint(self):
        self.f["geometry"]["PT7"][0] = 2500
        self.blocked()

    def test_tolerance(self):
        self.f["geometry"]["PT7"][1] = 0.15
        self.assertTrue(self.one()["preview_supported"])
        self.f["geometry"]["PT7"][1] = 0.150001
        self.blocked()

    def test_outlet_conflict(self):
        self.duct["links"] = [dict(basis="reciprocal_gap")]
        self.blocked()

    def test_bad_shape(self):
        self.assertRaises(ValueError, links.preview, self.book(), "BB", [640])

    def test_inside(self):
        self.assertIsNone(links.preview(self.book(), "AA", [900, 230])["proposal"])

    def test_unchanged(self):
        self.assertRaises(ValueError, links.preview, self.book(), "AA", [500, 200])

    def test_sizes(self):
        for value in [[True, 200], [0, 5], [-1], [999999, 2], [500.1, 160], [], ["630", 200], None]:
            self.assertRaises(ValueError, links.preview, self.book(), "AA", value)

    def test_shift(self):
        for value in [True, float("inf"), float("nan"), 0.0000001, 1e9]:
            self.assertRaises(ValueError, links.preview, self.book(), "AA", [510, 200], value)

    def test_page(self):
        self.assertRaises(ValueError, links.links, self.book(), None, -1)
        self.assertRaises(ValueError, links.links, self.book(), None, 0, 41)

    def test_immutable(self):
        a = fingerprint(self.d)
        p = links.preview(self.book(), "AA", [500, 200], 20, 30)
        self.assertEqual(p["proposal"]["points_after"]["PT7"], [620.0, 30.0, 0.0])
        self.assertEqual(fingerprint(self.d), a)
        self.assertFalse(p["can_write"] or p["can_stage"] or p["automatic_update_verified"])

    def test_overlap(self):
        x = cp(self.duct)
        x["handle"] = "CC"
        self.d["rows"]["CC"] = x
        self.p["items"].append(["CC", store.DUCT, self.b[2], 0, True, True, [], []])
        self.blocked()
        x["geometry"] = {"START": [0, 50, 0], "END": [2000, 50, 0]}
        self.assertIn(
            "projection_hits_other_axis", links.preview(self.book(), "AA", [540, 200], 0, 50)["blocking"]
        )

    def candidate(self):
        x = cp(self.book())
        x["data"]["summary"]["sha256"] = "b" * 64
        x["data"]["rows"]["BB"]["fields"]["R2"] = 630
        x["data"]["rows"]["AA"]["fields"]["S1"] = "630×200|||"
        return x

    def check(self, b):
        return check.compare(
            self.book(), b, "AA", [630, 200], 0.0, 0.0, self.proposal()["preview_sha256"]
        )

    def test_synthetic_only(self):
        r = self.check(self.candidate())
        self.assertTrue(r["readable_projection_matches"])
        self.assertFalse(r["network_verified"] or r["reopen_verified"])

    def test_forgot_text(self):
        b = self.candidate()
        b["data"]["rows"]["AA"] = self.f
        self.assertFalse(self.check(b)["readable_projection_matches"])

    def test_scope_changed(self):
        b = self.candidate()
        b["data"]["summary"]["top"] += 1
        self.assertFalse(self.check(b)["readable_projection_matches"])

    def test_extras(self):
        b = self.candidate()
        b["data"]["rows"]["FF"] = cp(self.f)
        self.assertEqual(self.check(b)["unexpected_count"], 1)

    def test_reactor_removed(self):
        b = self.candidate()
        b["heads"]["BB"]["raw_set"] = []
        self.assertFalse(self.check(b)["readable_projection_matches"])

    def test_sha(self):
        self.assertRaises(
            ValueError, check.compare, self.book(), self.candidate(), "AA", [630, 200], 0, 0, "0" * 64
        )

    def test_wrong_units_compare(self):
        b = self.candidate()
        b["data"]["summary"]["units"] = "Millimeters"
        self.assertRaises(ValueError, self.check, b)

    def test_full_no_delta(self):
        self.assertFalse(self.check(self.book())["readable_projection_matches"])

    def test_skip_32(self):
        self.duct["layout_tag"] = 32
        self.blocked()


class Layout(unittest.TestCase):
    def test_zero(self):
        self.assertRaises(ValueError, impact.fmt, 0)

    def test_frac(self):
        self.assertEqual(impact.fmt(15200.0001, True), "15,200.0001")

    def test_rate(self):
        self.assertRaises(ValueError, impact.fmt, 15200.00001)

    def test_unsupported(self):
        self.assertRaises(ValueError, store.load, "fake", "0" * 64)

    def test_runner_pin(self):
        with patch.object(store, "BRIDGE_SHA", "0" * 64):
            self.assertRaises(ValueError, store.guard)

    def test_digest_pin(self):
        with patch.object(store, "DLL_SHA", "0" * 64):
            self.assertRaises(ValueError, store.guard)

    def test_schema(self):
        self.assertEqual(len(bridge.READ), 7)
        self.assertFalse(any("apply" in f.__name__ for f in bridge.READ))

    def test_slope(self):
        s = pair()[0]["rows"]["BB"]
        s["geometry"]["START"][2] = 3
        r = schedule.arrange(s, "x", 100, [])
        self.assertIsNone(schedule.leader(s, "x", 100, [], r)["center"])

    def test_circle_box(self):
        self.assertTrue(schedule.overlap([1, 2, 3, 4], [3, 1, 4, 2]))
        self.assertFalse(schedule.overlap([1, 2, 3, 4], [4, 2, 5, 4]))

    def test_block_both(self):
        rows = pair()[0]["rows"]
        s = rows["BB"]
        x = [("AA", "text", [-10000, -10000, 10000, 10000])]
        r = schedule.arrange(s, "500×200", 50, x)
        self.assertIsNone(r["center"])
        self.assertIsNone(schedule.leader(s, "500×200", 50, x, r)["center"])

    def test_rotation(self):
        r = dict(
            point=[1, 1, 0],
            kind="text",
            text="12345",
            display=["Center", "Middle", "", 10.0, math.pi / 2, 1.0],
        )
        boxes, n = schedule.obstacles({}, dict(A=r))
        self.assertEqual(n, 0)
        self.assertGreater(boxes[0][2][3], 25)

    def test_leader(self):
        r = pair()[0]["rows"]["BB"]
        boxes = []
        bad = schedule.arrange(r, "500×300", 450, boxes)
        self.assertEqual(schedule.leader(r, "500×300", 450, boxes, bad)["state"], "leader_candidate")

    def test_units(self):
        self.assertRaises(ValueError, schedule.schedule, {}, "fake", None, 0)

    def test_root_options(self):
        self.assertRaises(ValueError, schedule.schedule, {}, "fake", None, 100, {})

    def test_raw_unseen(self):
        self.assertRaises(
            ValueError, family.decode, ["B", "TCH_DBHVACDUCT", "0", 8, "AA==", 0, "", 0, ""]
        )

    def test_unbound_profile(self):
        self.assertRaises(
            ValueError, family.build, dict(version="AC1015"), dict(summary=dict(version="AC1015"))
        )

    def test_evidence33(self):
        self.assertRaises(ValueError, evaluate.lookup, store.join(*pair()), "AB")


class Floor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.idx = disk.load(impact.H10, impact.H10_SHA)
        cls.top = versions.source(impact.H10, impact.H10_SHA)
        cls.subset = cls.top | {
            "rows": {
                h: r
                for h, r in cls.top["rows"].items()
                if r.get("zone") or r["layer"].startswith("H10-")
            }
        }

    def test_ledger(self):
        self.assertEqual(impact.h10(self.subset, self.idx, [])["changes"], [])

    def test_missed_segment(self):
        self.assertRaises(
            ValueError,
            impact.h10,
            self.subset,
            self.idx,
            [dict(handle="3BE7C", field="fields.R27", before=675, after=800)],
        )

    def test_dimensions_unchanged(self):
        self.assertRaises(
            ValueError,
            impact.h10,
            self.subset,
            self.idx,
            [dict(handle="3BE7C", field="fields.R2", before=675, after=800)],
        )

    def test_unmatched_room(self):
        m = cp(self.subset)
        del m["rows"]["3C0C8"]
        self.assertRaises(ValueError, impact.h10, m, self.idx, [])

    def test_dirty(self):
        m = cp(self.subset)
        m["rows"]["3C0C9"]["text"] = "1351"
        self.assertRaises(ValueError, impact.h10, m, self.idx, [])

    def test_title_shifted(self):
        m = cp(self.subset)
        m["rows"]["3C111"]["point"][0] += 100
        self.assertRaises(ValueError, impact.h10, m, self.idx, [])

    def test_duplicate(self):
        m = cp(self.subset)
        m["rows"]["ABC"] = cp(m["rows"]["3C108"])
        self.assertRaises(ValueError, impact.h10, m, self.idx, [])

    def test_wrong_digest(self):
        self.assertRaises(ValueError, impact.h10, self.subset | dict(sha256="1" * 64), self.idx, [])

    def test_no_tag32(self):
        self.assertRaises(ValueError, family.load, impact.H10, impact.H10_SHA)


if __name__ == "__main__":
    unittest.main()
