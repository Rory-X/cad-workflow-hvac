import os
# ruff: noqa: E402
"""Adversarial host identity and retirement tests. No write API or desktop interaction."""

from pathlib import Path
import sys
import unittest
import ast
from types import SimpleNamespace as NS
from unittest.mock import patch
import ctypes
import tempfile

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.append(str(E / "tools"))
from t30_project import host_identity as host, jobs as project
from t30_checkpoint import ledger, retired
from t30_stretch import guard, h14, jobs as stretch
from t30_engine import jobs
from t30_spot import desktop as spot
from t30_local import live


class Snapshot(unittest.TestCase):
    def test_wiring(self):
        for f in (
            project.process_stamp,
            guard.process_stamp,
            h14.guard.process_stamp,
            spot.process_stamp,
        ):
            self.assertIs(f, host.process_stamp)
        source = Path(jobs.__file__).with_name("worker.py").read_text("utf8")
        self.assertNotIn("process_iter(", source)
        self.assertIn("from t30_project.host_identity import process_stamp", source)
        self.assertLess(source.index("require_new(directory("), source.index("if process_stamp("))
        self.assertLess(source.index("if process_stamp("), source.index("run(attempt, secret)"))
        self.assertNotIn("process_iter(", Path(project.__file__).read_text("utf8"))
        self.assertEqual(host.VERSION, "1.16.0")

    def test_input_rejected_before_enumeration(self):
        with patch.object(host, "scan", side_effect=AssertionError("should not enumerate")):
            for p in (0, True, False, 1.0, -5, "1", 2**32, None):
                with self.subTest(p=p), self.assertRaises(ValueError):
                    host.process_stamp(p)

    def test_duplicate_and_ambiguous(self):
        for hits in (
            [],
            [(55, 0)],
            [(33, 2)],
            [(55, 3), (56, 4)],
            [(55, 0), (55, 2)],
            [(55, -1)],
            [(55, True)],
            [(55, None)],
            [(55, 2**32)],
            [(0, 0), (55, 1)],
            [(55.0, 1)],
        ):
            with self.subTest(hits=hits), self.assertRaises(ValueError):
                host.unique(hits, 55)
        host.unique([(31, 0), (55, 4)], 55)

    def test_valid_ms_abi(self):
        with (
            patch.object(host, "scan", side_effect=[[(31, 0), (55, 12)], [(55, 6)]]) as scan,
            patch.object(host, "probe", return_value=7.1239) as probe,
        ):
            self.assertEqual(project.process_stamp(55), 7124)
            self.assertEqual(scan.call_count, 2)
            self.assertEqual(probe.call_count, 2)

    def test_no_cached_stamp(self):
        with (
            patch.object(host, "scan", side_effect=[[(55, 2)], [(55, 3)], []]) as scan,
            patch.object(host, "probe", return_value=7.123),
        ):
            self.assertEqual(guard.process_stamp(55), 7123)
            self.assertRaises(ValueError, guard.process_stamp, 55)
            self.assertEqual(scan.call_count, 3)

    def test_same_millisecond_different_process(self):
        with (
            patch.object(host, "scan", return_value=[(55, 1)]),
            patch.object(host, "probe", side_effect=[1.0001, 1.0002]),
        ):
            self.assertRaises(ValueError, host.process_stamp, 55)

    def test_second_scan_missing_or_ambiguous(self):
        for after in ([], [(55, 0)], [(55, 2), (56, 2)], [(56, 4)], OSError("partial")):
            with (
                self.subTest(after=after),
                patch.object(host, "scan", side_effect=[[(55, 1)], after]),
                patch.object(host, "probe", return_value=1.0),
            ):
                self.assertRaises(ValueError, host.process_stamp, 55)

    def test_probe_access_denied(self):
        for error in (host.psutil.AccessDenied(55), host.psutil.NoSuchProcess(55), OSError("failed")):
            with (
                self.subTest(error=error),
                patch.object(host, "scan", return_value=[(55, 2)]),
                patch.object(host, "probe", side_effect=error),
            ):
                self.assertRaises(ValueError, host.process_stamp, 55)

    @patch.object(host.cad_runtime, "select", return_value=NS(acad=Path("synthetic/acad.exe")))
    def test_probe_identity(self, selected):
        valid = dict(
            pid=55,
            create_time=lambda: 1000.001,
            exe=lambda: str(selected.return_value.acad),
            name=lambda: "ACAD.EXE",
            is_running=lambda: True,
        )
        with patch.object(host.psutil, "Process", return_value=NS(**valid)):
            self.assertEqual(host.probe(55), 1000.001)
        for overrides in [
            dict(pid=56),
            dict(create_time=lambda: float("nan")),
            dict(create_time=lambda: 0),
            dict(create_time=lambda: False),
            dict(exe=lambda: "D:/unverified/acad.exe"),
            dict(name=lambda: "other.exe"),
            dict(is_running=lambda: False),
        ]:
            with (
                self.subTest(k=list(overrides)),
                patch.object(host.psutil, "Process", return_value=NS(**(valid | overrides))),
            ):
                self.assertRaises(ValueError, host.probe, 55)

    def test_invalid_handle(self):
        for value in (0, None, host.INVALID_HANDLE_VALUE):
            with (
                patch.object(host, "_snap", return_value=value),
                patch.object(host, "_close", side_effect=AssertionError("close invalid")),
            ):
                self.assertRaises(OSError, host.scan)

    def test_close_and_incomplete(self):
        for first, err, close in [(0, 18, 1), (1, 0, 1), (1, 5, 1), (1, 18, 0)]:

            def advance(*a):
                ctypes.set_last_error(err)
                return 0

            with (
                self.subTest(first=first, err=err, close=close),
                patch.object(host, "_snap", return_value=99),
                patch.object(host, "_first", return_value=first),
                patch.object(host, "_next", side_effect=advance),
                patch.object(host, "_close", return_value=close) as f,
            ):
                self.assertRaises(OSError, host.scan)
                f.assert_called_once_with(99)

    def test_only_acad_records(self):
        seq = iter(
            [("other.exe", 12, 4), ("ACAD.EXE", 21, 2), ("acad.exe", 55, 0), ("notacad.exe", 99, 2)]
        )

        def nextrow(handle, p):
            self.assertEqual(handle, 99)
            try:
                name, pid, n = next(seq)
            except StopIteration:
                ctypes.set_last_error(18)
                return 0
            v = ctypes.cast(p, ctypes.POINTER(host.Entry)).contents
            self.assertEqual(v.dwSize, ctypes.sizeof(host.Entry))
            v.szExeFile = name
            v.th32ProcessID = pid
            v.cntThreads = n
            return 1

        with (
            patch.object(host, "_snap", return_value=99) as snap,
            patch.object(host, "_first", side_effect=nextrow),
            patch.object(host, "_next", side_effect=nextrow),
            patch.object(host, "_close", return_value=1) as f,
        ):
            self.assertEqual(host.scan(), [(21, 2), (55, 0)])
            snap.assert_called_once_with(2, 0)
            f.assert_called_once_with(99)

    def test_admit_drift(self):
        expected = dict(pid=55, documents=0, elevated=False, profile="THvac30V1", session_verified=True)
        with (
            patch.object(guard, "process_stamp", side_effect=[1, 2]),
            patch.object(guard.resident, "call_live", return_value=expected),
        ):
            self.assertRaises(ValueError, guard.admit, 55)
        for q in [
            dict(pid=56),
            dict(documents=1),
            dict(documents=False),
            dict(elevated=True),
            dict(session_verified=False),
            dict(profile="other"),
        ]:
            with (
                patch.object(guard, "process_stamp", return_value=1),
                patch.object(guard.resident, "call_live", return_value=expected | q),
            ):
                self.assertRaises(ValueError, guard.admit, 55)

    def test_guard_keeps_com_and_space_checks(self):
        data = dict(
            DWGTITLED=1,
            INSUNITS=4,
            TILEMODE=1,
            WORLDUCS=1,
            UCSORG=[0, 0, 0],
            UCSXDIR=[1, 0, 0],
            UCSYDIR=[0, 1, 0],
            PERSPECTIVE=0,
            VIEWDIR=[0, 0, 1],
            VIEWTWIST=0,
        )
        with tempfile.TemporaryDirectory(prefix="test-host-") as d:
            fn = Path(d) / "no-cad.bin"
            fn.write_bytes(b"not a drawing")
            with (
                patch.object(live, "guard") as check,
                patch.object(guard, "process_stamp", return_value=12),
            ):
                for edit in [
                    {},
                    dict(DWGTITLED=0),
                    dict(INSUNITS=0),
                    dict(TILEMODE=0),
                    dict(WORLDUCS=0),
                    dict(PERSPECTIVE=1),
                    dict(VIEWDIR=[1, 0, 0]),
                    dict(VIEWTWIST=0.5),
                ]:
                    doc = NS(GetVariable=(data | edit).__getitem__, ModelSpace=NS(Count=69))
                    args = (object(), doc, fn, True, 55, 12, 69)
                    if edit:
                        self.assertRaises(ValueError, guard.fixed, *args)
                    else:
                        guard.fixed(*args)
                self.assertEqual(check.call_count, 8)
                self.assertRaises(ValueError, guard.fixed, *args[:5], 13, 69)


