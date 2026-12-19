import os
# ruff: noqa: E402
"""Fresh subprocess JSON-RPC/stdio and CLI protocol verification for G09 (t30_design)."""

import json
import queue
import subprocess
import sys
import threading
from pathlib import Path

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
READER = E / "tools/t30_design/reader.py"
sys.path.insert(0, str(E / "tools"))
from t30_design import bridge


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def run_protocol() -> dict:
    cmd = [str(E / "venv/Scripts/python.exe"), "-I", "-B", "-X", "utf8", str(READER), "--stdio"]
    proc = subprocess.Popen(
        cmd,
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    q: queue.Queue = queue.Queue()
    errors: list[str] = []
    seq = 0
    calls: list[dict] = []

    def receive():
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    def drain():
        for line in proc.stderr:
            if len(errors) < 8:
                errors.append(line.decode("utf8", "replace")[:160])

    threads = [threading.Thread(target=fn, daemon=True) for fn in (receive, drain)]
    for th in threads:
        th.start()

    def rpc(method: str, params: dict, notice: bool = False):
        nonlocal seq
        seq += 1
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notice:
            msg["id"] = seq
        proc.stdin.write((json.dumps(msg, allow_nan=False) + "\n").encode())
        proc.stdin.flush()
        if notice:
            return None
        while True:
            line = q.get(timeout=120)
            require(line is not None, f"server exited unexpectedly: {errors}")
            resp = json.loads(line)
            if "id" not in resp:
                continue
            require(resp["id"] == seq and "result" in resp, f"invalid RPC reply: {resp}")
            return resp["result"]

    def call(name: str, arguments: dict, reject: bool = False):
        res = rpc("tools/call", {"name": name, "arguments": arguments})
        failed = bool(res.get("isError"))
        require(failed == reject, f"{name} reject={reject} mismatch: {str(res.get('content'))[:200]}")
        calls.append({"tool": name, "rejected": reject})
        if reject:
            return None
        data = res.get("structuredContent") or json.loads(res["content"][0]["text"])
        require(data.get("can_write") is False, f"{name} can_write must be False")
        return data

    try:
        init = rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "g09-protocol-check", "version": "1"},
            },
        )
        rpc("notifications/initialized", {}, notice=True)
        require(init["serverInfo"]["name"] == "t30_design_readonly", "unexpected server name")

        tools = rpc("tools/list", {})["tools"]
        spec = {t["name"]: t for t in tools}
        expected = {fn.__name__ for fn in bridge.READ}
        require(set(spec) == expected, f"tool set mismatch: {set(spec) ^ expected}")
        for name, tool in spec.items():
            ann = tool["annotations"]
            require(
                ann["readOnlyHint"] is True
                and ann["destructiveHint"] is False
                and ann["openWorldHint"] is False
                and tool["inputSchema"]["additionalProperties"] is False,
                f"unsafe tool annotations or schema for {name}",
            )

        caps = call("t30_design_capabilities", {})
        require(len(caps["categories"]) == 12, "expected 12 G09 categories")

        # Positive MCP tool call: psychrometrics
        psy_ok = call(
            "t30_design_psychrometrics",
            {
                "payload": {
                    "basis_id": "PROTO-PSY",
                    "pressure_pa": 101325,
                    "entering_state": {"dry_bulb_c": 26, "rh_pct": 65},
                    "leaving_state": {"dry_bulb_c": 16, "rh_pct": 90},
                    "airflow_m3h": 1500,
                }
            },
        )
        require(psy_ok["status"] == "ok", "psychrometrics protocol positive failed")

        # Negative MCP tool call: missing curve equipment screen -> pending_manufacturer_curves
        eq_pending = call(
            "t30_design_equipment_screen",
            {
                "payload": {
                    "basis_id": "PROTO-EQ",
                    "zone": "W1",
                    "duty": {
                        "condition": "GZ-7-12",
                        "air_m3h": 3250,
                        "static_pa": 100,
                        "total_kw": 15,
                        "sensible_kw": 11,
                        "max_noise_db": 48,
                        "max_water_m3h": 2.3,
                        "max_water_pa": 35000,
                        "space_mm": [1600, 1200, 400],
                    },
                    "candidates": [],
                }
            },
        )
        require(eq_pending["status"] == "pending_manufacturer_curves", "must mark pending")

        # Rejection tests via MCP
        call("t30_design_capabilities", {"extra_field": 1}, reject=True)
        call(
            "t30_design_h10_audit",
            {
                "source": "gz-5f-h10",
                "expected_sha256": "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397",
                "proposed_flowdir_policy": "reverse_by_endpoint_order",
            },
            reject=True,
        )
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            raise
        for th in threads:
            th.join(timeout=3)
        proc.stdout.close()
        proc.stderr.close()

    require(not errors and proc.returncode == 0, f"server stderr or nonzero exit: {errors}")

    # Verify sibling SHA-256 self-pins accept intact tree and reject tampered pin digest
    from t30_design import reader as design_reader

    design_reader.require_parent()
    tampered = dict(design_reader.PINS)
    tampered["equipment.py"] = "0" * 64
    tamper_rejected = False
    try:
        design_reader.require_parent(pins=tampered)
    except ValueError:
        tamper_rejected = True
    require(tamper_rejected, "tampered sibling SHA-256 pin was not rejected")

    # Verify non-isolated execution is rejected without writing __pycache__
    non_iso = subprocess.run(
        [str(E / "venv/Scripts/python.exe"), "-B", "-X", "utf8", str(READER), "--list"],
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    require(non_iso.returncode == 2, f"non-isolated invocation must exit 2, got {non_iso.returncode}")
    require(not any((E / "tools/t30_design").rglob("__pycache__")), "__pycache__ found in tools/t30_design")

    return {
        "passed": True,
        "server": "t30_design_readonly",
        "tool_count": len(spec),
        "pinned_siblings": len(design_reader.PINS),
        "tamper_pin_rejected": tamper_rejected,
        "non_isolated_rejected": True,
        "calls": calls,
    }


if __name__ == "__main__":
    print(json.dumps(run_protocol(), ensure_ascii=False, indent=2))
