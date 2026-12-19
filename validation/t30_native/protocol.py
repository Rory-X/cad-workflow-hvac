# ruff: noqa: E402
"""Offline-safe read-only CLI & FastMCP stdio protocol tests for t30_native/reader.py (with pin, whitelist & zero-__pycache__ checks)."""

from __future__ import annotations

import os

import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading

BASE = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[2]))
PYTHON = Path(os.environ.get("CAD_WORKFLOW_PYTHON", str(BASE / "venv/Scripts/python.exe")))
READER = BASE / "tools/t30_native/reader.py"
EVIDENCE_SHEETS = BASE / "deliverables/AG-HVAC-progress/evidence/native-engine/g08_split_sheets"
LIVE_PROBE_ENABLED = "--live-probe" in sys.argv


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def test_cli_list_and_non_isolated_rejection() -> None:
    res = subprocess.run(
        [str(PYTHON), "-I", "-B", "-X", "utf8", str(READER), "--list"],
        cwd=BASE,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=30,
    )
    require(res.returncode == 0, f"--list failed: {res.stderr.decode('utf-8', 'replace')}")
    listed = json.loads(res.stdout.decode("utf-8"))
    require(
        listed["can_write"] is False
        and len(listed["tools"]) == 14
        and "t30_native_reaudit_h13" in listed["tools"]
        and "t30_native_probe_live_t30" in listed["tools"]
        and "t30_native_active_doc_status" in listed["tools"]
        and "t30_native_read_active_handles" in listed["tools"]
        and "t30_native_scan_active_hvac" in listed["tools"]
        and "t30_native_cua_precheck" in listed["tools"],
        "unexpected --list payload",
    )

    bad = subprocess.run(
        [str(PYTHON), str(READER), "--list"],
        cwd=BASE,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=30,
    )
    require(bad.returncode != 0, "non-isolated python was not rejected")
    require(not (READER.parent / "__pycache__").exists(), "rejected non-isolated call wrote __pycache__")


