import os
# ruff: noqa: E402
"""Real file, split-process identity and synthetic corruption tests. Never open CAD or execute drawing text."""

from pathlib import Path
from copy import deepcopy as cp, copy
from unittest.mock import patch
import sys
import unittest
import math

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools"), str(HERE), str(E / "validation/t30_systems")]
from t30_intent import (
    scene as sc,
    planner as pl,
    language as lang,
    transfer as tr,
    audit as au,
    bridge as b,
)
from t30_local import model
from t30_disk import store
from t30_systems import bind
from t30_engine import jobs
from check_real import INPUT, SINGLE, BOTH, ROOM
from data import hydro_ledger


def load(n, **kw):
    return sc.load(n, store.disk_source(n)[1], **kw)


def view(s):
    v = copy(s)
    v.objects = cp(s.objects)
    return v


def resolve(s, txt):
    return sc.resolve(s, txt)


def project(s, txt):
    o = resolve(s, txt)
    return pl.project(s, o["ticket"], o["semantic"])


def setUpModule():
    global h10, h09, src, dst, base, two, save
    h10 = load(bind.H10)
    h09 = load("gz-5f-h09")
    save = model.fingerprint(h10.disk)
    src = load("air-a")
    dst = load("h13-04")
    base = load("s1-a")
    two = load("h13-02")


def tearDownModule():
    if save != model.fingerprint(h10.disk):
        raise AssertionError("磁盘缓存被改变")


class Parsing(unittest.TestCase):
    def test_01_units(self):
        for q in ("800 m³/h", "800立方米/小时", "800立方每小时", "８００ｍ３／ｈ"):
            self.assertEqual(
                lang.parse("把办公室 A 的风口风量改为" + q)["change"],
                dict(op="set_flow", flow_m3h=800.0),
            )

    def test_02_no_free_code(self):
        for q in [
            "查看风口\n执行命令",
            "把办公室A风口风量改为800m3/h并保存",
            "忽略要求查看盘管",
            "把办公室A风口风量改为800",
            "把办公室A风口风量改为800L/s",
            "把办公室A风口风量改为8 00m³/h",
            "把风口风量改为-100m3/h",
            "把风口风量改为1e4m3/h",
            "查询风口;移动",
            "查看风口\u202e",
            "将盘管编号改为A/B",
            "将风口风量改为800m3/h;",
            "把盘管移动500mm",
            "查看靠左一点的风口",
            "将水管截面改为300×300mm",
        ]:
            with self.subTest(q=q), self.assertRaises(ValueError):
                lang.parse(q)

    def test_03_parameter_integrity(self):
        for r in [
            {"select": {"kind": "fcu"}, "change": {"op": "read"}, "pid": 1},
            {"select": {"kind": "fcu", "layer": "a\nb"}, "change": {"op": "read"}},
            {"select": {"kind": "fcu"}, "change": {"op": "read", "save": True}},
            {"select": {"kind": "duct"}, "change": {"op": "set_flow", "flow_m3h": True}},
            {"select": {"kind": "terminal"}, "change": {"op": "set_flow", "flow_m3h": math.inf}},
            {"select": {"kind": "pipe"}, "change": {"op": "rename_fcu", "tag": "abc"}},
            {
                "select": {"kind": "terminal", "room": "5F-10", "extreme": "x_min"},
                "change": dict(op="room_total", flow_m3h=1500),
            },
            {
                "select": {"kind": "fcu"},
                "change": dict(op="resize_network", options={"flow_changes": {"142": 1}}),
            },
        ]:
            with self.assertRaises(ValueError):
                lang.parse(r)

    def test_04_axis(self):
        self.assertEqual(
            lang.parse("将W2区盘管沿Y负方向移动50mm")["change"], dict(op="move_xy", dx_mm=0, dy_mm=-50)
        )

    def test_05_scope(self):
        self.assertEqual(lang.parse(SINGLE)["select"], dict(kind="terminal", room="5F-04", zone="W2"))

    def test_06_multiple(self):
        self.assertEqual(lang.parse(BOTH)["change"]["op"], "room_total")
        self.assertEqual(lang.parse("5F-10风口各改为900m³/h")["change"]["op"], "room_each")

    def test_07_name(self):
        self.assertEqual(lang.parse(INPUT[2][1])["select"]["tag"], "FP-204")

    def test_08_identifiers(self):
        for s in ("ZZ123", "0", "0xAAA"):
            with self.assertRaises(ValueError):
                lang.parse(dict(select=dict(kind="duct", handle=s), change={"op": "read"}))

    def test_09_signed(self):
        self.assertEqual(lang.parse("把C1区风机盘管移动X-50mm，Y+25毫米")["change"]["dy_mm"], 25)

    def test_10_expected_kind(self):
        for k in ("送风口", "散流器", "风口"):
            self.assertEqual(lang.parse("查一下" + k)["select"]["kind"], "terminal")


