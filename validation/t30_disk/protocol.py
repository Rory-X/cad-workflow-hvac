import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Only new disk tools and existing read-only health checks."""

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
from t30_disk import bridge as b
from hvac_stage.store import sha
from eng import require


def check(candidate=False):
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
            in {fn.__name__ for fn in b.READ}
            | {"cad_doctor", "t30_engine_catalog", "t30_engine_status"},
            "不执行其他动作",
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
        extra = {x.__name__ for x in b.READ}
        writes = {
            "t30_shift_stage",
            "t30_shift_apply",
            "t30_project_stage",
            "t30_project_apply",
            "make_air_sheet",
            "run_SampleProject",
            "prepare_t30_overlay",
            "t30_stage_edit",
            "t30_apply_copy",
            "t30_stage_branch",
            "t30_apply_branch",
        }
        require(
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and set(['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule']) <= types.keys() and set(['t30_project_compare', 't30_project_review', 't30_project_session', 't30_project_status', 't30_project_stage', 't30_project_apply']) <= types.keys() and set(['t30_intent_audit', 't30_intent_handback', 't30_intent_plan', 't30_intent_resolve', 't30_intent_transfer']) <= types.keys() and set(['t30_route_anchors', 't30_route_compare', 't30_route_direction', 't30_route_plan']) <= types.keys() and len(extra) == 8 and set(['t30_system_balance', 't30_system_bind', 't30_system_change', 't30_system_equipment', 't30_system_move', 't30_system_plant', 't30_system_review', 't30_system_segment', 't30_system_space', 't30_system_zone']) <= types.keys() and extra <= types.keys(), "工具集不符"
        )
        require(
            {k for k, t in types.items() if not t["annotations"]["readOnlyHint"]} == writes
            and all(
                types[k]["inputSchema"]["additionalProperties"] is False
                and types[k]["annotations"]["openWorldHint"] is False
                for k in extra
            ),
            "参数和写入能力不符",
        )
        health = call("cad_doctor")
        require(
            health["reader_hash_ok"]
            and health["stage"]["disk_evidence"]["version"] == "1.3.0"
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["missing"],
            "发布自检",
        )
        cat = call("t30_engine_catalog")
        require(
            cat["trial"]["plan_sha256"]
            == "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4",
            "原预演发生变化",
        )

        def source(n):
            s = call("t30_disk_inventory", source=n)
            return dict(source=n, expected_sha256=s["sha256"]), s

        f, s = source("gz-5f-h10")
        require(s["parsed"] == 320 and s["alternate_points"] == 7, "H10 解析数量错误")
        found = call(
            "t30_disk_find", **f, kind="fcu", contains="W2", point=[6077250, -100146.12], radius=0.1
        )
        require(found["matches"] == 1 and found["items"][0]["handle"] == "3BE2B", "W2 定位错误")
        u = call("t30_disk_read", **f, handle="3BE2B", depth=1)
        require(
            len(u["entries"]) == 2 and u["non_traversed"]["fcu_to_pipe_only"] == 2, "设备单向关系出错"
        )
        w = call("t30_disk_water", **f, fcu="3BE2B")
        require(
            w["water"]["2"]["root_candidate"] == "3BF2B"
            and w["water"]["3"]["root_candidate"] == "3BF4B",
            "供回不符",
        )
        net = call("t30_disk_network", **f)
        require(
            len(net["networks"]) == 7
            and sum(len(n["terminals"]) for n in net["networks"].values()) == 17,
            "反推风路失败",
        )
        call("t30_disk_find", True, **f, point=[1, 2])
        call("t30_disk_read", True, source="gz-5f-h10", expected_sha256="0" * 64, handle="3BE2B")
        call("t30_disk_inventory", True, source="gz-5f-h10", extra="no")
        call("t30_disk_inventory", True, source="E:/outside/no.dwg")
        hist, s = source("h13-04")
        reducer = call("t30_disk_read", **hist, handle="1D7", depth=0)["entries"][0]["object"]
        require(abs(reducer["fields"]["R28"] - 692.820323) < 0.001, "R28")
        plan = call("t30_disk_network", **hist, root="137")["plan"]
        require(len(plan["edits"]) == 29 and not plan["can_stage"], "未按边界退回预演")
        rr = call("t30_disk_repair_check", **hist, handle="1D8")
        require(not rr["proposal"] and not rr["can_write"], "不能臆断断接")
        delta = call(
            "t30_disk_compare",
            source="air-a",
            source_sha256=cat["aliases"]["air-a"],
            candidate=hist["source"],
            candidate_sha256=hist["expected_sha256"],
        )
        require(delta["by_field"] == {"fields.R27": 4}, "H13-04 差异错误")
        sample, s = source("sample:实例-办公楼空调通风初步设计.dwg")
        require(s["tch"] == 3813 and s["parsed"] == 3798, "样图数量变化")
        items = call("t30_disk_find", **sample, kind="fcu", limit=2)
        require(items["matches"] == 236 and items["next_offset"] == 2, "设备识别不符")
        call("t30_disk_network", True, **sample)
        tags = call("t30_disk_labels", **sample)
        require(tags["count"] == 12 and tags["summary"]["values_agree"] == 10, "标注筛查不符")
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == cat["trial"]["plan_sha256"], "H14 状态复查")
        require(sha(config) == prior, "配置发生变化")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(extra),
            tools=len(types),
            read_only=len(types) - len(writes),
            write_capable=sorted(writes),
            schemas={n: types[n]["inputSchema"] for n in sorted(extra)},
            calls=log,
            expected_rejections=sum(v["expected_rejection"] for v in log),
            old_job_state=status["state"],
            config_unchanged=True,
            desktop_used=False,
            candidate=candidate,
            passed=True,
        )
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=6)


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1:] == ["--candidate"]), ensure_ascii=False, indent=2))