def test_stdio_mcp_cold_start() -> None:
    proc = subprocess.Popen(
        [str(PYTHON), "-I", "-B", "-X", "utf8", str(READER), "--stdio"],
        cwd=BASE,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    q: queue.Queue[bytes | None] = queue.Queue()
    stderr_lines: list[str] = []
    seq = 0

    def _read_stdout():
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    def _drain_stderr():
        for line in proc.stderr:
            if len(stderr_lines) < 20:
                stderr_lines.append(line.decode("utf-8", "replace").rstrip())

    threading.Thread(target=_read_stdout, daemon=True).start()
    threading.Thread(target=_drain_stderr, daemon=True).start()

    def rpc(method: str, params: dict, notice: bool = False) -> dict | None:
        nonlocal seq
        seq += 1
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notice:
            msg["id"] = seq
        proc.stdin.write((json.dumps(msg, allow_nan=False) + "\n").encode("utf-8"))
        proc.stdin.flush()
        if notice:
            return None
        while True:
            raw = q.get(timeout=45)
            require(raw is not None, f"MCP stdio server closed prematurely: {stderr_lines}")
            reply = json.loads(raw)
            if "id" not in reply:
                continue
            require(reply["id"] == seq and "result" in reply, f"invalid RPC reply: {reply}")
            return reply["result"]

    try:
        init = rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "native-protocol-test", "version": "1"},
            },
        )
        require(init["serverInfo"]["name"] == "t30_native_readonly", "wrong serverInfo")
        rpc("notifications/initialized", {}, notice=True)

        listed = rpc("tools/list", {})
        tools = {t["name"]: t for t in listed["tools"]}
        require(len(tools) == 14, f"expected 14 read-only tools, got {len(tools)}")
        for name, t in tools.items():
            ann = t.get("annotations", {})
            require(ann.get("readOnlyHint") is True and ann.get("destructiveHint") is False, f"{name} missing readOnlyHint")

        cap_res = rpc("tools/call", {"name": "t30_native_capabilities", "arguments": {}})
        cap_data = cap_res.get("structuredContent") or json.loads(cap_res["content"][0]["text"])
        require(
            cap_data["can_write"] is False
            and cap_data["live_cad_execution_blocked"] is True
            and cap_data.get("execution_modes") == ["simulated_host", "mock_com_test", "real_live_t30_com"],
            f"bad capabilities: {cap_data}",
        )

        # Offline default: t30_native_probe_live_t30 MUST NOT attach to COM unless allow_com_attach=True!
        probe_res = rpc("tools/call", {"name": "t30_native_probe_live_t30", "arguments": {}})
        probe_data = probe_res.get("structuredContent") or json.loads(probe_res["content"][0]["text"])
        require(
            probe_data["attached"] is False
            and probe_data["com_attach_gated"] is True
            and probe_data["can_write"] is False
            and probe_data["license_status"] == "unknown_unverified"
            and probe_data["license_verified"] is False
            and probe_data["ready_for_zero_doc_write"] is False,
            f"offline probe must stay gated and unknown_unverified: {probe_data}",
        )

        if LIVE_PROBE_ENABLED:
            live_res = rpc("tools/call", {"name": "t30_native_probe_live_t30", "arguments": {"allow_com_attach": True}})
            live_data = live_res.get("structuredContent") or json.loads(live_res["content"][0]["text"])
            require(
                live_data["connected"] is True and live_data["can_write"] is False and "license_verified" in live_data,
                "bad opt-in live probe",
            )

        # Offline defaults for the 3 Wave 7 active-doc read-only tools MUST stay COM-gated
        for gated_name, gated_args in (
            ("t30_native_active_doc_status", {}),
            ("t30_native_read_active_handles", {"handles": ["3BE2B"]}),
            ("t30_native_scan_active_hvac", {}),
        ):
            g_res = rpc("tools/call", {"name": gated_name, "arguments": gated_args})
            g_data = g_res.get("structuredContent") or json.loads(g_res["content"][0]["text"])
            require(
                g_data["attached"] is False and g_data["com_attach_gated"] is True and g_data["can_write"] is False,
                f"offline tool {gated_name} must stay COM-gated: {g_data}",
            )

        h13_res = rpc("tools/call", {"name": "t30_native_reaudit_h13", "arguments": {}})
        h13_data = h13_res.get("structuredContent") or json.loads(h13_res["content"][0]["text"])
        require(h13_data["verified"] is True and h13_data["auto_count"] == 3 and h13_data["ui_recovery_count"] == 1, "H13 MCP audit mismatch")

        # Whitelist negative checks (P2#7): %TEMP% paths MUST be rejected on all 5 path-reading tools!
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tmp_dwg = tmp_dir / "outside.dwg"
            tmp_dwg.write_text('{"format":"T30_NATIVE_SIM_DWG_V1","objects":{}}', encoding="utf-8")
            for tool_name, arguments in [
                ("t30_native_plan_splice", {"dwg_path": str(tmp_dwg), "reducer_handle": "12"}),
                ("t30_native_plan_reconnect", {"dwg_path": str(tmp_dwg), "fcu_handle": "10", "dx_mm": 100.0, "dy_mm": 0.0}),
                ("t30_native_plan_gap_repair", {"dwg_path": str(tmp_dwg), "duct_handle": "10", "target_handle": "11"}),
                ("t30_native_audit_split_sheets", {"air_dwg": str(tmp_dwg), "water_dwg": str(tmp_dwg)}),
                ("t30_native_diagnose_job", {"job_dir": str(tmp_dir)}),
            ]:
                rej = rpc("tools/call", {"name": tool_name, "arguments": arguments})
                require(rej.get("isError") is True, f"{tool_name} failed to reject %TEMP% outside-whitelist path!")

        # Positive whitelist check: deliverables/AG-HVAC-progress evidence passes audit_split_sheets
        air_ev = EVIDENCE_SHEETS / "N-5F-A-01-五层风管平面图.dwg"
        water_ev = EVIDENCE_SHEETS / "N-5F-W-01-五层冷冻水管平面图.dwg"
        if air_ev.is_file() and water_ev.is_file():
            aud_res = rpc(
                "tools/call",
                {
                    "name": "t30_native_audit_split_sheets",
                    "arguments": {
                        "air_dwg": str(air_ev),
                        "water_dwg": str(water_ev),
                        "air_pdf": str(EVIDENCE_SHEETS / "N-5F-A-01-五层风管平面图.pdf"),
                        "water_pdf": str(EVIDENCE_SHEETS / "N-5F-W-01-五层冷冻水管平面图.pdf"),
                    },
                },
            )
            aud_data = aud_res.get("structuredContent") or json.loads(aud_res["content"][0]["text"])
            require(aud_data["consistent"] is True and aud_data["can_write"] is False, f"whitelisted split audit failed: {aud_data}")

        bad_res = rpc("tools/call", {"name": "t30_native_nonexistent", "arguments": {}})
        require(bad_res.get("isError") is True, "unknown tool should return isError=True")
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        proc.wait(timeout=10)


def main() -> None:
    test_cli_list_and_non_isolated_rejection()
    test_stdio_mcp_cold_start()
    print(
        json.dumps(
            {
                "protocol_tests_passed": True,
                "tools_checked": 14,
                "offline_safe": not LIVE_PROBE_ENABLED,
                "path_whitelist_verified": True,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
