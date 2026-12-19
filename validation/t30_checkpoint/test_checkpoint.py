# ruff: noqa: E402
"""Pure negative cases plus receipt replay with synthetic objects, no real workspace or CAD updates."""

from pathlib import Path
from copy import deepcopy
from unittest.mock import patch
import json
import sys
import unittest
import io
import time

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.extend([str(HERE), str(E / "tools"), str(E / "validation/t30_engine")])
import inject
from t30_checkpoint import ledger, prefix, REVIEW
from t30_engine import jobs
from t30_stretch import h14


class Trial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = {}
        cls.fixture = jobs.spec()
        inject.run(cls.fixture, "manual", cls.c)
        cls.auto = {}
        inject.run(cls.fixture, "all_native", cls.auto)

    def play(self, case=None, **overrides):
        c = (self.c if case is None else case) | overrides
        return ledger.verify_bytes(
            c["log"],
            c["steps"],
            c["spec"],
            c["attempt"],
            c["readings"]["before"],
            c["readings"]["changed"],
            "simulated-saved",
        )

    def test_replay(self):
        x = self.play()
        self.assertEqual(
            (x["fields"], x["already_target"], x["put"], x["journal_events"]), (34, 0, 34, 158)
        )
        self.assertEqual(x["last"], self.play(self.auto)["last"])

    def test_skip(self):
        self.assertEqual(self.play(self.auto)["already_target"], 29)

    def test_replay_foreign_file(self):
        self.assertRaises(ValueError, self.play, steps=self.auto["steps"])

    def test_attempt_inherited(self):
        self.assertRaises(ValueError, self.play, attempt=self.auto["attempt"])

    def test_wrong_queue(self):
        m, p, w, q = self.c["spec"]
        self.assertRaises(ValueError, self.play, spec=(m, p, w, q[::-1]))

    def test_strict_type(self):
        self.assertFalse(ledger.agree(1, True))
        self.assertFalse(ledger.agree(1, 1.0))

    def test_missing_checkpoints(self):
        self.assertRaises(ValueError, h14.trace, [], [], 1, "0" * 64)

    def test_missing_newline(self):
        self.assertRaises(ValueError, self.play, steps=self.c["steps"][:-1])

    def test_log_missing_newline(self):
        self.assertRaises(ValueError, self.play, log=self.c["log"][:-1])

    def test_double_newline(self):
        self.assertRaises(ValueError, self.play, log=self.c["log"] + b"\n")

    def test_duplicate_key(self):
        self.assertRaises(ValueError, ledger.lines, b'{"index":1,"index":1}\n', 200, 5)

    def test_invalid_number(self):
        self.assertRaises(ValueError, ledger.parse, b'{"v":NaN}')

    def test_count(self):
        self.assertRaises(ValueError, ledger.lines, b"{}\n" * 35, 400, 34)

    def test_cap(self):
        self.assertRaises(ValueError, ledger.lines, b"{}\n", 1, 34)

    def test_frame_overflow(self):
        self.assertRaises(ValueError, ledger.write_row, io.BytesIO(), dict(value="0" * 60000))

    def test_missing_confirmation_timing(self):
        self.assertRaises(ValueError, ledger.identity, self.c["attempt"] | {"started": -1})

    def test_barrier_latched(self):
        pf = prefix.Prefix(self.c["spec"], self.c["readings"]["before"])
        self.assertRaises(ValueError, pf.advance, 1, {}, False)
        self.assertTrue(pf.closed)
        self.assertRaises(ValueError, pf.advance, 0, {}, False)

    def test_no_end_on_incomplete(self):
        pf = prefix.Prefix(self.c["spec"], self.c["readings"]["before"])
        self.assertRaises(ValueError, pf.end, self.c["readings"]["changed"])
        self.assertTrue(pf.closed)

    def test_attempt_changed(self):
        self.assertRaises(ValueError, self.play, attempt=self.c["attempt"] | {"nonce": "e" * 32})

    def test_prior_scalar_wrong_type(self):
        pf = prefix.Prefix(self.c["spec"], self.c["readings"]["before"])
        self.assertRaises(ValueError, pf.verify_prior, 0, pf.queue[0], 500)

    def test_session_typed(self):
        a = self.c["attempt"]
        sample = dict(
            pid=a["pid"],
            documents_before=0,
            documents_after=0,
            saved=True,
            dbmod_saved=0,
            dbmod_reopened=4,
            read_only_reopen=True,
            result_sha256="e" * 64,
        )
        ledger.check_session(sample, a)
        for k, v in [
            ("pid", True),
            ("documents_before", False),
            ("saved", 1),
            ("dbmod_reopened", 0.0),
            ("extra", 2),
            ("result_sha256", "000"),
            ("dbmod_saved", 1),
        ]:
            self.assertRaises(ValueError, ledger.check_session, sample | {k: v}, a)

    def test_generic_not_server(self):
        import os
        import psutil

        self.assertRaises(ValueError, ledger.mcp_parent, os.getpid(), psutil.Process().create_time())

    def test_secret(self):
        body = {k: v for k, v in self.c["attempt"].items() if k != "worker_seal"}
        a, s = ledger.seal(body)
        ledger.verify_secret(a, s)
        self.assertNotIn(s, json.dumps(a))
        self.assertRaises(ValueError, ledger.verify_secret, a, "c" * 64)
        self.assertRaises(ValueError, ledger.verify_secret, a | {"pid": 10}, s)
        self.assertRaises(ValueError, ledger.seal, a)

    def diagnostic(self, n, extra=b"", more=b""):
        c = self.c
        logs = c["log"].splitlines(keepends=True)
        end = [i for i, row in enumerate(logs) if json.loads(row)["phase"] == "checkpoint"][n - 1]
        log = b"".join(logs[: end + 1]) + more
        first = b"".join(c["steps"].splitlines(keepends=True)[:n])
        return ledger.diagnose(log, first + extra, c["spec"], c["attempt"], c["readings"]["before"])

    def test_partial_diagnostic(self):
        v = self.diagnostic(2, b'{"a":1', b'{"phase"')
        self.assertTrue(v["truncated"])
        self.assertEqual(v["first_unconfirmed"], {"step": 3, "handle": "1D7", "field": "fields.R28"})
        self.assertEqual(v["recorded_puts"], 2)
        self.assertFalse(v["may_retry"] or v["verified_by_this_count"])

    def test_unpaired_diagnostic(self):
        v = self.diagnostic(7, self.c["steps"].splitlines(keepends=True)[7])
        self.assertTrue(v["unpaired_frame"])
        self.assertEqual(v["matched_steps"], 7)
        self.assertEqual(v["observed_complete_lines"], 8)
        self.assertFalse(v["may_retry"] or v["verified_by_this_count"])

    def test_excess_diagnostic(self):
        self.assertRaises(ValueError, self.diagnostic, 7, b"{}\n{}\n")

    def test_full_diagnostic_no_permit(self):
        v = self.diagnostic(34)
        self.assertEqual(v["last_matched"]["step"], 34)
        self.assertIsNone(v["first_unconfirmed"])
        self.assertFalse(v["may_retry"] or v["verified_by_this_count"])

    def test_short_diagnostic_no_acceptance(self):
        c = self.c
        self.assertRaises(
            ValueError, self.play, steps=b"".join(c["steps"].splitlines(keepends=True)[:23])
        )

    def test_observed_linkage(self):
        obs = self.play(self.auto)["auto_observations"]
        self.assertEqual(len(obs), 29)
        self.assertTrue(all(k["first_seen_after"] == 1 and k["field"] != "text" for k in obs))
        self.assertEqual([k["step"] for k in obs], list(range(2, 31)))

    def test_handoff(self):
        body = {k: v for k, v in self.c["attempt"].items() if k != "worker_seal"}
        a, s = ledger.seal(body)
        req = dict(attempt=a, secret=s)
        self.assertEqual(ledger.read_input(ledger.encode(req)), (a, s))
        self.assertRaises(ValueError, ledger.read_input, ledger.encode(req | {"script": "unexpected"}))
        self.assertRaises(ValueError, ledger.read_input, b"x" * 2050)

    def test_preflight_busy(self):
        with (
            patch.object(h14.guard, "admit", side_effect=ValueError("busy")),
            patch.object(h14.contract, "attest") as call,
        ):
            self.assertRaises(ValueError, h14.preflight, None, None, None, 1)
            call.assert_not_called()

    def test_bad_parent(self):
        with patch.object(h14, "issuing_process", return_value=False):
            self.assertRaises(ValueError, h14.verify_owner, jobs.directory(jobs.JOB), self.c["attempt"])

    def test_wrong_root(self):
        self.assertRaises(ValueError, h14.verify_owner, Path("fake"), self.c["attempt"])

    def test_old_time(self):
        self.assertRaises(ValueError, ledger.Budget, {"started": 1})

    def test_future(self):
        self.assertRaises(ValueError, ledger.Budget, {"started": time.time_ns() + ledger.NS})

    def test_slow(self):
        clock = ledger.Budget(self.c["attempt"] | {"started": time.time_ns()})
        self.assertRaises(ValueError, clock.baseline, 7 * ledger.NS)
        clock.baseline(ledger.NS)

    def test_no_budget_bypass(self):
        clock = ledger.Budget({"started": time.time_ns()})
        clock.born -= ledger.SAVE_LIMIT + 1
        self.assertRaises(ValueError, clock.now)
        clock.after_save()
        clock.born -= 100 * ledger.NS
        self.assertRaises(ValueError, clock.now)

    def test_do_not_leak_clock(self):
        clock = ledger.Budget({"started": time.time_ns()})
        self.assertLessEqual(clock.now(), ledger.NS)
        self.assertLess(ledger.SAVE_LIMIT, ledger.CLOSE_LIMIT)
        self.assertLess(ledger.CLOSE_LIMIT, 360 * ledger.NS)

    def test_simulated_end_to_end_status(self):
        # Entire receipt assembled in memory. This intentionally mocks storage, not the acceptance code.
        # No receipt files, completion records or execution capabilities leave this test.
        from types import SimpleNamespace
        from t30_stretch import jobs as stretch
        from t30_project import jobs as project
        from unittest.mock import MagicMock

        a = self.auto["attempt"]
        root = Path("NO_DISK")
        m, p, w, q = self.auto["spec"]
        new = "1" * 64
        start = self.auto["log"].replace(b"simulated-saved", new.encode())
        selection = ("9 " + "".join('"' + h + '" ' for h in w) + "DONE").encode()
        body = {"journal.jsonl": start, ledger.STEPS: self.auto["steps"], "selection.txt": selection}
        data = {
            "attempt.json": a,
            "consumed.json": a,
            "session.json": dict(
                pid=a["pid"],
                documents_before=0,
                documents_after=0,
                saved=True,
                dbmod_saved=0,
                dbmod_reopened=4,
                read_only_reopen=True,
                result_sha256=new,
            ),
        }
        data.update({k + ".json": v for k, v in self.auto["readings"].items()})

        def obj(path, *args):
            f = MagicMock()
            f.key = path.name
            f.read_bytes.side_effect = lambda: body[f.key]
            f.read_text.side_effect = lambda *x: body[f.key].decode()
            f.samefile.side_effect = lambda v: f.key == v.key
            f.stat.return_value = SimpleNamespace(st_nlink=1)
            return f

        def digest(f):
            if f.key == "manifest.json":
                return ledger.MANIFEST
            if f.key == m["path"].name:
                return jobs.SEED
            return new

        def read(r, n):
            self.assertEqual(root, r)
            return data[n]

        def item(r, n):
            self.assertEqual(root, r)
            return obj(r / n)

        def exists(path):
            self.assertEqual(path.parent, root)
            return path.name in data or path.name in body

        with (
            patch.object(jobs, "regular", obj),
            patch.object(jobs, "sha", digest),
            patch.object(jobs, "read_job", read),
            patch.object(jobs, "verified", return_value=(root, m, p, w)),
            patch.object(jobs, "fresh", return_value=False),
            patch.object(h14, "item", item),
            patch.object(h14, "read", read),
            patch.object(h14, "sha", digest),
            patch.object(project, "item", item),
            patch.object(project, "read", read),
            patch.object(
                h14,
                "listing",
                return_value=h14.FILES | set(jobs.EVIDENCE) | {"work.dwg", "receipt.json"},
            ),
            patch.object(
                h14.guard,
                "disk_h14",
                return_value=dict(review_sha256=REVIEW, disk_matches=True, simulated=True),
            ),
            patch.object(jobs.model, "disk_index", return_value={}),
            patch.object(jobs, "disk_check", return_value={"simulated": True}),
            patch.object(Path, "exists", exists),
            patch.object(ledger.os.path, "lexists", exists),
        ):
            data["receipt.json"] = jobs.report(root, m, p, w)
            r = jobs.status(jobs.JOB)
            self.assertTrue(
                r["verified_output"] and r["field_progress"]["checked"] and not r["allow_retry"]
            )
            self.assertEqual(r["field_progress"]["matched_steps"], 34)
            self.assertEqual(
                r["receipt"]["full_record_review"]["execution_trace"]["already_target"], 29
            )
            self.assertEqual(stretch.prior(), ledger.fingerprint(data["receipt.json"]))
            data["receipt.json"]["full_record_review"]["execution_trace"]["already_target"] = 29.0
            self.assertRaises(ValueError, stretch.prior)
            data["receipt.json"]["full_record_review"]["execution_trace"]["already_target"] = 29
            body[ledger.STEPS] = body[ledger.STEPS][:-1]
            self.assertRaises(ValueError, stretch.prior)

    def test_preflight_projection_only(self):
        # The actual work package is a terminal record. Do not act on it even when mocked.
        import os
        import tempfile
        from t30_stretch import evidence

        real, m, p, w = jobs.verified(jobs.JOB)
        self.assertTrue(jobs.retired.details(real)["evidence_intact"])
        with patch.object(h14.guard, "admit", side_effect=AssertionError("must not reach CAD")):
            self.assertRaisesRegex(ValueError, "封存", h14.preflight, real, m, p, 123)
        # Retain all previous positive/negative metadata checks on a detached, non-DWG fixture.
        with tempfile.TemporaryDirectory(prefix="hvac-contract-") as td:
            root = Path(td)
            for name in h14.FILES:
                (root / name).write_bytes(
                    (real / name).read_bytes() if name == "manifest.json" else b"DUMMY"
                )
            with (
                patch.object(h14.guard, "admit", return_value=1),
                patch.object(h14.guard, "process_stamp", return_value=1),
                patch.object(ledger, "mcp_parent", return_value=True),
                patch.object(jobs, "directory", return_value=root),
                patch.object(jobs, "verified", return_value=(root, m, p, w)),
                patch.object(h14, "item", side_effect=lambda d, n: d / n),
            ):
                data = h14.preflight(root, m, p, 123)
                self.assertEqual(data["parent_pid"], os.getpid())
                self.assertEqual(data["review_sha256"], REVIEW)
                self.assertEqual(data["bindings_sha256"], ledger.BINDINGS)
                with patch.object(h14.contract, "attest", return_value="x" * 64):
                    self.assertRaises(ValueError, h14.preflight, root, m, p, 123)
                self.assertEqual(evidence.build("h14").review["review_sha256"], REVIEW)
            self.assertTrue(jobs.fresh(root))
        self.assertFalse(jobs.fresh(real))

    def test_receipt_contract_composition(self):
        # Pure mocks, in-memory file reads. No real receipt, no job directory access.
        c = self.c
        a = c["attempt"]
        db = c["readings"]
        m, p, w, q = c["spec"]
        root = Path("in-memory-only")
        new = "simulated-saved"
        fakepaths = {}

        class F:
            def __init__(self, n):
                self.n = n

            def samefile(self, v):
                return self.n == v.n

            def read_bytes(self):
                return {"journal.jsonl": c["log"], ledger.STEPS: c["steps"]}[self.n]

        def item(r, n):
            self.assertEqual(r, root)
            return fakepaths.setdefault(n, F(n))

        def read(r, n):
            self.assertEqual(r, root)
            return a

        with (
            patch.object(h14, "item", item),
            patch.object(h14, "read", read),
            patch.object(h14, "listing", return_value=h14.FILES | set(jobs.EVIDENCE) | {"work.dwg"}),
            patch.object(
                h14, "sha", side_effect=lambda f: ledger.MANIFEST if f.n == "manifest.json" else new
            ),
            patch.object(
                h14.guard, "disk_h14", return_value=dict(review_sha256=REVIEW, simulated=True)
            ) as disk,
        ):
            result = h14.receipt(root, a, m, p, w, F("result.dwg"), new, db)
            self.assertTrue(result["simulated"])
            self.assertEqual(result["execution_trace"]["fields"], 34)
            disk.assert_called_once()
            altered = deepcopy(db)
            altered["unselected"]["lengths"]["1D7"] += 0.0001
            self.assertRaises(ValueError, h14.receipt, root, a, m, p, w, F("result.dwg"), new, altered)
            disk.assert_called_once()


