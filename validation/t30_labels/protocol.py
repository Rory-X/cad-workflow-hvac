import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Only label and lookup tools and existing read-only health checks."""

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
from t30_labels import bridge as b
from check_real import OFFICE, FIRE, DUST, TRIAL, BOTH, BRANCH

from hvac_stage.store import sha
from eng import require


def check(candidate=False, extra_copy=None):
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
            in {x.__name__ for x in b.READ}
            | {
                "cad_doctor",
                "t30_disk_inventory",
                "t30_engine_status",
                "t30_engine_catalog",
                "t30_intent_resolve",
                "t30_intent_plan",
            },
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
        extra = reads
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
            "t30_project_apply",
            "t30_project_stage",
        }
        require(
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and len(extra) == 7 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["label_review"]["version"] == "1.8.0"
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["missing"],
            "发布自检",
        )
        cat = call("t30_engine_catalog")
        require(cat["trial"]["plan_sha256"] == BRANCH, "既有计划变化")

        def dwg(src):
            return dict(source=src, expected_sha256=call("t30_disk_inventory", source=src)["sha256"])

        office = dwg(OFFICE)
        a = call("t30_label_links", **office, limit=4)
        require(a["matched"] == 12 and a["next_offset"] == 4, "专业标注分页")
        z = call("t30_label_links", **office, focus="5EC30")
        require(z["items"][0]["dimension"] == "9F202" and z["items"][0]["preview_supported"], "风管反查")
        rect = call("t30_label_preview", **office, focus="5EC30", section_values=[630, 200], dy=50.0)
        require(rect["proposal"]["dimension"] == "9F202" and not rect["can_write"], "矩形预演")
        cmp = dict(
            source=OFFICE,
            source_sha256=office["expected_sha256"],
            focus="5EC30",
            section_values=[630, 200],
            dy=50.0,
            preview_sha256=rect["preview_sha256"],
            candidate=OFFICE,
            candidate_sha256=office["expected_sha256"],
        )
        original = call("t30_label_compare", **cmp)
        require(
            "no_new_version" in original["issues"] and not original["readable_projection_matches"],
            "同图误判",
        )
        call("t30_label_compare", True, **(cmp | dict(dy=10)))
        call("t30_label_preview", True, **office, focus="5EC30", section_values=[True, 200])
        call("t30_label_preview", True, **office, focus="9F202", section_values=[400])
        call("t30_label_links", True, **(office | dict(expected_sha256="a" * 64)))
        call("t30_label_links", True, **office, execute=True)
        call("t30_label_links", True, **office, offset=-1)
        neg = call("t30_label_preview", **dwg(FIRE), focus="BBC", section_values=[800, 200])
        require(neg["proposal"] is None, "无引用误改")
        dust = dwg(DUST)
        bad = call("t30_label_preview", **dust, focus="246D", section_values=[570])
        require("value_conflict" in bad["blocking"], "冲突未停止")
        call("t30_label_schedule", True, **dust, root="243F")
        call("t30_family32_read", True, **dust)
        call("t30_family32_labels", True, **dust)
        h14 = dict(source="h13-04", expected_sha256=cat["trial"]["source_sha256"])
        sch = call("t30_label_schedule", **h14, root="137", scale=50, options={})
        require(
            sch["registered_resize_sha256"] == BRANCH and sch["created_dimensions"] == 0, "原预案不符"
        )

        def intent(src, text):
            ticket = call("t30_intent_resolve", request=text, source=src)["ticket"]
            p = call("t30_intent_plan", ticket=ticket)
            args = dict(ticket=ticket, plan_sha256=p["plan_sha256"])
            return args, call("t30_label_impact", **args)

        args, trial = intent("h13-04", TRIAL)
        require(
            trial["ordinary_count"] == trial["included_in_original"] == 4
            and trial["backend_plan_sha256"] == BRANCH,
            "文字联动",
        )
        call("t30_label_impact", True, **(args | dict(plan_sha256="0" * 64)))
        call("t30_label_impact", True, **(args | dict(ticket=args["ticket"] | dict(targets=["ABC"]))))
        floor = dict(source="gz-5f-h10", expected_sha256=cat["aliases"]["gz-5f-h10"])
        all_zones = call("t30_label_schedule", **floor)
        require(len(all_zones["items"]) == 52 and all_zones["total_m3h"] == 15200, "分区合排")
        call("t30_label_schedule", True, **floor, options={})
        a, imp = intent("gz-5f-h10", BOTH)
        require(
            imp["ordinary_count"] == 6
            and imp["included_in_original"] == 0
            and imp["details"]["proposed_flow_m3h"] == 15450,
            "全层复核",
        )
        tests = {f.__name__ for f in b.READ}
        copy_evidence = None
        if extra_copy:
            src, key = extra_copy
            arg = dict(source=src, expected_sha256=key)
            o = call("t30_family32_read", **arg, kind="fcu", limit=3)
            require(
                o["matched"] == 132 and o["summary"]["parsed"] == 6167 and o["next_offset"] == 3,
                "独立工程枚举",
            )
            t = call("t30_family32_read", **arg, focus="24596")["fcu_check"]
            require(
                t["ducts"][0]["sum_R27"] == 1352 and t["ducts"][0]["sum_minus_duct"] == 0, "实图分风"
            )
            x = call("t30_family32_labels", **arg, focus="2446A")
            require(
                x["items"][0]["status"] == "value_conflict" and x["items"][0]["same_unique_xyz"],
                "完整图反例",
            )
            cnt = call("t30_family32_labels", **arg, limit=2)
            require(cnt["matched"] == 308, "完整图数量")
            copy_evidence = dict(
                sha256=key,
                coverage=o["summary"]["parsed"],
                dimension_check=x["items"][0],
                matrix=cnt["summary"],
            )
            call("t30_family32_read", True, **arg, focus="46F6B")
            call("t30_label_schedule", True, **arg, root="24596")
            call("t30_family32_labels", True, **arg, execute=True)
        else:
            tests -= {"t30_family32_read", "t30_family32_labels"}
        require({v["tool"] for v in log if not v["expected_rejection"]} >= tests, "有未调用的新入口")
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == BRANCH and sha(config) == prior, "H14 或配置改变")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(tests),
            copy=copy_evidence,
            floor_sha256=all_zones["review_sha256"],
            impact_sha256=imp["review_sha256"],
            preview_sha256=rect["preview_sha256"],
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
    args = sys.argv[1:]
    candidate = "--candidate" in args
    if candidate:
        args.remove("--candidate")
    require(not args or len(args) == 3 and args[0] == "--copy", "可选 --copy 授权副本路径 小写SHA256")
    print(json.dumps(check(candidate, args[1:]), ensure_ascii=False, indent=2))
