# ruff: noqa: E402
"""No CAD. All broken and repaired cases here are synthetic in-memory facts, not saved drawings."""

import sys
import copy
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools"]
from pydantic import validate_call
from t30_recovery import store as s, compare as c, bridge as b
from t30_local.model import fingerprint


def data(ok=False):
    return dict(
        sha256=("b" if ok else "a") * 64,
        version="AC1032",
        units="Unitless",
        fingerprint="{0E40AE15-FE80-4538-A49A-715F14624309}",
        top=2,
        blocks=[
            ["2", "*MODEL_SPACE", "model", 2, 0, False],
            ["11", "HATCH_TEST", "definition", 1, 0, False],
        ],
        layers=[["7", "0", 0, True, True], ["8", "TEST", 0, True, True]],
        rows=[
            ["9", "HATCH", "11", "7" if ok else "0", "7", True, "913:" + "1" * 64],
            ["A", "LINE", "2", "7", "7", True, ""],
            ["B", "TCH_PIPE", "2", "8", "8", True, ""],
        ],
        incoming={},
        digests={
            k: fingerprint([k, ok if k == "9" else 0])
            for k in ("2", "7", "8", "9", "A", "B", "11", "12")
        },
    )


def profile():
    return {
        "B": dict(
            status="decoded",
            fields={"R27": 32},
            ports={"1": "A"},
            geometry={"PT0": [1, 2, 3]},
            stream="b" * 64,
        )
    }


def diff(a=None, r=None, **kw):
    return c.compare(s.Frame(a or data()), s.Frame(r or data(True)), profile(), profile(), **kw)


class Model(unittest.TestCase):
    def test_raw_vs_display(self):
        f = s.Frame(data())
        self.assertEqual(f.describe("9")["issue"], "null_reference")
        self.assertIsNone(f.describe("A")["issue"])
        self.assertEqual(f.describe("9")["resolved_layer"], f.describe("A")["resolved_layer"])
        self.assertEqual(f.summary["zero_layer_handles"], ["7"])

    def test_fatal(self):
        for key, value in [
            ("version", "AC1027"),
            ("top", True),
            ("top", 3),
            ("units", ""),
            ("sha256", "B" * 64),
            ("incoming", {"11": 1}),
            ("layers", []),
            ("unknown", None),
        ]:
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    s.Frame(data() | {key: value})

    def test_keys(self):
        for key in ["blocks", "layers", "rows"]:
            f = data()
            f[key].append(f[key][0])
            self.assertRaises(ValueError, s.Frame, f)
        for h in ("9", "11", "7"):
            f = data()
            del f["digests"][h]
            self.assertRaises(ValueError, s.Frame, f)

    def test_entities(self):
        for i, z in [(0, "1"), (1, "\r"), (2, "A"), (3, "xy"), (4, "00"), (5, 1), (6, "a")]:
            f = data()
            f["rows"][0][i] = z
            self.assertRaises(ValueError, s.Frame, f)

    def test_layers(self):
        for raw, reason in [
            ("", "not_exposed"),
            ("A", "not_layer"),
            ("8", "resolution_mismatch"),
            ("E", "missing_handle"),
        ]:
            q = data()
            q["rows"][0][3] = raw
            self.assertEqual(s.Frame(q).issues, {"9": reason})

    def test_owners(self):
        f = s.Frame(data())
        self.assertEqual(s.audit(f, "owners", None, None, 0, 1)["items"][0]["owner"], "11")
        self.assertEqual(s.audit(f, "issues", "2", None, 0, 2)["matched"], 0)
        self.assertEqual(s.audit(f, "issues", None, "a", 0, 1)["items"][0]["handle"], "A")

    def test_list(self):
        f = s.Frame(data())
        self.assertEqual(
            [s.audit(f, "all", None, None, i, 1)["items"][0]["handle"] for i in range(3)],
            ["9", "A", "B"],
        )
        self.assertIsNone(s.audit(f, "all", None, None, 2, 1)["next_offset"])

    def test_bad_focus(self):
        f = s.Frame(data())
        for v in [
            ("all", "88", None, 0, 1),
            ("all", "2", "9", 0, 2),
            ("owners", None, "9", 0, 12),
            ("issues", None, "0", 0, 12),
            ("issues", None, "09", 0, 12),
            ("issues", None, "9", 1, 1),
            ("h", None, None, 0, 1),
        ]:
            self.assertRaises(ValueError, s.audit, f, *v)

    def test_invalid_pages(self):
        for a, u in [(True, 1), (-1, 1), (1, False), (0, 41), (0, 0), (0, 1.0), (600001, 1)]:
            self.assertRaises(ValueError, s.paging, a, u)

    def test_invalid_context(self):
        for name in (
            "C:/Windows/fake.dwg",
            "../x.dwg",
            "sample:空调水路.dwg",
            "CAD_WORKFLOW_ROOT/inbox/../out.dwg",
            "CAD_WORKFLOW_ROOT/runs/x:foo.dwg",
        ):
            with patch.object(s, "run_locked", side_effect=AssertionError):
                self.assertRaises((ValueError, OSError), s.load, name, "a" * 64)

    def test_context_changed(self):
        with (
            patch.object(s, "guard", side_effect=[1, 2]),
            patch.object(s, "read", return_value=s.Frame(data())),
        ):
            self.assertRaises(ValueError, s.load, "stub", "a" * 64)

    def test_hash_pin(self):
        self.assertEqual(s.sha(s.SCRIPT), s.PIN)
        self.assertEqual(s.sha(s.LIB), s.DLL)

    def test_no_tool_injection(self):
        with patch.object(s, "read", side_effect=AssertionError):
            self.assertRaises(ValueError, validate_call(b.t30_layer_refs), "x", "abc")
            self.assertRaises(ValueError, validate_call(b.t30_layer_refs), "x", "a" * 64, limit=True)
            self.assertRaises(ValueError, validate_call(b.t30_layer_refs), "x", "a" * 64, command="OPEN")

    def test_flags(self):
        for v in (None, False, 1, "true"):
            with patch.object(s, "guard", side_effect=AssertionError):
                self.assertRaises(
                    ValueError, validate_call(b.t30_recovery_compare), "x", "a" * 64, "y", "b" * 64, v
                )


