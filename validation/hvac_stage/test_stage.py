import os
"""Offline tests. Independent of CAD, with no writes to drawings or the source evidence."""

# ruff: noqa: E402
import copy
import hashlib
import sys
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
K = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(K / "tools"), str(E / "tools")]
from hvac_stage import READ_TOOLS, audit, bridge, drawing, floor, resident, store

H = {"case": "gz-5f-h10"}
OLD = {"case": "gz-5f-legacy"}


class TestInputs(unittest.TestCase):
    def setUp(self):
        self.m = store.decode(E / "cases/stage/floor-demo.json")
        self.z = self.m["zones"][0]
        self.rr = self.z["rooms"]

    def bad(self):
        self.assertRaises(ValueError, floor.review, self.m)

    def test_demo_parallel(self):
        x = floor.review(self.m)
        z = x["zones"][0]
        self.assertEqual((z["segments"], z["required_pa"], z["margin_pa"]), ([500, 400, 250], 99, -4))
        self.assertIsNone(x["fresh_m3h"])
        self.assertIsNone(x["peak_room_kw"])

    def test_absent_pressure(self):
        self.rr[0].pop("path_pa")
        self.assertIsNone(floor.review(self.m)["zones"][0]["margin_pa"])

    def test_profile_coincident(self):
        for i, r in enumerate(self.rr):
            r["hourly_kw"] = [0] * 24
            r["hourly_kw"][i] = 10 + i
        self.assertEqual(floor.review(self.m)["peak_room_kw"], 12)
        self.rr[1].pop("hourly_kw")
        self.assertIsNone(floor.review(self.m)["peak_room_kw"])

    def test_incomplete_profile(self):
        self.rr[0]["hourly_kw"] = [2] * 23
        self.bad()

    def test_duplicates(self):
        self.rr[1]["id"] = "a01"
        self.bad()

    def test_bad_zero(self):
        self.rr[0]["path_pa"] = 0
        self.bad()

    def test_allowed_zero(self):
        for r in self.rr:
            r["fresh_m3h"] = 0
        self.assertEqual(floor.review(self.m)["fresh_m3h"], 0)

    def test_bad_key(self):
        self.z["cad_command"] = "no"
        self.bad()

    def test_bad_id(self):
        self.rr[1]["id"] = "a\nq"
        self.bad()

    def test_nonfinite(self):
        self.rr[1]["area_m2"] = float("nan")
        self.bad()

    def test_bool_number(self):
        self.z["available_pa"] = True
        self.bad()

    def test_forged_total(self):
        self.z["design_m3h"] = 1810
        self.bad()

    def test_point_total(self):
        self.rr[0]["terminals"][0]["flow_m3h"] += 20
        self.bad()

    def test_point_collision(self):
        self.rr[1]["terminals"][0]["point_mm"] = self.z["equipment_mm"]
        self.bad()

    def test_undersized(self):
        self.z["widths_mm"] = [100]
        self.bad()

    def test_wrong_floor(self):
        self.assertRaises(ValueError, floor.diff, self.m, {**self.m, "floor": "5F"})

    def test_wrong_project(self):
        self.assertRaises(ValueError, floor.diff, self.m, {**self.m, "project": "different"})

    def test_room_order(self):
        b = copy.deepcopy(self.m)
        b["zones"][0]["rooms"].reverse()
        self.assertTrue(floor.diff(self.m, b)["zone_mapping"][0]["order_changed"])

    def test_cases(self):
        a = floor.review(H)
        self.assertEqual(
            [
                a["zone_count"],
                a["room_count"],
                a["supply_m3h"],
                a["fresh_m3h"],
                a["peak_room_kw"],
                a["peak_hours"],
            ],
            [7, 16, 15200, 3090, 61.323, [14]],
        )
        self.assertEqual(len(a["unresolved"]), 7)

    def test_compare_versions(self):
        d = floor.diff(OLD, H)
        self.assertEqual(d["before"]["supply_m3h"], 14800)
        self.assertEqual(len(d["flow_changed_rooms"]), 14)
        self.assertEqual(d["zone_mapping"][0]["changed"]["water_dn"], [25, 32])
        self.assertEqual(d["zone_mapping"][2]["after"], ["C1", "C3"])

    def test_single_room_split_outlets(self):
        p = floor.plan(H, "C2")
        self.assertEqual((len(p["terminals"]), len(p["segments"])), (2, 1))
        self.assertFalse(p["execution"])

    def test_wcs(self):
        p = floor.plan(H, "W2")
        self.assertEqual(p["equipment_wcs_mm"], [6077250, -100146.12, 2897])
        self.assertEqual(p["terminals"][0]["point_wcs_mm"], [6071500, -99800, 2800])
        self.assertEqual([x["width_mm"] for x in p["segments"]], [800, 500, 400, 400, 400])

    def test_case_mix(self):
        self.assertRaises(ValueError, floor.review, dict(H, zones=[]))

    def test_missing_zone(self):
        self.assertRaises(ValueError, floor.plan, H, "absent")

    def test_complete_points_not_approval(self):
        plan = floor.plan(H, "W2")
        self.assertTrue(plan["layout_inputs_complete"])
        self.assertFalse(plan["engineering_clearance"] or plan["execution"])
        self.assertEqual(
            plan["missing_air_by_field"], {"fresh_m3h": [], "exhaust_m3h": ["5F-04", "5F-06", "5F-07"]}
        )
        self.assertEqual([r["fresh_m3h"] for r in plan["room_air"]], [150, 240, 210])
        self.assertNotIn("独立新风需求", plan["missing"])

    def test_no_double_counting_two_outlets(self):
        plan = floor.plan(H, "C2")
        self.assertEqual(
            (
                len(plan["terminals"]),
                len(plan["room_air"]),
                sum(x["fresh_m3h"] for x in plan["room_air"]),
            ),
            (2, 1, 600),
        )

    def test_partial_air_missing(self):
        self.rr[0]["fresh_m3h"] = 0
        self.rr[1]["exhaust_m3h"] = 0
        plan = floor.plan(self.m, "U1")
        self.assertFalse(plan["layout_inputs_complete"])
        self.assertEqual(
            plan["missing_air_by_field"], {"fresh_m3h": ["A02", "A03"], "exhaust_m3h": ["A01", "A03"]}
        )


