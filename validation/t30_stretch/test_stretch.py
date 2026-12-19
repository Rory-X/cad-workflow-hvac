# ruff: noqa: E402
"""Isolated invariants and negative cases. No CAD connection, no real task or side effects in runs/."""

import sys
import unittest
import time
import tempfile
from pathlib import Path
from unittest.mock import patch
from copy import deepcopy as clone

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools", str(HERE)]
from t30_stretch import guard, commands as c, jobs as j, bridge, h14, evidence as e
from t30_engine import jobs as branch
from mock_shift import group


def setUpModule():
    global A, B
    A = e.build("h14")
    B = e.build("h15")


def frame_wrapper(t, post=True):
    return dict(
        frame=clone(t.target if post else t.m["frame"]),
        text={
            k: dict(handle=k, layer=o["layer"], object_name="AcDbText", point=o["point"], text=o["text"])
            for k, o in t.m["rows"].items()
            if o["kind"] == "text"
        },
        lengths={k: o["fields"]["R28"] for k, o in t.disk["rows"].items() if o["kind"] == "reducer"},
    )


def synthetic(t):
    dest = clone(t.projected)
    key = "7" * 64
    dest["summary"]["sha256"] = key
    new = clone(t.raw)
    new["sha256"] = key
    for h in t.review["targets"]:
        new["signatures"][h] += "fake"
    top = dict(
        sha256=key,
        units="Millimeters",
        total=len(t.m["rows"]),
        native=len(t.target),
        layouts=clone(t.m["meta"]["layouts"]),
        items=[
            [h, *row]
            for h, row in e.checks.disk_expected(t.m, dict(labels=t.plan.get("labels", {}))).items()
        ],
    )
    return t, dest, new, top


class Plan(unittest.TestCase):
    def test_frame(self):
        self.assertEqual(B.review["review_sha256"], j.REVIEW)

    def test_h14(self):
        self.assertEqual(A.plan["plan_sha256"], branch.PLAN)
        self.assertEqual(A.review["protected_entity_records"], 279)

    def test_air(self):
        self.assertEqual(A.review["duct_width_evidence"]["1E5"]["peers"], ["1E9"])
        self.assertEqual(A.review["duct_width_evidence"]["1D8"]["peers"], ["1D6", "1E7"])

    def test_no_authority(self):
        self.assertFalse(B.review["can_write"] or B.review["executed"] or A.review["can_write"])

    def test_sizes(self):
        self.assertEqual(
            (len(B.plan["edits"]), len(B.review["targets"]), B.review["protected_entity_records"]),
            (32, 17, 297),
        )

    def test_extra_witness(self):
        self.assertFalse(B.review["notes"][0]["replace"])
        self.assertEqual(B.review["notes"][0]["handle"], "4D")

    def test_air_length(self):
        self.assertEqual(B.plan["air"]["signed_after_mm"], 2429.6)

    def test_water(self):
        self.assertEqual(
            [a["legs"][-1]["signed_after_mm"] for a in B.plan["water"]], [5289.3289, 5388.4474]
        )

    def test_grade(self):
        self.assertFalse(B.review["window"]["protected_grade_crossing"]["connected"])

    def test_stale(self):
        self.assertRaises(
            ValueError, e.core, "h15", B.m, B.plan | dict(delta_mm=[1, 0, 0]), None, B.raw, B.disk
        )

    def test_no_plan_switch(self):
        self.assertRaises(ValueError, e.core, "h14", B.m, B.plan, None, B.raw, B.disk)

    def test_anchor(self):
        self.assertTrue(all(B.target[h] == B.m["frame"][h] for h in e.FIXED))

    def test_unknown(self):
        self.assertRaises(ValueError, e.build, "h13-03")

    def test_port_collision(self):
        d = clone(B.disk)
        d["rows"]["20E"]["ports"]["1"] = "216"
        self.assertRaises(ValueError, e.geometry, d, B.plan)

    def test_window(self):
        with patch.object(e, "BOUNDS", [750, 6050, 1490, 8950]):
            self.assertRaises(ValueError, e.geometry, B.disk, B.plan)

    def test_changed_ref(self):
        d = clone(B.disk)
        d["rows"]["20E"]["other_references"] = []
        self.assertRaises(ValueError, e.geometry, d, B.plan)

    def test_protected_layer(self):
        r = clone(B.raw)
        next(row for row in r["layers"] if row[0] == "EQ-风机盘管")[1] = 4
        self.assertRaises(ValueError, e.core, "h15", B.m, B.plan, None, r, B.disk)

    def test_opaque(self):
        r = clone(B.raw)
        r["signatures"]["220"] = "other"
        self.assertRaises(ValueError, e.core, "h15", B.m, B.plan, None, r, B.disk)

    def test_nondestructive(self):
        old = e.fp(A.disk)
        e.project_h14(A.disk, A.plan)
        self.assertEqual(e.fp(A.disk), old)

    def test_pipe_refs(self):
        self.assertEqual(B.disk["rows"]["20E"]["ports"], B.projected["rows"]["20E"]["ports"])
        self.assertEqual(B.disk["rows"]["20E"]["other_references"], ["1FE"])