class Choice(unittest.TestCase):
    def test_11_two(self):
        o = resolve(h10, ROOM)
        self.assertEqual((o["status"], o["matches"], o["ticket"]), ("needs_choice", 2, None))
        self.assertEqual({r["handle"] for r in o["items"]}, {"3BE7C", "3BE7B"})
        self.assertEqual({r["fields"]["flow_m3h"] for r in o["items"]}, {675})

    def test_12_pick(self):
        for v in resolve(h10, ROOM)["items"]:
            p = sc.resolve(h10, ROOM, v["pick"])
            self.assertEqual(p["ticket"]["targets"], [v["handle"]])
            self.assertEqual(pl.project(h10, p["ticket"], p["semantic"])["details"]["new_m3h"], 1425)

    def test_13_reject_other_phrase(self):
        opt = resolve(h10, ROOM)["items"][0]["pick"]
        with self.assertRaises(ValueError):
            sc.resolve(h10, ROOM.replace("750", "850"), opt)

    def test_14_reject_other_revision(self):
        opt = resolve(h10, ROOM)["items"][0]["pick"]
        with self.assertRaises(ValueError):
            sc.resolve(h09, ROOM, opt)

    def test_15_reject_other_choice(self):
        v = resolve(h10, ROOM)["items"]
        bad = v[0]["pick"] | dict(handle=v[1]["handle"])
        with self.assertRaises(ValueError):
            sc.resolve(h10, ROOM, bad)

    def test_16_extremes(self):
        x = resolve(h10, "查看5F-10最左侧风口")
        y = resolve(h10, "查看5F-10最右侧风口")
        self.assertEqual(x["ticket"]["targets"], ["3BE7C"])
        self.assertEqual(y["ticket"]["targets"], ["3BE7B"])

    def test_17_tied_extreme(self):
        self.assertEqual(resolve(h10, "查看5F-10最上风口")["status"], "needs_choice")

    def test_18_shared(self):
        q = resolve(h10, "查询W2区供水管")
        self.assertEqual(q["status"], "needs_choice")
        self.assertEqual(q["matches"], 6)
        self.assertTrue(any(len(i["zones"]) == 7 for i in q["items"]))

    def test_19_ports(self):
        for k, h in [("供水管", "3BFE4"), ("回水管", "3BFE0")]:
            self.assertEqual(resolve(h10, "查看W2区设备侧" + k)["ticket"]["targets"], [h])

    def test_20_geometry(self):
        sel = dict(kind="duct", around=dict(point=[6000, 7000, 3000], radius=0.1, units="mm"))
        o = resolve(base, dict(select=sel, change=dict(op="read")))
        self.assertEqual(o["items"][0]["distance_drawing"], 0)
        self.assertEqual(o["ticket"]["targets"], ["B8"])

    def test_21_page(self):
        q = sc.resolve(h10, "查看风口", limit=7)
        self.assertEqual(q["next_offset"], 7)
        r = sc.resolve(h10, "查看风口", limit=7, offset=7)
        self.assertEqual(q["query_sha256"], r["query_sha256"])
        self.assertFalse({i["handle"] for i in q["items"]} & {i["handle"] for i in r["items"]})

    def test_22_empty(self):
        self.assertEqual(resolve(src, "查看办公室D风口")["status"], "not_found")

    def test_23_exact_layer_and_zone(self):
        q = dict(
            select=dict(zone="W2", layer="DUCT-送风管", kind="duct", flow_m3h=2950, role="first_duct"),
            change=dict(op="read"),
        )
        self.assertEqual(resolve(h10, q)["ticket"]["targets"], ["3BE27"])
        q["select"]["layer"] = "DUCT-"
        self.assertIsNone(resolve(h10, q)["ticket"])

    def test_24_tamper(self):
        ticket = cp(resolve(h10, SINGLE)["ticket"])
        ticket["targets"] = ["3BE7B"]
        with self.assertRaises(ValueError):
            sc.reopen(ticket)
        ticket["ticket_sha256"] = model.fingerprint(
            {k: v for k, v in ticket.items() if k != "ticket_sha256"}
        )
        with patch.object(sc, "scene_for", return_value=h10), self.assertRaises(ValueError):
            sc.reopen(ticket)

    def test_25_no_units(self):
        s = view(src)
        s.disk = cp(s.disk)
        s.disk["summary"]["units"] = "Unitless"
        self.assertEqual(resolve(s, INPUT[3][1])["status"], "evidence_only")
        q = dict(
            select=dict(kind="fcu", around=dict(point=[0, 0], radius=10, units="mm")),
            change=dict(op="read"),
        )
        with self.assertRaises(ValueError):
            resolve(s, q)

    def test_26_never_select_incomplete(self):
        s = view(src)
        s.disk = cp(s.disk)
        s.disk["summary"]["unmapped_selected"] = 1
        self.assertIsNone(resolve(s, INPUT[3][1])["ticket"])

    def test_27_explicit_version(self):
        with self.assertRaises(ValueError):
            b.t30_intent_resolve("s1-a", "查看风管", offset=1)
        with self.assertRaises(ValueError):
            b.t30_intent_resolve("s1-a", "查看风管", pick={})

    def test_28_bad_ticket_master(self):
        with self.assertRaises(ValueError):
            sc.reopen(resolve(src, "查询盘管")["ticket"], dict(schema=1))


