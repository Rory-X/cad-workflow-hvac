import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Read-only review, comparison and stopped-state probes only."""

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
from t30_stretch import bridge as b, jobs, evidence

BRANCH = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"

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
            in {x.__name__ for x in b.READ if x.__name__ != "t30_shift_session"}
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
        extra = reads | set(b.WRITE)
        writes = {
            *b.WRITE,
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
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and len(extra) == 6 and extra <= types.keys(), "工具集不符"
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
            and health["stage"]["shift_trial"]["version"] == "1.11.0"
            and not health["stage"]["shift_trial"]["live_verified"]
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["missing"],
            "发布自检",
        )
        cat = call("t30_engine_catalog")
        require(cat["trial"]["plan_sha256"] == BRANCH, "既有计划变化")

        for k, confirm in [("t30_shift_stage", jobs.PREPARE), ("t30_shift_apply", jobs.EXEC)]:
            require(
                types[k]["inputSchema"]["properties"]["confirmation"]["const"] == confirm, "批准常量不符"
            )
        require(
            set(types["t30_shift_apply"]["inputSchema"]["required"])
            == {
                "job_id",
                "review_sha256",
                "expected_pid",
                "fresh_challenge",
                "challenge_sha256",
                "confirmation",
            },
            "缺授权参数",
        )
        before = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        s0 = call("t30_shift_status", job_id=evidence.JOB)
        call("t30_trial_review", True, case="h10")
        call("t30_trial_review", True, case="h15", shift_mm=-100)
        call("t30_trial_review", True, case="h14", execute=True)
        call("t30_shift_status", True, job_id=cat["trial"]["job_id"])
        call("t30_shift_status", True, job_id="stretch-" + "0" * 32)
        a = call("t30_trial_review", case="h14")
        b15 = call("t30_trial_review", case="h15")
        require(
            a["plan_sha256"] == BRANCH
            and a["targets"]
            and len(a["targets"]) == 15
            and a["protected_entity_records"] == 279
            and not a["executed"]
            and a["duct_width_evidence"]["1E5"]["peers"] == ["1E9"],
            "H14 签名或断面",
        )
        require(
            b15["review_sha256"] == jobs.REVIEW
            and b15["targets"] == evidence.MOVING
            and not b15["executed"]
            and b15["plan_sha256"] == evidence.PLAN
            and len(b15["expected_selection"]["water"]) == 7
            and b15["protected_entity_records"] == 297,
            "三端审查",
        )

        def comp(a, src, sha_key, reject=False, **kw):
            return call(
                "t30_trial_compare",
                reject,
                case=a["case"],
                review_sha256=a["review_sha256"],
                candidate=src,
                candidate_sha256=sha_key,
                **kw,
            )

        x = comp(a, "air-b", cat["aliases"]["air-b"])
        y = comp(b15, "h13-03", evidence.SEED)
        z = comp(b15, "hydro", cat["aliases"]["hydro"])
        require(
            not any(j["disk_matches"] for j in (x, y, z))
            and not x["difference_count"]
            and x["records"]["unexpected_count"] == 25
            and y["records"]["missing_count"] == 17
            and z["records"]["missing_count"] == 16
            and z["difference_count"] > 0,
            "历史参照或原图误当新改稿",
        )
        comp(a, "h13-04", evidence.SEED, True)
        comp(b15, "h13-03", evidence.SEED, True, write=True)
        comp(a | dict(review_sha256=jobs.REVIEW), "air-b", cat["aliases"]["air-b"], True)
        after = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        s1 = call("t30_shift_status", job_id=evidence.JOB)
        require(before == after and s0 == s1 and sha(config) == prior, "状态或配置变化")
        tests = reads - {"t30_shift_session"}
        require({k["tool"] for k in log if not k["expected_rejection"]} >= tests, "只读覆盖不足")
        return dict(
            server=info["serverInfo"]["name"],
            tools=len(types),
            read_only=len(types) - len(writes),
            write_capable=sorted(writes),
            tested_new=sorted(tests),
            schema_only=sorted(extra - tests),
            schemas={k: types[k]["inputSchema"] for k in sorted(extra)},
            calls=log,
            expected_rejections=sum(k["expected_rejection"] for k in log),
            case_sha256={"h14": a["review_sha256"], "h15": b15["review_sha256"]},
            state_h14=after["state"],
            state_h15=s1["state"],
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
    require(sys.argv[1:] in ([], ["--candidate"]), "只支持正式版或 --candidate")
    print(json.dumps(check(bool(sys.argv[1:])), indent=2, ensure_ascii=False))
