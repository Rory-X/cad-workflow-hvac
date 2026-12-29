"""Prepare a decision for the user. No grant, CAD process or drawing on request."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'tools'))
import cad_probe
import workspace_auth as auth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--versions', action='store_true', help='Read-only version and interface inventory')
    mode.add_argument('--status', action='store_true')
    mode.add_argument('--revoke', metavar='REQUEST_ID')
    mode.add_argument('--import-copy', type=Path, metavar='DWG')
    mode.add_argument('--project-session', action='store_true', help='Offer ongoing access, not just one test')
    parser.add_argument('--request-id', help='Look up only this request with --status')
    parser.add_argument('--project-root', type=Path)
    parser.add_argument('--output-root', type=Path)
    parser.add_argument('--allow-native-cad', action='store_true')
    parser.add_argument('--ttl-hours', type=int, default=8)
    parser.add_argument('--json', action='store_true', help='Responses always use JSON')
    args = parser.parse_args()
    if args.request_id is not None and not args.status:
        parser.error('--request-id requires --status')
    if args.allow_native_cad and not args.project_session:
        parser.error('--allow-native-cad requires --project-session')
    try:
        if args.versions:
            from cad_interfaces import report
            result = report()
        elif args.status:
            result = auth.status(args.request_id)
        elif args.revoke is not None:
            result = auth.revoke(args.revoke)
        elif args.import_copy is not None:
            result = auth.import_copy(args.import_copy)
        else:
            result = cad_probe.prepare(project_root=args.project_root, output_root=args.output_root,
                                       project_session=args.project_session, allow_native_cad=args.allow_native_cad,
                                       hours=args.ttl_hours)
    except Exception as exc:
        print(json.dumps(dict(status='blocked', active=False, error=type(exc).__name__,
                              message=str(exc) if type(exc) in (PermissionError, RuntimeError) and not getattr(exc,'errno',None)
                              else '无法核对本机环境或项目路径。'), ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
