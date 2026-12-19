# ruff: noqa: E402
"""Offline unit and integrated evidence tests; no production command, real job or real CAD session."""

from pathlib import Path
import sys
import os
import time
import json
import tempfile
import unittest
import subprocess
import psutil
from copy import deepcopy as cp, copy
from contextlib import ExitStack
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools"), str(HERE)]
from t30_project import intake, records, evidence as ev, jobs, desktop
from t30_local import model
from t30_local.jobs import once
from hvac_stage.store import sha
from t30_intent import scene, planner
from simulate import fixture
from check_real import PIN, JOIN, BAD


def setUpModule():
    global a, b, old
    a = fixture("04")
    b = fixture("03")
    old = [model.fingerprint(q.s.disk) for q in (a, b)]


def tearDownModule():
    if old != [model.fingerprint(q.s.disk) for q in (a, b)]:
        raise ValueError("源图缓存被改动")


class Intake(unittest.TestCase):
    def test_01_manifest(self):
        self.assertEqual(sha(records.SCRIPT), records.GUARD_SHA)

    def test_02_old_project(self):
        for q in (a, b):
            self.assertFalse(q.rv["can_prepare"])
            self.assertFalse(q.rv["can_write"])
            with self.assertRaises(ValueError):
                intake.bind(q.ticket, q.plan["plan_sha256"], strict=True)

    def test_03_paths(self):
        for source in [
            "SampleProject",
            "gz-5f-h10",
            "h13-04",
            "../escape",
            "CAD_WORKFLOW_ROOT/runs/input.dwg",
            "CAD_WORKFLOW_ROOT/inbox/a.dwg",
            "CAD_WORKFLOW_ROOT/inbox/x/f/read.dwg",
            "CAD_WORKFLOW_ROOT/inbox/x/f.dwg:more",
            str(E / JOIN),
            "CAD_WORKFLOW_ROOT/inbox/H04-05b6d/abc.dwg",
        ]:
            with self.assertRaises((ValueError, OSError)):
                intake.eligible_source(source, a.s.sha)

    def test_04_raw_guard(self):
        self.assertEqual(records.describe(a.raw)["off_model"], 225)
        self.assertEqual(records.describe(b.raw)["entities"], 314)

    def test_05_old_trial_excluded(self):
        self.assertTrue(set(PIN[k] for k in PIN if k.endswith("dwg")) <= intake.PROTECTED)

    def test_06_unsupported_content(self):
        for k in records.EXTERNAL:
            with self.assertRaises(ValueError):
                intake.safe_observations(a.s, a.plan, a.raw | {k: 1})

    def test_07_unsafe_layer(self):
        target = a.s.disk["rows"][a.plan["targets"][0]]["layer"]
        for flag, on in [(1, True), (4, True), (16, True), (0, False)]:
            r = cp(a.raw)
            item = next(layer for layer in r["layers"] if layer[0] == target)
            item[1:] = [flag, on]
            with self.assertRaises(ValueError):
                intake.safe_observations(a.s, a.plan, r)

    def test_08_replay_key(self):
        changes = cp(a.plan["changes"])
        name = intake.physical_job(a.s.sha, changes)
        changes.reverse()
        changes[0]["after"] = int(changes[0]["after"])
        self.assertEqual(name, intake.physical_job(a.s.sha, changes))
        self.assertNotEqual(name, intake.physical_job(b.s.sha, changes))
        self.assertRegex(name, jobs.JOB_RE)

    def test_09_protected_class(self):
        r = cp(a.raw)
        r["signatures"].pop("142")
        with self.assertRaises(ValueError):
            intake.safe_observations(a.s, a.plan, r)

    def test_10_incompatible(self):
        for change in [
            dict(status="blocked"),
            dict(family="network"),
            dict(can_write=True),
            dict(action={"op": "move_xy"}),
            dict(expected_top_existing=[]),
            dict(source_sha256="0" * 64),
        ]:
            with self.assertRaises(ValueError):
                intake.safe_observations(a.s, a.plan | change, a.raw)

    def test_11_unknown(self):
        with self.assertRaises(ValueError):
            intake.bind({}, "a" * 64)

    def test_12_oversize(self):
        with self.assertRaises(ValueError):
            intake.cap({"payload": "A" * 801000}, 800000)

    def test_13_drift(self):
        with self.assertRaises(ValueError):
            intake.review(a.ticket, "0" * 64)

    def test_14_mixed_scope(self):
        v = cp(a.ticket)
        v["targets"] = ["143"]
        with self.assertRaises(ValueError):
            intake.review(v, a.plan["plan_sha256"])

    def test_15_independent(self):
        s = scene.load(str(E / JOIN), PIN[JOIN])
        self.assertIsNone(s.top)
        self.assertIsNone(model.by_sha(s.sha))
        m, t, w = ev.covered(s.disk)
        self.assertEqual(len(m["frame"]), 50)
        self.assertEqual(len(w), 1)
        self.assertEqual(len(t), 1)

    def test_16_refuse_partial(self):
        s = scene.load(str(E / BAD), PIN[BAD])
        self.assertEqual(s.disk["summary"]["unmapped_selected"], 2)
        with self.assertRaises(ValueError):
            ev.covered(s.disk)


