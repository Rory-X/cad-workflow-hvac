import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Only routing tools and existing read-only health checks."""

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
from t30_routing import bridge as b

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
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and set(['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule']) <= types.keys() and set(['t30_project_compare', 't30_project_review', 't30_project_session', 't30_project_status', 't30_project_stage', 't30_project_apply']) <= types.keys() and set(['t30_intent_audit', 't30_intent_handback', 't30_intent_plan', 't30_intent_resolve', 't30_intent_transfer']) <= types.keys() and len(extra) == 4 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["system_review"]["version"] == "1.4.0"
            and health["stage"]["routing"]["version"] == "1.5.0"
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

        src = dict(source="gz-5f-h10", expected_sha256=cat["aliases"]["gz-5f-h10"])
        anchor = call("t30_route_anchors", **src, zone="W2")
        require(anchor["unit"] == "3BE2B" and anchor["water"]["2"]["anchor"] == "3BF1F", "锚点不符")
        base = dict(**src, zone="W2", dx_mm=300, dy_mm=500)
        plan = call("t30_route_plan", **base)
        require(
            plan["strategy"]["air"] == "post_reducer"
            and plan["ledger"]["existing_changed"] == 27
            and plan["metrics"]["water"]["W2"]["delta_m"] == -0.4
            and not plan["can_write"]
            and plan["anchors_sha256"] == anchor["anchors_sha256"],
            "三端重布不符",
        )
        turn = call("t30_route_plan", **src, zone="E1", dx_mm=2300, dy_mm=0)
        require(
            len(turn["ledger"]["proposed_new"]) == 8 and turn["strategy"]["air"] == "dogleg", "双弯失败"
        )
        cross = call("t30_route_plan", **src, zone="W2", dx_mm=-400, dy_mm=0)
        require(
            cross["rechecked"]["pipes"] == 56 and cross["strategy"]["water_detours"] == ["2"], "水路失败"
        )
        stop = call("t30_route_plan", **src, zone="C1", dx_mm=150, dy_mm=0)
        require(
            stop["status"] == "blocked" and stop["plan_sha256"] is None and "ledger" not in stop,
            "保护末端失败",
        )
        cand = dict(candidate=src["source"], candidate_sha256=src["expected_sha256"])
        diff = call("t30_route_compare", **base, plan_sha256=plan["plan_sha256"], **cand)
        require(
            not diff["projected_fields_match"]
            and not diff["protected_differences"]
            and len(diff["unchanged_targets"]) == 27,
            "未改图不得核成",
        )
        a = call("t30_route_direction", expected_sha256=src["expected_sha256"])
        require(
            len(a["details"]) == 8
            and len(a["changed_and_review"]) == 4
            and len(a["review"]) == 6
            and not a["verified_arrow_count"],
            "方向历史复核",
        )
        x, y = a["details"]["3BFE4"]["disk_order"]
        obs = {
            "3BFE4": dict(
                evidence_id="TEST",
                native_start=x,
                native_end=y,
                flowdir="起点->终点",
                arrow_from=x,
                arrow_to=y,
            )
        }
        check = call("t30_route_direction", expected_sha256=src["expected_sha256"], observations=obs)
        require(
            not check["details"]["3BFE4"]["reported_check"]["arrow_matches_service"]
            and check["review"] == a["review"],
            "观测不得替代实测",
        )
        call("t30_route_anchors", True, **src, zone="W99")
        call("t30_route_plan", True, **base, execute=True)
        call("t30_route_plan", True, **base, limits={"unexpected": 1})
        call("t30_route_plan", True, **src, zone="W2", dx_mm=True, dy_mm=200)
        call("t30_route_compare", True, **base, plan_sha256="a" * 64, **cand)
        call(
            "t30_route_compare",
            True,
            **base,
            plan_sha256=plan["plan_sha256"],
            **cand,
            created={"@DO": "3BE2B"},
        )
        call("t30_route_direction", True, expected_sha256="0" * 64)
        call(
            "t30_route_direction",
            True,
            expected_sha256=src["expected_sha256"],
            observations={"3BFE4": {"flowdir": "guess"}},
        )
        require({r["tool"] for r in log if not r["expected_rejection"]} >= extra, "没有逐个实调新入口")
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == cat["trial"]["plan_sha256"], "H14 状态复查")
        require(sha(config) == prior, "配置发生变化")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(extra),
            plan_sha256=plan["plan_sha256"],
            trace_sha256=a["trace_sha256"],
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