class Stop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = jobs.directory(jobs.JOB)

    def test_lock(self):
        self.assertEqual(retired.NAME, jobs.JOB)
        self.assertEqual(self.root, retired.ARCHIVE)
        with patch.object(
            Path, "exists", side_effect=AssertionError("do not consult mutable evidence")
        ):
            self.assertRaises(ValueError, retired.require_new, self.root)
            self.assertRaises(ValueError, retired.require_new, Path(str(self.root).upper()))

    def test_gate_before_operation(self):
        # Never call a real write method in this test; audit the ordering on source bytes.
        for code, seq in [
            (jobs.stage, ["directory", "retired.require_new", "root.exists", "root.mkdir"]),
            (
                jobs.apply,
                ["verified", "retired.require_new", "fresh", "preflight", "once", "subprocess.run"],
            ),
            (h14.preflight, ["jobs.retired.require_new", "guard.admit"]),
            (h14.worker_check, ["jobs.retired.require_new", "ledger.verify_secret"]),
        ]:
            import inspect

            f = ast.parse(inspect.getsource(code))
            calls = [
                ast.unparse(n.func)
                for n in sorted(
                    [v for v in ast.walk(f) if isinstance(v, ast.Call)],
                    key=lambda v: (v.lineno, v.col_offset),
                )
            ]
            positions = [calls.index(k) for k in seq]
            self.assertEqual(positions, sorted(positions))

    def test_exact_historical_evidence(self):
        r = jobs.status(jobs.JOB)
        self.assertEqual(r["state"], "stopped_check_files")
        self.assertTrue(r["execution_retired"])
        self.assertFalse(r["verified_output"] or r["can_write"] or r["can_stage"] or r["allow_retry"])
        x = r["retirement"]
        self.assertTrue(x["work_disk_matches_base"] and x["evidence_intact"])
        self.assertEqual(x["at"], "read_before")
        self.assertEqual(x["seconds_to_stop"], 233.456943)
        self.assertFalse(
            x["memory_checked"] or x["baseline_complete"] or x["save_recorded"] or x["writes_recorded"]
        )
        self.assertRaises(ValueError, stretch.prior)

    def test_record_rejection(self):
        records = [self.root / n for n in retired.PINS]
        for paths in (
            records[:-1],
            records + [self.root / "receipt.json"],
            records + [self.root / "checkpoints.jsonl"],
            [],
        ):
            with patch.object(Path, "iterdir", return_value=iter(paths)):
                self.assertRaises(ValueError, retired.details, self.root)
        with patch.object(retired, "sha", return_value="0" * 64):
            self.assertRaises(ValueError, retired.details, self.root)

    def test_conflict_not_stage(self):
        with (
            patch.object(jobs, "verified", return_value=(self.root, None, None, None)),
            patch.object(jobs, "fresh", return_value=True),
            patch.object(retired, "details", side_effect=ValueError("changed")),
        ):
            x = jobs.status(jobs.JOB)
            self.assertEqual(x["state"], "integrity_conflict")
            self.assertTrue(x["execution_retired"])
            self.assertFalse(x["allow_retry"] or x["verified_output"] or x["can_stage"])

    def test_change_while_reading(self):
        with (
            patch.object(jobs, "verified", return_value=(self.root, None, None, None)),
            patch.object(retired, "details", side_effect=[{"a": 1}, {"a": 2}]),
        ):
            s = jobs.status(jobs.JOB)
            self.assertEqual(s["state"], "integrity_conflict")
            self.assertFalse(s["verified_output"])

    def test_no_budget_change(self):
        self.assertEqual(
            (ledger.START_LIMIT, ledger.SAVE_LIMIT, ledger.CLOSE_LIMIT),
            tuple(x * ledger.NS for x in (180, 230, 325)),
        )
        self.assertEqual(ledger.VERSION, "1.15.0")

    def test_accepted_data_not_authority(self):
        self.assertRaises(ValueError, retired.details, Path("alternate"))
        with (
            patch.object(
                project, "process_stamp", side_effect=AssertionError("no process interaction")
            ),
            patch.object(guard, "admit", side_effect=AssertionError("no desktop")),
        ):
            self.assertRaisesRegex(ValueError, "封存", h14.preflight, self.root, None, None, 55)


if __name__ == "__main__":
    if not sys.flags.isolated or not sys.dont_write_bytecode or sys.flags.optimize:
        raise ValueError("use isolated Python")
    unittest.main(verbosity=2)