def corrupt(mode):
    def test(self):
        current = self.c
        log = [json.loads(v) for v in current["log"].splitlines()]
        steps = [json.loads(v) for v in current["steps"].splitlines()]
        row = steps[4]
        event = next(x for x in log if x["phase"] == "checkpoint")
        if mode == "dropped":
            steps.pop(3)
        elif mode == "repeated":
            steps[2] = steps[1]
        elif mode == "swap":
            steps[0], steps[1] = steps[1], steps[0]
        elif mode == "reverse":
            steps.reverse()
        elif mode == "type":
            row["index"] = 4.0
        elif mode == "extra":
            row["unexpected"] = 1
        elif mode == "previous":
            row["previous"] = "0" * 64
        elif mode == "duration":
            row["elapsed_ns"] = 0
        elif mode == "duration_large":
            row["elapsed_ns"] = ledger.SAVE_LIMIT + 1
        elif mode == "observed":
            row["observed_ns"] = 0
        elif mode == "no_time":
            row["observed_ns"] = True
        elif mode == "skip":
            row["updated"] = False
        elif mode == "claim":
            row["updated"] = 1
        elif mode == "width":
            row["frame"]["frame"]["1D7"]["fields"]["R7"] = 501
        elif mode == "flow":
            row["frame"]["frame"]["1EC"]["fields"]["R27"] = 740
        elif mode == "port":
            row["frame"]["frame"]["1D8"]["ports"].pop("1")
        elif mode == "label":
            row["frame"]["text"]["45"]["text"] = "altered"
        elif mode == "length":
            row["frame"]["lengths"]["1D7"] = 700
        elif mode == "identity":
            row["frame"]["frame"]["1E6"]["layer"] = "altered"
        elif mode == "chain":
            event["chain"] = "a" * 64
        elif mode == "step_hash":
            event["frame_sha256"] = "a" * 64
        elif mode == "update_count":
            event["confirmed"] += 1
        elif mode == "auto":
            event["automatic"] = [2]
        elif mode == "pid":
            log[0]["pid"] = 9
        elif mode == "swap_actions":
            log[6], log[7] = log[7], log[6]
        elif mode == "bool":
            log[2]["ro"] = 0
        elif mode == "duplicate":
            log.insert(5, log[5])
        elif mode == "no_log":
            log.clear()
        elif mode == "foreign_key":
            log[-1]["field"] = "x"
        elif mode == "select":
            next(x for x in log if x["phase"] == "selected")["count"] = 35
        elif mode == "skip_barrier":
            log[:] = [x for x in log if x["phase"] != "barrier"]
        elif mode == "missing_presave":
            log[:] = [x for x in log if x["phase"] != "presave_checked"]
        elif mode == "drift_presave":
            next(x for x in log if x["phase"] == "presave_checked")["frame_sha256"] = "f" * 64
        elif mode == "save_early":
            log.insert(5, dict(phase="save", time_ns=log[4]["time_ns"]))
        elif mode == "no_save":
            log[:] = [x for x in log if x["phase"] != "save"]
        elif mode == "replay_close":
            log.append(log[-1])
        elif mode == "tail":
            log.pop()
        elif mode == "wrong_result":
            next(x for x in log if x["phase"] == "close_saved")["sha256"] = "forged"
        elif mode == "whitespace":
            self.assertRaises(ValueError, self.play, steps=b" " + current["steps"])
            return
        else:
            raise AssertionError(mode)
        self.assertRaises(
            ValueError,
            self.play,
            log=b"".join(ledger.encode(x) for x in log),
            steps=b"".join(ledger.encode(x) for x in steps),
        )

    return test


for key in "dropped repeated swap reverse type extra previous duration duration_large observed no_time skip claim width flow port label length identity chain step_hash update_count auto pid swap_actions bool duplicate no_log foreign_key select skip_barrier missing_presave drift_presave save_early no_save replay_close tail wrong_result whitespace".split():
    setattr(Trial, "test_tamper_" + key, corrupt(key))


def identity_bad(k):
    def test(self):
        arg = self.c["attempt"].copy()
        arg[k] = None
        self.assertRaises(ValueError, ledger.identity, arg)

    return test


for key in "checkpoint_version queue_sha256 bindings_sha256 nonce parent_started parent_pid started worker_seal pid host_started review_sha256 manifest_sha256 plan_sha256 job".split():
    setattr(Trial, "test_handshake_" + key, identity_bad(key))
if __name__ == "__main__":
    unittest.main(verbosity=1)
