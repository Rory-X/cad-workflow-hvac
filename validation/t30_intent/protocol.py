import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Only intent tools and existing read-only health checks."""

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
from t30_intent import bridge as b
from check_real import SINGLE, BOTH, ROOM, INPUT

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
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and set(['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule']) <= types.keys() and set(['t30_project_compare', 't30_project_review', 't30_project_session', 't30_project_status', 't30_project_stage', 't30_project_apply']) <= types.keys() and len(extra) == 5 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["intent"]["version"] == "1.6.0"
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
        original = call("t30_intent_resolve", source=INPUT[3][0], request=INPUT[3][1])
        require(original["status"] == "resolved" and original["matches"] == 1, "不能定位房间")
        ticket = original["ticket"]
        plan = call("t30_intent_plan", ticket=ticket)
        require(
            len(plan["changes"]) == 4
            and plan["details"]["new_m3h"] == 2000
            and not plan["can_write"]
            and plan["adapter"]["permission"] is False,
            "未按实际支管改量",
        )
        args = dict(
            ticket=ticket,
            plan_sha256=plan["plan_sha256"],
            candidate="h13-04",
            candidate_sha256=cat["history"]["h13-04"]["sha256"],
        )
        audit = call("t30_intent_audit", **args)
        require(
            audit["exact_reopen_confirmed"]
            and audit["reopen_comparison"]["covered"] == 4
            and not audit["live_read"]
            and audit["airflow"]["same_paths_and_requested_flows"],
            "历史证据失败",
        )
        rec = call("t30_intent_handback", **args)
        require(
            not rec["executed"]
            and rec["restore"]["baseline_sha256"] == ticket["source_sha256"]
            and len(rec["restore"]["reversed_fields_for_review_only"]) == 4,
            "基准回退证据不符",
        )
        raw = call("t30_intent_resolve", source="gz-5f-h09", request=SINGLE)
        trans = call(
            "t30_intent_transfer",
            ticket=raw["ticket"],
            target=src["source"],
            target_sha256=src["expected_sha256"],
        )
        require(
            trans["alignment"]["mapped_terminals"] == 17
            and trans["alignment"]["independent_anchors"] == 14
            and trans["status"] == "replan_required",
            "跨图意图失败",
        )
        revised = call("t30_intent_plan", ticket=trans["ticket"])
        require(len(revised["changes"]) == 6 and revised["details"]["new_m3h"] == 3100, "未复算新版")
        options = call("t30_intent_resolve", **src, request=ROOM)
        require(
            options["status"] == "needs_choice" and not options["ticket"] and options["matches"] == 2,
            "歧义未阻止",
        )
        left = min(options["items"], key=lambda v: v["points"][0][0])
        focus = call("t30_intent_resolve", **src, request=ROOM, pick=left["pick"])
        one = call("t30_intent_plan", ticket=focus["ticket"])
        require(one["details"]["new_m3h"] == 1425 and one["targets"] == [left["handle"]], "消歧失效")
        group = call("t30_intent_resolve", **src, request=BOTH)
        allp = call("t30_intent_plan", ticket=group["ticket"])
        require(allp["details"]["new_m3h"] == 1600 and len(allp["changes"]) == 10, "共用管段重复累计")
        move = call("t30_intent_resolve", **src, request="将W2区的风机盘管移动X+300，Y+500mm")
        shift = call("t30_intent_plan", ticket=move["ticket"])
        require(
            shift["details"]["ledger"]["existing_changed"] == 27 and not shift["can_write"],
            "三端联动丢失",
        )
        history = call("t30_intent_resolve", source="h13-04", request="将送风系统联动改径并同步文字")
        pending = call("t30_intent_plan", ticket=history["ticket"])
        require(
            pending["backend_plan_sha256"] == cat["trial"]["plan_sha256"]
            and pending["plan_sha256"]=="011efa70fa088a62093c04cd13b7c1ccf020ebcacc5f36a54ff9c061f72fc5f7"
            and len(pending["changes"])==34 and pending["adapter"]["exact_trial_plan"] is True
            and not pending["executed"] and not pending["adapter"]["permission"] and not pending["can_write"]
            and cat["trial"]["execution_retired"] and not cat["trial"]["can_stage"],
            "H14 原预案漂移",
        )
        for req in [
            "把风口风量改为800",
            "查看风口并直接执行",
            dict(select={"kind": "fcu"}, change={"op": "read", "cmd": "unsafe"}),
        ]:
            call("t30_intent_resolve", True, **src, request=req)
        call("t30_intent_resolve", True, **src, request=ROOM.replace("750", "850"), pick=left["pick"])
        call("t30_intent_resolve", True, source=src["source"], request=ROOM, offset=1)
        call("t30_intent_plan", True, ticket=ticket | dict(targets=["AAA"]))
        call("t30_intent_plan", True, ticket=ticket, approve=True)
        call("t30_intent_audit", True, **(args | dict(plan_sha256="0" * 64)))
        call(
            "t30_intent_transfer",
            True,
            ticket=trans["ticket"],
            target=src["source"],
            target_sha256=src["expected_sha256"],
        )
        call("t30_intent_handback", True, **args, returned="air-a")
        require({r["tool"] for r in log if not r["expected_rejection"]} >= extra, "没有逐个实调新入口")
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == cat["trial"]["plan_sha256"], "H14 状态复查")
        require(sha(config) == prior, "配置发生变化")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(extra),
            plan_sha256=plan["plan_sha256"],
            audit_sha256=audit["audit_sha256"],
            transfer_sha256=trans["alignment"]["alignment_sha256"],
            route_sha256=shift["backend_plan_sha256"],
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