class Proof(unittest.TestCase):
    def test_17_native(self):
        for q, number in ((a, 180), (b, 232)):
            data = ev.compare_frame(q.s.disk, q.before)
            self.assertEqual(data["fields"], number)
            self.assertEqual(data["outlets"], 3)
            self.assertEqual(ev.patch(q.before, q.plan)[0], q.after)

    def test_18_raw(self):
        for q in (a, b):
            out = records.compare(q.raw, q.raw2, q.plan["expected_top_existing"])
            self.assertEqual(out["changed"], q.plan["expected_top_existing"])
            self.assertTrue(out["raw_change_set_matches"])

    def test_19_raw_hidden_difference(self):
        h = next(h for h in a.raw["signatures"] if h not in a.s.top["rows"])
        raw = cp(a.raw2)
        raw["signatures"][h] += "f"
        out = records.compare(a.raw, raw, a.plan["expected_top_existing"])
        self.assertEqual(out["unexpected"], [h])
        self.assertFalse(out["raw_change_set_matches"])

    def test_20_deletion(self):
        y = cp(a.raw2)
        y["signatures"].pop("142")
        x = records.compare(a.raw, y, ["142"])
        self.assertEqual(x["removed"], ["142"])
        self.assertFalse(x["raw_change_set_matches"])

    def test_21_duplicate_allow(self):
        for bad in [["142", "142"], ["FFFEEE"], ["0"], ["no"], ["1D8", "1d8"]]:
            with self.assertRaises(ValueError):
                records.compare(a.raw, a.raw2, bad)

    def test_22_wrong_expected(self):
        self.assertEqual(records.compare(a.raw, a.raw2, ["142"])["unexpected_count"], 3)

    def test_23_same_file(self):
        v = records.compare(b.raw, b.raw, ["137"])
        self.assertTrue(v["same_file"])
        self.assertFalse(v["raw_change_set_matches"])
        self.assertEqual(v["missing"], ["137"])

    def test_24_wrong_version(self):
        with self.assertRaises(ValueError):
            records.scan(a.s.source, "0" * 64)

    def test_25_structure(self):
        self.assertFalse(
            records.compare(
                a.raw, a.raw2 | dict(structure_sha256="a" * 64), a.plan["expected_top_existing"]
            )["raw_change_set_matches"]
        )

    def test_26_broken(self):
        v = cp(a.before)
        v["1C5"]["ports"].pop("2")
        with self.assertRaises(ValueError):
            ev.compare_frame(a.s.disk, v)

    def test_27_wrong_flow(self):
        v = cp(a.before)
        v["142"]["fields"]["R27"] += 1
        with self.assertRaises(ValueError):
            ev.compare_frame(a.s.disk, v)

    def test_28_native_section(self):
        v = cp(a.before)
        v["1C5"]["fields"]["R2"] = 20
        with self.assertRaises(ValueError):
            ev.compare_frame(a.s.disk, v)

    def test_29_cross_system(self):
        v = cp(b.before)
        v["137"]["ports"]["2"] = v["137"]["ports"]["3"]
        with self.assertRaises(ValueError):
            ev.compare_frame(b.s.disk, v)

    def test_30_class(self):
        v = cp(b.before)
        v["137"]["object_name"] = "AcDbProxy"
        with self.assertRaises(ValueError):
            ev.compare_frame(b.s.disk, v)

    def test_31_missing_read(self):
        v = cp(b.before)
        v.pop("137")
        with self.assertRaises(ValueError):
            ev.compare_frame(b.s.disk, v)

    def test_32_water(self):
        for key, value in [
            ("DNDIAMETER", 50),
            ("LENGTH", 320),
            ("FLOWDIR", "?"),
            ("SYSTYPE", "其他"),
            ("SELEVATION", -1),
        ]:
            v = cp(b.before)
            v["1FE"]["fields"][key] = value
            with self.assertRaises(ValueError):
                ev.compare_frame(b.s.disk, v)

    def test_33_changed_water_in_reopen(self):
        v = cp(b.after)
        v["1FE"]["fields"]["FLOWDIR"] = "终点->起点"
        with self.assertRaises(ValueError):
            ev.evidence_check(b.s, b.can, b.plan, b.before, b.after, v, b.raw, b.raw2)

    def test_34_bad_delta(self):
        for edit in [dict(after=802), dict(before=1100), dict(field="fields.R2"), dict(handle="143")]:
            p = cp(a.plan)
            p["changes"][0].update(edit)
            with self.assertRaises(ValueError):
                ev.intent_check(a.s.disk, p)

    def test_35_poisoned_tag(self):
        p = cp(b.plan)
        p["action"]["tag"] = "x;QUIT"
        p["changes"][0]["after"] = "x;QUIT"
        with self.assertRaises(ValueError):
            ev.intent_check(b.s.disk, p)

    def test_36_undeclared_delta(self):
        p = cp(a.plan)
        p["changes"].pop()
        with self.assertRaises(ValueError):
            ev.intent_check(a.s.disk, p)

    def test_37_wrong_payload(self):
        p = cp(a.plan)
        p["action"]["flow_m3h"] = 999.0
        with self.assertRaises(ValueError):
            ev.intent_check(a.s.disk, p)

    def test_38_unsupported_tag(self):
        v = cp(b.before)
        v["137"]["fields"].pop("S5")
        with self.assertRaises(ValueError):
            ev.compare_frame(b.s.disk, v)

    def test_39_finite(self):
        self.assertFalse(ev.near(float("nan"), 1))
        self.assertFalse(ev.near(True, 1))

    def test_40_reordered_disk(self):
        self.assertEqual(ev.intent_check(a.s.disk, a.plan)["to_m3h"], 2000)
        self.assertEqual(ev.intent_check(b.s.disk, b.plan)["to_m3h"], 1800)

    def test_41_visible(self):
        ch = copy(a.can)
        ch.top = cp(ch.top)
        ch.top["rows"]["45"]["text"] = "changed"
        with self.assertRaises(ValueError):
            ev.evidence_check(a.s, ch, a.plan, a.before, a.after, a.after, a.raw, a.raw2)

    def test_42_raw_vs_h13(self):
        v = cp(a.raw2)
        v["signatures"]["143"] = "changed"
        with self.assertRaises(ValueError):
            ev.evidence_check(a.s, a.can, a.plan, a.before, a.after, a.after, a.raw, v)


