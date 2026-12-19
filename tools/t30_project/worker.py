# ruff: noqa: E402
"""Hidden, single-purpose child. No application startup or desktop takeover."""

import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from t30_project import desktop

if __name__ == "__main__":
    try:
        d = json.loads(sys.stdin.buffer.read(4097))
        desktop.run(d["attempt"], d["handoff"])
        out = {"ok": True}
    except Exception as ex:
        out = {"ok": False, "type": type(ex).__name__}
    print(json.dumps(out))
