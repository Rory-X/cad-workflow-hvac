"""Create or inspect the one-time project work-area authorization.

This script is called by the onboarding agent only after the user grants the
project scope in natural language.  It never asks the user to type an internal
confirmation string.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
from workspace_auth import grant, revoke, status  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="CAD Workflow HVAC project authorization")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="show current authorization")
    mode.add_argument("--revoke", action="store_true", help="revoke current authorization")
    parser.add_argument("--project-root", help="authorized project work area")
    parser.add_argument("--output-root", help="new-file output directory inside project-root")
    parser.add_argument("--allow-native-cad", action="store_true", help="allow native CAD writes inside the authorized copy")
    parser.add_argument("--ttl-hours", type=float, default=24 * 30)
    parser.add_argument("--auth-file", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if args.status:
        result = status(args.auth_file)
    elif args.revoke:
        result = revoke(args.auth_file)
    else:
        if not args.project_root:
            parser.error("--project-root is required unless --status or --revoke is used")
        scopes = {"read_project", "create_outputs", "modify_project_copy"}
        if args.allow_native_cad:
            scopes.add("native_cad")
        result = grant(
            args.project_root,
            output_root=args.output_root,
            scopes=scopes,
            ttl_s=args.ttl_hours * 3600,
            auth_file=args.auth_file,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
