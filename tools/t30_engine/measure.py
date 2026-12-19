"""Read-only process boundary. No Open, Close, Save, commands or setters."""

# ruff: noqa: E402
import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from t30_engine.identify import measure

if __name__ == "__main__":
    try:
        out = {"ok": True, "answer": measure(**json.loads(sys.stdin.buffer.read(16385)))}
    except Exception as exc:
        out = dict(
            ok=False,
            reason=type(exc).__name__
            + " "
            + (str(exc)[:180] if isinstance(exc, ValueError) else "只读测量失败，保持现场"),
        )
    print(json.dumps(out, allow_nan=False, ensure_ascii=True))