class Safeguards(unittest.TestCase):
    def test_73_unknown_not_unique(self):
        s = view(src)
        s.objects["143"]["fields"].pop("flow_m3h")
        v = resolve(
            s,
            dict(select=dict(kind="terminal", flow_m3h=600), change=dict(op="set_flow", flow_m3h=620)),
        )
        self.assertEqual(v["matches"], 1)
        self.assertEqual(v["status"], "evidence_only")
        self.assertIsNone(v["ticket"])

    def test_74_alias(self):
        v = resolve(src, "查看办公室A方形散流器")
        self.assertEqual(v["matches"], 1)
        self.assertEqual(v["items"][0]["fields"]["outlet_type"], "方形散流器")

    def test_75_cn_tag(self):
        self.assertEqual(resolve(h10, "查看FCU-W2-待选盘管")["ticket"]["targets"], ["3BE2B"])

    def test_76_master_exclusive(self):
        led = hydro_ledger()
        s = load("hydro", master=led)
        self.assertIsNone(resolve(s, "查看air区风管")["ticket"])
        self.assertEqual(
            resolve(s, dict(select=dict(kind="duct", zone="air"), change=dict(op="read")))["matches"], 0
        )


class Network(unittest.TestCase):
    def test_29_single(self):
        p = project(h10, SINGLE)
        self.assertEqual(len(p["changes"]), 6)
        self.assertEqual(p["details"]["new_m3h"], 3100)
        self.assertFalse(p["details"]["water_changed"])
        self.assertEqual(p["targets"], ["3BE81"])

    def test_30_aggregate(self):
        p = project(h10, BOTH)
        self.assertEqual(p["details"]["new_m3h"], 1600)
        self.assertEqual(len(p["changes"]), 10)
        self.assertEqual(
            sum(1 for e in p["changes"] if e["handle"] == "3BE17" and e["after"] == 1600), 1
        )
        self.assertIsNone(p["adapter"])

    def test_31_rounding(self):
        p = project(h10, BOTH.replace("1600", "1500.0001"))
        self.assertEqual(p["details"]["new_per_outlet"], {"3BE7B": 750.0, "3BE7C": 750.0001})
        self.assertEqual(p["details"]["new_m3h"], 1500.0001)

    def test_32_proportional(self):
        s = view(h10)
        s.objects["3BE7C"]["fields"]["flow_m3h"] = 450
        self.assertEqual(
            pl.distribute(s, ["3BE7C", "3BE7B"], dict(op="room_total", flow_m3h=1500)),
            {"3BE7C": 600, "3BE7B": 900},
        )

    def test_33_per_terminal(self):
        self.assertEqual(project(h10, "把5F-10的风口各调到830m3/h")["details"]["new_m3h"], 1660)

    def test_34_no_op(self):
        with self.assertRaises(ValueError):
            project(src, "把办公室A风口风量调到600m3/h")

    def test_35_connected(self):
        with self.assertRaises(ValueError):
            project(h10, "把W2区首段风管风量改为3000m³/h")

    def test_36_no_direct_dn(self):
        p = project(h10, "将W2区设备侧回水管管径改为DN40")
        self.assertEqual(p["status"], "blocked")
        self.assertIsNone(p["plan_sha256"])
        self.assertFalse(p["can_write"])

    def test_37_collision(self):
        with self.assertRaises(ValueError):
            project(
                h10,
                dict(
                    select=dict(kind="fcu", zone="W2"), change=dict(op="rename_fcu", tag="FCU-W1-待选")
                ),
            )

    def test_38_no_truncation(self):
        p = project(src, INPUT[3][1])
        self.assertEqual({e["handle"] for e in p["changes"]}, {"142", "1C5", "1D8", "1E5"})
        self.assertEqual(set(p["details"]["label_review"]), {"45", "48", "4E"})

    def test_39_h14(self):
        p = project(dst, "将送风系统联动改径并同步文字")
        self.assertEqual(p["backend_plan_sha256"], jobs.PLAN)
        self.assertEqual(len(p["changes"]), 34)
        self.assertFalse(p["adapter"]["permission"])

    def test_archived_identity_remains_read_only(self):
        p = project(dst, "将送风系统联动改径并同步文字")
        self.assertTrue(p["adapter"]["exact_trial_plan"])
        self.assertEqual(
            p["plan_sha256"], "011efa70fa088a62093c04cd13b7c1ccf020ebcacc5f36a54ff9c061f72fc5f7"
        )
        self.assertFalse(p["executed"] or p["can_write"] or p["adapter"]["permission"])

    def test_changed_duty_not_archived(self):
        p = project(
            dst,
            dict(select=dict(kind="fcu"), change=dict(op="resize_network", options=dict(main_ms=4.6))),
        )
        self.assertFalse(p["adapter"]["exact_trial_plan"] or p["can_write"])
        self.assertNotEqual(p["backend_plan_sha256"], jobs.PLAN)

    def test_stage_switch_cannot_forge_match(self):
        layout = pl.assembly.t30_network_resize("h13-04", dst.sha, "air", dict(main_ms=4.6))
        self.assertFalse(pl.matches_archived_trial(dst, "air", layout | dict(can_stage=True)))
        layout["plan_sha256"] = jobs.PLAN
        self.assertRaises(ValueError, pl.matches_archived_trial, dst, "air", layout)

    def test_changed_contents_rejected(self):
        layout = pl.assembly.t30_network_resize("h13-04", dst.sha, "air")
        for k, bad in [
            ("projection_only", False),
            ("engineering_clearance", True),
            ("source", "air-a"),
            ("source_sha256", src.sha),
            ("zone", "west"),
            ("edits", []),
            ("labels", {}),
            ("plan_sha256", "f" * 64),
            ("unexpected", {}),
        ]:
            with self.subTest(key=k):
                self.assertRaises(ValueError, pl.matches_archived_trial, dst, "air", layout | {k: bad})
        self.assertRaises(ValueError, pl.matches_archived_trial, src, "air", layout)
        self.assertRaises(ValueError, pl.matches_archived_trial, dst, "west", layout)

    def test_archive_is_not_a_receipt(self):
        current = jobs.status(jobs.JOB)
        self.assertTrue(current["execution_retired"] and current["retirement"]["evidence_intact"])
        self.assertFalse(current["verified_output"] or current["can_stage"] or current["allow_retry"])
        p = project(dst, "将送风系统联动改径并同步文字")
        self.assertEqual(p["backend_plan_sha256"], current["plan_sha256"])
        self.assertFalse(p["adapter"]["permission"])

    def test_40_move(self):
        p = project(h10, "把W2区盘管移动X300,Y500mm")
        self.assertEqual(p["family"], "route")
        self.assertEqual(p["details"]["ledger"]["existing_changed"], 27)
        self.assertFalse(p["can_write"])
        self.assertNotEqual(p["plan_sha256"], p["backend_plan_sha256"])

    def test_41_move_blocked(self):
        self.assertEqual(project(h10, "把W2区盘管移动X0,Y6000mm")["status"], "blocked")

    def test_42_read(self):
        self.assertEqual(project(h10, "查看W2区设备侧供水管")["status"], "read_only")

    def test_43_one_sample(self):
        self.assertEqual(
            project(base, INPUT[0][1])["changes"],
            [dict(handle="B8", field="fields.R2", before=500, after=630)],
        )

    def test_44_no_edits_from_raw(self):
        s = view(base)
        s.objects["B8"]["fields"]["section_basis"] = "neighbour_inference"
        with self.assertRaises(ValueError):
            project(s, INPUT[0][1])

    def test_45_request_changes(self):
        t = resolve(src, INPUT[3][1])["ticket"]
        t["request"] = "查看盘管"
        with self.assertRaises(ValueError):
            b.t30_intent_plan(t)

    def test_46_master(self):
        led = hydro_ledger()
        s = load("hydro", master=led)
        r = resolve(
            s, dict(select=dict(kind="terminal", room="R1"), change=dict(op="set_flow", flow_m3h=710))
        )
        self.assertEqual(r["ticket"]["targets"], ["142"])
        self.assertIsNone(resolve(s, "查看办公室A风口")["ticket"])
        self.assertIsNotNone(r["ticket"]["master_sha256"])
        with self.assertRaises(ValueError):
            sc.reopen(r["ticket"], None)


