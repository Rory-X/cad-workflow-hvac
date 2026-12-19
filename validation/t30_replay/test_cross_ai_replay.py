# ruff: noqa: E402
"""Fresh-process cross-AI cold-start read-only replay verification (G11).

Simulates an independent AI client with zero prior chat memory:
1. Reads repository documentation (`README.md`, `skills/autocad-hvac/SKILL.md`,
   `skills/autocad-hvac/references/capability-matrix.md`) to discover services & rules.
2. Launches fresh stdio MCP subprocesses (`-I -B -X utf8`, `CREATE_NO_WINDOW`), discovers
   tools via `initialize` + `tools/list`, and verifies read-only boundaries.
3. Executes the end-to-end read-only workflow:
   - `autocad_hvac`: `cad_doctor` -> `verify_hvac_release(case="gz-5f-h10")` -> H14/H15 status
   - `t30_locator_readonly`: 14-type matrix -> `5F-10 风口调到 750` disambiguation (`needs_choice`)
     -> leftmost `1,425` (`750+675`) -> `W2` `2,950 -> 3,100` (6 flow / 5 text / 27 resize)
   - `t30_design_readonly`: psychrometrics (exact enthalpy conservation) + full-path duct loss
     + missing-data pending negative case
   - `t30_native_readonly`: capabilities (`can_write=False`, `live_cad_execution_blocked=True`),
     read-only `t30_native_compile_plan`, H13 4-archive re-audit, and stale-result / wrong-version
     detection via `t30_native_audit_delta`
   - Plus `--list` cold discovery of `t30_splice`, `t30_hydronet`, and `t30_batch`
4. Explicitly rejects intentionally supplied stale results, forged SHA-256 digests, and
   wrong DWG versions; verifies H10 source DWG, `.codex/config.toml`, and zero `__pycache__`.
"""

from __future__ import annotations

import os

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[2]))
PYTHON = Path(os.environ.get("CAD_WORKFLOW_PYTHON", str(E / "venv/Scripts/python.exe")))
H10_DWG = E / "projects/SampleProject/stage-v1/H10/sample-floor.dwg"
H14_JOB = "retired-job-a"
H15_JOB = "retired-job-b"


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require_isolated_runtime() -> None:
    require(
        sys.flags.isolated
        and sys.dont_write_bytecode
        and not sys.flags.optimize
        and bool(sys.flags.utf8_mode)
        and Path(sys.executable) == PYTHON,
        "must run with CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8",
    )


def snapshot_pycaches() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for root in (E / "tools", E / "validation"):
        if root.is_dir():
            for p in sorted(root.rglob("__pycache__")):
                rel = p.relative_to(E).as_posix()
                found[rel] = sorted(f.name for f in p.iterdir())
    return found


def find_new_module_pycaches() -> list[str]:
    dirs = [
        E / "tools" / m
        for m in ("t30_splice", "t30_hydronet", "t30_locator", "t30_native", "t30_design", "t30_batch")
    ] + [
        E / "validation" / m
        for m in ("t30_splice", "t30_hydronet", "t30_locator", "t30_native", "t30_design", "t30_batch", "t30_replay")
    ]
    found: list[str] = []
    for d in dirs:
        if d.is_dir():
            for p in sorted(d.rglob("__pycache__")):
                found.append(p.relative_to(E).as_posix())
    return found


