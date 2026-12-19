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
from t30_recovery import bridge as b

BRANCH = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"

from check_real import K, FULL, HY, HY2, control, controls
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
            line = q.get(timeout=220)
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

        writes = {
            "t30_apply_branch",
            "t30_apply_copy",
            "t30_project_stage",
            "t30_project_apply",
            "t30_stage_branch",
            "t30_stage_edit",
            "t30_shift_stage",
            "t30_shift_apply",
            "make_air_sheet",
            "run_SampleProject",
            "prepare_t30_overlay",
        }
        ids = {"t30_layer_refs", "t30_recovery_compare"}
        require(
            len(tools) == len(types) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys()
            and ids <= types.keys()
            and all(
                not types[n]["inputSchema"]["additionalProperties"]
                and types[n]["annotations"]["readOnlyHint"]
                and not types[n]["annotations"]["openWorldHint"]
                for n in ids
            ),
            "协议范围",
        )
        require(
            {k for k, t in types.items() if not t["annotations"]["readOnlyHint"]} == writes, "写权限变化"
        )
        health = call("cad_doctor")
        require(
            not health["missing"]
            and health["stage"]["recovery"]["version"] == "1.12.0"
            and not health["stage"]["recovery"]["can_repair"]
            and health["reader_hash_ok"],
            "配置未加载",
        )
        job = "branch-" + BRANCH[:32]
        st0 = call("t30_engine_status", job_id=job)
        require(st0["state"] == "stopped_check_files" and st0["execution_retired"] is True and st0["retirement"]["evidence_intact"] is True and st0["allow_retry"] is False and st0["verified_output"] is False, "H14 状态变化")
        common = dict(source=FULL, expected_sha256=K)
        chk = "t30_layer_refs"
        diff = "t30_recovery_compare"
        for arg in [
            dict(expected_sha256=K.upper()),
            dict(offset=-1),
            dict(limit=41),
            dict(focus="0"),
            dict(owner="xyz"),
            dict(view="repair"),
            dict(source="C:/forbidden/external.dwg"),
            dict(command="SAVE"),
            dict(expected_sha256="a" * 64),
        ]:
            call(chk, True, **(common | arg))
        p, k = control("layer")
        p2, k2 = control("back")
        both = dict(source=p, source_sha256=k, candidate=p2, candidate_sha256=k2, same_lineage=True)
        for arg in [
            dict(same_lineage=False),
            dict(candidate_sha256=k),
            dict(message="save"),
            dict(view="apply"),
            dict(candidate="hydro", candidate_sha256=HY),
        ]:
            call(diff, True, **(both | arg))
        for tag, expected in [
            ("back", "same_payload_except_pointer"),
            ("other", "additional_payload_difference"),
            ("seed", "unproved"),
        ]:
            path, digest = control(tag)
            v = call(diff, **(both | dict(candidate=path, candidate_sha256=digest, focus="33")))
            require(
                not v["host_verified"]
                and not v["can_repair"]
                and not v["can_write"]
                and v["items"][0]["layer_evidence"] == expected,
                "填充差异",
            )
        h = call(
            diff,
            source="hydro",
            source_sha256=HY,
            candidate="h13-03",
            candidate_sha256=HY2,
            same_lineage=True,
            view="native",
        )
        require(
            h["matched"] == 1
            and h["items"][0]["handle"] == "137"
            and "fields.S5" in h["items"][0]["changed_fields"],
            "历史专业差异",
        )
        owners = call(chk, **common, view="owners")
        require(
            owners["matched"] == 2
            and owners["summary"]["model_native"] == 7601
            and owners["summary"]["issues"] == 218,
            "完整图异常计数",
        )
        first = call(chk, **common, owner="C9F3", offset=180, limit=2)
        require(
            [r["handle"] for r in first["items"]] == ["14BD1", "14BD2"] and first["next_offset"] is None,
            "恢复日志与源句柄不符",
        )
        good = call(chk, **common, focus="1c8a4")
        require(good["items"][0]["issue"] is None, "合法 0 层误报")
        selfcmp = call(
            diff,
            source=FULL,
            source_sha256=K,
            candidate=FULL,
            candidate_sha256=K,
            same_lineage=True,
            view="original_issues",
            limit=1,
        )
        require(
            selfcmp["matched"] == 218
            and selfcmp["summary"]["checks"]["same_bytes"]
            and not selfcmp["summary"]["mapped_records_only_layer_redirects"],
            "同文件不能算恢复",
        )
        after = call("t30_engine_status", job_id=job)
        require(
            after == st0
            and sha(config) == prior
            and sha(Path(FULL)) == K
            and len(controls()) == 41
            and not errors
            and proc.poll() is None,
            "现场或协议改变",
        )
        return dict(
            server=info["serverInfo"]["name"],
            tools=len(types),
            read_only=len(types) - len(writes),
            write_capable=sorted(writes),
            calls=log,
            expected_rejections=sum(q["expected_rejection"] for q in log),
            schemas={n: types[n]["inputSchema"] for n in sorted(ids)},
            stage_h14=after["state"],
            config_unchanged=True,
            desktop_used=False,
            original_summary=owners["summary"],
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
    require(
        sys.argv[1:] in (["--copy", FULL, K], ["--candidate", "--copy", FULL, K]),
        "只支持正式版或 --candidate",
    )
    print(json.dumps(check(sys.argv[1] == "--candidate"), indent=2, ensure_ascii=False))
