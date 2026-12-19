import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Only project read tools and existing read-only health checks."""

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
from t30_project import bridge as b
from check_real import JOIN, PIN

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
            in {
                "t30_project_review",
                "t30_project_compare",
                "t30_project_status",
                "t30_intent_resolve",
                "t30_intent_plan",
                "t30_intent_audit",
            }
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
        reads = {x.__name__ for x in b.READ}
        extra = reads | set(b.WRITE)
        writes = {
            "t30_shift_stage",
            "t30_shift_apply",
            "make_air_sheet",
            "run_SampleProject",
            "prepare_t30_overlay",
            "t30_stage_edit",
            "t30_apply_copy",
            "t30_stage_branch",
            "t30_apply_branch",
            *b.WRITE,
        }
        require(
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and set(['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule']) <= types.keys() and len(extra) == 6 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["project_copy"]["version"] == "1.7.0"
            and not health["stage"]["project_copy"]["live_verified"]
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

        require(
            all(types[k]["annotations"]["readOnlyHint"] for k in reads)
            and not any(types[k]["annotations"]["readOnlyHint"] for k in b.WRITE),
            "写行为未独立标注",
        )
        for name, value in [
            ("t30_project_stage", "H16_PREPARE_TRUSTED_PROJECT_COPY"),
            ("t30_project_apply", "H16_AUTHORIZED_EMPTY_T30_PROPERTY_COPY"),
        ]:
            schema = types[name]["inputSchema"]
            require(
                schema["properties"]["confirmation"]["const"] == value
                and "confirmation" in schema["required"]
                and not set(schema["properties"])
                & {"script", "command", "expression", "output", "file", "source", "path"},
                "执行入口必须封闭",
            )
        require(
            set(types["t30_project_apply"]["inputSchema"]["required"])
            == {
                "job_id",
                "review_sha256",
                "expected_pid",
                "fresh_challenge",
                "challenge_sha256",
                "confirmation",
            },
            "缺少独占门禁",
        )
        h1 = cat["history"]["h13-01"]
        h2 = cat["history"]["h13-02"]
        one = call("t30_intent_resolve", source="s1-a", request="查看直风管")
        h = one["ticket"]["targets"][0]
        direct = dict(
            source="s1-a",
            source_sha256=one["source_sha256"],
            candidate="h13-01",
            candidate_sha256=h1["sha256"],
        )
        count = call("t30_project_compare", **direct, allowed_handles=[h])
        require(
            count["raw_change_set_matches"]
            and count["changed"] == [h]
            and count["unchanged_entity_records"] == 33,
            "孤立尺寸变化漏检",
        )
        air = call("t30_intent_resolve", source="air-a", request="把办公室A风口风量改为800m3/h")
        plan = call("t30_intent_plan", ticket=air["ticket"])
        review = call("t30_project_review", ticket=air["ticket"], plan_sha256=plan["plan_sha256"])
        require(
            not review["can_prepare"]
            and not review["can_write"]
            and review["blocking"]
            and len(review["changes"]) == 4,
            "登记试件不得进入本入口",
        )
        kwargs = dict(
            source="air-a",
            source_sha256=air["source_sha256"],
            candidate="h13-04",
            candidate_sha256=cat["history"]["h13-04"]["sha256"],
        )
        proof = call("t30_project_compare", **kwargs, allowed_handles=plan["expected_top_existing"])
        require(
            proof["raw_change_set_matches"]
            and proof["changed_count"] == 4
            and proof["unchanged_entity_records"] == 290,
            "原始对象范围不符",
        )
        ng = call("t30_project_compare", **kwargs, allowed_handles=plan["targets"])
        require(ng["unexpected_count"] == 3 and not ng["raw_change_set_matches"], "漏报上游越界")
        local = call(
            "t30_intent_resolve",
            source=str(E / JOIN),
            expected_sha256=PIN[JOIN],
            request="把盘管FP-204的代号改为FP-204-P",
        )
        ind = call("t30_intent_plan", ticket=local["ticket"])
        ext = call("t30_project_review", ticket=local["ticket"], plan_sha256=ind["plan_sha256"])
        require(
            not ext["can_prepare"]
            and ext["independent_recalculation"]["guard"]["entities"] == 314
            and ext["changes"][0]["field"] == "fields.S5",
            "未登记实图取证失败",
        )
        hist = call(
            "t30_intent_audit",
            ticket=air["ticket"],
            plan_sha256=plan["plan_sha256"],
            candidate=kwargs["candidate"],
            candidate_sha256=kwargs["candidate_sha256"],
        )
        require(
            hist["exact_reopen_confirmed"] and hist["reopen_comparison"]["covered"] == 4,
            "原有历史复核受影响",
        )
        call("t30_project_status", True, job_id="invalid-path")
        call("t30_project_review", True, ticket=air["ticket"], plan_sha256="a" * 64)
        call(
            "t30_project_review",
            True,
            ticket=air["ticket"],
            plan_sha256=plan["plan_sha256"],
            execute=True,
        )
        call(
            "t30_project_review",
            True,
            ticket=air["ticket"] | {"targets": ["FEED"]},
            plan_sha256=plan["plan_sha256"],
        )
        call("t30_project_compare", True, **direct, allowed_handles=[h, h])
        call("t30_project_compare", True, **direct, allowed_handles=["00000000000000FF"])
        call(
            "t30_project_compare",
            True,
            **(direct | {"candidate_sha256": h2["sha256"]}),
            allowed_handles=[h],
        )
        call("t30_project_compare", True, **direct, allowed_handles=[h], output="not_allowed")
        require(
            {r["tool"] for r in log if not r["expected_rejection"]}
            >= {"t30_project_review", "t30_project_compare"},
            "未复核新只读入口",
        )
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == cat["trial"]["plan_sha256"], "H14 状态复查")
        require(sha(config) == prior, "配置发生变化")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=["t30_project_review", "t30_project_compare"],
            refusal_only=["t30_project_status"],
            schema_only=["t30_project_session", *b.WRITE],
            plan_sha256=plan["plan_sha256"],
            audit_sha256=hist["audit_sha256"],
            unregistered_review_sha256=ext["review_sha256"],
            registered_review_sha256=review["review_sha256"],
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
