"""Relay the user's answer to one pending request; never auto-approve or retry."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'tools'))
from cad_probe import decide


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request-id', required=True)
    parser.add_argument('--decision', choices=('approve', 'decline'), required=True)
    parser.add_argument('--json', action='store_true', help='Responses always use JSON')
    args = parser.parse_args()
    try:
        result = decide(args.request_id, args.decision)
    except Exception as exc:
        result = dict(status='blocked', cad_write_verified=False, can_retry=False,
                      error=type(exc).__name__, message='本次申请无效、过期或已处理，请先检查状态。')
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['status'] in ('tested','active','declined') else 2


if __name__ == '__main__':
    raise SystemExit(main())
