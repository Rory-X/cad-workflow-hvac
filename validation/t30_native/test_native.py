# ruff: noqa: E402
"""Comprehensive offline, simulated-host, read-only live-probe & adversarial regression tests for G04, G05, G06, and G08."""

from __future__ import annotations

import os

from copy import deepcopy
import math
from pathlib import Path
import sys
import tempfile
import unittest

BASE = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[2]))
if str(BASE / "tools") not in sys.path:
    sys.path.insert(0, str(BASE / "tools"))

from t30_native import generator, live_bridge, modifier, reconnect, split_sheets
from t30_native.model import ACAD_IMAGE, THVAC_PROFILE, T30_CLASSES, load_sim_dwg, save_sim_dwg

LIVE_PROBE_ENABLED = "--live-probe" in sys.argv
if LIVE_PROBE_ENABLED:
    sys.argv = [a for a in sys.argv if a != "--live-probe"]


def _sample_3room_spec(reverse_order: bool = False, direction: list[int] | None = None) -> dict:
    rooms = [
        {"id": "R1", "terminals": [{"id": "T1", "point_mm": [8000, 4200, 2800], "flow_m3h": 600}]},
        {"id": "R2", "terminals": [{"id": "T2", "point_mm": [12000, 4200, 2800], "flow_m3h": 700}]},
        {"id": "R3", "terminals": [{"id": "T3", "point_mm": [16000, 4200, 2800], "flow_m3h": 500}]},
    ]
    if reverse_order:
        rooms = list(reversed(rooms))
    return {
        "project": "test-3room",
        "floor": "5F",
        "zones": [
            {
                "id": "Z1",
                "fcu_tag": "FCU-Z1",
                "fcu_point_mm": [3000, 7000, 2897],
                "direction": direction or [1, 0],
                "water_dn": 25,
                "water_header_offset_mm": 2500.0,
                "rooms": rooms,
            }
        ],
    }