class Diff(unittest.TestCase):
    def setUp(self):
        self.t, self.dest, self.raw, self.top = synthetic(B)

    def compare(self):
        return e.compare(self.t, self.dest, self.raw, self.top)

    def test_synthetic(self):
        v = self.compare()
        self.assertTrue(v["disk_matches"])
        self.assertFalse(v["real_reopen"] or v["can_write"])

    def test_other(self):
        self.assertTrue(e.compare(*synthetic(A))["disk_matches"])

    def test_no_change(self):
        self.raw["signatures"]["137"] = B.raw["signatures"]["137"]
        self.assertFalse(self.compare()["disk_matches"])

    def test_incomplete(self):
        del self.raw["signatures"]["220"]
        self.assertFalse(self.compare()["disk_matches"])

    def test_offmodel(self):
        h = min(B.raw["signatures"].keys() - B.m["rows"].keys())
        self.raw["signatures"][h] = "other"
        self.assertEqual(self.compare()["records"]["unexpected"], [h])

    def test_copy_drift(self):
        self.top["sha256"] = "b" * 64
        self.assertRaises(ValueError, self.compare)

    def test_visible(self):
        self.top["items"][0][2] = "misc"
        self.assertIn("visible_index_mismatch", self.compare()["issues"])

    def test_link(self):
        self.dest["rows"]["20E"]["ports"]["1"] = "FFFF"
        self.assertFalse(self.compare()["disk_matches"])

    def test_sup_return(self):
        self.dest["rows"]["20E"]["fields"]["SYSTYPE"] = "空冷回水"
        self.assertFalse(self.compare()["disk_matches"])

    def test_new_refs(self):
        self.dest["rows"]["210"]["other_references"].append("212")
        self.assertTrue(self.compare()["decoded_differences"])

    def test_reversed(self):
        x = self.dest["rows"]["202"]["geometry"]
        x["START"], x["END"] = x["END"], x["START"]
        self.assertFalse(self.compare()["disk_matches"])

    def test_r28(self):
        self.dest["rows"]["1D7"]["fields"]["R28"] += 1
        self.assertFalse(self.compare()["disk_matches"])

    def test_inferred(self):
        self.dest["rows"]["1C5"]["inferred"]["section"]["value"][0] = 1350
        self.assertFalse(self.compare()["disk_matches"])

    def test_anchor(self):
        self.dest["rows"]["1D5"]["geometry"]["PT2"][0] += 0.001
        self.assertFalse(self.compare()["disk_matches"])

    def test_tamper(self):
        self.raw["structure_sha256"] = "moved"
        self.assertFalse(self.compare()["disk_matches"])

    def test_bad_frame(self):
        a = frame_wrapper(B)
        a["frame"]["137"]["fields"]["S5"] = "bad"
        self.assertRaises(ValueError, j.snapshot, B, a, "changed")

    def test_flowdir(self):
        a = frame_wrapper(B)
        a["frame"]["214"]["fields"]["FLOWDIR"] = "reverse"
        self.assertRaises(ValueError, j.snapshot, B, a, "selected")

    def test_slot(self):
        a = frame_wrapper(B)
        a["frame"]["137"]["ports"]["2"] = "212"
        self.assertRaises(ValueError, j.snapshot, B, a, "reopened")

    def test_protected(self):
        a = frame_wrapper(B)
        a["frame"]["204"]["geometry"]["lo"][0] -= 0.000001
        self.assertRaises(ValueError, j.snapshot, B, a, "changed")

    def test_before(self):
        self.assertEqual(j.snapshot(B, frame_wrapper(B, False), "before")["checked"]["native"], 50)

    def test_later(self):
        self.assertRaises(ValueError, j.snapshot, B, frame_wrapper(B, False), "reopened")

    def test_untouched_text(self):
        a = frame_wrapper(B)
        a["text"]["4D"]["text"] = "updated"
        self.assertRaises(ValueError, j.snapshot, B, a, "changed")