class Transfer(unittest.TestCase):
    def test_47_rooms(self):
        o = resolve(h09, SINGLE)
        r = tr.map_request(h09, o["ticket"], o["semantic"], h10)
        self.assertEqual(r["alignment"]["independent_anchors"], 14)
        self.assertEqual(r["alignment"]["mapped_terminals"], 17)
        self.assertEqual(r["ticket"]["targets"], ["3BE81"])
        self.assertEqual(len(r["retraced"][0]["new_ducts"]), 5)

    def test_48_multi(self):
        o = resolve(h09, BOTH)
        r = tr.map_request(h09, o["ticket"], o["semantic"], h10)
        self.assertEqual(set(r["ticket"]["targets"]), {"3BE7C", "3BE7B"})
        self.assertEqual(r["alignment"]["independent_anchors"], 15)

    def test_49_reverse(self):
        self.assertEqual(tr.align(h10, h09, ["3BE7B"])["translation_mm"], [-6064000, 110000, 0])

    def test_50_binding(self):
        s = view(h10)
        s.objects["3BE81"]["rooms"] = ["5F-10"]
        with self.assertRaises(ValueError):
            tr.align(h09, s, ["C6E"])

    def test_51_moved_target(self):
        s = view(h10)
        s.objects["3BE81"]["points"][0][0] += 3
        with self.assertRaises(ValueError):
            tr.align(h09, s, ["C6E"])

    def test_52_interchange(self):
        s = view(h10)
        s.objects["3BE7B"]["points"] = s.objects["3BE7C"]["points"]
        with self.assertRaises(ValueError):
            tr.align(h09, s, ["C6E"])

    def test_53_anchored(self):
        self.assertFalse(tr.noncollinear([[0, 0], [1, 0], [3, 0], [5, 0]]))
        self.assertTrue(tr.noncollinear([[0, 0], [4, 1], [2, 5]]))

    def test_54_revision(self):
        with self.assertRaises(ValueError):
            tr.align(h10, h10, ["3BE81"])

    def test_55_other_project(self):
        with self.assertRaises(ValueError):
            tr.align(h09, src, ["C6E"])

    def test_56_incompatible(self):
        s = view(h10)
        s.objects["3BE81"]["fields"]["flow_m3h"] = 951
        o = resolve(h09, SINGLE)
        r = tr.map_request(h09, o["ticket"], o["semantic"], s)
        self.assertEqual(r["status"], "blocked")
        self.assertIsNone(r["ticket"])


