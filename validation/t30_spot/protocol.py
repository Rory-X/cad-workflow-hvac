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
from t30_spot import bridge as b

BRANCH = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"

from check_real import K, FULL, controls, AREA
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
            in {x.__name__ for x in b.OFFLINE}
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
        ids = {t.__name__ for t in b.READ}
        plan = "t30_spot_plan"
        replay = "t30_spot_replay"
        live = "t30_spot_live"
        require(
            len(tools) == len(types) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys()
            and ids == {plan, replay, live}
            and ids <= types.keys()
            and all(
                not types[n]["inputSchema"]["additionalProperties"]
                and types[n]["annotations"]["readOnlyHint"]
                and not types[n]["annotations"]["openWorldHint"]
                for n in ids
            ),
            "范围变化",
        )
        live_schema = types[live]["inputSchema"]
        require(
            live_schema["properties"]["confirmation"]["const"] == "READ_NAMED_SAVED_COPY_ONLY"
            and live_schema["properties"]["handles"]["maxItems"] == 32
            and set(live_schema["required"])
            == {"path", "expected_sha256", "handles", "batch_sha256", "expected_pid", "confirmation"},
            "实测参数松动",
        )
        require(
            {k for k, t in types.items() if not t["annotations"]["readOnlyHint"]} == writes,
            "文件权限变化",
        )
        health = call("cad_doctor")
        require(
            not health["missing"]
            and health["stage"]["spot"]["version"] == "1.13.0"
            and not health["stage"]["spot"]["live_verified"]
            and health["stage"]["recovery"]["version"] == "1.12.0"
            and health["reader_hash_ok"],
            "候选自检",
        )
        job = "branch-" + BRANCH[:32]
        st0 = call("t30_engine_status", job_id=job)
        require(st0["state"] == "stopped_check_files" and st0["execution_retired"] is True and st0["retirement"]["evidence_intact"] is True and st0["allow_retry"] is False and st0["verified_output"] is False, "H14 状态变化")
        h13 = dict(
            source="h13-03",
            expected_sha256="acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
        )
        witness = ["137", "1C4", "1C5", "202", "214"]
        old = call(plan, **h13, handles=witness)
        require(old["property_candidates"] == witness, "试件不符")
        packet = dict(**h13, handles=witness, batch_sha256=old["batch_sha256"])
        z = call(replay, **packet)
        require(
            z["count"] == 5
            and not z["live_read"]
            and z["evidence"] == "archived_reopen"
            and z["items"][1]["not_equated"]["fields.R2"]["observed"] == 1300,
            "历史证据混淆",
        )
        for arg in [
            dict(handles=["0"]),
            dict(handles=["1c5", "1C5"]),
            dict(handles=["137"] * 33),
            dict(handles=["137"], change="move"),
            dict(handles=["137"], expected_sha256="a" * 64),
            dict(filters={"layer": "0"}),
            dict(point=[1, 2]),
            dict(area={"bounds": [0, 1, 1, 0]}),
            dict(handles=["137"], offset=1),
            dict(handles=witness, limit=1),
            dict(handles=["137"], issue_target="137"),
            dict(point=[0, 1], radius=-1),
            dict(handles=["137"], limit=True),
        ]:
            call(plan, True, **(h13 | arg))
        for arg in [
            dict(batch_sha256="0" * 64),
            dict(handles=list(reversed(witness))),
            dict(handles=witness[:3]),
            dict(source="h13-01"),
            dict(source=FULL),
        ]:
            call(replay, True, **(packet | arg))
        req = dict(source=FULL, expected_sha256=K)
        area = call(plan, **req, area=AREA, filters={"kind": "fcu"}, limit=10)
        part = call(
            plan, **req, area=AREA, filters={"kind": "fcu"}, offset=area["next_offset"], limit=10
        )
        require(
            area["total"] == 18
            and len(area["items"]) == 10
            and len(part["items"]) == 8
            and not (set(area["property_candidates"]) & set(part["property_candidates"]))
            and area["ordered_set_sha256"] == part["ordered_set_sha256"],
            "分页重复",
        )
        hit = call(plan, **req, point=[479399.628, 438964.986, 3500], radius=0.2)
        require(
            hit["total"] == 2
            and hit["property_candidates"] == ["2446A"]
            and "55E68" in hit["disk_only"],
            "同位冲突被忽略",
        )
        cases = []
        for target in ("55E68", "24CFC", "24D08", "24D13", "24D1F", "24D2B"):
            p = call(plan, **req, issue_target=target)
            require(
                not p["live_read"]
                and not p["can_write"]
                and p["units"] == "Unitless"
                and len(p["property_candidates"]) == (3 if target == "55E68" else 7),
                "不合格样本",
            )
            cases.append(p["batch_sha256"])
        require(len(set(cases)) == 6, "重复批次")
        negative = call(plan, **req, handles=["24235", "251DF", "46F6B", "49803"])
        require(
            len(negative["disk_only"]) == 4 and negative["batch_sha256"] is None, "未知类被当成已支持"
        )
        after = call("t30_engine_status", job_id=job)
        require(
            after == st0
            and sha(config) == prior
            and sha(Path(FULL)) == K
            and len(controls()) == 16
            and not errors
            and proc.poll() is None,
            "现场或协议变化",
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
            live_schema_only=live,
            batches=cases,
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