class Commands(unittest.TestCase):
    def setUp(self):
        self.required = B.review["expected_selection"]

    def selection(self, k, ids):
        return c.parse(("1D8 " + group(ids) + " DONE").encode("ascii"), k, self.required)

    def test_sets(self):
        self.assertEqual(set(self.required["air"]) & set(self.required["water"]), {"137"})
        self.assertEqual(
            self.selection("water", reversed(self.required["water"])), self.required["water"]
        )

    def test_repeated(self):
        self.assertRaises(ValueError, self.selection, "water", ["137"] * 7)

    def test_prior(self):
        self.assertRaises(ValueError, c.parse, b'1D8 ("1D8") DONE', "air", self.required)

    def test_unrecognized(self):
        self.assertRaises(ValueError, c.expression, "_.SAVEAS")

    def test_linebreak(self):
        self.assertRaises(ValueError, c.quoted, ["137\nQUIT"])

    def test_partial(self):
        self.assertRaises(ValueError, c.parse, b'1D8 ("137")', "water", self.required)

    def test_protected(self):
        self.assertRaises(
            ValueError,
            c.parse,
            (
                group(e.MOVING) + " " + group(c.RIGID) + " S " + group(e.MOVING[:-1] + ["204"]) + " DONE"
            ).encode(),
            "stretch",
            {},
        )

    def test_incomplete(self):
        self.assertRaises(
            ValueError,
            c.parse,
            (group(e.MOVING) + " " + group(c.RIGID[:-1]) + " S " + group(e.MOVING) + " DONE").encode(),
            "stretch",
            {},
        )

    def test_spoof(self):
        self.assertRaises(
            ValueError,
            c.parse,
            (group(e.MOVING) + " " + group(c.RIGID) + " S " + group(e.MOVING) + " DONE DONE").encode(),
            "stretch",
            {},
        )

    def test_fixed_scope(self):
        for k in c.OUTPUT:
            x = c.expression(k)
            self.assertEqual(x.count("\r"), 1)
            self.assertNotIn("RCOV", x)
            self.assertNotIn("SAVE", x)
            self.assertTrue("WORLDUCS" in x and e.JOB.upper() in x)
            self.assertEqual(x.count("_.STRETCH"), int(k == "stretch"))
            self.assertEqual(x.count('(command "XTXZ"'), int(k != "stretch"))
            self.assertLess(len(x), 1900)

    def test_no_implicit(self):
        self.assertRaises(ValueError, j.folder, "../invalid")

    def test_cannot_stage(self):
        self.assertRaises(ValueError, j.stage, e.SEED, e.PLAN, j.REVIEW, "invalid")

    def test_cannot_dispatch(self):
        self.assertRaises(ValueError, j.dispatch, e.JOB, j.REVIEW, 1, {}, "a" * 64, "wrong")

    def test_no_overlap(self):
        self.assertFalse(set(bridge.WRITE) & {"t30_apply_branch", "t30_project_apply"})

    def test_bad_expected(self):
        self.assertRaises(ValueError, j.permit, "wrong", j.REVIEW, 1)

    def test_boarding(self):
        with patch.object(branch, "status", return_value=dict(state="staged", verified_output=False)):
            self.assertRaises(ValueError, j.prior)

    def test_live_proof(self):
        with (
            patch.object(guard, "process_stamp", return_value=1),
            patch.object(
                guard.resident,
                "call_live",
                return_value=dict(
                    session_verified=True, pid=7, profile="THvac30V1", documents=0, elevated=False
                ),
            ),
        ):
            self.assertEqual(guard.admit(7), 1)

    def test_stale_boot(self):
        with (
            patch.object(guard, "process_stamp", side_effect=[1, 2]),
            patch.object(
                guard.resident,
                "call_live",
                return_value=dict(
                    session_verified=True, pid=7, profile="THvac30V1", documents=0, elevated=False
                ),
            ),
        ):
            self.assertRaises(ValueError, guard.admit, 7)

    def test_not_ready(self):
        for bad in [
            dict(session_verified=False),
            dict(documents=1),
            dict(pid=8),
            dict(elevated=True),
            dict(profile="AutoCAD"),
            dict(documents=False),
        ]:
            data = (
                dict(session_verified=True, pid=7, profile="THvac30V1", documents=0, elevated=False)
                | bad
            )
            with (
                patch.object(guard, "process_stamp", return_value=1),
                patch.object(guard.resident, "call_live", return_value=data),
            ):
                self.assertRaises(ValueError, guard.admit, 7)

    def test_different_worker(self):
        with (
            patch.object(guard, "admit", side_effect=[1, 2]),
            patch.object(guard, "recheck_h14", return_value="mock"),
            patch.object(h14, "listing", return_value=h14.FILES),
        ):
            self.assertRaises(ValueError, h14.preflight, Path("mock"), {}, {}, 1)


