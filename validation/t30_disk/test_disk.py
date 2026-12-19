"""Production read-only tests; negative cases touch cloned dictionaries only. No AutoCAD or desktop."""

# ruff: noqa: E402
from pathlib import Path
import sys
import unittest
import math
from unittest.mock import patch
from copy import deepcopy as copy

W = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(W), "CAD_WORKFLOW_ROOT/tools"]
from t30_disk import store, query, codec, evidence, bridge
from t30_local import model


def setUpModule():
    global m, a, f, old, water, smoke
    # An attempt to use an archived property frame or the usual model cache must fail.
    with (
        patch.object(model, "overlays", side_effect=AssertionError("fixture lookup")),
        patch.object(model, "load", side_effect=AssertionError("not a disk read")),
    ):
        m = store.load("h13-04")
        a = store.load("air-a")
        f = store.load("gz-5f-h10")
        old = store.load("sample:实例-办公楼空调通风初步设计.dwg")
        water = store.load("sample:空调水路.dwg")
        smoke = store.load("sample:风管防排烟.dwg")


def sever():
    x = copy(m)
    del x["rows"]["1E7"]["ports"]["2"]
    evidence.connect(x["rows"])
    evidence.infer_sections(x["rows"])
    return x


class Disk(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(f["summary"]["kinds"]["fcu"], 7)
        self.assertEqual(f["summary"]["parsed"], 320)
        self.assertEqual(m["summary"]["edges"], {"reciprocal_ids_only": 3, "reciprocal_xyz": 29})

    def test_R28(self):
        r = m["rows"]["1D7"]
        self.assertAlmostEqual(r["fields"]["R28"], 692.820323, 6)
        self.assertAlmostEqual(math.dist(*r["geometry"].values()), r["fields"]["R28"], 5)

    def test_inferred_not_direct(self):
        d = m["rows"]["1D8"]
        self.assertNotIn("R2", d["fields"])
        self.assertEqual(d["inferred"]["section"]["value"], [500.0, 200.0])
        self.assertEqual(d["inferred"]["section"]["peers"], ["1D6", "1E7"])

    def test_flex_not_scaled(self):
        r = m["rows"]["1C4"]
        self.assertEqual(r["fields"]["R2"], 1.3)
        self.assertEqual(r["inferred"]["section"]["value"], [1300, 120])
        self.assertIn("flex_map_values_not_com_dimensions", r["warnings"])

    def test_wcs_beats_saved_local(self):
        d = f["rows"]["3BE27"]
        self.assertEqual(d["historic_points_not_wcs"]["END"], [1820.4, 7000, 3000])
        self.assertAlmostEqual(d["geometry"]["END"][0], 6077250, 4)
        self.assertEqual(f["summary"]["alternate_points"], 7)

    def test_legacy_runtime(self):
        self.assertEqual(old["summary"]["kinds"]["fcu"], 236)
        self.assertEqual(query.search(old, system="新风系统", kind="duct")["matches"], 223)
        self.assertEqual(old["rows"]["2C187"]["fields"]["R27"], 2500)
        self.assertEqual(old["summary"]["unmapped_selected"], 5)

    def test_legacy_dimensions(self):
        q = query.labels(old, "9F202")["items"][0]
        self.assertEqual(q["listed"], [500, 200])
        self.assertEqual(q["candidates"], {"5EC30": ["PT7"]})
        self.assertEqual(q["state"], "values_agree")
        self.assertEqual(query.labels(smoke, "BBB")["items"][0]["state"], "no_axis_match")

    def test_legacy_geometry_not_label(self):
        d = copy(smoke)
        r = d["rows"]["BBC"]
        r["fields"]["S1"] = "777×999|||"
        c = query.labels(d, "BBC")["items"][0]
        self.assertEqual(c["state"], "review_mismatch")
        self.assertIn("1050", c["candidates"])
        d["rows"]["F111"] = copy(d["rows"]["1050"])
        d["rows"]["F111"]["handle"] = "F111"
        self.assertEqual(query.labels(d, "BBC")["items"][0]["state"], "ambiguous")

    def test_legacy_valve(self):
        r = water["rows"]["611"]
        self.assertEqual(set(r["ports"].values()), {"B12", "B14"})
        self.assertEqual([x["handle"] for x in r["links"] if x["basis"] == "inline_xyz"], ["637"])
        self.assertEqual(water["summary"]["unmapped_selected"], 2)

    def test_current_selection(self):
        r = query.search(f, kind="fcu", contains="W2")
        self.assertEqual((r["matches"], r["items"][0]["handle"]), (1, "3BE2B"))
        self.assertEqual(
            query.search(f, kind="duct", point=[6077250, -99650, 3000], radius=0.01)["items"][0][
                "handle"
            ],
            "3BE27",
        )

    def test_no_assembly_membership_from_kind(self):
        self.assertNotIn("fcu", smoke["summary"]["kinds"])
        self.assertGreater(smoke["summary"]["kinds"]["air_equipment"], 0)
        self.assertGreater(smoke["summary"]["kinds"]["terminal"], 0)

    def test_spatial_guards(self):
        for kw in [
            dict(point=[1]),
            dict(point=[1, 2], radius=-1),
            dict(point=[1, float("nan")], radius=2),
            dict(radius=5),
            dict(point=[True, 5], radius=5),
            dict(limit=0),
            dict(limit=41),
            dict(offset=-1),
        ]:
            self.assertRaises(ValueError, query.search, f, **kw)

    def test_paging(self):
        first = query.search(old, kind="fcu", limit=2)
        second = query.search(old, kind="fcu", limit=2, offset=first["next_offset"])
        self.assertEqual(first["next_offset"], 2)
        self.assertFalse(
            set(q["handle"] for q in first["items"]) & set(q["handle"] for q in second["items"])
        )

    def test_references(self):
        r = query.neighborhood(f, "3BE2B", 1)
        self.assertEqual([x["object"]["handle"] for x in r["entries"]], ["3BE2B", "3BE2A"])
        self.assertEqual(r["non_traversed"]["fcu_to_pipe_only"], 2)

    def test_limit(self):
        self.assertTrue(query.neighborhood(m, "1D8", 5, 1)["truncated"])
        self.assertRaises(ValueError, query.neighborhood, f, "NO")
        self.assertRaises(ValueError, query.neighborhood, f, "3BE2B", 13)
        self.assertRaises(ValueError, query.neighborhood, f, "3BE2B", 1, 65)

    def test_water(self):
        r = query.water(f, "3BE2B")
        s, t = r["water"]["2"], r["water"]["3"]
        self.assertEqual([s["root_candidate"], t["root_candidate"]], ["3BF2B", "3BF4B"])
        self.assertAlmostEqual(s["length_m"], 32.218269)
        self.assertAlmostEqual(t["length_m"], 33.806748)
        self.assertTrue(set(s["path"]).isdisjoint(t["path"]))
        self.assertEqual(len(s["attached_fcus"]), 7)

    def test_water_cross(self):
        v = copy(f)
        v["rows"]["3BFE4"]["fields"]["SYSTYPE"] = "空冷回水"
        self.assertRaises(ValueError, query.water, v, "3BE2B")

    def test_water_broken(self):
        v = copy(f)
        v["rows"]["3BFE4"]["geometry"]["END"][2] += 1
        evidence.connect(v["rows"])
        self.assertRaises(ValueError, query.water, v, "3BE2B")

    def test_water_terminal_claim(self):
        v = copy(f)
        del v["rows"]["3BE33"]["ports"]["2"]
        evidence.connect(v["rows"])
        self.assertRaises(ValueError, query.water, v, "3BE2B")

    def test_legacy_stop(self):
        self.assertRaises(ValueError, query.network, old)
        self.assertRaises(ValueError, query.water, water, "AA5")
        self.assertRaises(ValueError, query.repair, old, "2C187")

    def test_new_duct_root(self):
        bad = copy(m)
        bad["summary"]["units"] = "Unitless"
        self.assertRaises(ValueError, query.network, bad)
        bad = copy(m)
        bad["summary"]["other_classes"] = {"TCH_X": 1}
        self.assertRaises(ValueError, query.network, bad)

    def test_section_conflict(self):
        bad = copy(m)
        bad["rows"]["1D6"]["fields"]["R2"] = 400
        bad["rows"]["1D8"]["inferred"].clear()
        evidence.infer_sections(bad["rows"])
        self.assertIn("different_peer_sections", bad["rows"]["1D8"]["warnings"])
        self.assertNotIn("section", bad["rows"]["1D8"]["inferred"])
        self.assertRaises(ValueError, query.network, bad)

    def test_network(self):
        r = query.network(f)
        self.assertEqual(len(r["networks"]), 7)
        self.assertEqual(sum(x["total_m3h"] for x in r["networks"].values()), 15200)
        self.assertEqual(len(r["section_evidence"]), 59)

    def test_simulation(self):
        r = query.network(m, "137")
        self.assertEqual(len(r["plan"]["edits"]), 29)
        self.assertFalse(r["plan"]["can_stage"])
        self.assertTrue(r["plan"]["blocking"])
        self.assertEqual(r["networks"]["137"]["total_m3h"], 2000)

    def test_flow_change_preview(self):
        r = query.network(a, "137", dict(changes={"142": 800}))
        self.assertEqual(r["plan"]["after"]["total_m3h"], 2000)
        self.assertEqual(a["rows"]["142"]["fields"]["R27"], 600)
        self.assertEqual(len(r["plan"]["edits"]), 33)

    def test_compare(self):
        r = query.compare(a, m)
        self.assertEqual(r["by_field"], {"fields.R27": 4})
        self.assertEqual(set(e["handle"] for e in r["events"]), {"1D8", "1C5", "1E5", "142"})
        self.assertFalse(r["can_certify"])
        self.assertRaises(ValueError, query.compare, a, old)

    def test_unread_width(self):
        u = store.load("s1-a")
        v = store.load("h13-01")
        r = query.compare(u, v)
        self.assertEqual(r["unread_direct_duct_sizes"], ["B8"])
        self.assertFalse(r["can_certify"])
        self.assertRaises(ValueError, query.network, v)

    def test_repair(self):
        b = sever()
        r = query.repair(b, "1D8")
        self.assertEqual(r["proposal"]["missing_reverse"], ["1E7", "2", "1D8"])
        self.assertFalse(r["can_write"])
        self.assertFalse("2" in b["rows"]["1E7"]["ports"])
        self.assertIsNone(query.repair(m, "1D8")["proposal"])

    def test_repair_rejects_crossing(self):
        for key in ("occupied", "system", "gap", "collision", "two_sides"):
            b = sever()
            t = b["rows"]["1E7"]
            if key == "occupied":
                t["ports"]["2"] = "1E5"
            if key == "system":
                t["fields"]["S3"] = "排风"
            if key == "gap":
                t["geometry"]["PT2"][2] += 15
            if key == "collision":
                b["rows"]["1E8"]["geometry"]["PT2"] = t["geometry"]["PT2"]
            if key == "two_sides":
                del b["rows"]["1D8"]["ports"]["2"]
            evidence.connect(b["rows"])
            self.assertIsNone(query.repair(b, "1D8")["proposal"], key)

    def test_no_writes(self):
        self.assertEqual(len(bridge.READ), 8)
        self.assertFalse(any("apply" in fn.__name__ or "stage" in fn.__name__ for fn in bridge.READ))

    def test_pinning(self):
        self.assertRaises(ValueError, store.load, "h13-04", "0" * 64)
        self.assertRaises(ValueError, store.disk_source, "sample:..\\not-allowed.dwg")
        self.assertRaises(ValueError, store.disk_source, "CAD_WORKFLOW_ROOT/tools/server.py")
        self.assertRaises(ValueError, store.disk_source, "E:/other/a.dwg")
        self.assertRaises(ValueError, store.disk_source, "CAD_WORKFLOW_ROOT/inbox/../assets/test.dwg")

    def test_bounds(self):
        self.assertRaises(ValueError, codec.Bits, "", 100)
        self.assertRaises(ValueError, codec.Bits, "", 600000)
        b = codec.Bits("AA==", 8)
        self.assertRaises(ValueError, b.take, 9)
        self.assertRaises(ValueError, codec.handles, "/w==", 8)

    def test_no_malformed_identity(self):
        r = ["10", "TCH_DBHVACDUCT", "layer", 8, "AA==", 0, "", 0, ""]
        data = dict(
            top=2,
            native=2,
            items=[r, r],
            version="AC1032",
            sha256="0" * 64,
            units="Millimeters",
            other={},
        )
        self.assertRaises(ValueError, evidence.index, data)
        data["items"] = [r]
        data["native"] = 1
        v = evidence.index(data)
        self.assertEqual(v["summary"]["parsed"], 0)
        self.assertRaises(ValueError, query.object_for, v, "10")

    def test_frame_errors(self):
        self.assertRaises(ValueError, query.compare, a, m, [])
        self.assertRaises(ValueError, query.compare, a, m, ["142", "142"])
        self.assertRaises(ValueError, query.network, m, "142")
        self.assertRaises(ValueError, query.network, m, None, {"changes": {"142": 800}})


if __name__ == "__main__":
    unittest.main(verbosity=2)