@contextmanager
def stdio_mcp(cmd: list[str], expected_server_name: str, timeout_s: int = 120):
    proc = subprocess.Popen(
        cmd,
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    q: queue.Queue[bytes | None] = queue.Queue()
    stderr_lines: list[str] = []
    seq = 0

    def _recv() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    def _drain() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            if len(stderr_lines) < 16:
                stderr_lines.append(line.decode("utf-8", "replace").rstrip()[:240])

    threads = [threading.Thread(target=fn, daemon=True) for fn in (_recv, _drain)]
    for th in threads:
        th.start()

    def rpc(method: str, params: dict[str, Any], notice: bool = False) -> dict[str, Any] | None:
        nonlocal seq
        seq += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notice:
            msg["id"] = seq
        assert proc.stdin is not None
        proc.stdin.write((json.dumps(msg, allow_nan=False) + "\n").encode("utf-8"))
        proc.stdin.flush()
        if notice:
            return None
        while True:
            raw = q.get(timeout=timeout_s)
            require(raw is not None, f"{expected_server_name} exited early: {stderr_lines}")
            reply = json.loads(raw)
            if "id" not in reply:
                continue
            require(
                reply["id"] == seq and "result" in reply,
                f"{expected_server_name} invalid RPC reply: {reply}",
            )
            return reply["result"]

    def call_tool(name: str, arguments: dict[str, Any], *, expect_error: bool = False) -> Any:
        res = rpc("tools/call", {"name": name, "arguments": arguments})
        assert res is not None
        is_err = bool(res.get("isError"))
        require(
            is_err == expect_error,
            f"{expected_server_name}.{name} expect_error={expect_error} mismatch: {str(res.get('content'))[:240]}",
        )
        if is_err:
            content = res.get("content") or []
            return {"isError": True, "text": content[0].get("text", "") if content else ""}
        val = res.get("structuredContent")
        if val is None and res.get("content"):
            val = json.loads(res["content"][0]["text"])
        return val

    try:
        init = rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "cross-ai-cold-replay", "version": "1"},
            },
        )
        assert init is not None
        require(
            init["serverInfo"]["name"] == expected_server_name,
            f"unexpected serverInfo.name: {init['serverInfo']}",
        )
        rpc("notifications/initialized", {}, notice=True)
        tools_reply = rpc("tools/list", {})
        assert tools_reply is not None
        tools = tools_reply["tools"]
        yield init["serverInfo"], tools, call_tool
        require(proc.poll() is None, f"{expected_server_name} terminated unexpectedly")
    finally:
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            raise
        for th in threads:
            th.join(timeout=3)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
    require(proc.returncode == 0, f"{expected_server_name} exit={proc.returncode}, stderr={stderr_lines}")


def verify_docs() -> dict[str, Any]:
    readme = (E / "README.md").read_text("utf-8")
    skill = (E / "skills/autocad-hvac/SKILL.md").read_text("utf-8")
    matrix_doc = (E / "skills/autocad-hvac/references/capability-matrix.md").read_text("utf-8")

    required_services = [
        "autocad_hvac",
        "t30_splice_readonly",
        "t30_hydronet_readonly",
        "t30_locator_readonly",
        "t30_native_readonly",
        "t30_design_readonly",
        "t30_batch_readonly",
    ]
    for svc in required_services:
        require(svc in matrix_doc, f"capability-matrix.md missing service {svc}")
    require("capability-matrix.md" in readme, "README.md missing capability-matrix.md index")
    require("cad_doctor" in skill and "verify_hvac_release" in skill, "SKILL.md missing core entrypoints")
    require("G00" in matrix_doc and "G11" in matrix_doc, "capability-matrix.md missing G00-G11")
    require("test_cross_ai_replay.py" in matrix_doc, "capability-matrix.md missing replay command")

    return {
        "readme_sha256": sha256_file(E / "README.md"),
        "skill_sha256": sha256_file(E / "skills/autocad-hvac/SKILL.md"),
        "capability_matrix_sha256": sha256_file(E / "skills/autocad-hvac/references/capability-matrix.md"),
        "documented_services": required_services,
    }


