# ruff: noqa: E402
"""Verify parent ownership using a plain isolated Python child, never the actual CAD worker."""

from pathlib import Path
import sys
import json
import os
import subprocess
import psutil

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))
from t30_project.desktop import issuing_process
from eng import require


def rejected(pid, started):
    try:
        issuing_process(pid, started)
    except ValueError:
        return True
    return False


if __name__ == "__main__":
    require(
        sys.flags.isolated
        and not sys.flags.optimize
        and sys.dont_write_bytecode
        and Path(sys.executable) == E / "venv/Scripts/python.exe",
        "fixed interpreter only",
    )
    if sys.argv[1:] == ["--probe"]:
        pid, start = json.loads(sys.stdin.buffer.read(128))
        yes = issuing_process(pid, start)
        require(
            yes and rejected(os.getpid(), start) and rejected(pid, start + 1) and rejected(False, start),
            "wrong parent accepted",
        )
        print(
            json.dumps(
                dict(
                    passed=True,
                    correct_parent=True,
                    rejected_parent_pid=True,
                    rejected_parent_time=True,
                    rejected_boolean=True,
                    desktop_used=False,
                    called_worker=False,
                )
            )
        )
    else:
        require(not sys.argv[1:], "unsupported")
        args = [os.getpid(), psutil.Process().create_time()]
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--probe"]
        r = subprocess.run(
            cmd,
            cwd=E,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=35,
            input=json.dumps(args).encode(),
            capture_output=True,
        )
        require(r.returncode == 0 and not r.stderr, "parent handoff failed")
        v = json.loads(r.stdout)
        require(v["passed"], "proof")
        print(json.dumps(v))
