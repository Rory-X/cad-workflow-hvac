# ruff: noqa: E402
"""Process boundary for the only two internally selected desktop operations."""

import json
import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), "CAD_WORKFLOW_ROOT/tools"]
from t30_local.live import probe_in_host


def main():
    req = json.loads(sys.stdin.buffer.read(16385))
    mode = req["mode"]
    if mode == "read":
        return probe_in_host(**req["args"])
    if mode == "native":
        from t30_local.native import apply_in_host

        return apply_in_host(**req["args"])
    raise ValueError("未知内部模式")


if __name__ == "__main__":
    try:
        answer = dict(ok=True, result=main())
    except Exception as exc:
        reason = (
            str(exc)[:160]
            if type(exc) in (ValueError, RuntimeError)
            else type(exc).__name__
            + "：对象不可用、专业模块未加载或会话变化。检查任务记录，不自动重发。"
        )
        answer = dict(ok=False, reason=reason)
    print(json.dumps(answer, ensure_ascii=True, allow_nan=False))