def run_replay() -> dict[str, Any]:
    require_isolated_runtime()
    t_start = time.perf_counter()

    h10_before = sha256_file(H10_DWG)
    cfg = Path.home() / ".codex/config.toml"
    cfg_before = sha256_file(cfg) if cfg.is_file() else None
    pycache_before = snapshot_pycaches()
    require(not find_new_module_pycaches(), f"unexpected module __pycache__: {find_new_module_pycaches()}")

    docs = verify_docs()

    # 1. Discover companion --list entries for the remaining 3 read-only services
    cli_companions: dict[str, Any] = {}
    for mod, expected_count in (("t30_splice", 4), ("t30_hydronet", 6), ("t30_batch", 2)):
        proc = subprocess.run(
            [str(PYTHON), "-I", "-B", "-X", "utf8", str(E / "tools" / mod / "reader.py"), "--list"],
            cwd=E,
            capture_output=True,
            text=True,
            encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=30,
        )
        require(proc.returncode == 0, f"{mod} --list failed: {proc.stderr}")
        listed = json.loads(proc.stdout)
        require(
            listed["can_write"] is False and len(listed["tools"]) == expected_count,
            f"{mod} --list mismatch: {listed}",
        )
        cli_companions[mod] = {
            "version": listed["version"],
            "can_write": listed["can_write"],
            "tool_count": len(listed["tools"]),
        }

    # 2. Fresh stdio cold start of primary server (`autocad_hvac`)
    with stdio_mcp(
        [str(PYTHON), "-I", "-B", "-X", "utf8", str(E / "tools/server.py")],
        "autocad_hvac",
    ) as (srv_info, tools, call):
        ro_count = sum(1 for t in tools if t.get("annotations", {}).get("readOnlyHint"))
        require(len(tools) == 131 and ro_count == 120, f"unexpected main tool counts: {len(tools)}/{ro_count}")

        doctor = call("cad_doctor", {})
        require(
            doctor["reader_hash_ok"] is True
            and not doctor["missing"]
            and doctor["stage"]["flow"]["version"] == "1.18.0"
            and doctor["stage"]["host_identity"]["version"] == "1.16.0",
            "cad_doctor baseline mismatch",
        )
        h10_rel = call("verify_hvac_release", {"case": "gz-5f-h10"})
        h10_sha = h10_rel["dwg_sha256"]
        require(
            h10_rel["integrity"] is True
            and h10_sha == h10_before
            and h10_rel["engineering_clearance"] is False
            and h10_rel["network"]["fcus"] == 7
            and h10_rel["network"]["diffusers"] == 17,
            "gz-5f-h10 release verification failed",
        )
        h14_st = call("t30_engine_status", {"job_id": H14_JOB})
        require(
            h14_st["state"] == "stopped_check_files"
            and h14_st["execution_retired"] is True
            and h14_st["allow_retry"] is False
            and h14_st["verified_output"] is False,
            "H14 retirement state mismatch",
        )
        h15_st = call("t30_shift_status", {"job_id": H15_JOB})
        require(
            h15_st["state"] == "not_prepared" and h15_st["verified_output"] is False,
            "H15 status mismatch",
        )

        # Replay stale-result detection on primary server: compare unchanged H10 against W2 projection
        w2_res = call(
            "t30_intent_resolve",
            {"source": "gz-5f-h10", "expected_sha256": h10_sha, "request": "把 W2 区 5F-04 的风口风量改为1100 m³/h"},
        )
        require(w2_res["status"] == "resolved", "main W2 resolve failed")
        w2_plan = call("t30_intent_plan", {"ticket": w2_res["ticket"]})
        require(w2_plan["status"] == "projection" and w2_plan["executed"] is False, "main W2 plan failed")
        w2_rev = call(
            "t30_flow_review",
            {
                "source": "gz-5f-h10",
                "expected_sha256": h10_sha,
                "requests": [{"ticket": w2_res["ticket"], "plan_sha256": w2_plan["plan_sha256"]}],
            },
        )
        stale_flow_cmp = call(
            "t30_flow_compare",
            {
                "source": "gz-5f-h10",
                "expected_sha256": h10_sha,
                "requests": [{"ticket": w2_res["ticket"], "plan_sha256": w2_plan["plan_sha256"]}],
                "review_sha256": w2_rev["review_sha256"],
                "candidate": "gz-5f-h10",
                "candidate_sha256": h10_sha,
                "same_lineage": True,
            },
        )
        require(
            stale_flow_cmp["flow_only_status"] == "unchanged_source"
            and stale_flow_cmp["flow_only_native"]["mismatch_count"] == 6
            and stale_flow_cmp["combined_reopen_verified"] is False,
            "stale unchanged source was not caught by t30_flow_compare",
        )

        # Negative: forged SHA-256 rejected on main server
        main_bad_sha = call(
            "t30_intent_resolve",
            {"source": "gz-5f-h10", "expected_sha256": "0" * 64, "request": "把5F-10最左侧风口风量改为750m³/h"},
            expect_error=True,
        )

        main_summary = {
            "serverInfo": srv_info,
            "tools_total": len(tools),
            "tools_readonly": ro_count,
            "flow_version": doctor["stage"]["flow"]["version"],
            "host_identity_version": doctor["stage"]["host_identity"]["version"],
            "h10_sha256": h10_sha,
            "h14_state": h14_st["state"],
            "h15_state": h15_st["state"],
            "stale_unchanged_detected": {
                "flow_only_status": stale_flow_cmp["flow_only_status"],
                "mismatch_count": stale_flow_cmp["flow_only_native"]["mismatch_count"],
                "combined_reopen_verified": stale_flow_cmp["combined_reopen_verified"],
            },
            "forged_sha256_rejected": main_bad_sha["isError"],
        }

    # 3. Fresh stdio cold start of `t30_locator_readonly` (G01 + G02)
    with stdio_mcp(
        [str(PYTHON), "-I", "-B", "-X", "utf8", str(E / "tools/t30_locator/reader.py"), "--stdio"],
        "t30_locator_readonly",
    ) as (srv_info, tools, call):
        require(len(tools) == 6, f"expected 6 locator tools, got {len(tools)}")
        for t in tools:
            require(t["annotations"]["readOnlyHint"] is True, f"non-readonly tool {t['name']}")

        mat = call("t30_locator_matrix", {})
        require(
            mat["can_write"] is False
            and len(mat["result"]["types"]) == 14
            and mat["result"]["defaults_all_writable"] is False,
            "14-type matrix mismatch",
        )

        amb = call(
            "t30_locator_find",
            {"source": "gz-5f-h10", "expected_sha256": h10_sha, "request": "把5F-10风口风量调到750 m³/h"},
        )
        require(
            amb["can_write"] is False
            and amb["result"]["status"] == "needs_choice"
            and amb["result"]["matches"] == 2,
            f"5F-10 ambiguity failed: {amb['result']}",
        )

        left = call(
            "t30_locator_cosim",
            {
                "source": "gz-5f-h10",
                "expected_sha256": h10_sha,
                "requests": ["把5F-10最左侧风口风量改为750m³/h"],
            },
        )
        lr = left["result"]
        require(
            left["can_write"] is False
            and lr["executed"] is False
            and lr["after_m3h"] == 1425.0
            and lr["terminal_flows"] == {"3BE7B": 675.0, "3BE7C": 750.0},
            f"5F-10 leftmost mismatch: {lr}",
        )

        w2 = call(
            "t30_locator_cosim",
            {
                "source": "gz-5f-h10",
                "expected_sha256": h10_sha,
                "requests": ["把 W2 区 5F-04 的风口风量改为1100 m³/h"],
            },
        )
        wr = w2["result"]
        require(
            w2["can_write"] is False
            and wr["executed"] is False
            and wr["before_m3h"] == 2950.0
            and wr["after_m3h"] == 3100.0
            and wr["flow_changes_count"] == 6
            and wr["text_suggestions_count"] == 5
            and wr["resize_projections_count"] == 27
            and wr["water_changed"] is False,
            f"W2 cosim mismatch: {wr}",
        )

        # Negative cases: forged SHA-256 and wrong DWG version
        loc_bad_sha = call(
            "t30_locator_find",
            {"source": "gz-5f-h10", "expected_sha256": "f" * 64, "request": "5F-10"},
            expect_error=True,
        )
        loc_bad_ver = call(
            "t30_locator_find",
            {
                "source": "gz-5f-h10",
                "expected_sha256": h10_sha,
                "request": "5F-10",
                "expected_version": "AC1027",
            },
            expect_error=True,
        )

        locator_summary = {
            "serverInfo": srv_info,
            "tool_count": len(tools),
            "matrix_types": len(mat["result"]["types"]),
            "ambiguous_5f10": {"status": amb["result"]["status"], "matches": amb["result"]["matches"]},
            "leftmost_5f10": {"after_m3h": lr["after_m3h"], "terminal_flows": lr["terminal_flows"]},
            "w2_cosim": {
                "before_m3h": wr["before_m3h"],
                "after_m3h": wr["after_m3h"],
                "flow_changes_count": wr["flow_changes_count"],
                "text_suggestions_count": wr["text_suggestions_count"],
                "resize_projections_count": wr["resize_projections_count"],
            },
            "forged_sha256_rejected": loc_bad_sha["isError"],
            "wrong_version_rejected": loc_bad_ver["isError"],
        }

    # 4. Fresh stdio cold start of `t30_design_readonly` (G09 psychro + duct loss)
    with stdio_mcp(
        [str(PYTHON), "-I", "-B", "-X", "utf8", str(E / "tools/t30_design/reader.py"), "--stdio"],
        "t30_design_readonly",
    ) as (srv_info, tools, call):
        require(len(tools) == 14, f"expected 14 design tools, got {len(tools)}")
        for t in tools:
            require(t["annotations"]["readOnlyHint"] is True, f"non-readonly tool {t['name']}")

        psy = call(
            "t30_design_psychrometrics",
            {
                "payload": {
                    "basis_id": "REPLAY-PSY",
                    "pressure_pa": 101325.0,
                    "entering_state": {"dry_bulb_c": 26.0, "rh_pct": 65.0},
                    "leaving_state": {"dry_bulb_c": 16.0, "rh_pct": 90.0},
                    "airflow_m3h": 3100.0,
                }
            },
        )
        require(psy["can_write"] is False and psy["status"] == "ok", f"psychro failed: {psy}")
        pr = psy["result"]
        q_tot = pr["enthalpy_total_cooling_kw"]
        q_sens = pr["sensible_cooling_kw"]
        q_lat = pr["latent_cooling_kw"]
        require(abs((q_sens + q_lat) - q_tot) <= 1e-3, f"enthalpy conservation drift: {q_sens}+{q_lat} vs {q_tot}")

        duct = call(
            "t30_design_duct_loss",
            {
                "payload": {
                    "basis_id": "REPLAY-DUCT",
                    "air": {"temperature_c": 16.0, "pressure_pa": 101325.0, "roughness_mm": 0.15},
                    "segments": {
                        "S1": {"flow_m3h": 3100.0, "width_mm": 630.0, "height_mm": 250.0, "length_m": 10.0, "limit_ms": 6.0},
                        "B1": {"flow_m3h": 1100.0, "width_mm": 400.0, "height_mm": 250.0, "length_m": 6.0, "limit_ms": 3.5},
                    },
                    "fittings": {
                        "T1-B": {"source_id": "ASHRAE-ED3", "coefficient": 0.8, "ref_flow_m3h": 1100.0, "ref_width_mm": 400.0, "ref_height_mm": 250.0},
                    },
                    "paths": [
                        {"path_id": "P1", "segments": ["S1", "B1"], "fittings": ["T1-B"], "terminal_pa": 15.0, "return_path_pa": 8.0, "misc_external_pa": 5.0},
                    ],
                }
            },
        )
        require(
            duct["can_write"] is False
            and duct["status"] == "ok"
            and duct["result"]["worst_complete_loss_pa"] > 28.0,
            f"duct loss failed: {duct}",
        )

        # Negative: missing fitting data -> pending_missing_data, NOT zero-filled
        duct_neg = call(
            "t30_design_duct_loss",
            {
                "payload": {
                    "basis_id": "REPLAY-DUCT-NEG",
                    "air": {"temperature_c": 16.0, "pressure_pa": 101325.0, "roughness_mm": 0.15},
                    "segments": {"S1": {"flow_m3h": 2000.0, "width_mm": 500.0, "height_mm": 250.0, "length_m": 8.0}},
                    "fittings": {"T1": {"missing": True}},
                    "paths": [{"path_id": "P1", "segments": ["S1"], "fittings": ["T1"], "terminal_pa": 15.0}],
                }
            },
        )
        require(
            duct_neg["status"] == "pending_missing_data"
            and duct_neg["result"]["worst_complete_loss_pa"] is None,
            f"missing fitting loss must stay pending: {duct_neg}",
        )

        design_summary = {
            "serverInfo": srv_info,
            "tool_count": len(tools),
            "psychro_total_kw": q_tot,
            "psychro_conservation_err_kw": round(abs((q_sens + q_lat) - q_tot), 6),
            "duct_worst_pa": duct["result"]["worst_complete_loss_pa"],
            "missing_fitting_status": duct_neg["status"],
        }

    # 5. Fresh stdio cold start of `t30_native_readonly` (read-only planning + stale/wrong-version audit)
    with stdio_mcp(
        [str(PYTHON), "-I", "-B", "-X", "utf8", str(E / "tools/t30_native/reader.py"), "--stdio"],
        "t30_native_readonly",
    ) as (srv_info, tools, call):
        require(len(tools) == 14, f"expected 14 native tools, got {len(tools)}")
        for t in tools:
            require(t["annotations"]["readOnlyHint"] is True, f"non-readonly tool {t['name']}")

        caps = call("t30_native_capabilities", {})
        require(
            caps["can_write"] is False and caps["live_cad_execution_blocked"] is True,
            f"unexpected native capabilities: {caps}",
        )

        plan = call(
            "t30_native_compile_plan",
            {
                "spec": {
                    "project": "cross-ai-replay",
                    "floor": "5F",
                    "zones": [
                        {
                            "id": "Z1",
                            "fcu_tag": "FCU-REPLAY",
                            "fcu_point_mm": [3000, 7000, 2897],
                            "direction": [1, 0],
                            "water_dn": 25,
                            "water_header_offset_mm": 2500.0,
                            "rooms": [
                                {"id": "R1", "terminals": [{"id": "T1", "point_mm": [8000, 4200, 2800], "flow_m3h": 600}]},
                                {"id": "R2", "terminals": [{"id": "T2", "point_mm": [12000, 4200, 2800], "flow_m3h": 700}]},
                            ],
                        }
                    ],
                }
            },
        )
        require(
            plan["can_write"] is False
            and plan["object_count"] > 0
            and len(plan["compiled_sha256"]) == 64,
            f"native compile plan failed: {plan}",
        )

        h13 = call("t30_native_reaudit_h13", {})
        require(
            h13["can_write"] is False
            and h13["verified"] is True
            and h13["auto_count"] == 3
            and h13["ui_recovery_count"] == 1,
            f"H13 reaudit failed: {h13}",
        )

        # Negative: intentionally supplied stale fields + stale ordinary text + wrong DWG version
        stale_audit = call(
            "t30_native_audit_delta",
            {
                "expected_changes": [{"handle": "142", "field": "fields.R27", "before": 600.0, "after": 800.0}],
                "before_fields": {"142": {"R27": 600.0}},
                "after_fields": {"142": {"R27": 600.0}},
                "expected_version": "AC1032",
                "actual_version": "AC1027",
                "plain_texts_after": {"48": "办公室 A    600"},
                "expected_texts": {"48": "办公室 A    800"},
            },
        )
        require(
            stale_audit["can_write"] is False
            and stale_audit["match"] is False
            and {"version_mismatch", "missing_changes", "stale_ordinary_text"} <= set(stale_audit["issues"]),
            f"stale/wrong-version audit failed to catch issues: {stale_audit}",
        )

        native_summary = {
            "serverInfo": srv_info,
            "tool_count": len(tools),
            "can_write": caps["can_write"],
            "executed": False,
            "live_cad_execution_blocked": caps["live_cad_execution_blocked"],
            "compiled_sha256": plan["compiled_sha256"],
            "compiled_object_count": plan["object_count"],
            "h13_verified": h13["verified"],
            "stale_result_caught": {
                "match": stale_audit["match"],
                "issues": stale_audit["issues"],
            },
        }

    # 6. Post-run invariants: H10 unchanged, config unchanged, zero __pycache__
    h10_after = sha256_file(H10_DWG)
    cfg_after = sha256_file(cfg) if cfg.is_file() else None
    pycache_after = snapshot_pycaches()
    require(h10_before == h10_after, "sample-floor.dwg changed during read-only replay")
    require(cfg_before == cfg_after, "global config changed during read-only replay")
    require(
        pycache_after == pycache_before and not find_new_module_pycaches(),
        f"__pycache__ created during replay: before={pycache_before}, after={pycache_after}",
    )

    return {
        "passed": True,
        "duration_s": round(time.perf_counter() - t_start, 3),
        "prior_memory_used": False,
        "desktop_used": False,
        "write_requests": 0,
        "global_config_unchanged": True,
        "h10_source_unchanged": True,
        "pycache_clean": True,
        "docs": docs,
        "cli_companions": cli_companions,
        "autocad_hvac": main_summary,
        "t30_locator_readonly": locator_summary,
        "t30_design_readonly": design_summary,
        "t30_native_readonly": native_summary,
    }


if __name__ == "__main__":
    print(json.dumps(run_replay(), ensure_ascii=False, indent=2, allow_nan=False))