class Challenge(unittest.TestCase):
    def setUp(self):
        self.p = dict(
            version=j.VERSION,
            job_id=j.JOB,
            pid=8,
            stamp=3,
            source_sha256=e.SEED,
            plan_sha256=e.PLAN,
            review_sha256=j.REVIEW,
            manifest_sha256="a" * 64,
            prior_receipt="b" * 64,
            issued_ms=time.time_ns() // 10**6,
        )
        self.key = j.challenge(self.p)

    def verify(self, stamp=3, files=None, key=None):
        with (
            patch.object(j, "item", return_value=Path("mock")),
            patch.object(j, "sha", return_value="a" * 64),
            patch.object(j, "listing", return_value=files or j.BASE_FILES),
            patch.object(guard, "process_stamp", return_value=stamp),
        ):
            j.validate_challenge(None, self.p, key or self.key, 8)

    def test_ok(self):
        self.verify()

    def test_mutated(self):
        self.p["pid"] = 9
        self.assertRaises(ValueError, self.verify)

    def test_pid_reuse(self):
        self.assertRaises(ValueError, self.verify, 4)

    def test_expired(self):
        self.p["issued_ms"] -= 90001
        self.assertRaises(ValueError, self.verify, key=j.challenge(self.p))

    def test_plan(self):
        self.p["plan_sha256"] = branch.PLAN
        self.assertRaises(ValueError, self.verify, key=j.challenge(self.p))

    def test_scope(self):
        self.p["extra"] = True
        self.assertRaises(ValueError, self.verify)

    def test_other_process(self):
        with patch.object(j, "SECRET", b"other"):
            self.assertRaises(ValueError, self.verify)

    def test_used(self):
        self.assertRaises(ValueError, self.verify, files=j.BASE_FILES | {"attempt.json"})

    def test_after_attempt(self):
        for file, state in [
            ("attempt.json", "started_or_unknown"),
            ("failure.json", "stopped_check_files"),
            ("work.dwg", "started_or_unknown"),
            ("consumed.json", "started_or_unknown"),
            ("more.txt", "started_or_unknown"),
        ]:
            with tempfile.TemporaryDirectory() as d:
                root = Path(d)
                [(root / n).touch() for n in j.BASE_FILES | {file}]
                with (
                    patch.object(j, "folder", return_value=root),
                    patch.object(j, "verify", return_value=(root, B)),
                ):
                    r = j.status(j.JOB)
                    self.assertEqual(r["state"], state)
                    self.assertFalse(r["allow_retry"] or r["verified_output"])

    def test_partial(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(j, "folder", return_value=Path(d)),
            patch.object(j, "verify", side_effect=ValueError("incomplete")),
        ):
            self.assertEqual(j.status(j.JOB)["state"], "integrity_conflict")

    def test_missing(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(j, "folder", return_value=Path(d) / "missing"),
        ):
            self.assertEqual(j.status(j.JOB)["state"], "not_prepared")

    def test_no_parent(self):
        self.assertRaises((ValueError, KeyError), j.assert_envelope, {})

    def test_duplicate_event(self):
        self.assertRaises(ValueError, h14.trace, [], [], 1, "0" * 64)


if __name__ == "__main__":
    unittest.main()
