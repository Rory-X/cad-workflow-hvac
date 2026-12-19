"""Project-scope authorization regression for the isolated simulated write path."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from t30_native.generator import compile_network, execute_in_sim_host  # noqa: E402
from t30_native.model import load_sim_dwg  # noqa: E402
from t30_native.modifier import execute_modification_for_project  # noqa: E402
from workspace_auth import grant  # noqa: E402


class AuthorizedIsolatedWrite(unittest.TestCase):
    def test_single_project_grant_runs_write_save_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "agent-output"
            auth_file = root / "authorization.json"
            grant(
                root,
                output_root=output,
                scopes={"read_project", "create_outputs", "modify_project_copy", "native_cad"},
                auth_file=auth_file,
            )
            compiled = compile_network(
                {
                    "project": "auth-test",
                    "floor": "TEST",
                    "zones": [
                        {
                            "id": "Z1",
                            "fcu_tag": "FCU-TEST",
                            "fcu_point_mm": [3000, 7000, 2897],
                            "rooms": [
                                {"id": "R1", "terminals": [{"id": "T1", "point_mm": [8000, 4200, 2800], "flow_m3h": 600}]},
                                {"id": "R2", "terminals": [{"id": "T2", "point_mm": [12000, 4200, 2800], "flow_m3h": 700}]},
                            ],
                        }
                    ],
                }
            )
            generated = execute_in_sim_host(compiled, output, "base.dwg")
            source = Path(generated["dwg_path"])
            payload, _ = load_sim_dwg(source)
            terminal = next(h for h, obj in payload["objects"].items() if obj["kind"] == "terminal")
            old_flow = float(payload["objects"][terminal]["fields"]["R27"])
            result = execute_modification_for_project(
                source,
                output / "job",
                {"flow_updates": {terminal: old_flow + 50.0}},
                request_id="auth-" + uuid.uuid4().hex[:16],
                authorized_scopes=["flow"],
                authorization_file=auth_file,
            )
            self.assertTrue(result["receipt"]["test_passed"])
            self.assertTrue(result["reopen_verification"]["verified"])
            self.assertEqual(result["receipt"]["execution_mode"], "simulated_host")
            self.assertFalse(result["receipt"]["live_cad_verified"])
            self.assertFalse(result["receipt"]["deliverable_eligible"])


if __name__ == "__main__":
    unittest.main()