class Paired(unittest.TestCase):
    def test_pure(self):
        r = diff()
        self.assertEqual(r["matched"], 1)
        self.assertTrue(r["summary"]["mapped_records_only_layer_redirects"])
        self.assertEqual(r["items"][0]["issue_fate"], "null_to_named_zero_only")
        self.assertFalse(r["host_verified"] or r["can_write"] or r["can_repair"])

    def test_mismatch(self):
        for k, v in [
            ("units", "Millimeters"),
            ("fingerprint", None),
            ("fingerprint", ""),
            ("fingerprint", "0" * 32),
            ("fingerprint", "1" * 32),
        ]:
            self.assertRaises(ValueError, diff, None, data(True) | {k: v})

    def test_unrelated(self):
        r = data(True)
        r["rows"][1][1] = "SOLID"
        self.assertRaises(ValueError, diff, None, r)

    def test_owner(self):
        r = data(True)
        r["blocks"][1][1] = "renamed"
        self.assertEqual(diff(None, r)["items"][0]["issue_fate"], "block_scope_changed")

    def test_missing(self):
        r = data(True)
        del r["digests"]["9"]
        del r["rows"][0]
        r["blocks"][1][3] = 0
        a = diff(None, r)
        self.assertEqual(a["summary"]["raw_records"]["removed"], 1)
        self.assertEqual(a["items"][0]["issue_fate"], "missing_from_candidate")

    def test_layer_name(self):
        r = data(True)
        r["rows"][0][3:5] = ["8", "8"]
        self.assertEqual(diff(None, r)["items"][0]["issue_fate"], "not_named_zero")
        r = data(True)
        r["layers"][0][3] = False
        self.assertEqual(diff(None, r)["items"][0]["issue_fate"], "layer_table_changed")

    def test_no_recovery(self):
        a = diff(data(), data())
        self.assertEqual(a["matched"], 0)
        self.assertIn("same_bytes", a["summary"]["blockers"])
        self.assertEqual(a["summary"]["flagged_reference_fates"], {"still_invalid": 1})

    def test_unsupported(self):
        for a, mode in [("", "unproved"), ("913:" + "2" * 64, "additional_payload_difference")]:
            r = data(True)
            r["rows"][0][6] = a
            d = diff(None, r)
            self.assertEqual(d["items"][0]["layer_evidence"], mode)
            self.assertFalse(d["summary"]["mapped_records_only_layer_redirects"])

    def test_same_digest(self):
        r = data(True)
        r["digests"]["9"] = data()["digests"]["9"]
        self.assertIn("outside_entity_changes", diff(None, r)["summary"]["blockers"])

    def test_new_reference(self):
        r = data(True)
        r["rows"][1][3] = "0"
        q = diff(None, r, view="new_issues")
        self.assertEqual(q["matched"], 1)
        self.assertEqual(q["items"][0]["handle"], "A")
        self.assertFalse(q["summary"]["mapped_records_only_layer_redirects"])

    def test_added(self):
        r = data(True)
        r["digests"]["C"] = "d" * 64
        q = diff(None, r, view="other_records")
        self.assertIn("other_handle_changes", q["summary"]["blockers"])
        self.assertEqual(q["items"][0]["record"], "added")

    def test_native(self):
        r = data(True)
        r["digests"]["B"] = "d" * 64
        q = diff(None, r, view="native")
        self.assertEqual(q["items"][0]["changed_fields"], [])
        self.assertEqual(q["summary"]["native"]["raw_changes"], 1)
        self.assertIn("outside_entity_changes", q["summary"]["blockers"])

    def test_breakdown(self):
        right = profile()
        right["B"]["ports"]["1"] = "7"
        right["B"]["fields"]["R27"] = 42
        right["B"]["geometry"]["PT0"][2] = 5
        q = c.compare(s.Frame(data()), s.Frame(data(True)), profile(), right, view="native")
        self.assertEqual(q["items"][0]["changed_fields"], ["fields.R27", "geometry.PT0", "ports.1"])
        self.assertIn("native_projections_same", q["summary"]["blockers"])

    def test_reject_unknown(self):
        self.assertRaises(ValueError, diff, focus="FF")
        self.assertRaises(ValueError, diff, view="dummy")
        self.assertRaises(ValueError, c.compare, s.Frame(data()), s.Frame(data(True)), {}, profile())

    def test_pages(self):
        a = diff()
        b2 = diff(focus="B")
        self.assertEqual(a["review_sha256"], b2["review_sha256"])
        self.assertEqual(b2["items"][0]["record"], "unchanged")

    def test_read_untouched(self):
        d = data()
        copy0 = copy.deepcopy(d)
        diff(d)
        self.assertEqual(d, copy0)


if __name__ == "__main__":
    unittest.main()