class TestG04Generator(unittest.TestCase):
    def test_2_3_6_rooms_dual_terminals_multi_fcu_and_order_variation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec2 = {
                "zones": [
                    {
                        "id": "Z2R",
                        "fcu_point_mm": [2000, 7000, 2897],
                        "rooms": [
                            {"id": "A", "terminals": [{"id": "A1", "point_mm": [6000, 4000, 2800], "flow_m3h": 950}]},
                            {"id": "B", "terminals": [{"id": "B1", "point_mm": [10000, 4000, 2800], "flow_m3h": 450}]},
                        ],
                    }
                ]
            }
            r2 = generator.execute_in_sim_host(generator.compile_network(spec2), root, "two_rooms.dwg")
            self.assertTrue(r2["reopen_verification"]["verified"])
            # Verified T30 commands only: zero invented SGHS/SBZB/FKZB!
            cmds = {s["cmd"] for s in r2["desktop_commands"]["steps"]}
            self.assertTrue(cmds <= {"FGHZ", "SGGX", "SBLG", "RCOV", "XTXZ", "vla-copy"})
            self.assertFalse(cmds & {"SGHS", "SBZB", "FKZB"})
            # Authentic T30 annotation & schedule class names (P3#10)
            p2, _ = load_sim_dwg(Path(r2["dwg_path"]))
            dxf_classes = {o["dxf_class"] for o in p2["objects"].values()}
            self.assertIn("TCH_HVACDIMENSION", dxf_classes)
            self.assertIn("TCH_SHEET", dxf_classes)
            self.assertNotIn("TCH_HVAC_DIM", dxf_classes)
            self.assertNotIn("TCH_TABLE", dxf_classes)
            self.assertEqual(T30_CLASSES["TCH_HVACDIMENSION"], "TDbHvacDimension")
            self.assertEqual(T30_CLASSES["TCH_SHEET"], "TDbSheet")

            c3a = generator.compile_network(_sample_3room_spec(reverse_order=False))
            c3b = generator.compile_network(_sample_3room_spec(reverse_order=True))
            self.assertEqual(len(c3a["objects"]), len(c3b["objects"]))
            r3 = generator.execute_in_sim_host(c3b, root, "three_rooms_reordered.dwg")
            self.assertEqual(r3["reopen_verification"]["zones"]["Z1"]["total_flow_m3h"], 1800.0)

            spec_rot = {
                "zones": [
                    {
                        "id": "ZROT",
                        "fcu_point_mm": [10000, 20000, 2897],
                        "direction": [0, -1],
                        "rooms": [
                            {"id": "R1", "terminals": [{"id": "T1", "point_mm": [13000, 15000, 2800], "flow_m3h": 500}]},
                            {"id": "R2", "terminals": [{"id": "T2", "point_mm": [13000, 10000, 2800], "flow_m3h": 800}]},
                        ],
                    }
                ]
            }
            r_rot = generator.execute_in_sim_host(generator.compile_network(spec_rot), root, "rotated.dwg")
            self.assertTrue(r_rot["reopen_verification"]["verified"])

            spec6 = {
                "zones": [
                    {
                        "id": "Z6R",
                        "fcu_point_mm": [2000, 10000, 2897],
                        "rooms": [
                            {"id": "R1", "terminals": [{"id": "T1", "point_mm": [6000, 7000, 2800], "flow_m3h": 400}]},
                            {
                                "id": "R2",
                                "terminals": [
                                    {"id": "T2a", "point_mm": [9000, 7000, 2800], "flow_m3h": 675},
                                    {"id": "T2b", "point_mm": [12000, 7000, 2800], "flow_m3h": 675},
                                ],
                            },
                            {"id": "R3", "terminals": [{"id": "T3", "point_mm": [15000, 7000, 2800], "flow_m3h": 500}]},
                            {"id": "R4", "terminals": [{"id": "T4", "point_mm": [18000, 7000, 2800], "flow_m3h": 450}]},
                            {"id": "R5", "terminals": [{"id": "T5", "point_mm": [21000, 7000, 2800], "flow_m3h": 350}]},
                            {"id": "R6", "terminals": [{"id": "T6", "point_mm": [24000, 7000, 2800], "flow_m3h": 300}]},
                        ],
                    }
                ]
            }
            r6 = generator.execute_in_sim_host(generator.compile_network(spec6), root, "six_rooms_dual.dwg")
            self.assertEqual(r6["reopen_verification"]["zones"]["Z6R"]["total_flow_m3h"], 3350.0)

            spec_floor = {
                "zones": [
                    spec2["zones"][0],
                    {
                        "id": "Z_EAST",
                        "fcu_point_mm": [30000, 7000, 2897],
                        "rooms": [
                            {"id": "E1", "terminals": [{"id": "ET1", "point_mm": [34000, 4000, 2800], "flow_m3h": 650}]},
                            {"id": "E2", "terminals": [{"id": "ET2", "point_mm": [38000, 4000, 2800], "flow_m3h": 550}]},
                        ],
                    },
                ]
            }
            rf = generator.execute_in_sim_host(generator.compile_network(spec_floor), root, "whole_floor.dwg")
            self.assertEqual(sorted(rf["reopen_verification"]["zones"]), ["Z2R", "Z_EAST"])

    def test_conflict_rejections_including_same_proj_opposite_terminals(self) -> None:
        with self.assertRaises(ValueError):
            generator.compile_network({"zones": []})

        spec_obs = _sample_3room_spec()
        spec_obs["obstacles"] = [{"id": "BEAM-1", "min_mm": [7500, 6500, 2700], "max_mm": [8500, 7500, 3200]}]
        with self.assertRaises(ValueError):
            generator.compile_network(spec_obs)

        spec_short = _sample_3room_spec()
        spec_short["min_straight_mm"] = 5000.0
        with self.assertRaises(ValueError):
            generator.compile_network(spec_short)

        # Adversarial PoC: same-proj opposite-side terminals MUST be rejected explicitly during input validation
        spec_same_proj = {
            "zones": [
                {
                    "id": "Z_SAME_X",
                    "fcu_point_mm": [2000, 7000, 2897],
                    "rooms": [
                        {"id": "NORTH", "terminals": [{"id": "N1", "point_mm": [8000, 10000, 2800], "flow_m3h": 500}]},
                        {"id": "SOUTH", "terminals": [{"id": "S1", "point_mm": [8000, 4000, 2800], "flow_m3h": 500}]},
                    ],
                }
            ]
        }
        with self.assertRaisesRegex(ValueError, "沿干管轴向间距不足"):
            generator.compile_network(spec_same_proj)