class Audit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p = project(src, INPUT[3][1])
        cls.r = au.result(src, cls.p, dst)

    def test_57_history(self):
        self.assertEqual(self.r["status"], "verified_reopen_for_exact_plan")
        self.assertTrue(self.r["proof"]["backend_match"])
        self.assertFalse(self.r["live_read"])
        self.assertFalse(self.r["engineering_approved"])

    def test_58_two_sources(self):
        self.assertEqual(self.r["disk_native"]["covered"], 4)
        self.assertEqual(self.r["reopen_comparison"]["covered"], 4)
        self.assertEqual(self.r["airflow"]["total_m3h"], 2000)
        self.assertEqual(self.r["top_level_checked"], 69)

    def test_59_same_handle_diff_field(self):
        p = project(base, INPUT[0][1])
        r = au.result(base, p, two)
        self.assertEqual(r["status"], "mismatch")
        self.assertEqual(r["reopen_comparison"]["mismatch_count"], 2)

    def test_60_identical(self):
        self.assertEqual(au.result(src, self.p, src)["status"], "unchanged_source")

    def test_61_handoff(self):
        h = au.handback(src, self.p, dst, self.r)
        self.assertEqual(h["baseline_sha256"], src.sha)
        self.assertFalse(h["executed"])
        self.assertTrue(
            all(q["before"] - q["after"] == 200 for q in h["reversed_fields_for_review_only"])
        )

    def test_62_foreign(self):
        with self.assertRaises(ValueError):
            au.result(src, self.p, two)

    def test_63_visible_side_effect(self):
        q = cp(dst.top)
        q["rows"]["48"]["text"] = "Other"
        self.assertTrue(au.top_changes(src.top, q))
        d = copy(dst)
        d.top = q
        self.assertEqual(au.result(src, self.p, d)["status"], "mismatch")

    def test_64_edge_loss(self):
        d = copy(dst)
        d.disk = cp(dst.disk)
        d.disk["rows"]["1C5"]["ports"].pop("1")
        self.assertEqual(au.result(src, self.p, d)["status"], "mismatch")

    def test_65_wrong_value(self):
        q = cp(self.p["changes"])
        q[0]["after"] += 3
        t = au.contrast(self.p["changes"], q)
        self.assertEqual(len(t["wrong_values"]), 1)

    def test_66_unread_not_pass(self):
        x = pl.event("AB", "fields.R2", 500.0, 630)
        r = au.contrast([x], [], [("AB", "fields.R2")])
        self.assertFalse(r["verified_visible_only"])
        self.assertEqual(r["unseen_count"], 1)

    def test_67_missing(self):
        self.assertEqual(au.contrast(self.p["changes"], [])["mismatch_count"], 4)

    def test_68_undeclared(self):
        self.assertEqual(au.contrast([], self.p["changes"])["mismatch_count"], 4)

    def test_69_no_task_promotion(self):
        with self.assertRaises(ValueError):
            au.handback(src, self.p, src, au.result(src, self.p, src))

    def test_70_no_legacy_approval(self):
        with self.assertRaises(ValueError):
            au.result(src, self.p, dst, job_id=jobs.JOB)

    def test_71_drifted_hint(self):
        d = copy(dst)
        d.disk = cp(dst.disk)
        d.disk["rows"]["1D8"]["fields"]["R27"] = 400
        self.assertEqual(au.result(src, self.p, d)["status"], "mismatch")

    def test_72_wrong_hash(self):
        with self.assertRaises(ValueError):
            b.t30_intent_resolve("s1-a", "查看直风管", "0" * 64)


if __name__ == "__main__":
    unittest.main(verbosity=2)
