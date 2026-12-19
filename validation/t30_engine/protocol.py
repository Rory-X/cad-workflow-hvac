import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Default is entirely offline; --stage stages one immutable input only."""

import argparse
import json
import sys
import threading
import queue
import subprocess
import tomllib
from pathlib import Path

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(E / "tools"), str(HERE)]
from t30_engine import bridge as b, jobs
from hvac_stage.store import sha
from eng import require
from test_engine import example


def check(candidate, stage):
    require(not (candidate and stage), "禁止演练环境落盘")
    config = Path.home() / ".codex/config.toml"
    prior = sha(config)
    c = tomllib.loads(config.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
    cmd = [str(E / "venv/Scripts/python.exe"), "-I", "-B", "-X", "utf8", str(E / "tools/server.py")]
    require([c["command"], *c["args"]] == cmd, "注册有变化")
    if candidate:
        cmd[-1] = str(HERE.parent / "admin/preview_server.py")
    proc = subprocess.Popen(
        cmd,
        creationflags=subprocess.CREATE_NO_WINDOW,
        cwd=E,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    q = queue.Queue()
    errors = []
    log = []
    seq = 0

    def receive():
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    def drain():
        for line in proc.stderr:
            if len(errors) < 8:
                errors.append(line.decode("utf8", "replace")[:100])

    for task in (receive, drain):
        threading.Thread(target=task, daemon=True).start()

    def rpc(method, params, notice=False):
        nonlocal seq
        seq += 1
        req = dict(jsonrpc="2.0", method=method, params=params)
        if not notice:
            req["id"] = seq
        proc.stdin.write((json.dumps(req, ensure_ascii=True, allow_nan=False) + "\n").encode())
        proc.stdin.flush()
        if notice:
            return
        while True:
            line = q.get(timeout=145)
            require(line, "提前退出 " + str(errors))
            v = json.loads(line)
            if "id" not in v:
                continue
            require(v["id"] == seq and "result" in v, "协议响应错误 " + str(v)[:160])
            return v["result"]

    def call(name, reject=False, **args):
        require(
            name
            not in (
                "t30_apply_branch",
                "t30_apply_copy",
                "t30_trace_live",
                "t30_session_status",
                "make_air_sheet",
                "run_SampleProject",
                "prepare_t30_overlay",
            ),
            "禁用桌面与出图",
        )
        res = rpc("tools/call", dict(name=name, arguments=args))
        fail = bool(res.get("isError"))
        require(fail == reject, name + " 应答异常 " + str(res.get("content"))[:300])
        log.append(dict(tool=name, expected_rejection=reject))
        if not reject:
            return res.get("structuredContent") or json.loads(res["content"][0]["text"])

    try:
        info = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="local-interoperability", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        types = {t["name"]: t for t in tools}
        extra = {x.__name__ for x in b.READ} | set(b.WRITE)
        writes = {
            "t30_shift_stage",
            "t30_shift_apply",
            "t30_project_stage",
            "t30_project_apply",
            "t30_stage_edit",
            "t30_apply_copy",
            "run_SampleProject",
            "make_air_sheet",
            "prepare_t30_overlay",
            *b.WRITE,
        }
        require(len(tools) == len(types) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and set(['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule']) <= types.keys() and set(['t30_project_compare', 't30_project_review', 't30_project_session', 't30_project_status', 't30_project_stage', 't30_project_apply']) <= types.keys() and set(['t30_intent_audit', 't30_intent_handback', 't30_intent_plan', 't30_intent_resolve', 't30_intent_transfer']) <= types.keys() and extra <= types.keys() and set(['t30_route_anchors', 't30_route_compare', 't30_route_direction', 't30_route_plan']) <= types.keys() and set(['t30_system_balance', 't30_system_bind', 't30_system_change', 't30_system_equipment', 't30_system_move', 't30_system_plant', 't30_system_review', 't30_system_segment', 't30_system_space', 't30_system_zone']) <= types.keys() and set(['t30_disk_compare', 't30_disk_find', 't30_disk_inventory', 't30_disk_labels', 't30_disk_network', 't30_disk_read', 't30_disk_repair_check', 't30_disk_water']) <= types.keys(), "工具数量或名称不符")
        require(
            {n for n, t in types.items() if not t["annotations"]["readOnlyHint"]} == writes
            and all(
                t["annotations"]["openWorldHint"] is False
                and t["annotations"]["destructiveHint"] is False
                for t in tools
            ),
            "MCP 工具标注不符",
        )
        require(
            all(types[k]["inputSchema"].get("additionalProperties") is False for k in extra),
            "参数未封闭",
        )
        require(
            types["t30_apply_branch"]["inputSchema"]["properties"]["confirmation"]["const"]
            == jobs.ALLOWED,
            "授权类型常量缺失",
        )
        result = dict(
            candidate=candidate,
            tools=len(tools),
            read_only=len(tools) - len(writes),
            write_capable=sorted(writes),
            server=info["serverInfo"]["name"],
            protocol=info["protocolVersion"],
            new_schemas={n: types[n]["inputSchema"] for n in sorted(extra)},
            calls=log,
            desktop_used=False,
        )
        health = call("cad_doctor")
        require(
            health["reader_hash_ok"]
            and not health["missing"]
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["local_edit"]["attachment_errors"],
            "历史工具自检失败",
        )
        old = call("t30_local_capabilities")
        require(old["version"] == "1.1.0", "旧局部 API 异常")
        cat = call("t30_engine_catalog")
        require(
            cat["version"] == "1.2.0"
            and cat["trial"]["job_id"] == jobs.JOB
            and cat["history"]["h13-04"]["sha256"] == jobs.SEED,
            "新版本异常",
        )
        base = dict(source="h13-04", expected_sha256=jobs.SEED)
        air = {**base, "zone": "air"}
        r = call("t30_engine_read", **base, handles=["142", "1D8"])
        require(r["items"][0]["fields"]["R27"] == 800, "错用先前 600")
        p = call("t30_network_resize", **air, options={"main_ms": 5, "branch_ms": 3})
        require(not p["can_stage"] and p["execution_retired"] and p["plan_sha256"] == jobs.PLAN, "重算不同")
        call("t30_network_resize", True, **air, options={"command": "invalid"})
        call("t30_engine_read", True, **base, handles=["142"], extra="reject")
        call("t30_engine_read", True, source="h13-04", expected_sha256="0" * 64, handles=["142"])
        r = call("t30_trace_network", **base, root="137")
        require(r["zones"]["137"]["total_m3h"] == 2000 and not r["can_write"], "推导错")
        alias = cat["aliases"]
        data = call(
            "t30_plan_reconnect",
            source="hydro",
            expected_sha256=alias["hydro"],
            fcu="137",
            dx_mm=-50,
            dy_mm=0,
        )
        require(data["geometric_check"] and len(data["water"]) == 2, "三端投影失败")
        data = call(
            "t30_contract_reducer",
            source="air-a",
            expected_sha256=alias["air-a"],
            zone="air",
            reducer="1DB",
            options={"flow_changes": {"142": 240}, "shrink": True},
        )
        require(len(data["remove"]) == 4, "删并错误")
        from copy import deepcopy

        lost = deepcopy(jobs.spec()[0]["frame"])
        del lost["1D8"]["ports"]["2"]
        r = call("t30_recover_edge", **air, observed=lost)
        require(r["restore"][0]["peer"] == "1E7", "修复建议错误")
        info = call("t30_scope_dwg", source="sample:空调水路.dwg")
        require(info["blocking"] and not info["can_write"], "缺项放行")
        r = call("t30_floor_crosscheck", expected_sha256=alias["gz-5f-h10"])
        require(len(r["zones"]) == 7 and r["summary"]["room_count"] == 16, "楼层交叉核验失败")
        r = call("t30_equipment_screen", **example())
        require(len(r["shortlist"]) == 1, "选型过滤错误")
        call("t30_engine_status", True, job_id="invalid")
        require(not stage, "已中止的任务禁止重新准备")
        if not candidate:
            result["job"] = call("t30_engine_status", job_id=jobs.JOB)
            require(result["job"]["state"]=="stopped_check_files" and result["job"]["execution_retired"] and not result["job"]["allow_retry"], "中止记录不符")
        result["not_exercised"] = sorted(extra - {x["tool"] for x in log if not x["expected_rejection"]})
        result["config_unchanged"] = sha(config) == prior
        require(result["config_unchanged"], "全局配置变化")
        return result
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=6)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", action="store_true")
    ap.add_argument("--stage", action="store_true")
    a = ap.parse_args()
    print(json.dumps(check(a.candidate, a.stage), ensure_ascii=False, indent=2, allow_nan=False))
