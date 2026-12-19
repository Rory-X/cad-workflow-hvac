# ruff: noqa: E402
"""Read-only JSON CLI. For writes, use the installed MCP with explicit user permission."""

import inspect
import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[3] / "tools"), "CAD_WORKFLOW_ROOT/tools"]
from pydantic import validate_call
from t30_project.bridge import t30_project_review,t30_project_compare,t30_project_status
RO_FUNCS=(t30_project_review,t30_project_compare,t30_project_status)


def pairs(rows):
    d = dict(rows)
    if len(d) != len(rows):
        raise ValueError("拒绝重复键")
    return d


def main():
    funcs = {f.__name__: f for f in RO_FUNCS}
    if sys.argv[1:] == ["--list"]:
        return {n: f.__doc__ for n, f in funcs.items()}
    if len(sys.argv) != 2 or sys.argv[1] not in funcs:
        raise ValueError("仅支持 --list 中的只读工具")
    raw = sys.stdin.buffer.read(1048577)
    if len(raw) > 1048576:
        raise ValueError("输入过大")
    args = json.loads(raw.decode("utf-8-sig").strip() or "{}", object_pairs_hook=pairs)
    if type(args) is not dict:
        raise ValueError("参数应为 JSON 对象")
    fn = funcs[sys.argv[1]]
    inspect.signature(fn).bind(**args)
    return validate_call(fn)(**args)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2, allow_nan=False))
    except Exception as ex:
        print(json.dumps({"failed": True, "reason": str(ex)[:350]}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