class TestG05ModifierAndH13Audit(unittest.TestCase):
    def test_h13_reaudit_and_negative_classifications(self) -> None:
        if not (modifier.H13_ROOT / "SHA256.txt").is_file():
            self.skipTest("公开仓库不包含 H13 归档成果")
        rep = modifier.reaudit_h13()
        self.assertTrue(rep["verified"])
        self.assertEqual(rep["auto_count"], 3)
        self.assertEqual(rep["ui_recovery_count"], 1)
        self.assertEqual(rep["cases"]["h13-04"]["updated_flow_handles"], ["142", "1C5", "1D8", "1E5"])
        self.assertEqual(sorted(rep["cases"]["h13-04"]["unchanged_plain_texts"]), ["45", "48", "4E"])

        expected = [{"handle": "142", "field": "fields.R27", "before": 600.0, "after": 800.0}]
        before = {"142": {"R27": 600.0}, "143": {"R27": 700.0}, "1F1": {"R27": 500.0}}
        after_same_sum = {"142": {"R27": 750.0}, "143": {"R27": 750.0}, "1F1": {"R27": 500.0}}
        cls_same = modifier.classify_modification_audit(expected, before, after_same_sum)
        self.assertFalse(cls_same["match"])
        self.assertIn("same_total_different_distribution", cls_same["issues"])

        cls_ver = modifier.classify_modification_audit(
            expected,
            before,
            {"142": {"R27": 800.0}, "1E5": {"R27": 800.0}},
            expected_version="AC1032",
            actual_version="AC1027",
            plain_texts_after={"48": "办公室 A 600"},
            expected_texts={"48": "办公室 A 800"},
        )
        self.assertIn("version_mismatch", cls_ver["issues"])
        self.assertIn("stale_ordinary_text", cls_ver["issues"])

    def test_combo_modification_tee_elbow_geometry_sync_and_unverified_binding_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = generator.compile_network(_sample_3room_spec())
            res = generator.execute_in_sim_host(compiled, root, "base.dwg")
            src = Path(res["dwg_path"])
            payload, _ = load_sim_dwg(src)
            objs = payload["objects"]
            fcu_h = next(h for h, o in objs.items() if o["kind"] == "fcu")
            t1_h = next(h for h, o in objs.items() if o["kind"] == "terminal" and o["extra"]["terminal_id"] == "T1")
            t2_h = next(h for h, o in objs.items() if o["kind"] == "terminal" and o["extra"]["terminal_id"] == "T2")
            t3_h = next(h for h, o in objs.items() if o["kind"] == "terminal" and o["extra"]["terminal_id"] == "T3")
            s1_h = next(h for h, o in objs.items() if o["kind"] == "duct" and o["extra"].get("tag") == "Z1-S1")
            b1_h = next(h for h, o in objs.items() if o["kind"] == "duct" and o["extra"].get("tag") == "Z1-B1")
            s3_h = next(h for h, o in objs.items() if o["kind"] == "duct" and o["extra"].get("tag") == "Z1-S3")
            tee1_h = next(h for h, o in objs.items() if o["kind"] == "tee")
            el_h = next(h for h, o in objs.items() if o["kind"] == "elbow")

            # Add an unbound plain text to verify refusal of unverified batch replacement
            unbound_txt_h = "9F00"
            payload["objects"][unbound_txt_h] = {
                "handle": unbound_txt_h,
                "dxf_class": "TextEntity",
                "object_name": "AcDbText",
                "layer": "HVAC-标注",
                "kind": "text",
                "fields": {},
                "geometry": {"PT0": [5000.0, 5000.0, 0.0]},
                "ports": {},
                "visible": True,
                "text": "UNBOUND NOTE",
                "extra": {"binding_verified": False},
            }
            src_unbound = root / "with_unbound.dwg"
            save_sim_dwg(src_unbound, payload)

            with self.assertRaises(ValueError):
                modifier.execute_modification(
                    src_unbound,
                    root / "job-refuse-unbound",
                    {"flow_updates": {t1_h: 850.0}, "batch_text_targets": [unbound_txt_h], "require_verified_binding": True},
                    request_id="mod-refuse-1",
                )

            # Combo modification resizing S1 (main+tee1), B1 (tee1 branch -> shifts PT0/PT2/PT3), and S3 (elbow -> shifts PT0/PT2)!
            old_tee_pt3 = list(objs[tee1_h]["geometry"]["PT3"])
            old_el_pt0 = list(objs[el_h]["geometry"]["PT0"])
            mod_res = modifier.execute_modification(
                src,
                root / "job-combo",
                {
                    "flow_updates": {t1_h: 850.0},
                    "section_updates": {
                        s1_h: {"width_mm": 630.0},
                        b1_h: {"width_mm": 400.0},
                        s3_h: {"width_mm": 320.0},
                    },
                    "tag_updates": {fcu_h: "FCU-Z1-NEW"},
                    "update_annotations": True,
                    "update_schedule": True,
                },
                request_id="mod-combo-1",
            )
            self.assertTrue(mod_res["receipt"]["test_passed"])
            self.assertEqual(mod_res["receipt"]["status"], "simulated_test_passed")
            self.assertFalse(mod_res["receipt"]["verified_output"])
            self.assertFalse(mod_res["receipt"]["deliverable_eligible"])
            # reopen_verification checks EVERY port gap <= 0.15 mm — proving tee & elbow flanges/ducts shifted cleanly!
            self.assertTrue(mod_res["reopen_verification"]["verified"])
            re_payload, _ = load_sim_dwg(root / "job-combo/result.dwg")
            re_objs = re_payload["objects"]
            self.assertNotEqual(re_objs[tee1_h]["geometry"]["PT3"], old_tee_pt3)
            self.assertNotEqual(re_objs[el_h]["geometry"]["PT0"], old_el_pt0)
            self.assertEqual(re_objs[fcu_h]["fields"]["S5"], "FCU-Z1-NEW")
            self.assertEqual(re_objs[t1_h]["fields"]["R27"], 850.0)
            self.assertEqual(re_objs[t2_h]["fields"]["R27"], 700.0)
            self.assertEqual(re_objs[t3_h]["fields"]["R27"], 500.0)
            tbl = next(o for o in re_objs.values() if o["kind"] == "schedule_table")
            self.assertEqual(tbl["extra"]["rows"][0]["fcu_tag"], "FCU-Z1-NEW")
            self.assertEqual(tbl["extra"]["rows"][0]["total_flow_m3h"], 2050.0)


