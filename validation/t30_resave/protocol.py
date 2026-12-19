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
from t30_resave import bridge as b

BRANCH = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"

from check_real import K, G, ORIG, SAVED, PAIR, AREA, validate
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
    messages = queue.Queue()
    errors = []
    log = []
    seq = 0

    def receive():
        for line in proc.stdout:
            messages.put(line)
        messages.put(None)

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
            line = messages.get(timeout=220)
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
                "t30_spot_plan",
                "t30_layer_refs",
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
        inv, read, issues, water, compare = [x.__name__ for x in b.READ]
        require(
            len(ids) == 5
            and len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys()
            and ids <= types.keys()
            and all(
                not types[n]["inputSchema"]["additionalProperties"]
                and types[n]["annotations"]["readOnlyHint"]
                and not types[n]["annotations"]["openWorldHint"]
                for n in ids
            ),
            "新接口未注册或边界变化",
        )
        require(
            {k for k, t in types.items() if not t["annotations"]["readOnlyHint"]} == writes,
            "文件入口变化",
        )
        require(
            types[read]["inputSchema"]["properties"]["handles"]["anyOf"][0]["maxItems"] == 32
            and "same_lineage" in types[compare]["inputSchema"]["required"],
            "参数变化",
        )
        health = call("cad_doctor")
        require(
            not health["missing"]
            and health["reader_hash_ok"]
            and health["stage"]["resave"]
            == {"version": "1.14.0", "first": inv, "read_only": 5, "can_write": False}
            and health["stage"]["spot"]["version"] == "1.13.0",
            "自检异常",
        )
        job = "branch-" + BRANCH[:32]
        before = call("t30_engine_status", job_id=job)
        require(before["state"] == "stopped_check_files" and before["execution_retired"] is True and before["retirement"]["evidence_intact"] is True and before["allow_retry"] is False and not before["verified_output"], "任务非预期")
        for mod in [
            dict(expected_sha256=G),
            dict(expected_sha256=K.upper()),
            dict(view="patch"),
            dict(offset=-1),
            dict(limit=33),
            dict(limit=True),
            dict(offset=1),
            dict(write=True),
            dict(source="unknown"),
        ]:
            call(inv, True, **(SAVED | mod))
        for mod in [
            dict(handles=["00"]),
            dict(handles=["024CFC"]),
            dict(handles=["24CFC", "24cfc"]),
            dict(handles=["24CFC"] * 33),
            dict(handles=[]),
            dict(handles=["2446A"], change="move"),
            dict(handles=["2446A"], offset=1),
        ]:
            call(read, True, **(SAVED | mod))
        for mod in [
            dict(same_lineage=False),
            dict(same_lineage=1),
            dict(candidate_sha256=G),
            dict(source_sha256=K),
            dict(candidate=PAIR["source"]),
            dict(view="apply"),
            dict(focus="0"),
        ]:
            call(compare, True, **(PAIR | mod))
        call(issues, True, **SAVED, request="移动图纸")
        call(water, True, **SAVED, handle="00000")
        scope = call(inv, **SAVED)
        q = scope["summary"]
        require(
            q["all_tch"] == 10547
            and q["decoded"] == 9084
            and q["layer_issues"] == 0
            and q["profile"] == "resaved",
            "恢复版盘点",
        )
        one = call(inv, **SAVED, view="rejected", limit=4)
        two = call(inv, **SAVED, view="rejected", limit=4, offset=one["next_offset"])
        require(
            one["ordered_set_sha256"] == two["ordered_set_sha256"]
            and len({x["handle"] for x in one["items"] + two["items"]}) == 8,
            "分页重复",
        )
        h = call(read, **SAVED, handles=["55E68", "2446A", "24CFC", "56408", "46735", "23A9A", "46F6B"])
        require(
            h["items"][0]["record"]["fields"]["S1"] == "320×120mm|||"
            and h["items"][1]["record"]["fields"]["R3"] == 250
            and h["items"][2]["record"]["other_references"] == ["24ECB", "24ECC"]
            and h["items"][4]["record"]["fields"]["DN_LABEL"] == "DN20"
            and h["items"][5]["coordinates"] == "definition_local"
            and not h["items"][6]["record"]
            and h["items"][6]["status"] == "rejected",
            "记录身份混淆",
        )
        p = call(read, **SAVED, point=[479399.628, 438964.986, 3500], radius=0.2)
        require({r["handle"] for r in p["items"]} == {"55E68", "2446A"}, "同位对象筛查")
        a = call(read, **SAVED, area=AREA, filters={"kind": "fcu"}, limit=10)
        z = call(read, **SAVED, area=AREA, filters={"kind": "fcu"}, limit=10, offset=a["next_offset"])
        require(
            a["total"] == 18
            and len(z["items"]) == 8
            and len({t["handle"] for t in a["items"] + z["items"]}) == 18,
            "图名窗",
        )
        for params in [
            dict(handles=["14BD1"]),
            dict(handles=["1C8A4"]),
            dict(point=[0, 0]),
            dict(point=[0, 1], radius=-1),
            dict(area=AREA, point=[0, 1], radius=0.2),
            dict(area={"bounds": [0, 0, 0, 0]}),
            dict(area=AREA, filters={"x": "bad"}),
            dict(handles=["2446A", "24463"], limit=1),
        ]:
            call(read, True, **SAVED, **params)
        dim = call(issues, **SAVED, request="新风尺寸标注冲突")
        fcu = call(issues, **SAVED, request="盘管风量差异", area=AREA)
        gap = call(issues, **SAVED, request="接口错位", focus="23AE4")
        require(
            dim["matched"] == gap["matched"] == 1
            and dim["items"][0]["target"] == "55E68"
            and gap["items"][0]["distance"] == 4300
            and [v["delta"] for v in fcu["items"]] == [99, 92, 92, 92, 92],
            "分组错误",
        )
        call(issues, True, **SAVED, request="接口错位", focus="23A9A")
        call(water, True, **SAVED, handle="2446A")
        call(water, True, **SAVED, handle="49803")
        wa = call(water, **SAVED, handle="56405")
        wb = call(water, **SAVED, handle="56408")
        wc = call(water, **SAVED, handle="4672F")
        require(
            len(wc["relationships"]) == 2
            and all(x["device_auxiliary"] and not x["pipe_auxiliary"] for x in wc["relationships"])
            and wa["candidates"]["1"]["state"] == "one_close"
            and wb["candidates"]["1"]["state"] == "not_close"
            and not wa["connection_proved"],
            "水侧候选",
        )
        original = call(inv, **ORIG)
        require(
            original["summary"]["profile"] == "map32" and original["summary"]["layer_issues"] == 218,
            "原版不符",
        )
        view = call(compare, **PAIR)
        review = view["review_sha256"]
        vs = view["summary"]
        require(
            vs["states"] == {"matched_projection": 8943, "unverified": 1463, "observed_difference": 141}
            and vs["water_auxiliary"]["edge_changes"] == 143
            and vs["layer_issues"]["destinations"] == {"$AUDIT_BAD_LAYER1": 218}
            and not vs["verified_equivalence"],
            "对照不符",
        )
        for name, focus, n0 in [
            ("layer_issues", "14BD2", 1),
            ("changes", "46735", 1),
            ("auxiliary", "4672F", 2),
            ("auxiliary", "56408", 2),
            ("all", "55E68", 1),
            ("unsupported", "46F6B", 1),
            ("ordinary", "49734", 1),
            ("other_records", "65724", 1),
        ]:
            hit = call(compare, **PAIR, view=name, focus=focus)
            require(hit["matched"] == n0 and hit["review_sha256"] == review, "复核摘要漂移")
        call(compare, True, **PAIR, view="changes", focus="55E68")
        call(compare, True, **PAIR, view="all", focus="55E68", offset=1)
        call(
            compare,
            True,
            source=PAIR["candidate"],
            source_sha256=K,
            candidate=PAIR["source"],
            candidate_sha256=G,
            same_lineage=True,
        )
        # The live chooser remains separate. Reading a compatibility record must not make unqualified live properties admissible.
        old = call("t30_spot_plan", **SAVED, handles=["55E68", "2446A", "4672F"])
        require(
            old["property_candidates"] == ["2446A"] and set(old["disk_only"]) == {"55E68", "4672F"},
            "原实测门槛被改变",
        )
        final = call("t30_engine_status", job_id=job)
        require(
            before == final and not errors and proc.poll() is None and prior == sha(config), "状态改变"
        )
        validate()
        for response in [scope, one, two, h, p, a, z, dim, fcu, gap, wa, wb, wc, original, view, hit]:
            require(
                not response["can_write"]
                and not response["can_repair"]
                and not response["complete_network"]
                and response["disk_only"]
                and not response["live_read"]
                and response["version"] == "1.14.0",
                "结果范围",
            )
        return dict(
            server=info["serverInfo"]["name"],
            tools=len(types),
            read_only=len(types) - len(writes),
            write_capable=sorted(writes),
            calls=log,
            expected_rejections=sum(q["expected_rejection"] for q in log),
            schemas={n: types[n]["inputSchema"] for n in sorted(ids)},
            stage_h14=final["state"],
            config_unchanged=True,
            desktop_used=False,
            candidate=candidate,
            review_sha256=review,
            counts=vs,
            old_api_unchanged=True,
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
        sys.argv[1:] in (["--copies", G, K], ["--candidate", "--copies", G, K]), "仅固定的已授权双版核验"
    )
    validate()
    print(json.dumps(check(sys.argv[1] == "--candidate"), indent=2, ensure_ascii=False, allow_nan=False))
