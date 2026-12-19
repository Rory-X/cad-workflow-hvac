"""Bounded, read-only CLI for clients whose stdio catalog has not refreshed."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
from hvac_stage.bridge import READ_ACTIONS


def main():
    if sys.argv[1:] == ["--list"]:
        return {n: fn.__doc__ for n, fn in READ_ACTIONS.items()}
    if len(sys.argv) != 2 or sys.argv[1] not in READ_ACTIONS:
        raise ValueError("仅可使用 --list 中的只读工具")
    body = sys.stdin.buffer.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("参数过大")

    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("拒绝重复键")
        return out

    args = json.loads(body.decode("utf-8-sig").strip() or "{}", object_pairs_hook=pairs)
    if not isinstance(args, dict):
        raise ValueError("参数应为 JSON 对象")
    return READ_ACTIONS[sys.argv[1]](**args)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, allow_nan=False, indent=2))
    except Exception as err:
        print(json.dumps({"failure": str(err)[:280]}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
