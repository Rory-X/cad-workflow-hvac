import os
# ruff: noqa: E402
"""1.17 contract checks. Detached data only; no host, job, setting or disk mutation."""

import sys
import unittest
import hashlib
import json
from unittest.mock import patch
from pathlib import Path

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))
from t30_notes import reader, bridge, store
from t30_engine import jobs
from t30_local.model import fingerprint
from hvac_stage import bridge as stage


class Bound(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(reader.RELEASE.read_bytes())

    def test_integrity(self):
        reader.require_parent()
        self.assertEqual(len(reader.verified_core(self.manifest)), 169)
        self.assertEqual(len(reader.PINS), 6)
        self.assertEqual(
            set(reader.PINS),
            {"__init__.py", "bridge.py", "query.py", "store.py", "codec.py", "notes.ps1"},
        )
        self.assertEqual(reader.PINS["notes.ps1"], store.PIN)

    def test_topology(self):
        rows = {k: h for k, h in self.manifest.items() if k.startswith(("tools/", "cases/"))}
        for n in ("tools/t30_engine/jobs.py", "tools/t30_circuit/reader.py"):
            del rows[n]
            self.assertEqual((reader.E / n).read_bytes().count(fingerprint(rows).encode()), 1)

    def test_missing_required(self):
        for n in [
            "tools/t30_engine/jobs.py",
            "tools/t30_notes/reader.py",
            "tools/t30_circuit/reader.py",
            "tools/t30_notes/notes.ps1",
            "tools/t30_notes/query.py",
            "tools/t30_notes/store.py",
            "tools/hvac_stage/bridge.py",
        ]:
            with self.subTest(n=n):
                self.assertRaises(
                    ValueError, reader.verified_core, {k: h for k, h in self.manifest.items() if k != n}
                )

    def test_changed_dependency(self):
        for n in (
            "tools/t30_engine/jobs.py",
            "tools/t30_notes/reader.py",
            "tools/t30_circuit/reader.py",
            "tools/t30_notes/notes.ps1",
            "tools/t30_notes/codec.py",
            "tools/hvac_stage/bridge.py",
            "skills/autocad-tangent-inspect/references/notes.md",
        ):
            with self.subTest(n=n):
                self.assertRaises(ValueError, reader.verified_core, self.manifest | {n: "0" * 64})

    def test_no_foreign_path(self):
        data = self.manifest.copy()
        data["tools/../outside.py"] = data.pop("tools/t30_notes/codec.py")
        with patch.object(reader, "check", wraps=reader.check) as record:
            self.assertRaises(ValueError, reader.verified_core, data)
            self.assertTrue(all(".." not in t.args[0].parts for t in record.call_args_list))

    def test_no_bootstrap_exception_for_script_change(self):
        name = "tools/t30_engine/jobs.py"
        path = reader.E / name
        altered = path.read_bytes() + b"\n# modified\n"
        read = Path.read_bytes
        with patch.object(Path, "read_bytes", lambda p: altered if p == path else read(p)):
            self.assertRaises(
                ValueError,
                reader.verified_core,
                self.manifest | {name: hashlib.sha256(altered).hexdigest()},
            )

    def test_serialization_change(self):
        compact = json.dumps(self.manifest, ensure_ascii=False).encode()
        read = Path.read_bytes
        with patch.object(Path, "read_bytes", lambda p: compact if p == reader.RELEASE else read(p)):
            self.assertRaises(ValueError, reader.require_parent)

    def test_notes_only(self):
        self.assertEqual(len({f.__name__ for f in bridge.READ}), 6)
        self.assertTrue(all(f.__name__.startswith("t30_notes_") for f in bridge.READ))
        self.assertEqual(
            stage.health()["notes"],
            dict(
                version="1.17.0",
                reader="notes-0.1.0",
                first="t30_notes_inventory",
                read_only=6,
                can_write=False,
                live_checked=False,
            ),
        )

    def test_before_dispatch(self):
        cases = [{}, {}, {}, {}, {"sheet": "A", "serial": 1}]
        with (
            patch.object(reader, "require_parent", side_effect=ValueError("unverified")),
            patch.object(store, "load", side_effect=AssertionError("read before verification")),
            patch.object(store, "stamp", side_effect=AssertionError("lookup before verification")),
        ):
            for f, kw in zip(bridge.READ[:-1], cases, strict=True):
                self.assertRaisesRegex(ValueError, "unverified", f, "x", "a" * 64, **kw)
            self.assertRaisesRegex(
                ValueError, "unverified", bridge.READ[-1], "x", "a" * 64, "y", "b" * 64, True
            )

    def test_recheck_on_return(self):
        with patch.object(reader, "require_parent", side_effect=ValueError("stale")):
            self.assertRaisesRegex(ValueError, "stale", bridge.reply, {})

    def test_write_guard_rejects_swapped_reader(self):
        t = self.manifest | {"tools/t30_notes/reader.py": "0" * 64}
        with (
            patch.object(jobs, "decode", return_value=t),
            patch.object(jobs, "regular", side_effect=lambda p: p),
        ):
            self.assertRaisesRegex(ValueError, "执行依赖集合", jobs.validate_installation)


if __name__ == "__main__":
    unittest.main(verbosity=2)
