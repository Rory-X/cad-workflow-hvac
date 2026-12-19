"""Hidden isolated worker; one pinned plan, stdin only."""

# ruff: noqa: E402
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from t30_engine.desktop import run
from t30_engine.jobs import HERE, BASE

if __name__ == "__main__":
    try:
        if HERE != BASE / "tools/t30_engine":
            raise ValueError("仅限已部署适配器")
        from t30_checkpoint.ledger import read_input

        attempt, secret = read_input(sys.stdin.buffer.read(2049))
        from t30_project.host_identity import process_stamp
        from t30_checkpoint.retired import require_new
        from t30_engine.jobs import directory

        require_new(directory(attempt["job"]))
        if process_stamp(attempt["pid"]) != attempt["host_started"]:
            raise ValueError("宿主进程或启动时刻已改变")
        run(attempt, secret)
        result = dict(ok=True)
    except Exception as e:
        result = dict(
            ok=False,
            reason=type(e).__name__
            + " "
            + (
                str(e)[:200]
                if isinstance(e, (ValueError, RuntimeError))
                else "请查 journal.jsonl 最后阶段"
            ),
        )
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
