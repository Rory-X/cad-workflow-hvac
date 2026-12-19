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
from t30_metric import bridge as b
from check_real import FIX, KEY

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
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and len(extra) == 3 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["metric"]["version"] == "1.10.0"
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["missing"],
            "发布自检",
        )
        cat = call("t30_engine_catalog")
        require(cat["trial"]["plan_sha256"] == BRANCH, "既有计划变化")

        fix = dict(source=(FIX / "fixture.dwg").as_posix(), expected_sha256=KEY)
        args = dict(
            **fix, handle="3A", point=[6549.9274041034, 7305.2111943758], radius=0.01, parents=["51"]
        )
        result = call("t30_block_pick", **args)
        require(
            result["status"] == "single_in_expanded_set"
            and result["items"][0]["path"] == [dict(insert="51", row=1, column=1)],
            "阵列行列错误",
        )
        one = result["items"][0]
        other = call("t30_block_pick", **(args | dict(radius=20000)))
        require(other["matched"] == 6 and not other["chosen_identity"], "重叠代选")
        sheet = call(
            "t30_block_pick",
            **fix,
            scope="paper",
            root="1B",
            handle="3A",
            point=[45.331271636, 136.7283441246],
            radius=0.001,
        )
        require(sheet["status"] == "single_in_expanded_set", "布局未命中")
        for change in [
            dict(execute=True),
            dict(radius=-1),
            dict(scope="paper"),
            dict(point=[1]),
            dict(point=[True, False]),
            dict(parents=["51", "51"]),
            dict(expected_sha256="a" * 64),
        ]:
            call("t30_block_pick", True, **(args | change))
        audit = call("t30_metric_audit", **fix)
        require(audit["whole_count"] == 0 and not audit["physical_scale_verified"], "无数据冒充实测")
        view = call("t30_plan_window", **fix, area=dict(bounds=[-60000, -60000, 60000, 60000]))
        require(not view["matched"], "嵌套误作顶层")
        call("t30_plan_window", True, **fix, area={})
        call("t30_plan_window", True, **fix, area=dict(bounds=[0, 0, 1, 1], save=True))
        call("t30_plan_window", True, **fix, area=dict(bounds=[0, 0, 1, 1]), limit=41)
        call("t30_metric_audit", True, **fix, filter="convert")
        call("t30_metric_audit", True, **fix, assume_mm=True)
        hist = dict(source="gz-5f-h10", expected_sha256=cat["aliases"]["gz-5f-h10"])
        h10 = call("t30_metric_audit", **hist, filter="all", limit=2)
        require(
            h10["whole_count"] == h10["matched"] == 4492 and h10["next_offset"] == 2,
            "历史图尺寸统计意外",
        )
        full = None
        tests = extra
        if extra_copy:
            source, key = extra_copy
            x = dict(source=source, expected_sha256=key)
            d = call("t30_metric_audit", **x, filter="explicit", limit=40)
            rest = call("t30_metric_audit", **x, filter="explicit", offset=d["next_offset"], limit=40)
            require(
                d["whole_count"] == 1441
                and d["matched"] == 62
                and len(set(v["handle"] for v in d["items"] + rest["items"])) == 62
                and not rest["next_offset"]
                and d["ledger_sha256"] == rest["ledger_sha256"],
                "分页错版",
            )
            scope = dict(title="负一层制冷机房剖面图", relative_box=[-26000, 0, 26000, 33000])
            example = call("t30_metric_audit", **x, area=scope, focus="5D3AB")
            require(
                example["matched"] == 1
                and example["items"][0]["ratio"] == 2.0
                and example["summary"]["count"] == 9,
                "机房视图",
            )
            a = dict(title="四层空调风系统平面图", relative_box=[-45000, 0, 45000, 40000])
            context = call("t30_plan_window", **x, area=a, limit=1)
            require(context["by_kind"]["fcu"] == 18 and context["by_kind"]["duct"] == 86, "风管视图")
            hit = call(
                "t30_block_pick",
                **x,
                handle="24CFC",
                point=[554955.017731, 360022.295038],
                radius=0.1,
                parents=[],
            )
            require(hit["matched"] == 1, "几何错位")
            call("t30_metric_audit", True, **x, area=scope | dict(title="不存在"))
            call("t30_plan_window", True, **x, area=a | dict(title_handle="5D3AB"))
            full = dict(
                sha256=key,
                ledger_sha256=d["ledger_sha256"],
                view_sha256=context["selection_sha256"],
                pick_identity=hit["chosen_identity"],
                explicit=d["matched"],
                scale_not_assumed=not example["physical_scale_verified"],
            )
        require(
            {item["tool"] for item in log if not item["expected_rejection"]} >= tests, "未运行覆盖项"
        )
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == BRANCH and sha(config) == prior, "H14 或配置改变")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(tests),
            project=full,
            fixture=one["identity_sha256"],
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
