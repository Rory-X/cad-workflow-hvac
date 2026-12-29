from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import cad_probe  # noqa: E402
import workspace_auth as auth  # noqa: E402
from t30_native.guard import CONFIRM_PREPARE, ExecutionGate  # noqa: E402


class AuthorizedProjectFlow(unittest.TestCase):
    def setUp(self):
        fake = patch.object(auth.cad_runtime, "binding", return_value="1" * 64)
        fake.start()
        self.addCleanup(fake.stop)

    def _grant(self, root: Path, *, project_session: bool = True):
        engine = root / "engine"
        project = root / "project"
        adapter = root / "adapter.exe"
        engine.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        adapter.write_bytes(b"adapter")
        source = project / "source.dwg"
        source.write_bytes(b"synthetic drawing; never a customer file")
        result = auth.propose(
            adapter,
            project_root=project if project_session else None,
            output_root=project / "agent-output" if project_session else None,
            project_session=project_session,
            allow_native_cad=project_session,
            hours=2,
        )
        return engine, project, source, adapter, result

    def _finish(self, grant):
        grant.folder.mkdir(parents=True, exist_ok=False)
        (grant.folder / "probe.dwg").write_bytes(b"verified synthetic result")
        auth.finish(grant, auth.digest(grant.folder / "probe.dwg"))

    def test_pending_must_be_explicitly_approved_and_project_export_is_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(auth, "ROOT", root / "engine"), patch.object(auth, "STATE", root / "state"):
                engine, project, source, _adapter, pending = self._grant(root)
                self.assertEqual(pending["status"], "awaiting_user")
                with self.assertRaises(PermissionError):
                    auth.require_project(source=source, binding="0" * 64, native=True)
                grant = auth.consume(pending["request_id"])
                self._finish(grant)
                self.assertEqual(auth.status()["status"], "active")
                checked = auth.require_project(source=source, binding=grant.binding, native=True)
                self.assertEqual(checked.request_id, grant.request_id)
                job = engine / "runs" / "local-test-binding"
                job.mkdir(parents=True)
                (job / "result.dwg").write_bytes(b"verified project output")
                exported = Path(auth.export_verified(source, job, grant.binding, auth.digest(job / "result.dwg"), native=True))
                self.assertTrue(exported.is_file())
                self.assertTrue(exported.is_relative_to(project / "agent-output"))

    def test_decline_cannot_revoke_completed_grant(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(auth, "ROOT", root / "engine"), patch.object(auth, "STATE", root / "state"):
                _engine, _project, _source, _adapter, pending = self._grant(root)
                self.assertEqual(auth.decline(pending["request_id"])["status"], "declined")
                with self.assertRaises(PermissionError):
                    auth.decline(pending["request_id"])
                _engine, project, source, _adapter, pending2 = self._grant(root)
                grant = auth.consume(pending2["request_id"])
                self._finish(grant)
                with self.assertRaises(PermissionError):
                    auth.decline(grant.request_id)
                self.assertEqual(auth.status(grant.request_id)["status"], "active")

    def test_test_mode_never_creates_project_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(auth, "ROOT", root / "engine"), patch.object(auth, "STATE", root / "state"):
                _engine, _project, _source, _adapter, pending = self._grant(root, project_session=False)
                grant = auth.consume(pending["request_id"])
                self._finish(grant)
                self.assertEqual(auth.status(grant.request_id)["status"], "tested")
                with self.assertRaises(PermissionError):
                    auth.require_project(source=None, binding=grant.binding, native=True)

    def test_native_plan_is_bound_to_active_project_grant(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(auth, "ROOT", root / "engine"), patch.object(auth, "STATE", root / "state"):
                engine, _project, source, _adapter, pending = self._grant(root)
                grant = auth.consume(pending["request_id"])
                self._finish(grant)
                job = engine / "runs" / "local-native-binding"
                staged = ExecutionGate.stage_plan(
                    job,
                    source,
                    {"op": "live_modification", "edits": [{"handle": "A1", "field": "flow", "before": 1, "after": 2}]},
                    confirmation=CONFIRM_PREPARE,
                    project_binding=grant.binding,
                    user_prepare_confirm=True,
                )
                _plan, review, _manifest = ExecutionGate.load_verified_staged_plan(job, staged["review_sha256"])
                self.assertEqual(review["grant_binding"], grant.binding)
                auth.revoke(grant.request_id)
                with self.assertRaises(PermissionError):
                    ExecutionGate.load_verified_staged_plan(job, staged["review_sha256"])

    def test_cli_decision_runs_one_probe_after_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(auth, "ROOT", root / "engine"), patch.object(auth, "STATE", root / "state"):
                (root / "engine").mkdir(parents=True, exist_ok=True)
                adapter = root / "accoreconsole.exe"
                adapter.write_bytes(b"console")
                with patch.object(cad_probe, "find_core", return_value=adapter):
                    pending = cad_probe.prepare()
                self.assertEqual(pending["status"], "awaiting_user")

                def fake_probe(grant):
                    grant.folder.mkdir(parents=True, exist_ok=False)
                    result = grant.folder / "probe.dwg"
                    result.write_bytes(b"synthetic result")
                    return auth.digest(result)

                with patch.object(cad_probe, "_probe", side_effect=fake_probe) as probe:
                    result = cad_probe.decide(pending["request_id"], "approve")
                self.assertEqual(result["status"], "tested")
                probe.assert_called_once()
                with self.assertRaises(PermissionError):
                    cad_probe.decide(pending["request_id"], "approve")


if __name__ == "__main__":
    unittest.main()
