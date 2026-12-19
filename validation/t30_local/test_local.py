"""No CAD commands, document writes, or desktop attach. Includes real DWG reads and mocked COM setters."""

# ruff: noqa: E402
import copy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

K = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(K / "tools"), "CAD_WORKFLOW_ROOT/tools"]
from hvac_stage.store import index
from t30_local import READ, WRITE, bridge, jobs, live, model, native, plan


def key(alias):
    return index()["files"][model.ALIASES[alias]]


def test_plan(alias, h, **change):
    return plan.preview(alias, key(alias), h, change)


class Catalog(unittest.TestCase):
    def test_catalog(self):
        info = bridge.t30_local_capabilities()
        self.assertEqual(len(info["aliases"]), 11)
        self.assertEqual(len(info["actions"]), 6)
        self.assertFalse(info["attachment_errors"])
        self.assertEqual(tuple(bridge.ALL), READ + WRITE)

    def test_all_evidence_sets(self):
        for name, count in [
            ("s1-a", 1),
            ("s1-b", 1),
            ("air-a", 36),
            ("air-b", 36),
            ("hydro", 50),
            ("water", 26),
            ("west", 36),
            ("gz-5f-h09", 156),
            ("gz-5f-h10", 320),
        ]:
            rec, edges, proof, paths = model.overlays(name, key(name))
            self.assertEqual(len(rec), count)
            self.assertTrue(proof)
            for h, items in edges.items():
                for item in items:
                    self.assertIn(h, [t["handle"] for t in edges[item["handle"]]])

    def test_nonmatch(self):
        self.assertIsNone(model.by_sha("0" * 64))

    def test_paths(self):
        for n in [
            "C:/private.dwg",
            "CAD_WORKFLOW_ROOT/runs/../tools/x.dwg",
            "//remote/share/z.dwg",
            "CAD_WORKFLOW_ROOT/runs/a.dwg:alt.dwg",
            "CAD_WORKFLOW_ROOT/validation/test_mcp.py",
            "wrong",
            "bad\n",
        ]:
            with self.subTest(n=n):
                self.assertRaises(ValueError, model.resolve, n)

    def test_changed_readback(self):
        self.assertRaises(ValueError, model.overlays, "air-a", key("air-b"))

    def test_bad_extra_evidence(self):
        with patch.dict(model.ATTACHMENTS, {"S1-A.json": "0" * 64}):
            self.assertRaises(ValueError, model.fixture, "S1-A")

    def test_unknown_handle(self):
        for h in ["0", "00", "0x123", "FF\n", "-1", "abc\u202e", "A" * 18, None, 1]:
            self.assertRaises(ValueError, model.handle, h)

    def test_no_unknown_units(self):
        with patch.object(model, "load", return_value={"meta": {"units": "Unitless"}}):
            self.assertRaises(ValueError, model.find, "demo-a", near_mm=[1, 2], radius_mm=2)

    def test_bad_filters(self):
        for args in [
            dict(limit=0),
            dict(limit=51),
            dict(offset=2),
            dict(near_mm=[0, 1]),
            dict(radius_mm=3),
            dict(near_mm=[0, 1, 2, 3], radius_mm=1),
        ]:
            self.assertRaises(ValueError, model.find, "demo-a", **args)

    def test_never_infer_unknown(self):
        a = model.find("sample:空调水路.dwg", kind="native")
        self.assertGreater(a["native_count"], 0)
        self.assertEqual(a["readback_objects"], 0)
        self.assertNotIn("geometry", a["items"][0])
        self.assertNotIn("ports", a["items"][0])

    def test_wrong_hash(self):
        self.assertRaises(ValueError, model.load, "s1-a", "0" * 64)

    def test_signed_reference(self):
        self.assertRaises(ValueError, model.valid_hash, "A" * 64)


