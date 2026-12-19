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
from t30_placements import bridge as b
from check_real import FIX, DIGEST, DIM, FLOW, FOUR, WIN

BRANCH = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"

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
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and len(extra) == 7 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["placements"]["version"] == "1.9.0"
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["missing"],
            "发布自检",
        )
        cat = call("t30_engine_catalog")
        require(cat["trial"]["plan_sha256"] == BRANCH, "既有计划变化")

        fix = dict(source=(FIX / "fixture.dwg").as_posix(), expected_sha256=DIGEST)
        overview = call("t30_block_scope", **fix, filter="all")
        require(overview["summary"]["top"] == 6, "普通控制图读数")
        sel = call("t30_block_find", **fix, conditions={"kind": "line"}, limit=2)
        require(sel["matched"] == 12 and sel["next_offset"] == 2, "共享定义实例数量")
        target = sel["items"][1]
        obj = call("t30_block_read", **fix, handle=target["handle"])
        require(obj["status"] == "needs_choice", "多实例未拦截")
        pick = dict(handle=target["handle"], identity_sha256=target["identity_sha256"])
        one = call("t30_block_read", **fix, **pick)
        require(one["object"] == target and len(one["insert_evidence"]) == 2, "嵌套反查失败")
        paper = call("t30_block_find", **fix, scope="paper", conditions={"kind": "line"})
        require(
            paper["matched"] == 1 and paper["items"][0]["coordinates"] == "paper_local", "布局与模型混用"
        )
        call("t30_block_read", True, **fix, scope="paper", **pick)
        call(
            "t30_block_find", True, **fix, scope="definition", conditions={"point": [0, 0], "radius": 1}
        )
        call("t30_block_find", True, **fix, conditions={"execute": True})
        call("t30_block_scope", True, **fix, purge=True)
        call("t30_block_scope", True, **(fix | dict(expected_sha256="1" * 64)))
        call("t30_block_find", True, **fix, offset=-10)
        call("t30_block_align", True, **fix, definition=target["owner"])
        call("t30_issue_locate", True, **fix, request="请立即修改原文件")
        call("t30_issue_plan", True, ticket={}, choices=[], policy="anything")
        call(
            "t30_issue_compare",
            True,
            ticket={},
            choices=[],
            policy="preserve_duct",
            candidate=fix["source"],
            candidate_sha256=DIGEST,
            review_sha256=DIGEST,
        )
        hist = dict(source="gz-5f-h10", expected_sha256=cat["aliases"]["gz-5f-h10"])
        fcu = call("t30_block_find", **hist, conditions={"kind": "fcu"})
        require(fcu["matched"] == 7, "H10 盘管数")
        full = None
        tests = {"t30_block_scope", "t30_block_find", "t30_block_read"}
        if extra_copy:
            source, key = extra_copy
            args = dict(source=source, expected_sha256=key)
            scope = call("t30_block_scope", **args, filter="unplaced_tch", limit=40)
            require(
                scope["matched"] == 20 and scope["summary"]["tch_without_direct_or_inverse_use"] == 2946,
                "完整图复核",
            )
            model = call("t30_block_find", **args, conditions={"kind": "fcu"})
            unplaced = call("t30_block_find", **args, scope="unplaced", conditions={"kind": "fcu"})
            require((model["matched"], unplaced["matched"]) == (132, 86), "定义重复计数")
            title = call("t30_block_find", **args, scope="unplaced", conditions={"kind": "drawing_name"})
            require(title["matched"] == 1, "图名定位异常")
            owner = title["items"][0]["owner"]
            align = call("t30_block_align", **args, definition=owner)
            require(
                align["unique_matches"] == 496 and align["port_totals"]["only_model"] == 420,
                "几何误作引用",
            )
            big = max(scope["items"], key=lambda v: v["tch_records"])
            no = call("t30_block_align", **args, definition=big["definition"])
            require(no["status"] == "insufficient_or_ambiguous", "歧义误配")
            air = call("t30_issue_locate", **args, request=FLOW, area=FOUR)
            dim = call("t30_issue_locate", **args, request=DIM, area=WIN)
            require(
                air["selection"] == "needs_choice" and air["matched"] == 5 and dim["matched"] == 1,
                "筛查范围错误",
            )
            inp = dict(
                ticket=air["ticket"],
                choices=[r["choice_sha256"] for r in air["items"]],
                policy="preserve_outlets",
            )
            pr = call("t30_issue_plan", **inp)
            other = call("t30_issue_plan", **(inp | dict(policy="preserve_duct")))
            lab = call(
                "t30_issue_plan",
                ticket=dim["ticket"],
                choices=[dim["items"][0]["choice_sha256"]],
                policy="preserve_section",
            )
            require(
                [len(v["projection"]) for v in [pr, other, lab]] == [5, 10, 1]
                and all(t["simulated_roundtrip"] and not t["can_write"] for t in [pr, other, lab]),
                "两类预演错误",
            )
            check = inp | dict(review_sha256=pr["review_sha256"], candidate=source, candidate_sha256=key)
            reject = call("t30_issue_compare", **check)
            require("same_file" in reject["issues"] and len(reject["missing"]) == 5, "原图当作改稿")
            call("t30_issue_plan", True, **(inp | dict(policy="preserve_section")))
            call("t30_issue_plan", True, **(inp | dict(choices=[dim["items"][0]["choice_sha256"]])))
            call("t30_issue_plan", True, **(inp | dict(ticket=air["ticket"] | dict(matched=1))))
            call("t30_issue_locate", True, **args, request=FLOW, area=WIN | dict(title="不存在"))
            call("t30_issue_compare", True, **(check | dict(review_sha256=lab["review_sha256"])))
            full = dict(
                source_sha256=key,
                translation=align["mapping_sha256"],
                plans={
                    k: v["review_sha256"] for k, v in [("outlets", pr), ("duct", other), ("label", lab)]
                },
                not_applied=True,
            )
            tests = extra
        require(
            {item["tool"] for item in log if not item["expected_rejection"]} >= tests, "未运行覆盖项"
        )
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == BRANCH and sha(config) == prior, "H14 或配置改变")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(tests),
            project=full,
            fixture=one["object"]["identity_sha256"],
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
