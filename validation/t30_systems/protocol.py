import os
# ruff: noqa: E402
"""Fresh JSON-RPC/stdio test. Only system review tools and existing read-only health checks."""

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
from t30_systems import bridge as b
from data import plant_day, hydro_ledger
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
            len(types) == len(tools) == 131 and set(['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare']) <= types.keys() and set(['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare']) <= types.keys() and set(['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer']) <= types.keys() and set(['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare']) <= types.keys() and set(['t30_spot_plan', 't30_spot_replay', 't30_spot_live']) <= types.keys() and set(['t30_layer_refs', 't30_recovery_compare']) <= types.keys() and set(['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply']) <= types.keys() and set(['t30_block_pick', 't30_metric_audit', 't30_plan_window']) <= types.keys() and set(['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan']) <= types.keys() and set(['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule']) <= types.keys() and set(['t30_project_compare', 't30_project_review', 't30_project_session', 't30_project_status', 't30_project_stage', 't30_project_apply']) <= types.keys() and set(['t30_intent_audit', 't30_intent_handback', 't30_intent_plan', 't30_intent_resolve', 't30_intent_transfer']) <= types.keys() and set(['t30_route_anchors', 't30_route_compare', 't30_route_direction', 't30_route_plan']) <= types.keys() and len(extra) == 10 and extra <= types.keys(), "工具集不符"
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
        bind = call("t30_system_bind", **src)
        require(
            bind["duct_count"] == 52
            and bind["pipe_count"] == 54
            and len(bind["crosscheck"]["flowdir_ambiguities"]) == 6,
            "分段或流向核查发生变化",
        )
        overview = call("t30_system_review", **src)
        require(
            overview["summary"]["supply_m3h"] == 15200
            and overview["completeness"]["unconfirmed_bore_count"] == 54
            and overview["water"]["tee_count"] == 12,
            "守恒或缺项不符",
        )
        z = call("t30_system_zone", **src, zone="C2")
        require(
            len(z["rooms"]) == 1
            and len(z["air_routes"]) == 2
            and z["study_sha256"] == overview["study_sha256"],
            "一房多口或版本失配",
        )
        h = call("t30_system_segment", **src, handle="3BF29")
        require(
            len(h["served"]) == 7
            and len(h["segment"]["hourly_m3h"]) == 24
            and h["segment"]["straight_pa"] is None,
            "水管路径错误",
        )
        air = call("t30_system_segment", **src, handle="3BE27")
        require(
            air["segment"]["min_width_by_velocity_mm"] == 1366 and air["segment"]["flow_m3h"] == 2950,
            "喉口参数算错",
        )
        c = call(
            "t30_system_change", **src, delta={"basis_id": "SIM", "terminal_flows": {"3BE81": 1100}}
        )
        require(
            len(c["devices"]["W2"]["changed_ducts"]) == 5
            and len(c["air_routes"]["W2"]) == 3
            and not c["water_segments"],
            "风侧变化不符",
        )
        geom = call("t30_system_space", **src, limit=2)
        require(
            geom["pairs"] == 2808
            and geom["items"][0]["axis_vs_duct_mm"] == 195
            and geom["unknown_envelope_pairs"] == 2808,
            "净距不符",
        )
        move = call(
            "t30_system_move", expected_sha256=src["expected_sha256"], zone="W2", dx_mm=0, dy_mm=-50
        )
        require(
            move["comparison"]["other_route_lengths_unchanged"] and not move["can_write"], "设备投影错误"
        )
        room = call("t30_system_balance", **src)
        require(
            room["status"] == "missing_paths" and room["comparison"]["unassigned_if_only_wc_m3h"] == 890,
            "回流边界不符",
        )
        hist = call("t30_system_plant", **src)
        require(
            hist["central_end_kw"]["maximum"] == 87.402 and hist["chiller_kw"] is None,
            "旧稿不应冒充主机负荷",
        )
        synth = call("t30_system_plant", inputs=plant_day())
        require(
            synth["chiller_kw"]["maximum"] == 20
            and synth["heat_rejection_kw"]["maximum"] == 26
            and synth["separate_split_kw"]["maximum"] == 55,
            "合成边界反例错误",
        )
        equip = call(
            "t30_system_equipment",
            **src,
            zone="C2",
            limits=dict(
                condition="SIM",
                total_kw=7.296,
                sensible_kw=6,
                max_noise_db=40,
                space_mm=[2500, 1100, 870],
                load_source="SIM",
                cooling_boundary="room_no_credit",
            ),
            candidates=[dict(model="FAKE", source_id="SIM", condition="SIM", speed="M")],
        )
        require(not equip["eligible"] and equip["blocking"], "缺资料应阻塞")
        ledger = hydro_ledger()
        second = call(
            "t30_system_review", source="hydro", expected_sha256=ledger["source_sha256"], master=ledger
        )
        require(
            second["summary"]["supply_m3h"] == 1800
            and second["summary"]["peak_room_kw"] is None
            and second["climate"] is None,
            "跨项目带入历史数据",
        )
        call("t30_system_bind", True, source="gz-5f-h10", expected_sha256="0" * 64)
        call("t30_system_zone", True, **src, zone="NOT_EXISTING")
        call(
            "t30_system_change",
            True,
            **src,
            delta={"basis_id": "TEST", "terminal_flows": {"3BE2B": 1500}},
        )
        call("t30_system_review", True, **src, options={"script": "not permitted"})
        call(
            "t30_system_move",
            True,
            expected_sha256=src["expected_sha256"],
            zone="W2",
            dx_mm=True,
            dy_mm=20,
        )
        call("t30_system_space", True, **src, limit=1, unknown=1)
        call("t30_system_plant", True, inputs=plant_day() | {"day_id": "OTHER_DAY"})
        require({r["tool"] for r in log if not r["expected_rejection"]} >= extra, "没有逐个实调新入口")
        status = call("t30_engine_status", job_id=cat["trial"]["job_id"])
        require(status["plan_sha256"] == cat["trial"]["plan_sha256"], "H14 状态复查")
        require(sha(config) == prior, "配置发生变化")
        return dict(
            server=info["serverInfo"]["name"],
            tested_new=sorted(extra),
            study_sha256=overview["study_sha256"],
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