class Local(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = "gz-5f-h10"
        cls.rev = key(cls.src)
        cls.m = model.load(cls.src)
        cls.fcu = model.find(cls.src, zone="W2", kind="fcu")["items"][0]["handle"]

    def plan(self, h, **action):
        return test_plan(self.src, h, **action)

    def test_all_types(self):
        r = model.find(self.src, kind="native")
        self.assertEqual([r["total"], r["matches"], len(r["counts"])], [69328, 320, 10])
        self.assertEqual(r["counts"]["fcu"], 7)

    def test_types_and_layers(self):
        t = self.m["rows"]["3C035"]
        self.assertEqual((t["layer"], t["readback_layer"]), ("PIPE-空冷供水", "VPIPE-空冷供水"))
        self.assertEqual(self.m["meta"]["layer_discrepancy_count"], 14)

    def test_device_ports(self):
        rec = model.inspect(self.src, self.rev, self.fcu.lower(), 3)
        self.assertEqual(rec["object"]["ports"], {"2": "3BFE4", "3": "3BFE0", "4": "3BE2A"})
        self.assertEqual(len({t["handle"] for t in rec["context"]}), len(rec["context"]))
        self.assertGreater(len(rec["context"]), 3)

    def test_unknown_handle(self):
        self.assertRaises(ValueError, model.inspect, self.src, self.rev, "FFFFFF")

    def test_no_hops(self):
        self.assertEqual(model.inspect(self.src, self.rev, self.fcu, 0)["context"], [])

    def test_near_segment_not_center(self):
        a = model.find(self.src, kind="duct", near_mm=[6071500, -99000], radius_mm=1)
        self.assertEqual(a["items"][0]["handle"], "3BF0F")
        self.assertEqual(a["items"][0]["distance_mm"], 0)

    def test_near_z(self):
        a = model.find(self.src, kind="duct", near_mm=[6071500, -99000, 2000], radius_mm=2)
        self.assertFalse(a["matches"])

    def test_pages(self):
        a = model.find(self.src, kind="terminal", zone="W2", limit=2)
        b = model.find(
            self.src,
            kind="terminal",
            zone="W2",
            limit=2,
            expected_sha256=self.rev,
            offset=a["next_offset"],
        )
        self.assertEqual(len({r["handle"] for r in a["items"] + b["items"]}), 3)
        self.assertIsNone(b["next_offset"])

    def test_changed_page(self):
        self.assertRaises(ValueError, model.find, self.src, offset=1, expected_sha256="0" * 64)

    def test_service(self):
        r = self.m["rows"]["3BFE4"]
        self.assertEqual((r["service"], r["dn"]), ("空冷供水", 32))
        self.assertEqual(sum(x["basis"] == "water_node_xyz" for x in r["neighbors"]), 2)

    def test_terminal_not_native_port(self):
        r = self.m["rows"]["3BE81"]
        self.assertFalse(r["ports"])
        self.assertEqual(r["neighbors"][0]["basis"], "terminal_route_xy")

    def test_moving_device(self):
        r = self.plan(self.fcu, op="move_xy", dx_mm=-500, dy_mm=0)
        self.assertEqual(r["backend"], "plan_only")
        self.assertEqual(r["review_handles"], ["3BE2A", "3BFE0", "3BFE4"])
        a, b, c = r["reconnection_review"]
        self.assertEqual((a["original_span_mm"], a["action"]), (300, "retrace_crossed_anchor"))
        self.assertEqual((b["original_span_mm"], b["straight_distance_mm"]), (650, 150))
        self.assertFalse(r["executed"])

    def test_small_move(self):
        a = self.plan(self.fcu, op="move_xy", dx_mm=-100, dy_mm=0)
        self.assertEqual(a["reconnection_review"][0]["action"], "resize_candidate")
        self.assertTrue(a["blocking"])

    def test_outlet_moved(self):
        self.assertTrue(self.plan("3BE81", op="move_xy", dx_mm=1100, dy_mm=0)["blocking"])

    def test_terminal_flow(self):
        p = self.plan("3BE81", op="set_flow", flow_m3h=1000)
        self.assertEqual(len(p["changes"]), 6)
        self.assertEqual(p["changes"][1]["after"], 3000)
        self.assertNotIn("3BE80", p["write_handles"])
        self.assertFalse(p["executed"])
        self.assertTrue(any(k["over_trial_5_ms"] for k in p["velocity_screen"]))

    def test_split_terminal_flow(self):
        pair = model.find(self.src, kind="terminal", zone="C2")["items"]
        x = self.plan(pair[0]["handle"], op="set_flow", flow_m3h=725)
        self.assertEqual(x["changes"][1]["after"], 1400)
        self.assertNotIn(pair[1]["handle"], x["write_handles"])

    def test_dont_change_network_duct(self):
        self.assertRaises(ValueError, self.plan, "3BE27", op="set_flow", flow_m3h=1000)

    def test_connected_width(self):
        self.assertTrue(self.plan("3BE27", op="resize_duct", width_mm=1500, height_mm=120)["blocking"])

    def test_pipe_block(self):
        self.assertEqual(self.plan("3BFE4", op="set_dn", dn=40)["backend"], "plan_only")

    def test_wrong_type(self):
        self.assertRaises(ValueError, self.plan, "3BE81", op="set_dn", dn=25)

    def test_duplicate_name(self):
        self.assertRaises(ValueError, self.plan, self.fcu, op="rename_fcu", tag="FCU-W1-待选")

    def test_same_name(self):
        self.assertRaises(ValueError, self.plan, self.fcu, op="rename_fcu", tag="FCU-W2-待选")

    def test_new_name(self):
        self.assertEqual(
            self.plan(self.fcu, op="rename_fcu", tag="设备-新代号")["changes"][0]["field"], "fields.S5"
        )

    def test_intent_hash(self):
        a = self.plan("3BE81", op="set_flow", flow_m3h=1000)
        b = self.plan("3be81", flow_m3h=1000.0, op="set_flow")
        self.assertEqual(a, b)
        self.assertNotEqual(
            a["plan_sha256"], self.plan("3BE81", op="set_flow", flow_m3h=1050)["plan_sha256"]
        )
        self.assertEqual(self.m["rows"]["3BE81"]["flow_m3h"], 950)

    def test_h09_not_same_model(self):
        x = model.find("gz-5f-h09", zone="W2", kind="terminal")
        self.assertEqual(x["matches"], 3)
        self.assertNotIn("3BE81", {t["handle"] for t in x["items"]})
        self.assertFalse(model.find("gz-5f-h09", kind="fcu")["matches"])

    def test_other_template(self):
        a = model.find("hydro", kind="fcu")["items"][0]
        self.assertEqual(a["handle"], "137")
        self.assertEqual(
            model.inspect("hydro", key("hydro"), a["handle"])["object"]["ports"]["2"], "20E"
        )


class Safety(unittest.TestCase):
    def test_untyped(self):
        for op in [
            dict(op="command"),
            dict(op="set_flow", flow_m3h=True),
            dict(op="set_flow", flow_m3h=float("inf")),
            dict(op="move_xy", dx_mm=-1, dy_mm=8, run=True),
            dict(op="set_dn", dn=0),
            dict(op="set_text", text="abc\n_.QUIT"),
            dict(op="rename_fcu", tag=";Q"),
            dict(op="set_text", text="$(x)"),
            dict(op="set_flow", flow_m3h="0"),
        ]:
            with self.subTest(op=op):
                self.assertRaises(ValueError, plan.action, op)

    def test_pid(self):
        for bad in [True, 0, -2, 2**32]:
            self.assertRaises(ValueError, live.pid_ok, bad)

    def test_limit(self):
        for handles in [[], ["A", "a"], [hex(i)[2:] for i in range(1, 34)]]:
            self.assertRaises(ValueError, live.validated_request, "s1-a", key("s1-a"), handles, 1)

    def test_invalid_job(self):
        for bad in ["local-../work", "/tmp/other", "A" * 32, "local-" + "a" * 31]:
            self.assertRaises(ValueError, jobs.jobpath, bad)

    def test_request_id(self):
        for bad in ["../demo", "..", "x" * 65, "abc\n1234"]:
            self.assertRaises(ValueError, jobs.job_name, "f" * 64, bad)

    def test_hash_gate(self):
        with patch.object(jobs, "once") as write:
            self.assertRaises(
                ValueError,
                jobs.stage,
                "s1-a",
                key("s1-a"),
                "B8",
                dict(op="set_flow", flow_m3h=1900),
                "0" * 64,
                "abcdefgh",
            )
            write.assert_not_called()

    def test_cli_writes_absent(self):
        self.assertFalse({t.__name__ for t in bridge.RO_FUNCS} & set(WRITE))

    def test_bad_job_hash(self):
        with patch.object(
            jobs,
            "read_job",
            return_value={"plan_sha256": "e" * 64, "job": "bad", "request_id": "abcdefgh"},
        ):
            self.assertRaises(ValueError, jobs.verified, "local-" + "b" * 32)

    def test_wrong_pid_and_open(self):
        p = test_plan("s1-a", "B8", op="resize_duct", width_mm=630, height_mm=200)
        for pid, count in [(888, 0), (111, 1), (111, 2)]:
            app = SimpleNamespace(Documents=SimpleNamespace(Count=count))
            self.assertRaises(ValueError, native.eligible, dict(pid=pid, documents=count), 111, app, p)

    def test_reject_occupied(self):
        p = test_plan("s1-a", "B8", op="resize_duct", width_mm=630, height_mm=200)
        with (
            patch.object(jobs, "verified", return_value=(None, p)),
            patch(
                "hvac_stage.resident.call_live",
                return_value={"session_verified": True, "pid": 3, "documents": 1},
            ),
            patch.object(jobs, "fresh_attempt") as mut,
        ):
            self.assertRaises(
                ValueError, jobs.apply, "no-target", p["plan_sha256"], jobs.NATIVE_CONFIRM, 3
            )
            mut.assert_not_called()

    def test_gate(self):
        p = test_plan("demo-a", "FD", op="set_text", text="T1 复核")
        with (
            patch.object(jobs, "verified", return_value=(None, p)),
            patch.object(jobs, "fresh_attempt") as mut,
        ):
            self.assertRaises(ValueError, jobs.apply, "no-target", p["plan_sha256"], "")
            self.assertRaises(ValueError, jobs.apply, "no-target", "1" * 64, jobs.CORE_CONFIRM)
            mut.assert_not_called()

    def test_guard_ignores_user_graphics(self):
        r = {"handle": "17", "layer": "L", "neighbors": []}
        o = SimpleNamespace(
            Handle="17", Layer="L", ObjectName="AcDbText", TextString="original", Update=Mock()
        )
        self.assertRaises(
            ValueError,
            native.modify,
            o,
            {"handle": "17", "field": "fields.S5", "before": "original", "after": "xx"},
            r,
        )
        o.Update.assert_not_called()

    def test_conflicting_id(self):
        obj = SimpleNamespace(
            HandleToObject=lambda h: SimpleNamespace(ObjectID=4294967299 if h == "1" else 3, Handle=h)
        )
        m = {"rows": {h: {"dxf_class": "TCH_PIPE"} for h in ["1", "2"]}}
        self.assertRaises(ValueError, live.ids, obj, m, lambda: None)

    def test_s1_replay_before_after(self):
        a = model.load("s1-a")
        b = model.load("s1-b")
        d = plan.delta(a, b)
        self.assertEqual(d["changed"]["B8"], ["fields.R2", "fields.R27"])
        self.assertEqual(len(d["changed"]), 7)
        x = plan.compare("s1-a", "s1-b", ["B8"], key("s1-a"), key("s1-b"))
        self.assertEqual(x["unexpected_count"], 6)
        self.assertFalse(x["observed_scope_matches"])

    def test_mock_single_duct(self):
        src = model.load("s1-a")
        ref = src["rows"]["B8"]
        obj = SimpleNamespace(
            Handle="B8",
            Layer=ref["layer"],
            ObjectName="TDbHvacDuct",
            Hvac_Runtime=1,
            Hvac_R2=500,
            Hvac_R3=200,
            Hvac_R27=1800,
            Update=Mock(),
        )
        for patch_data, attribute, result in [
            (dict(op="resize_duct", width_mm=630, height_mm=200), "Hvac_R2", 630),
            (dict(op="set_flow", flow_m3h=1900), "Hvac_R27", 1900),
        ]:
            p = test_plan("s1-a", "B8", **patch_data)
            native.modify(obj, p["changes"][0], ref)
            self.assertEqual(getattr(obj, attribute), result)
        self.assertEqual(obj.Update.call_count, 2)

    def test_guard_others(self):
        p = test_plan("s1-a", "B8", op="set_flow", flow_m3h=1900)
        before = {"B8": {"fields": {"R27": 1800}}, "AA": {"fields": {"R27": 240}}}
        want = native.predicted(before, p)
        self.assertEqual(before["B8"]["fields"]["R27"], 1800)
        self.assertEqual(want["B8"]["fields"]["R27"], 1900)
        obs = copy.deepcopy(want)
        obs["AA"]["fields"]["R27"] = 239
        self.assertRaises(ValueError, native.equal_measurements, want, obs)

    def test_old_value_guard(self):
        p = test_plan("s1-a", "B8", op="set_flow", flow_m3h=1900)
        self.assertRaises(ValueError, native.predicted, {"B8": {"fields": {"R27": 1700}}}, p)

    def test_ordinary_target_only(self):
        a = model.load("demo-a")
        p = test_plan("demo-a", "FD", op="set_text", text="T1 复核")
        b = copy.deepcopy(a)
        b["rows"]["FD"]["text"] = "T1 复核"
        b["sha256"] = "different"
        self.assertEqual(jobs.validate_disk(a, b, p)["outside_changes"], 0)
        b["rows"]["12D"]["text"] = "changed"
        self.assertRaises(ValueError, jobs.validate_disk, a, b, p)

    def test_changes_not_silent(self):
        a = model.load("demo-a")
        p = test_plan("demo-a", "FD", op="set_text", text="T1 复核")
        b = copy.deepcopy(a)
        b["sha256"] = "new"
        b["rows"].pop("FE")
        self.assertRaises(ValueError, jobs.validate_disk, a, b, p)

    def test_no_write_external(self):
        self.assertRaises(
            ValueError,
            jobs.stage,
            "CAD_WORKFLOW_ROOT/inbox/any.dwg",
            "0" * 64,
            "A",
            {},
            "0" * 64,
            "abcde123",
        )

    def test_experimental_only(self):
        self.assertFalse(bridge.t30_local_capabilities()["limits"]["native_positive_desktop_test"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
