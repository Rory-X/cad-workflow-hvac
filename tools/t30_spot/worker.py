# ruff: noqa: E402
"""Fixed JSON reader. No document management, command strings, selectors or setters."""

from pathlib import Path
import sys
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from t30_spot.desktop import run

if __name__ == "__main__":
    try:
        if (
            Path(__file__).resolve() != Path("CAD_WORKFLOW_ROOT/tools/t30_spot/worker.py")
            or len(sys.argv) != 1
        ):
            raise ValueError("不是正式读取进程")
        blob = sys.stdin.buffer.read(8192)
        if len(blob) >= 8192:
            raise ValueError("请求超限")
        out = dict(ok=True, data=run(**json.loads(blob)))
    except Exception as exc:
        out = dict(
            ok=False,
            error=str(exc)[:220]
            if type(exc) is ValueError
            else type(exc).__name__ + "：未得到稳定的实测结果。未执行命令或保存。",
        )
    print(json.dumps(out, ensure_ascii=True, allow_nan=False))