class TestG06ReconnectionAndRepair(unittest.TestCase):
    def test_axial_and_non_axial_obstacle_avoidance_3port_reconnect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = generator.compile_network(_sample_3room_spec())
            res = generator.execute_in_sim_host(compiled, root, "base.dwg")
            src = Path(res["dwg_path"])
            payload, _ = load_sim_dwg(src)
            fcu_h = next(h for h, o in payload["objects"].items() if o["kind"] == "fcu")

            ax_res = reconnect.apply_fcu_reconnect(
                src, root / "job-axial", fcu_h, dx_mm=-150.0, dy_mm=0.0, request_id="reconn-ax-1"
            )
            self.assertEqual(ax_res["overlap"], [fcu_h])
            self.assertTrue(ax_res["receipt"]["test_passed"])
            self.assertFalse(ax_res["receipt"]["verified_output"])
            self.assertFalse(ax_res["receipt"]["deliverable_eligible"])

            nonax_res = reconnect.apply_fcu_reconnect(
                src,
                root / "job-nonaxial",
                fcu_h,
                dx_mm=200.0,
                dy_mm=-1600.0,
                obstacles=[{"id": "COL-1", "min_mm": [2000, 6200, 2700], "max_mm": [2400, 6600, 3600]}],
                request_id="reconn-nonax-1",
            )
            self.assertEqual(nonax_res["overlap"], [fcu_h])
            self.assertTrue(nonax_res["receipt"]["test_passed"])
            self.assertFalse(nonax_res["receipt"]["verified_output"])

            with self.assertRaises(ValueError):
                reconnect.plan_fcu_reconnect(
                    payload,
                    fcu_h,
                    dx_mm=200.0,
                    dy_mm=-1600.0,
                    obstacles=[{"id": "WALL-HIT", "min_mm": [2900, 5100, 2600], "max_mm": [3500, 5700, 3500]}],
                )

    def test_coaxial_merge_collinearity_and_reversed_slot_plus_gap_repair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = generator.compile_network(_sample_3room_spec())
            res = generator.execute_in_sim_host(compiled, root, "base.dwg")
            src = Path(res["dwg_path"])
            payload, _ = load_sim_dwg(src)

            reds = [h for h, o in payload["objects"].items() if o["kind"] == "reducer"]
            with self.assertRaises(ValueError):
                reconnect.plan_splice_merge(payload, reds[0])

            # 1. Adversarial PoC: two parallel ducts offset 1000 mm in Y MUST be rejected as non-collinear!
            offset_payload = {
                "format": "T30_NATIVE_SIM_DWG_V1",
                "version": "AC1032",
                "units": "Millimeters",
                "objects": {
                    "10": {"handle": "10", "dxf_class": "TCH_DBHVACDUCT", "object_name": "TDbHvacDuct", "layer": "DUCT-送风管", "kind": "duct", "fields": {"RUNTIME": 1, "R2": 400.0, "R3": 200.0, "R27": 1000.0, "S3": "送风"}, "geometry": {"START": [0.0, 0.0, 3000.0], "END": [2000.0, 0.0, 3000.0]}, "ports": {"2": "11"}},
                    "11": {"handle": "11", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风法兰", "kind": "flange", "fields": {"RUNTIME": 9, "R2": 400.0, "R3": 200.0, "S3": "送风"}, "geometry": {"PT0": [2000.0, 0.0, 3000.0], "PT2": [2000.2, 0.0, 3000.0]}, "ports": {"1": "10", "2": "12"}},
                    "12": {"handle": "12", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风管件", "kind": "reducer", "fields": {"RUNTIME": 4, "R5": 400.0, "R6": 200.0, "R7": 400.0, "R8": 200.0, "R28": 200.0, "S3": "送风"}, "geometry": {"PT0": [2000.2, 0.0, 3000.0], "PT2": [2500.0, 1000.0, 3000.0]}, "ports": {"1": "11", "2": "13"}},
                    "13": {"handle": "13", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风法兰", "kind": "flange", "fields": {"RUNTIME": 9, "R2": 400.0, "R3": 200.0, "S3": "送风"}, "geometry": {"PT0": [2500.0, 1000.0, 3000.0], "PT2": [2500.2, 1000.0, 3000.0]}, "ports": {"1": "12", "2": "14"}},
                    "14": {"handle": "14", "dxf_class": "TCH_DBHVACDUCT", "object_name": "TDbHvacDuct", "layer": "DUCT-送风管", "kind": "duct", "fields": {"RUNTIME": 1, "R2": 400.0, "R3": 200.0, "R27": 1000.0, "S3": "送风"}, "geometry": {"START": [2500.2, 1000.0, 3000.0], "END": [4500.0, 1000.0, 3000.0]}, "ports": {"1": "13"}},
                },
            }
            with self.assertRaises(ValueError):
                reconnect.plan_splice_merge(offset_payload, "12")

            # 2. Reversed-slot coaxial merge (up connects via slot "1" START, dn connects via slot "2" END) MUST produce exact span!
            rev_payload = {
                "format": "T30_NATIVE_SIM_DWG_V1",
                "version": "AC1032",
                "units": "Millimeters",
                "objects": {
                    "20": {"handle": "20", "dxf_class": "TCH_DBHVACDUCT", "object_name": "TDbHvacDuct", "layer": "DUCT-送风管", "kind": "duct", "fields": {"RUNTIME": 1, "R2": 400.0, "R3": 200.0, "R27": 1000.0, "S3": "送风"}, "geometry": {"START": [2000.0, 0.0, 3000.0], "END": [0.0, 0.0, 3000.0]}, "ports": {"1": "21"}},
                    "21": {"handle": "21", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风法兰", "kind": "flange", "fields": {"RUNTIME": 9, "R2": 400.0, "R3": 200.0, "S3": "送风"}, "geometry": {"PT0": [2000.0, 0.0, 3000.0], "PT2": [2000.2, 0.0, 3000.0]}, "ports": {"1": "20", "2": "22"}},
                    "22": {"handle": "22", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风管件", "kind": "reducer", "fields": {"RUNTIME": 4, "R5": 400.0, "R6": 200.0, "R7": 400.0, "R8": 200.0, "R28": 200.0, "S3": "送风"}, "geometry": {"PT0": [2000.2, 0.0, 3000.0], "PT2": [2200.2, 0.0, 3000.0]}, "ports": {"1": "21", "2": "23"}},
                    "23": {"handle": "23", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风法兰", "kind": "flange", "fields": {"RUNTIME": 9, "R2": 400.0, "R3": 200.0, "S3": "送风"}, "geometry": {"PT0": [2200.2, 0.0, 3000.0], "PT2": [2200.4, 0.0, 3000.0]}, "ports": {"1": "22", "2": "24"}},
                    "24": {"handle": "24", "dxf_class": "TCH_DBHVACDUCT", "object_name": "TDbHvacDuct", "layer": "DUCT-送风管", "kind": "duct", "fields": {"RUNTIME": 1, "R2": 400.0, "R3": 200.0, "R27": 1000.0, "S3": "送风"}, "geometry": {"START": [4500.0, 0.0, 3000.0], "END": [2200.4, 0.0, 3000.0]}, "ports": {"2": "23"}},
                },
            }
            rev_plan = reconnect.plan_splice_merge(rev_payload, "22")
            self.assertAlmostEqual(rev_plan["merged_length_mm"], 4500.0, places=3)

            # 3. Full coaxial merge on 3-room model + disk reopen
            eq_payload = deepcopy(payload)
            r_h = reds[-1]
            r_obj = eq_payload["objects"][r_h]
            fl1 = eq_payload["objects"][r_obj["ports"]["1"]]
            fl2 = eq_payload["objects"][r_obj["ports"]["2"]]
            d_up = next(v for v in fl1["ports"].values() if v != r_h)
            d_dn = next(v for v in fl2["ports"].values() if v != r_h)
            for h_set in (d_up, d_dn, fl1["handle"], fl2["handle"]):
                eq_payload["objects"][h_set]["fields"]["R2"] = 500.0
                eq_payload["objects"][h_set]["fields"]["R3"] = 200.0
            eq_src = root / "eq_reducer.dwg"
            save_sim_dwg(eq_src, eq_payload)
            merge_plan = reconnect.plan_splice_merge(eq_payload, r_h)
            merge_res = reconnect.apply_projected_topology(eq_src, root / "job-merge", merge_plan, request_id="merge-001")
            self.assertTrue(merge_res["receipt"]["test_passed"])
            self.assertFalse(merge_res["receipt"]["verified_output"])

            # 4. Rigid gap repair positive + negative rejections
            gap_payload = {
                "format": "T30_NATIVE_SIM_DWG_V1",
                "version": "AC1032",
                "units": "Millimeters",
                "objects": {
                    "300": {"handle": "300", "dxf_class": "TCH_DBHVACDUCT", "object_name": "TDbHvacDuct", "layer": "DUCT-送风管", "kind": "duct", "fields": {"RUNTIME": 1, "R2": 400.0, "R3": 200.0, "R27": 1000.0, "S3": "送风"}, "geometry": {"START": [1000.0, 2000.0, 3000.0], "END": [3000.0, 2000.0, 3000.0]}, "ports": {"1": "2FF"}},
                    "2FF": {"handle": "2FF", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风法兰", "kind": "flange", "fields": {"RUNTIME": 9, "R2": 400.0, "R3": 200.0, "S3": "送风"}, "geometry": {"PT0": [999.8, 2000.0, 3000.0], "PT2": [1000.0, 2000.0, 3000.0]}, "ports": {"2": "300"}},
                    "301": {"handle": "301", "dxf_class": "TCH_DBHFITTING", "object_name": "TDbHvacFitting", "layer": "DUCT-送风法兰", "kind": "flange", "fields": {"RUNTIME": 9, "R2": 400.0, "R3": 200.0, "S3": "送风"}, "geometry": {"PT0": [3012.0, 2000.0, 3000.0], "PT2": [3012.2, 2000.0, 3000.0]}, "ports": {"2": "302"}},
                    "302": {"handle": "302", "dxf_class": "TCH_DBHVACDUCT", "object_name": "TDbHvacDuct", "layer": "DUCT-送风管", "kind": "duct", "fields": {"RUNTIME": 1, "R2": 400.0, "R3": 200.0, "R27": 1000.0, "S3": "送风"}, "geometry": {"START": [3012.2, 2000.0, 3000.0], "END": [5000.0, 2000.0, 3000.0]}, "ports": {"1": "301"}},
                },
            }
            gap_plan = reconnect.plan_gap_repair(gap_payload, "300", "301", max_gap_mm=50.0)
            self.assertEqual(gap_plan["repaired_gap_mm"], 12.0)
            with self.assertRaises(ValueError):
                reconnect.plan_gap_repair(gap_payload, "300", "301", fabricate_id=True)
            bad_z = deepcopy(gap_payload)
            bad_z["objects"]["301"]["geometry"]["PT0"][2] = 3200.0
            with self.assertRaises(ValueError):
                reconnect.plan_gap_repair(bad_z, "300", "301")
            bad_sec = deepcopy(gap_payload)
            bad_sec["objects"]["301"]["fields"]["R2"] = 500.0
            with self.assertRaises(ValueError):
                reconnect.plan_gap_repair(bad_sec, "300", "301")
            bad_nonuniq = deepcopy(gap_payload)
            bad_nonuniq["objects"]["300"]["ports"] = {}
            with self.assertRaises(ValueError):
                reconnect.plan_gap_repair(bad_nonuniq, "300", "301")


class TestG08SplitSheets(unittest.TestCase):
    def test_split_sheets_full_h10_connectivity_cjk_pdfs_and_stale_detection(self) -> None:
        if not split_sheets.H10_MASTER.is_file():
            self.skipTest("公开仓库不包含 SampleProject 工程样例")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = split_sheets.generate_split_sheets(root, revision="R02")
            audit = out["audit"]
            self.assertTrue(audit["consistent"])
            self.assertFalse(audit["stale_sheet_detected"])
            self.assertFalse(audit["native_cad_dwg_verified"])
            self.assertEqual(audit["air_native_total_connected"], 210)
            self.assertEqual(audit["water_native_total_connected"], 117)
            self.assertEqual(audit["water_pipes_and_fcus_connected"], 61)
            self.assertEqual(audit["air_selection_per_zone"], split_sheets.EXPECTED_H10_AIR_PER_ZONE)
            self.assertGreaterEqual(audit["grid_intersections_checked"], 3)
            self.assertEqual(audit["unique_fcu_count"], 7)
            self.assertTrue(audit["pdfs"]["air_pdf"]["cjk_text_verified"])
            self.assertTrue(audit["pdfs"]["water_pdf"]["cjk_text_verified"])
            self.assertEqual(audit["pdfs"]["air_pdf"]["fcu_schedule_rows_verified"], 7)
            self.assertEqual(audit["pdfs"]["water_pdf"]["fcu_schedule_rows_verified"], 7)
            self.assertGreaterEqual(audit["pdfs"]["air_pdf"]["duct_size_annotations"], 10)
            self.assertGreaterEqual(audit["pdfs"]["water_pdf"]["pipe_dn_annotations"], 10)
            self.assertGreaterEqual(audit["pdfs"]["air_pdf"]["room_ids_verified"], 12)
            self.assertGreaterEqual(audit["pdfs"]["water_pdf"]["room_ids_verified"], 12)

            # Mutate 1 FCU on Air DWG only -> stale_sheet_detected MUST become True!
            air_p = Path(out["air_dwg"])
            water_p = Path(out["water_dwg"])
            air_data, _ = load_sim_dwg(air_p)
            w2_h = next(
                h for h, o in air_data["objects"].items() if o["kind"] == "fcu" and o["extra"].get("zone") == "W2"
            )
            air_data["objects"][w2_h]["geometry"]["PT0"][0] += 500.0
            stale_air = root / "stale_air.dwg"
            save_sim_dwg(stale_air, air_data)
            stale_audit = split_sheets.audit_split_sheets(stale_air, water_p)
            self.assertFalse(stale_audit["consistent"])
            self.assertTrue(stale_audit["stale_sheet_detected"])
            self.assertEqual(stale_audit["stale_diffs"][0]["zone"], "W2")
            self.assertEqual(stale_audit["stale_diffs"][0]["field"], "point_mm")


class TestLiveReadOnlyProbe(unittest.TestCase):
    def test_probe_live_t30_offline_mock_reports_license_status(self) -> None:
        """Offline-safe mock probe verifying caption & license_verified without touching any live acad.exe."""
        class _State:
            IsQuiescent = True

        class _Profiles:
            ActiveProfile = THVAC_PROFILE

        class _Prefs:
            Profiles = _Profiles()

        class _Docs:
            Count = 0

        class _FakeApp:
            HWND = 777009
            mock_pid = 99809
            Caption = "Autodesk AutoCAD 2024 - 未注册版 - [sample-floor.dwg - 只读]"
            Version = "24.3s (Mock)"
            FullName = str(ACAD_IMAGE)
            window_enabled = True
            loaded_arx = set(live_bridge.ESSENTIAL_ARX)
            Preferences = _Prefs()
            Documents = _Docs()

            def GetAcadState(self):
                return _State()

        class _Prov:
            def scan(self):
                return [(99809, 8)]

            def probe(self, pid: int):
                return {"pid": 99809, "start_ms": 1765700009000, "exe": str(ACAD_IMAGE), "elevated": False, "running": True}

        rep = live_bridge.probe_live_t30(app_override=_FakeApp(), provider=_Prov())
        self.assertTrue(rep["connected"])
        self.assertEqual(rep["license_status"], "negative_signal_blocked")
        self.assertTrue(rep["negative_signal_detected"])
        self.assertFalse(rep["license_verified"])
        self.assertFalse(rep["ready_for_zero_doc_write"])
        self.assertFalse(rep["can_write"])
        self.assertIn("未注册版", rep["caption"])

        # Clean caption without external license confirmation MUST stay unknown_unverified & blocked!
        _FakeApp.Caption = "Autodesk AutoCAD 2024"
        rep_clean = live_bridge.probe_live_t30(app_override=_FakeApp(), provider=_Prov())
        self.assertEqual(rep_clean["license_status"], "unknown_unverified")
        self.assertFalse(rep_clean["negative_signal_detected"])
        self.assertFalse(rep_clean["license_verified"])
        self.assertFalse(rep_clean["ready_for_zero_doc_write"])

    @unittest.skipUnless(LIVE_PROBE_ENABLED, "offline default: pass --live-probe explicitly to attach to running acad.exe")
    def test_probe_live_t30_readonly_never_touches_open_docs(self) -> None:
        """Opt-in read-only probe against live acad.exe verifying metadata & license without touching open docs."""
        rep = live_bridge.probe_live_t30()
        self.assertTrue(rep["connected"])
        self.assertEqual(rep["profile"], "THvac30V1")
        self.assertTrue(rep["essentials_loaded"])
        self.assertFalse(rep["elevated"])
        self.assertFalse(rep["can_write"])
        self.assertIn("caption", rep)
        self.assertIn("license_verified", rep)
        self.assertGreaterEqual(rep["arx_count"], 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
