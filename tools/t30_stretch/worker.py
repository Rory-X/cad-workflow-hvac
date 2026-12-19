# ruff: noqa: E402
"""Hidden worker. No public command-line arguments or arbitrary DWG paths."""

import sys
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from t30_stretch import desktop

if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read(4097))
        desktop.run(request["attempt"], request["handoff"])
        out = {"ok": True}
    except Exception as exc:
        out = {"ok": False, "type": type(exc).__name__}
    print(json.dumps(out))