class Guard(unittest.TestCase):
    def setUp(self):
        self.q = ExitStack()
        self.addCleanup(self.q.close)
        self.tmp = Path(
            self.q.enter_context(tempfile.TemporaryDirectory(prefix="cad-h16-test-"))
        ).resolve()
        self.root = self.tmp / intake.physical_job(a.s.sha, a.plan["changes"])
        self.root.mkdir()
        self.q.enter_context(patch.object(jobs, "RUNS", self.tmp))
        self.q.enter_context(
            patch.object(
                jobs,
                "regular",
                lambda p, *_: p
                if p.is_file() and p.parent == self.root
                else (_ for _ in ()).throw(ValueError("scope")),
            )
        )
        self.q.enter_context(patch.object(jobs, "process_stamp", lambda pid: 15.0))
        self.q.enter_context(patch.object(jobs, "validate_installation", lambda: None))
        self.q.enter_context(patch.object(jobs, "verify", lambda job: self.state))
        self.q.enter_context(
            patch.object(desktop.live, "host", side_effect=AssertionError("forbidden live call"))
        )
        for k in jobs.BASE_FILES - {"manifest.json"}:
            once(self.root / k, dict(sim=True))
        self.state = (self.root, a.s, a.plan, a.raw, a.rv)
        once(self.root / "manifest.json", jobs.manifest(self.root, a.rv))
        self.digest = sha(self.root / "manifest.json")
        self.payload = dict(
            job_id=self.root.name,
            pid=100,
            host_started=15.0,
            review_sha256=a.rv["review_sha256"],
            plan_sha256=a.plan["plan_sha256"],
            release=jobs.VERSION,
            manifest_sha256=self.digest,
            issued_ms=time.time_ns() // 1_000_000,
        )
        self.ck = jobs.challenge_digest(self.payload)

    def test_43_hmac(self):
        jobs.check_challenge(self.state, self.payload, self.ck)

    def test_44_hash_not_challenge(self):
        with self.assertRaises(ValueError):
            jobs.check_challenge(self.state, self.payload, model.fingerprint(self.payload))

    def test_45_drift(self):
        for k, value in dict(
            host_started=14.0,
            release="0.0",
            job_id="abc",
            review_sha256="a" * 64,
            manifest_sha256="b" * 64,
            plan_sha256="c" * 64,
            issued_ms=time.time_ns() // 1_000_000 - 92_000,
        ).items():
            d = self.payload | {k: value}
            with self.assertRaises(ValueError):
                jobs.check_challenge(self.state, d, jobs.challenge_digest(d))

    def test_46_foreign_session(self):
        with patch.object(jobs, "_SECRET", b"b" * 32), self.assertRaises(ValueError):
            jobs.check_challenge(self.state, self.payload, self.ck)

    def test_47_unknown_args(self):
        d = self.payload | dict(command="invalid")
        with self.assertRaises(ValueError):
            jobs.check_challenge(self.state, d, jobs.challenge_digest(d))

    def test_48_bad_job(self):
        for key in ["../x", "project-" + "z" * 40, "project-" + "0" * 39, "project-" + "a" * 43]:
            with self.assertRaises(ValueError):
                jobs.folder(key, False)

    def test_49_lost_result(self):
        once(self.root / "attempt.json", self.payload)
        out = jobs.status(self.root.name)
        self.assertEqual(out["state"], "started_or_unknown")
        self.assertFalse(out["allow_retry"])

    def test_50_receipt_alone(self):
        once(self.root / "receipt.json", dict(verified=True))
        r = jobs.status(self.root.name)
        self.assertFalse(r["verified_output"])
        self.assertEqual(r["state"], "integrity_conflict")

    def test_51_failure(self):
        once(self.root / "failure.json", dict(why="sim"))
        once(self.root / "receipt.json", dict(verified=True))
        self.assertEqual(jobs.status(self.root.name)["state"], "stopped_check_files")

    def test_52_stale(self):
        with patch.object(jobs, "verify", side_effect=ValueError("tampered")):
            self.assertEqual(jobs.status(self.root.name)["state"], "integrity_conflict")

    def test_53_bad_confirm(self):
        with self.assertRaises(ValueError):
            jobs.dispatch(self.root.name, a.rv["review_sha256"], 100, self.payload, self.ck, "old")
        self.assertFalse((self.root / "attempt.json").exists())

    def test_54_bad_stage_confirm(self):
        with self.assertRaises(ValueError):
            jobs.stage(a.ticket, a.plan["plan_sha256"], a.rv["review_sha256"], "old")

    def test_55_old_approval(self):
        with self.assertRaises(ValueError):
            jobs.stage(a.ticket, a.plan["plan_sha256"], a.rv["review_sha256"], intake.ACCEPT)

    def test_56_permit_negative(self):
        info = dict(session_verified=True, documents=0, pid=100, elevated=False)
        for k, value in [
            ("documents", 1),
            ("session_verified", False),
            ("elevated", True),
            ("pid", 123),
        ]:
            with (
                patch("hvac_stage.resident.call_live", return_value=info | {k: value}),
                self.assertRaises(ValueError),
            ):
                jobs.permit(self.root.name, a.rv["review_sha256"], 100)

    def test_57_permit(self):
        with patch(
            "hvac_stage.resident.call_live",
            return_value=dict(session_verified=True, documents=0, pid=100, elevated=False),
        ):
            out = jobs.permit(self.root.name, a.rv["review_sha256"], 100)
            jobs.check_challenge(self.state, out["fresh_challenge"], out["challenge_sha256"])
            self.assertEqual(out["valid_seconds"], 90)
            self.assertEqual(jobs.listing(self.root), jobs.BASE_FILES)

    def test_58_unknown_artifact(self):
        once(self.root / "other.json", {})
        with (
            patch("hvac_stage.resident.call_live", side_effect=AssertionError("must not access CAD")),
            self.assertRaises(ValueError),
        ):
            jobs.permit(self.root.name, a.rv["review_sha256"], 100)

    def test_59_one_shot(self):
        target = self.root / "attempt.json"
        once(target, self.payload)
        with self.assertRaises(FileExistsError):
            once(target, {"retry": True})
        self.assertEqual(json.loads(target.read_text("utf8")), self.payload)

    def test_60_real_parent(self):
        py = """import sys;sys.path[:0]=[sys.argv[1],sys.argv[2]];from t30_project.desktop import issuing_process;pid=int(sys.argv[3]);time=float(sys.argv[4]);assert issuing_process(pid,time)
try:issuing_process(pid,time-12)
except ValueError:print('OK')
else:raise RuntimeError('wrong timestamp')"""
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-c",
                py,
                str(HERE.parent),
                str(E / "tools"),
                str(os.getpid()),
                str(psutil.Process().create_time()),
            ],
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), b"OK")

    def test_61_nonreplay(self):
        d = self.payload | dict(
            parent_pid=100,
            parent_started=3.0,
            worker_seal=model.fingerprint(["a" * 64, self.payload]),
            nonce="0" * 32,
        )
        with patch.object(desktop, "issuing_process", return_value=True):
            desktop.verify_handoff(d, "a" * 64, self.state)
            with self.assertRaises(ValueError):
                desktop.verify_handoff(d, "b" * 64, self.state)

    def test_62_incomplete_log(self):
        (self.root / "journal.jsonl").write_text("not complete", "utf8")
        with self.assertRaises(ValueError):
            jobs.trace(self.root, a.plan)

    def test_63_extra_no_permission(self):
        with self.assertRaises(ValueError):
            jobs.check_challenge(self.state, self.payload | {"approval": True}, self.ck)

    def test_64_nonempty_clip(self):
        self.assertFalse(jobs.status(self.root.name)["verified_output"])