class TestNetwork(unittest.TestCase):
    def setUp(self):
        self.a = store.case(audit.AIR)
        self.r = store.case(audit.READ)
        self.snap = dict(air=self.a, readback=self.r)
        self.z = self.a["groups"]["W2"]
        self.pipe = self.r["st"]["water"][self.r["st"]["ports"]["W2"]["s"]]

    def bad(self):
        self.assertRaises(ValueError, audit.native_audit, self.snap)

    def test_round_trip(self):
        r = audit.native_audit(self.snap)
        self.assertEqual(r["evidence"], "untrusted_input")
        self.assertEqual(
            [
                r[k]
                for k in (
                    "fcus",
                    "air_objects",
                    "water_objects",
                    "water_selected",
                    "diffusers",
                    "air_ducts",
                    "water_pipes",
                )
            ],
            [7, 210, 110, 61, 17, 52, 54],
        )
        self.assertEqual([x["zone"] for x in r["exceedances"]], ["W1", "W2", "E1"])
        self.assertEqual(audit.native_audit(H, 6)["exceedance_count"], 0)

    def test_moved_terminal(self):
        self.a["raw"][self.z["segments"][0]["terminal"]]["PT0"][0] += 1100
        self.bad()

    def test_selected_same_quantity(self):
        self.r["air"]["W2"]["selected"][0] = "ABC01234"
        self.bad()

    def test_wrong_air_flow(self):
        self.a["raw"][self.z["segments"][0]["ducts"][0]]["R27"] += 1
        self.bad()

    def test_wrong_upstream(self):
        self.z["upstream"][1] = self.z["upstream"][-1]
        self.bad()

    def test_bad_link(self):
        self.a["raw"][self.z["fcu"]]["links"] = {}
        self.bad()

    def test_route_reversed(self):
        self.z["segments"][1]["ducts"].reverse()
        self.bad()

    def test_moved_origin(self):
        self.r["origin_for_local_coordinates_mm"][0] += 1
        self.bad()

    def test_wrong_service(self):
        self.pipe["SYSTYPE"] = "空冷回水"
        self.bad()

    def test_wrong_direction(self):
        self.pipe["FLOWDIR"] = "终点->起点"
        self.bad()

    def test_wrong_dn(self):
        self.pipe["DNDIAMETER"] = 65
        self.bad()

    def test_wrong_tee(self):
        t = next(t for t in self.r["st"]["water"].values() if t.get("FITTINGTYPE") == "三通")
        t["INUMBER"] = 2
        self.bad()

    def test_wrong_port(self):
        self.r["st"]["ports"]["W2"]["r"] = self.r["st"]["ports"]["W1"]["r"]
        self.bad()

    def test_wrong_water_flow(self):
        self.r["hyd"]["R"]["rows"][1]["allowance_m3h"] += 3
        self.bad()

    def test_wrong_selection(self):
        self.r["water"]["keys"].pop()
        self.bad()

    def test_no_reopen(self):
        self.r["read_only"] = False
        self.bad()

    def test_no_selection_message(self):
        self.r["air"]["E2"]["message"] = ""
        self.bad()

    def test_tampered_table_coordinates(self):
        self.a["groups"]["W2"]["pt"][0] += 2
        self.assertRaises(ValueError, audit.verify_tables, self.a, self.r, floor.parse(H))

    def test_release(self):
        x = audit.verify_release(H["case"])
        self.assertTrue(x["integrity"])
        self.assertFalse(x["engineering_clearance"])
        self.assertEqual((x["files"], x["pdf_pages"], x["csv_checked"]["pipes"]), (11, 4, 54))

    def test_reject_legacy(self):
        self.assertRaises(ValueError, audit.verify_release, OLD["case"])


