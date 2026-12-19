import os
# ruff: noqa: E402
"""Repeatable G01, G02, and G07-ref positive & negative test suite for t30_locator."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))

from t30_local import model
from t30_disk import store as disk_store
from t30_systems import bind
from t30_locator import reader, matrix, guard, locate, network, g07_ref, bridge

H10 = bind.H10
H10_SHA = bind.H10_SHA
H09_SHA = disk_store.disk_source("gz-5f-h09")[1]
AIR_A_SHA = disk_store.disk_source("air-a")[1]
RESAVED_COPY = g07_ref.DEFAULT_COPIES[2]


class MatrixG01Tests(unittest.TestCase):
    def test_14_type_matrix_explicit_permissions(self):
        m = matrix.list_matrix()
        self.assertEqual(m["count"], 14)
        self.assertFalse(m["defaults_all_writable"])
        self.assertTrue(m["read_only_companion"])
        expected_ids = {
            "fcu",
            "duct",
            "terminal",
            "flex",
            "flange",
            "elbow",
            "tee",
            "reducer",
            "pipe",
            "pipe_fitting",
            "pipe_valve",
            "annotation",
            "block",
            "table",
        }
        actual_ids = {row["type_id"] for row in m["types"]}
        self.assertEqual(actual_ids, expected_ids)
        non_writable_ids = {
            "flex",
            "flange",
            "elbow",
            "tee",
            "reducer",
            "pipe_fitting",
            "pipe_valve",
            "block",
            "table",
        }
        for row in m["types"]:
            self.assertFalse(row["read_only_companion_writable"])
            self.assertTrue(row["readable"])
            self.assertTrue(row["rejection_conditions"])
            if row["type_id"] in non_writable_ids:
                self.assertEqual(row["writable"], [])

    def test_dependency_and_hash_guards(self):
        reader.require_parent()
        with patch.object(reader, "PIN", "0" * 64):
            self.assertRaises(ValueError, reader.require_parent)
        with patch.dict(reader.PINS, {"locate.py": "f" * 64}):
            self.assertRaises(ValueError, reader.require_parent)
        # Forged SHA-256 rejected
        self.assertRaises(ValueError, locate.locate, H10, "0" * 64, "查看5F-10风口")
        self.assertRaises(ValueError, locate.locate, H10, H10_SHA.upper(), "查看5F-10风口")
        # Version mismatch rejected
        self.assertRaises(
            ValueError,
            locate.locate,
            H10,
            H10_SHA,
            "查看5F-10风口",
            expected_version="AC1021",
        )


class LocatorG01Tests(unittest.TestCase):
    def test_5f10_ambiguous_stops_with_two_candidates(self):
        res = locate.locate(H10, H10_SHA, "5F-10 风口调到 750")
        self.assertEqual(res["status"], "needs_choice")
        self.assertEqual(res["matches"], 2)
        self.assertIsNone(res["ticket"])
        self.assertFalse(res["can_write"])
        self.assertEqual({x["handle"] for x in res["items"]}, {"3BE7C", "3BE7B"})
        for item in res["items"]:
            self.assertEqual(item["source_version"], "AC1032")
            self.assertEqual(item["unit"], "Millimeters")
            self.assertIn("raw_properties", item)
            self.assertIn("readability", item)
            self.assertIn("adjacency", item)
            self.assertIn("evidence_level", item)
            self.assertIn("pick", item)

        # Pick leftmost explicitly and verify co-sim yields 750 + 675 = 1,425
        left_pick = min(res["items"], key=lambda x: x["points"][0][0])["pick"]
        resolved = locate.locate(H10, H10_SHA, "5F-10 风口调到 750", pick=left_pick)
        self.assertEqual(resolved["status"], "resolved")
        self.assertEqual(resolved["ticket"]["targets"], ["3BE7C"])

    def test_5f10_leftmost_and_whole_room_equal_split(self):
        left_cosim = network.cosimulate(H10, H10_SHA, ["5F-10 最左侧风口调到 750"])
        self.assertEqual(left_cosim["terminal_flows"], {"3BE7B": 675.0, "3BE7C": 750.0})
        self.assertEqual(left_cosim["after_m3h"], 1425.0)
        self.assertFalse(left_cosim["project_mutated"])

        room_cosim = network.cosimulate(H10, H10_SHA, ["把5F-10风口合计风量改为1600m³/h，按原比例分配"])
        self.assertEqual(room_cosim["terminal_flows"], {"3BE7B": 800.0, "3BE7C": 800.0})
        self.assertEqual(room_cosim["after_m3h"], 1600.0)

        room_nl = locate.locate(H10, H10_SHA, "5F-10整室1600等比例")
        self.assertEqual(room_nl["status"], "resolved")
        self.assertEqual(set(room_nl["ticket"]["targets"]), {"3BE7B", "3BE7C"})

    def test_all_lookup_axes(self):
        # Floor
        by_floor = locate.locate(H10, H10_SHA, "查看5F盘管")
        self.assertEqual(by_floor["status"], "needs_choice")
        self.assertEqual(by_floor["matches"], 7)
        # Zone
        by_zone = locate.locate(H10, H10_SHA, "查看W2区盘管")
        self.assertEqual(by_zone["status"], "resolved")
        self.assertEqual(by_zone["matches"], 1)
        # Equipment tag
        by_tag = locate.locate(H10, H10_SHA, "定位代号FCU-W2-待选的盘管")
        self.assertEqual(by_tag["ticket"]["targets"], by_zone["ticket"]["targets"])
        # Layer (both NL and structured)
        nl_layer = locate.locate(H10, H10_SHA, "查看图层DUCT-送风管的风管", limit=2)
        self.assertEqual(nl_layer["matches"], 52)
        nl_layer2 = locate.locate(H10, H10_SHA, "定位图层DUCT-送风管风管", limit=2)
        self.assertEqual(nl_layer2["matches"], 52)
        # Layer + flow + role structured
        by_layer = locate.locate(
            H10,
            H10_SHA,
            dict(
                select=dict(kind="duct", layer="DUCT-送风管", zone="W2", flow_m3h=2950, role="first_duct"),
                change=dict(op="read"),
            ),
        )
        self.assertEqual(by_layer["ticket"]["targets"], ["3BE27"])
        # Handle
        by_handle = locate.locate(H10, H10_SHA, "查看句柄3BE7C风口")
        self.assertEqual(by_handle["ticket"]["targets"], ["3BE7C"])
        # Coordinates
        by_coords = locate.locate(H10, H10_SHA, "定位坐标(6104000,-102300,2800)半径10mm风口")
        self.assertEqual(by_coords["ticket"]["targets"], ["3BE7C"])

    def test_14_types_coverage_across_drawings(self):
        # Verify H10 covers air/water/block/table/annotation; Resaved covers pipe_valve, TCH_SHEET, TCH_PIPEMULTDIM/DIMENSION2
        for k in ("fcu", "duct", "terminal", "flex", "flange", "elbow", "tee", "reducer", "pipe", "pipe_fitting", "annotation", "block", "table"):
            r = locate.locate(H10, H10_SHA, dict(select=dict(kind=k), change=dict(op="read")), limit=1)
            self.assertGreaterEqual(r["matches"], 1, f"missing type {k} in H10")
        valve_r = locate.locate(
            RESAVED_COPY["source"],
            RESAVED_COPY["expected_sha256"],
            dict(select=dict(kind="pipe_valve"), change=dict(op="read")),
            limit=1,
        )
        self.assertGreaterEqual(valve_r["matches"], 1)
        sheet_r = locate.locate(
            RESAVED_COPY["source"],
            RESAVED_COPY["expected_sha256"],
            dict(select=dict(kind="table"), change=dict(op="read")),
            limit=1,
        )
        self.assertGreaterEqual(sheet_r["matches"], 1)
        ann_r = locate.locate(
            RESAVED_COPY["source"],
            RESAVED_COPY["expected_sha256"],
            dict(select=dict(kind="annotation"), change=dict(op="read")),
            limit=1,
        )
        self.assertGreaterEqual(ann_r["matches"], 1)

    def test_negative_duplicate_room_unknown_unit_wrong_block_cross_version(self):
        # 1. Duplicate room name in ledger rejected
        from t30_systems import bind as sys_bind
        ctx = sys_bind.build(H10, H10_SHA)
        dup_master = deepcopy(ctx["master"])
        dup_master["zones"][1]["rooms"][0]["id"] = dup_master["zones"][0]["rooms"][0]["id"]
        self.assertRaises(
            ValueError,
            locate.locate,
            H10,
            H10_SHA,
            "查看5F-10风口",
            master=dup_master,
        )

        # 2. Cross-revision pick rejected
        opts = locate.locate(H10, H10_SHA, "5F-10 风口调到 750")
        self.assertRaises(
            ValueError,
            locate.locate,
            "gz-5f-h09",
            H09_SHA,
            "5F-10 风口调到 750",
            pick=opts["items"][0]["pick"],
        )

        # 3. Unknown unit (Unitless) never coerced to mm
        src, key = RESAVED_COPY["source"], RESAVED_COPY["expected_sha256"]
        self.assertRaises(
            ValueError,
            locate.locate,
            src,
            key,
            dict(select=dict(kind="fcu", around=dict(point=[0, 0, 0], radius=100, units="mm")), change=dict(op="read")),
        )
        unitless_edit = locate.locate(
            src,
            key,
            dict(select=dict(kind="pipe"), change=dict(op="set_dn", dn=40)),
        )
        self.assertEqual(unitless_edit["unit"], "Unitless")
        self.assertFalse(unitless_edit["coerced_to_mm"])
        self.assertEqual(unitless_edit["status"], "evidence_only")
        self.assertIsNone(unitless_edit["ticket"])

        # 4. Wrong block instance / non-model scope rejected
        blk = locate.locate(src, key, dict(select=dict(kind="block", scope="definition_local"), change=dict(op="read")), limit=1)
        if blk["items"]:
            bh = blk["items"][0]["handle"]
            self.assertRaises(
                ValueError,
                locate.inspect_object,
                src,
                key,
                bh,
                expected_scope="model_wcs",
            )
            self.assertRaises(
                ValueError,
                locate.inspect_object,
                src,
                key,
                bh,
                expected_block_name="__NON_EXISTENT_BLOCK__",
            )
        # Single-terminal vs whole-room must never be confused
        self.assertRaises(
            ValueError,
            locate.parse_request,
            dict(select=dict(kind="terminal", room="5F-10", extreme="x_min"), change=dict(op="room_total", flow_m3h=1600)),
        )
        amb_1600 = locate.locate(H10, H10_SHA, "5F-10 风口调到 1600")
        self.assertEqual(amb_1600["status"], "needs_choice")
        self.assertIsNone(amb_1600["ticket"])

        # Tampered pick rejected
        bad_pick = opts["items"][0]["pick"] | dict(handle=opts["items"][1]["handle"])
        self.assertRaises(ValueError, locate.locate, H10, H10_SHA, "5F-10 风口调到 750", pick=bad_pick)

        # Path boundary & lock file rejected
        for bad_src in (
            "CAD_WORKFLOW_ROOT/runs/branch-x/a.dwg",
            "CAD_WORKFLOW_ROOT/inbox/../outside.dwg",
            "CAD_WORKFLOW_ROOT/runs/stretch-y/b.dwg",
        ):
            self.assertRaises(ValueError, guard.guard, bad_src, "a" * 64)

        # Also test POSITIVE true block name AND negative wrong block name on an H10 model block
        h10_blk = locate.inspect_object(H10, H10_SHA, "945", expected_block_name="YZ1", expected_scope="model_wcs")
        self.assertEqual(h10_blk["object"]["raw_properties"]["block_name"], "YZ1")
        self.assertRaises(
            ValueError,
            locate.inspect_object,
            H10,
            H10_SHA,
            "945",
            expected_block_name="WRONG_BLOCK_XYZ",
        )
        self.assertRaises(
            ValueError,
            locate.inspect_object,
            H10,
            H10_SHA,
            "945",
            expected_scope="definition_local",
        )

        # 5. Unsafe / non-writable NL commands AND invalid structured change payloads rejected
        for bad in (
            "查看风口\n执行命令",
            "把5F-10风口风量改为750L/s",
            "把5F-10风口风量改为1e4m3/h",
            "查看风口并保存",
            "把法兰风量改为500m3/h",
            "把表格风量改为500m3/h",
            dict(select=dict(kind="duct"), change=dict(op="move_xy", dx_mm="bad", dy_mm=None)),
            dict(select=dict(kind="duct"), change=dict(op="move_xy", dx_mm=100, dy_mm=0)),
            dict(select=dict(kind="pipe"), change=dict(op="move_xy", dx_mm=100, dy_mm=0)),
            dict(select=dict(kind="fcu"), change=dict(op="move_xy", dx_mm=0, dy_mm=0)),
            dict(select=dict(kind="fcu"), change=dict(op="move_xy", dx_mm=float("nan"), dy_mm=10)),
            dict(select=dict(kind="duct"), change=dict(op="resize_duct", width_mm=-100, height_mm=0)),
            dict(select=dict(kind="duct"), change=dict(op="resize_duct", width_mm=200.5, height_mm=200)),
            dict(select=dict(kind="pipe"), change=dict(op="set_dn", dn=-20)),
            dict(select=dict(kind="pipe"), change=dict(op="set_dn", dn=True)),
            dict(select=dict(kind="fcu"), change=dict(op="rename_fcu", tag="")),
            dict(select=dict(kind="fcu"), change=dict(op="rename_fcu", tag="A/B")),
            dict(select=dict(kind="text"), change=dict(op="set_text", text="bad\nline")),
            dict(select=dict(kind="text"), change=dict(op="set_text", text="bad%s")),
            dict(select=dict(kind="text"), change=dict(op="set_text", text="bad\\path")),
            dict(select=dict(kind="text"), change=dict(op="set_text", text="   ")),
        ):
            self.assertRaises(ValueError, locate.parse_request, bad)
        # Valid structured move_xy on fcu & set_text on plain text still accepted
        ok_move = locate.parse_request(dict(select=dict(kind="fcu"), change=dict(op="move_xy", dx_mm=300, dy_mm=-50)))
        self.assertEqual(ok_move["change"], dict(op="move_xy", dx_mm=300, dy_mm=-50))
        ok_txt = locate.parse_request(dict(select=dict(kind="text"), change=dict(op="set_text", text="T1 三通复核")))
        self.assertEqual(ok_txt["change"]["text"], "T1 三通复核")


class TopologyAndCosimG02Tests(unittest.TestCase):
    def test_h10_independent_rebuild(self):
        topo = network.rebuild_topology(H10, H10_SHA)
        self.assertEqual(topo["zones_count"], 7)
        self.assertEqual(topo["air_branches_count"], 17)
        self.assertEqual(topo["fcu_count"], 7)
        self.assertEqual(topo["supply_return_paths_count"], 14)
        self.assertEqual(len(topo["reducer_checks"]), 17)
        self.assertEqual(topo["topology_diagnostics"]["promoted_crossings"], 0)
        self.assertFalse(topo["can_write"])

    def test_w2_and_c1_cosimulation(self):
        # W2: 5F-04 950 -> 1100, 06/07 stay 1000, total 2950 -> 3100; 6 flow fields, 5 text suggestions, 27 resize projections (including those 6)
        w2 = network.cosimulate(H10, H10_SHA, ["把 W2 区 5F-04 的风口风量改为1100 m³/h"])
        self.assertEqual(w2["zone"], "W2")
        self.assertEqual(w2["before_m3h"], 2950.0)
        self.assertEqual(w2["after_m3h"], 3100.0)
        self.assertEqual(w2["terminal_flows"], {"3BE7F": 1000.0, "3BE80": 1000.0, "3BE81": 1100.0})
        self.assertEqual(w2["flow_changes_count"], 6)
        self.assertEqual(w2["text_suggestions_count"], 5)
        self.assertEqual(w2["resize_projections_count"], 27)
        flow_keys = {(e["handle"], e["field"], e["before"], e["after"]) for e in w2["review"]["flow"]["changes"]}
        adv_flow_keys = {
            (e["handle"], e["field"], e["before"], e["after"])
            for e in w2["review"]["advisory_plan"]["changes"]
            if e["field"] == "fields.R27"
        }
        self.assertEqual(flow_keys, adv_flow_keys)
        self.assertIsNone(w2["worst_path_resistance"]["full_max_pa"])
        self.assertFalse(w2["water_changed"])
        self.assertFalse(w2["project_mutated"])

        # Synthetic explicit pressure packet check on W2 (explicitly marked SIM)
        adv = w2["review"]["advisory_plan"]
        inv = adv["pressure_inventory"]
        sim_packet = dict(
            basis_id="SIM-W2",
            plan_sha256=adv["plan_sha256"],
            operating_m3h=3100.0,
            pressure_basis="external_total_loss_equivalent",
            parts={k: dict(source_id="SIM", pa=1.5) for k in inv["events"]},
            ends={
                t: dict(source_id="SIM", operating_m3h=p["flow_m3h"], outlet_pa=12.0, return_path_pa=8.0, misc_external_pa=2.0)
                for t, p in inv["paths"].items()
            },
            available=dict(model="SIM-FCU", speed="H", source_id="SIM", operating_m3h=3100.0, equivalent_pa=80.0),
        )
        w2_p = network.cosimulate(H10, H10_SHA, ["把 W2 区 5F-04 的风口风量改为1100 m³/h"], pressure_packet=sim_packet)
        self.assertEqual(w2_p["worst_path_resistance"]["status"], "within_supplied_allowance")
        self.assertIsNotNone(w2_p["worst_path_resistance"]["full_max_pa"])
        self.assertGreater(w2_p["worst_path_resistance"]["margin_pa"], 0)

        # C1: 375 + 825 keeps shared upstream 1200
        c1 = network.cosimulate(H10, H10_SHA, ["把5F-08风口风量改为375m³/h", "把5F-09风口风量改为825m³/h"])
        self.assertEqual(c1["zone"], "C1")
        self.assertEqual(c1["before_m3h"], 1200.0)
        self.assertEqual(c1["after_m3h"], 1200.0)
        self.assertEqual(len(c1["shared_cancelled"]), 2)
        self.assertFalse(c1["project_mutated"])

    def _base_water_pair(self):
        return {
            "A001": dict(handle="A001", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[0, 100, 0]), ports={"1": "1001"}),
            "A002": dict(handle="A002", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[200, 100, 0]), ports={"1": "1001"}),
            "1001": dict(handle="1001", dxf_class="TCH_PIPE", kind="pipe", layer="PIPE", fields=dict(SYSTYPE="空冷供水", DN_LABEL="DN32"), geometry=dict(START=[0, 100, 0], END=[200, 100, 0]), ports={"1": "A001", "2": "A002"}),
            "A003": dict(handle="A003", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[100, 0, 0]), ports={"1": "1002"}),
            "A004": dict(handle="A004", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[100, 200, 0]), ports={"1": "1002"}),
            "1002": dict(handle="1002", dxf_class="TCH_PIPE", kind="pipe", layer="PIPE", fields=dict(SYSTYPE="空冷供水", DN_LABEL="DN32"), geometry=dict(START=[100, 0, 0], END=[100, 200, 0]), ports={"1": "A003", "2": "A004"}),
        }

    def test_negative_2d_crossing_refused(self):
        rows = self._base_water_pair()
        self.assertRaises(ValueError, network.validate_raw_topology, rows)
        diag = network.validate_raw_topology(rows, require_clean=False)
        self.assertTrue(any(i["kind"] == "2d_crossing_water" and not i["promoted_to_edge"] for i in diag["issues"]))

    def test_negative_z_offset_crossing_refused(self):
        rows = self._base_water_pair()
        rows["A003"]["geometry"]["PT0"][2] = 300.0
        rows["A004"]["geometry"]["PT0"][2] = 300.0
        rows["1002"]["geometry"]["START"][2] = 300.0
        rows["1002"]["geometry"]["END"][2] = 300.0
        self.assertRaises(ValueError, network.validate_raw_topology, rows)
        diag = network.validate_raw_topology(rows, require_clean=False)
        self.assertTrue(any(i["kind"] == "z_offset_crossing_water" and i["delta_z"] == 300.0 for i in diag["issues"]))

    def test_negative_one_way_ref_refused(self):
        rows = {
            "A": dict(handle="A", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[0, 0, 0]), ports={"1": "P1"}),
            "B": dict(handle="B", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[200, 0, 0]), ports={}),
            "P1": dict(handle="P1", dxf_class="TCH_PIPE", kind="pipe", layer="PIPE", fields=dict(SYSTYPE="空冷供水", DN_LABEL="DN32"), geometry=dict(START=[0, 0, 0], END=[200, 0, 0]), ports={"1": "A", "2": "B"}),
        }
        self.assertRaises(ValueError, network.validate_raw_topology, rows)
        diag = network.validate_raw_topology(rows, require_clean=False)
        self.assertTrue(any(i["kind"] == "one_way_ref" for i in diag["issues"]))

    def test_negative_mixed_service_refused(self):
        rows = {
            "A001": dict(handle="A001", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[0, 0, 0]), ports={"1": "1001"}),
            "A002": dict(handle="A002", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[200, 0, 0]), ports={"1": "1001", "2": "1002"}),
            "A003": dict(handle="A003", dxf_class="TCH_PIPEFITTING", kind="pipe_fitting", layer="PIPE", fields={}, geometry=dict(PT0=[400, 0, 0]), ports={"1": "1002"}),
            "1001": dict(handle="1001", dxf_class="TCH_PIPE", kind="pipe", layer="PIPE", fields=dict(SYSTYPE="空冷供水", DN_LABEL="DN32"), geometry=dict(START=[0, 0, 0], END=[200, 0, 0]), ports={"1": "A001", "2": "A002"}),
            "1002": dict(handle="1002", dxf_class="TCH_PIPE", kind="pipe", layer="PIPE", fields=dict(SYSTYPE="空冷回水", DN_LABEL="DN32"), geometry=dict(START=[200, 0, 0], END=[400, 0, 0]), ports={"1": "A002", "2": "A003"}),
        }
        self.assertRaises(ValueError, network.validate_raw_topology, rows)
        diag = network.validate_raw_topology(rows, require_clean=False)
        self.assertTrue(any(i["kind"] == "mixed_service" for i in diag["issues"]))

    def test_negative_air_crossings_and_mixed_service_refused(self):
        air_2d = {
            "D001": dict(handle="D001", dxf_class="TCH_DBHVACDUCT", kind="duct", layer="DUCT", fields=dict(S3="送风", R27=600.0), geometry=dict(START=[0, 100, 2800], END=[400, 100, 2800]), ports={}),
            "D002": dict(handle="D002", dxf_class="TCH_DBHVACDUCT", kind="duct", layer="DUCT", fields=dict(S3="送风", R27=600.0), geometry=dict(START=[200, 0, 2800], END=[200, 200, 2800]), ports={}),
        }
        self.assertRaises(ValueError, network.validate_raw_topology, air_2d)
        diag2 = network.validate_raw_topology(air_2d, require_clean=False)
        self.assertTrue(any(i["kind"] == "2d_crossing_air" for i in diag2["issues"]))

        air_z = deepcopy(air_2d)
        air_z["D002"]["geometry"]["START"][2] = 3100.0
        air_z["D002"]["geometry"]["END"][2] = 3100.0
        self.assertRaises(ValueError, network.validate_raw_topology, air_z)
        diagz = network.validate_raw_topology(air_z, require_clean=False)
        self.assertTrue(any(i["kind"] == "z_offset_crossing_air" and i["delta_z"] == 300.0 for i in diagz["issues"]))

        air_mixed = {
            "D001": dict(handle="D001", dxf_class="TCH_DBHVACDUCT", kind="duct", layer="DUCT", fields=dict(S3="送风", R27=600.0), geometry=dict(START=[0, 0, 2800], END=[200, 0, 2800]), ports={"2": "D002"}),
            "D002": dict(handle="D002", dxf_class="TCH_DBHVACDUCT", kind="duct", layer="DUCT", fields=dict(S3="排风", R27=600.0), geometry=dict(START=[200, 0, 2800], END=[400, 0, 2800]), ports={"1": "D001"}),
        }
        self.assertRaises(ValueError, network.validate_raw_topology, air_mixed)
        diagm = network.validate_raw_topology(air_mixed, require_clean=False)
        self.assertTrue(any(i["kind"] == "mixed_service" for i in diagm["issues"]))

        # Regression for exact algebraic 2D intersection (sloped segment at t=0.225, true xy_gap=0, dz=0 -> 2d_crossing_air, NOT z_offset)
        sloped_exact = {
            "D001": dict(handle="D001", dxf_class="TCH_DBHVACDUCT", kind="duct", layer="DUCT", fields=dict(S3="送风", R27=600.0), geometry=dict(START=[0, 0, 3000], END=[20000, 0, 3200]), ports={}),
            "D002": dict(handle="D002", dxf_class="TCH_DBHVACDUCT", kind="duct", layer="DUCT", fields=dict(S3="送风", R27=600.0), geometry=dict(START=[4500, -1000, 3045], END=[4500, 1000, 3045]), ports={}),
        }
        self.assertRaises(ValueError, network.validate_raw_topology, sloped_exact)
        diags = network.validate_raw_topology(sloped_exact, require_clean=False)
        self.assertTrue(
            any(
                i["kind"] == "2d_crossing_air" and i["xy_gap"] == 0.0 and i["delta_z"] == 0.0
                for i in diags["issues"]
            )
        )
        self.assertFalse(any(i["kind"] == "z_offset_crossing_air" for i in diags["issues"]))


class RegressionG07RefTests(unittest.TestCase):
    def test_SampleProject_complex_3_copies(self):
        res = g07_ref.verify_three_copies()
        self.assertEqual(res["copies_checked"], 3)
        self.assertEqual(res["same_lineage_copies"], 3)
        self.assertEqual(res["distinct_projects"], 1)
        self.assertTrue(res["three_copies_not_three_projects"])
        self.assertEqual(res["unit"], "Unitless")
        self.assertFalse(res["coerced_to_mm"])
        self.assertEqual(res["coil_records_per_window"], 66)
        self.assertEqual(res["xy_pair_candidates"], 62)
        self.assertEqual(res["port_geometry_and_z_consistent"], 61)
        self.assertTrue(res["unpaired_preserved"])
        self.assertTrue(res["conflicts_preserved"])
        self.assertFalse(res["nearest_point_forced"])
        for c in res["copies"]:
            self.assertEqual(c["air_records_per_window"], 66)
            self.assertEqual(c["water_records_per_window"], 66)
            self.assertEqual(c["matched_xy_candidates"], 62)
            self.assertEqual(c["port_geometry_and_z_consistent"], 61)
            self.assertEqual(len(c["unpaired_air"]), 4)
            self.assertEqual(len(c["unpaired_water"]), 4)
            self.assertEqual(len(c["z_conflicts"]), 1)
            self.assertEqual(len(c["air_flow_differences"]), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
