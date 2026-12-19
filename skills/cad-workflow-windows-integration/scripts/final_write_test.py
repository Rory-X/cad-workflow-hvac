"""Run the final isolated write/save/reopen test after the one-time grant."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from t30_native.generator import compile_network, execute_in_sim_host  # noqa: E402
from t30_native.model import load_sim_dwg  # noqa: E402
from t30_native.modifier import execute_modification_for_project  # noqa: E402
from workspace_auth import require_scope, status  # noqa: E402


def sample_spec() -> dict:
    return {
        "project": "cad-workflow-onboarding-write-test",
        "floor": "TEST",
        "zones": [
            {
                "id": "ZTEST",
                "fcu_tag": "FCU-TEST",
                "fcu_point_mm": [3000, 7000, 2897],
                "rooms": [
                    {"id": "R1", "terminals": [{"id": "T1", "point_mm": [8000, 4200, 2800], "flow_m3h": 600}]},
                    {"id": "R2", "terminals": [{"id": "T2", "point_mm": [12000, 4200, 2800], "flow_m3h": 700}]},
                ],
            }
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="CAD Workflow HVAC isolated final write test")
    parser.add_argument("--auth-file", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    auth = require_scope("native_cad", target=ROOT / "runs", auth_file=args.auth_file)
    run_dir = auth.output_root / (".cad-workflow-write-test-" + uuid.uuid4().hex)
    run_dir.mkdir(parents=True, exist_ok=False)
    source = Path(execute_in_sim_host(compile_network(sample_spec()), run_dir, "base.dwg")["dwg_path"])
    payload, source_sha = load_sim_dwg(source)
    terminal = next(h for h, obj in payload["objects"].items() if obj["kind"] == "terminal")
    before_flow = float(payload["objects"][terminal]["fields"]["R27"])
    result = execute_modification_for_project(
        source,
        run_dir / "modification-job",
        {"flow_updates": {terminal: before_flow + 50.0}},
        request_id="onboarding-" + uuid.uuid4().hex[:16],
        authorized_scopes=["flow"],
        authorization_file=args.auth_file,
    )
    out = {
        "status": "passed" if result["receipt"]["test_passed"] and result["reopen_verification"]["verified"] else "failed",
        "authorization": status(args.auth_file),
        "source": str(source),
        "source_sha256": source_sha,
        "result": result,
        "note": "This is an isolated simulated CAD/T30 write-save-reopen test; it does not claim a live CAD session was modified.",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if out["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