class TestSafety(unittest.TestCase):
    def test_readonly_dispatch(self):
        self.assertEqual(set(bridge.READ_ACTIONS), set(READ_TOOLS))
        self.assertNotIn("prepare_t30_overlay", bridge.READ_ACTIONS)

    def test_all_files(self):
        m = store.index()
        self.assertEqual(len(m["files"]), 72)
        for key in m["files"]:
            store.trusted(key)
        self.assertEqual(bridge.health()["manifest_or_dependency_errors"], [])

    def test_wrong_index(self):
        with patch("hvac_stage.pins.INDEX_SHA", "0" * 64):
            self.assertRaises(ValueError, store.index)

    def test_wrong_item(self):
        m = store.index()
        m["files"]["master.json"] = "0" * 64
        with patch("hvac_stage.store.index", return_value=m):
            self.assertRaises(ValueError, store.trusted, "master.json")

    def test_bad_stage(self):
        self.assertRaises(ValueError, store.stage_index, "../H10")

    def test_bad_path(self):
        for path in (
            "C:/Windows/no.dwg",
            "//server/share/test.dwg",
            "CAD_WORKFLOW_ROOT/projects/../bin/x.dwg",
            "CAD_WORKFLOW_ROOT/tools/eng.py",
            "CAD_WORKFLOW_ROOT/inbox/f.dwg:alt.dwg",
        ):
            self.assertRaises(ValueError, drawing.dwg, path)

    def test_no_output_on_mismatch(self):
        with patch.object(drawing, "rundir") as mkdir:
            self.assertRaises(ValueError, drawing.prepare, "SampleProject", "0" * 64, H, "W2")
            mkdir.assert_not_called()

    def test_no_output_if_no_points(self):
        with patch.object(drawing, "rundir") as mkdir:
            self.assertRaises(
                ValueError,
                drawing.prepare,
                "SampleProject",
                store.index()["original_sha256"],
                OLD,
                "FCU-5F-01",
            )
            mkdir.assert_not_called()

    def test_non_base(self):
        self.assertRaises(ValueError, drawing.prepare, "gz-5f-h10", store.index()["dwg_sha256"], H, "W2")

    def test_foreign_doc(self):
        app = SimpleNamespace(ActiveDocument=SimpleNamespace(FullName="C:/not-a-project.dwg"))
        answer, _ = resident.identify(app, dict(documents=1))
        self.assertFalse(answer["readable"] or answer["write_allowed"])
        self.assertNotIn("not-a-project", str(answer))

    def test_many_docs(self):
        for count in (0, 2):
            self.assertFalse(resident.identify(None, dict(documents=count))[0]["readable"])

    def test_dirty_or_busy(self):
        path = E / "runs/mock/mock.dwg"
        values = {
            "DBMOD": 17,
            "INSUNITS": 4,
            "CMDNAMES": "",
            "CMDACTIVE": 0,
            "DWGTITLED": 1,
            "DWGPREFIX": str(path.parent),
            "DWGNAME": path.name,
            "CPROFILE": "THvac30V1",
            "TILEMODE": 1,
            "UCSORG": [0, 0, 0],
            "UCSXDIR": [1, 0, 0],
            "UCSYDIR": [0, 1, 0],
        }
        app = SimpleNamespace(
            ActiveDocument=SimpleNamespace(
                FullName=str(path), GetVariable=values.get, Saved=False, ReadOnly=False
            )
        )
        with patch.object(resident, "regular", return_value=store.trusted("H10/sample-floor.dwg")):

            def status():
                return resident.identify(app, dict(documents=1, profile="THvac30V1"))[0]

            self.assertTrue(status()["dirty"] and status()["readable"])
            self.assertFalse(status()["write_allowed"])
            values["CMDACTIVE"] = 1
            self.assertFalse(status()["readable"])

    def test_invalid_pid(self):
        self.assertRaises(ValueError, resident.call_live, 0)

    def test_history(self):
        root = K / "projects/SampleProject/history-h11"
        c = store.decode(root / "catalog.json")
        archive = root / c["archive_name"]
        self.assertEqual(c["archive_sha256"], store.sha(archive))
        with zipfile.ZipFile(archive) as z:
            self.assertEqual(c["counts"]["past_output"], len(z.namelist()))
            for item in c["records"]:
                if item["role"] == "past_output":
                    self.assertEqual(hashlib.sha256(z.read(item["relative"])).hexdigest(), item["sha256"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