class Package(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(
            self.stack.enter_context(tempfile.TemporaryDirectory(prefix="offline-packet-"))
        ).resolve()
        self.stack.enter_context(patch.object(jobs, "RUNS", root))
        self.stack.enter_context(patch.object(jobs, "validate_installation", lambda: None))
        self.stack.enter_context(
            patch.object(
                jobs,
                "regular",
                lambda p, *_: p
                if p.is_relative_to(root) and p.is_file() and p.resolve() == p
                else (_ for _ in ()).throw(ValueError("模拟范围")),
            )
        )
        self.src = root / "independent-bytes.dwg"
        self.src.write_bytes(a.s.top["path"].read_bytes())
        self.stack.enter_context(patch.object(intake, "eligible_source", lambda *args: self.src))

        def fake_copy(src, dst, key):
            if not (
                src == self.src and dst.is_relative_to(root) and not dst.exists() and sha(src) == key
            ):
                raise ValueError("模拟副本变化")
            with dst.open("xb") as stream:
                stream.write(src.read_bytes())

        self.stack.enter_context(patch.object(jobs, "copy_new", fake_copy))
        self.stack.enter_context(
            patch.object(desktop.live, "host", side_effect=AssertionError("no desktop in packet tests"))
        )
        self.stack.enter_context(
            patch.object(jobs, "process_stamp", side_effect=AssertionError("no host"))
        )
        self.report = intake.review(a.ticket, a.plan["plan_sha256"])
        self.args = (a.ticket, a.plan["plan_sha256"], self.report["review_sha256"], intake.ACCEPT)
        self.state = jobs.stage(*self.args)
        self.root = Path(self.state["folder"])
        self.assertEqual(self.state["state"], "staged")
        self.assertEqual(jobs.listing(self.root), jobs.BASE_FILES)

    def test_65_fresh(self):
        self.assertFalse(self.state["reused"])
        self.assertFalse(self.state["verified_output"])
        self.assertTrue(jobs.stage(*self.args)["reused"])
        self.assertEqual(sha(self.src), sha(self.root / "base.dwg"))
        self.assertFalse(self.src.samefile(self.root / "base.dwg"))

    def test_66_tampered_base(self):
        (self.root / "base.dwg").write_bytes(b"TEST")
        self.assertEqual(jobs.status(self.root.name)["state"], "integrity_conflict")

    def test_67_manifest(self):
        (self.root / "manifest.json").write_text("{}", "utf8")
        self.assertFalse(jobs.status(self.root.name)["verified_output"])
        self.assertRaises(ValueError, jobs.stage, *self.args)

    def test_68_derived(self):
        p = self.root / "review.json"
        rv = json.loads(p.read_text("utf8"))
        rv["changes"][0]["after"] = 850
        rv["review_sha256"] = model.fingerprint({k: v for k, v in rv.items() if k != "review_sha256"})
        p.write_text(json.dumps(rv), "utf8")
        req = self.root / "request.json"
        data = json.loads(req.read_text("utf8"))
        data["review_sha256"] = rv["review_sha256"]
        req.write_text(json.dumps(data), "utf8")
        (self.root / "manifest.json").write_text(json.dumps(jobs.manifest(self.root, rv)), "utf8")
        self.assertEqual(jobs.status(self.root.name)["state"], "integrity_conflict")

    def test_69_old_plan_rephrase(self):
        hit = scene.resolve(a.s, "把办公室A风口风量改为800立方米每小时")
        ticket = hit["ticket"]
        plan = planner.project(a.s, ticket, hit["semantic"])
        rv = intake.review(ticket, plan["plan_sha256"])
        self.assertNotEqual(rv["review_sha256"], self.report["review_sha256"])
        self.assertEqual(intake.physical_job(a.s.sha, plan["changes"]), self.root.name)
        with self.assertRaises(ValueError):
            jobs.stage(ticket, plan["plan_sha256"], rv["review_sha256"], intake.ACCEPT)

    def test_70_already_begun(self):
        once(self.root / "attempt.json", dict(test=True))
        self.assertEqual(jobs.stage(*self.args)["state"], "started_or_unknown")
        with self.assertRaises(ValueError):
            jobs.permit(self.root.name, self.report["review_sha256"], 10)

    def test_71_invalid_review(self):
        with self.assertRaises(ValueError):
            jobs.stage(a.ticket, a.plan["plan_sha256"], "0" * 64, intake.ACCEPT)

    def test_72_not_authorization(self):
        with self.assertRaises(ValueError):
            jobs.dispatch(
                self.root.name, self.report["review_sha256"], 100, {}, "0" * 64, "not_authorized"
            )
        self.assertFalse((self.root / "attempt.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
