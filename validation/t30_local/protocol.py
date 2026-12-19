import os
"""New tools smoke/acceptance with a fresh hidden stdio server. Never requests native writes."""

import argparse
import datetime
import hashlib
import json
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path

import tomllib

ROOT = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
HERE = Path(__file__).resolve().parents[2]
CFG = Path.home() / ".codex/config.toml"
RO = {
    "t30_local_capabilities",
    "t30_find_objects",
    "t30_read_object",
    "t30_probe_local",
    "t30_preview_edit",
    "t30_compare_objects",
    "t30_job_status",
}
RW = {"t30_stage_edit", "t30_apply_copy"}
ASSEMBLY = ['t30_dimchain_find', 't30_dimchain_read', 't30_dimchain_terminal', 't30_dimchain_compare', 't30_multizone_floor', 't30_multizone_control', 't30_multizone_plan', 't30_multizone_pressure', 't30_multizone_equipment', 't30_flow_review', 't30_flow_compare'] + ['t30_notes_inventory', 't30_notes_find', 't30_notes_links', 't30_notes_schedule', 't30_notes_equipment', 't30_notes_compare'] + ['t30_circuit_inventory', 't30_circuit_trace', 't30_circuit_path', 't30_circuit_forecast', 't30_circuit_transfer'] + ['t30_resave_inventory', 't30_resave_read', 't30_resave_issues', 't30_resave_water', 't30_resave_compare'] + ['t30_spot_plan', 't30_spot_replay', 't30_spot_live'] + ['t30_layer_refs', 't30_recovery_compare'] + ['t30_shift_session', 't30_shift_status', 't30_trial_compare', 't30_trial_review', 't30_shift_stage', 't30_shift_apply'] + ['t30_block_pick', 't30_metric_audit', 't30_plan_window'] + ['t30_block_align', 't30_block_find', 't30_block_read', 't30_block_scope', 't30_issue_compare', 't30_issue_locate', 't30_issue_plan'] + ['t30_family32_labels', 't30_family32_read', 't30_label_compare', 't30_label_impact', 't30_label_links', 't30_label_preview', 't30_label_schedule'] + ['t30_project_compare', 't30_project_review', 't30_project_session', 't30_project_status', 't30_project_stage', 't30_project_apply'] + ['t30_intent_audit', 't30_intent_handback', 't30_intent_plan', 't30_intent_resolve', 't30_intent_transfer'] + ['t30_route_anchors', 't30_route_compare', 't30_route_direction', 't30_route_plan'] + ['t30_system_balance', 't30_system_bind', 't30_system_change', 't30_system_equipment', 't30_system_move', 't30_system_plant', 't30_system_review', 't30_system_segment', 't30_system_space', 't30_system_zone'] + ['t30_disk_compare', 't30_disk_find', 't30_disk_inventory', 't30_disk_labels', 't30_disk_network', 't30_disk_read', 't30_disk_repair_check', 't30_disk_water'] + ['t30_apply_branch', 't30_contract_reducer', 't30_engine_catalog', 't30_engine_read', 't30_engine_status', 't30_equipment_screen', 't30_floor_crosscheck', 't30_network_resize', 't30_plan_reconnect', 't30_recover_edge', 't30_scope_dwg', 't30_stage_branch', 't30_trace_live', 't30_trace_network']
OLD_RW = {"t30_shift_stage","t30_shift_apply", "t30_project_stage", "t30_project_apply", "t30_stage_branch", "t30_apply_branch", "make_air_sheet", "run_SampleProject", "prepare_t30_overlay"}


def check(x, msg):
    if not x:
        raise RuntimeError(msg)


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def test(live=False, demo=False):
    initial = sha(CFG)
    cfg = tomllib.loads(CFG.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
    command = [
        str(ROOT / "venv/Scripts/python.exe"),
        "-I",
        "-B",
        "-X",
        "utf8",
        str(ROOT / "tools/server.py"),
    ]
    check([cfg["command"], *cfg["args"]] == command, "非预期注册")
    root = ROOT / "projects/SampleProject/stage-v1"
    before = {str(p.relative_to(root)): sha(p) for p in root.rglob("*.dwg")}
    log = []
    success = set()
    q = queue.Queue()
    seq = 0
    err = []
    report = {
        "time": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "calls": log,
        "desktop_write_requested": False,
    }
    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
        cwd=ROOT,
    )

    def receive():
        for line in proc.stdout:
            q.put(line)
        q.put(None)

    def diag():
        for line in proc.stderr:
            if len(err) < 5:
                err.append(line.decode("utf8", "replace")[:180])

    for f in [receive, diag]:
        threading.Thread(target=f, daemon=True).start()

    def rpc(method, params, notice=False):
        nonlocal seq
        seq += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not notice:
            msg["id"] = seq
        proc.stdin.write((json.dumps(msg, ensure_ascii=True) + "\n").encode())
        proc.stdin.flush()
        if not notice:
            while True:
                raw = q.get(timeout=165)
                check(raw is not None, "服务提前退出 " + str(err))
                r = json.loads(raw)
                if "id" not in r:
                    continue
                check(r["id"] == seq and "result" in r, "协议异常 " + str(r)[:300])
                return r["result"]

    def call(name, reject=False, **kw):
        t = time.monotonic()
        r = rpc("tools/call", dict(name=name, arguments=kw))
        check(bool(r.get("isError")) == reject, name + " " + str(r.get("content"))[:420])
        log.append(dict(name=name, expect_rejection=reject, seconds=round(time.monotonic() - t, 3)))
        if reject:
            return
        success.add(name)
        return r.get("structuredContent") or json.loads(r["content"][0]["text"])

    try:
        info = rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "generic-local-client", "version": "1"},
            },
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        names = {t["name"] for t in tools}
        check(
            len(tools) == len(names) == 131
            and set(ASSEMBLY) <= names
            and RO | RW <= names
            and {t["name"] for t in tools if not t["annotations"]["readOnlyHint"]} == RW | OLD_RW,
            "工具集错误",
        )
        report.update(
            server=info["serverInfo"]["name"],
            tools=sorted(names),
            readonly=len(names - RW - OLD_RW),
            local_schemas={t["name"]: t["inputSchema"] for t in tools if t["name"] in RO | RW},
        )
        check(
            all(x.get("additionalProperties") is False for x in report["local_schemas"].values()),
            "根参数未封闭",
        )
        check(
            len(report["local_schemas"]["t30_preview_edit"]["properties"]["change"]["oneOf"]) == 6,
            "动作定义不全",
        )
        health = call("cad_doctor")
        check(
            not health["local_edit"]["attachment_errors"]
            and not health["stage"]["manifest_or_dependency_errors"]
            and not health["project_snapshot_changed"],
            "旧版依赖漂移",
        )
        caps = call("t30_local_capabilities")
        check(caps["version"] == "1.1.0" and len(caps["aliases"]) == 11, "能力表错误")
        report["version"] = caps["version"]
        inventories = {}
        expected = [
            ("demo-a", 0),
            ("demo-b", 0),
            ("s1-a", 1),
            ("s1-b", 1),
            ("air-a", 36),
            ("air-b", 36),
            ("hydro", 50),
            ("water", 26),
            ("west", 36),
            ("gz-5f-h09", 156),
            ("sample:空调水路.dwg", 601),
            ("gz-5f-h10", 320),
        ]
        for source, count in expected:
            t = call("t30_find_objects", source=source, kind="native", limit=1)
            check(
                t["matches"] == count
                and t["readback_objects"] == (0 if source.startswith("sample:") else count),
                "原生对象数量错误: " + source,
            )
            inventories[source] = {
                k: t[k]
                for k in [
                    "total",
                    "native_count",
                    "units",
                    "readback_objects",
                    "counts",
                    "sha256",
                    "layer_discrepancy_count",
                ]
            }
        report["inventories"] = inventories
        h10 = "gz-5f-h10"
        ver = inventories[h10]["sha256"]
        base = dict(source=h10, expected_sha256=ver)
        fcu = call("t30_find_objects", **base, kind="fcu", zone="W2")
        check(fcu["matches"] == 1, "无法唯一定位 W2")
        fcuh = fcu["items"][0]["handle"]
        r = call("t30_read_object", **base, handle=fcuh, depth=2)
        report["equipment"] = r
        check(set(r["object"]["ports"]) == {"2", "3", "4"}, "三端缺失")
        terms = call(
            "t30_find_objects",
            **base,
            kind="terminal",
            zone="W2",
            near_mm=[6071500, -99800],
            radius_mm=5,
        )
        check(terms["matches"] == 1, "坐标查找异常")
        th = terms["items"][0]["handle"]
        report["terminal"] = call("t30_read_object", **base, handle=th)
        flow = dict(**base, handle=th, change=dict(op="set_flow", flow_m3h=1000))
        fp = call("t30_preview_edit", **flow)
        report["flow"] = fp
        check(
            len(fp["changes"]) == 6 and fp["changes"][1]["after"] == 3000 and not fp["executed"],
            "末端传播不符",
        )
        move = dict(**base, handle=fcuh, change=dict(op="move_xy", dx_mm=-500, dy_mm=0))
        mp = call("t30_preview_edit", **move)
        check(
            mp["backend"] == "plan_only"
            and mp["reconnection_review"][0]["action"] == "retrace_crossed_anchor",
            "未检出越界位移",
        )
        report["move"] = mp
        for op, h in [
            (dict(op="rename_fcu", tag="FCU-W2-复核"), fcuh),
            (dict(op="resize_duct", width_mm=1500, height_mm=120), "3BE27"),
            (dict(op="set_dn", dn=40), r["object"]["ports"]["2"]),
        ]:
            part = call("t30_preview_edit", **base, handle=h, change=op)
            check(not part["executed"] and not part["engineering_clearance"], "预览状态错误")
            report[op["op"]] = part
        call("t30_find_objects", True, source="C:/Windows/file.dwg")
        call("t30_find_objects", True, source=h10, limit=100)
        call("t30_read_object", True, source=h10, expected_sha256="0" * 64, handle=fcuh)
        call("t30_preview_edit", True, **move, script="junk")
        call(
            "t30_preview_edit",
            True,
            **base,
            handle=th,
            change={"op": "set_flow", "flow_m3h": 1000, "extra": 1},
        )
        call("t30_preview_edit", True, **base, handle=fcuh, change={"op": "set_text", "text": "refuse"})
        call("t30_job_status", True, job_id="../unknown")
        call("t30_probe_local", True, **base, handles=["ABC"], expected_pid=0)
        check(
            call(
                "t30_compare_objects",
                source="s1-a",
                candidate="s1-b",
                source_sha256=inventories["s1-a"]["sha256"],
                candidate_sha256=inventories["s1-b"]["sha256"],
                allowed_handles=["B8"],
            )["unexpected_count"]
            == 6,
            "漏检标注变化",
        )
        if live:
            s = call("t30_session_status")
            report["session"] = s
            if s.get("readable"):
                targets = [
                    fcuh,
                    th,
                    *r["object"]["ports"].values(),
                    "3C035",
                    "3BE25",
                    "3BE29",
                    "3BF0C",
                    "3BEF5",
                    "3BF0F",
                    "3C0D9",
                ]
                obs = call("t30_probe_local", **base, handles=targets, expected_pid=s["pid"])
                report["live"] = obs
                check(
                    obs["pre_post_match"]
                    and not obs["write_allowed"]
                    and len(obs["objects"]) == len(targets)
                    and obs["objects"][0]["ports"] == r["object"]["ports"],
                    "现场对象不符",
                )
                actual = call(
                    "t30_probe_local",
                    **base,
                    handles=[fcuh],
                    expected_pid=s["pid"],
                    change={"op": "move_xy", "dx_mm": -500, "dy_mm": 0},
                )
                report["live_move"] = actual["local_projection"]
                check(
                    not actual["local_projection"]["can_stage"]
                    and actual["local_projection"]["target"] == fcuh
                    and abs(
                        actual["local_projection"]["changes"][0]["after"][0]
                        - actual["local_projection"]["changes"][0]["before"][0]
                        + 500
                    )
                    < 1e-6,
                    "现场投影异常",
                )
                check(call("t30_session_status") == s, "现场变化")
            else:
                report["live"] = {"skipped": True}
        if demo:
            request_id = "qa-" + uuid.uuid4().hex

            def prepare(data, key, tag):
                return call("t30_stage_edit", **data, plan_sha256=key, request_id=request_id + tag)

            move_pkg = prepare(move, mp["plan_sha256"], "move")
            report["movement_job"] = move_pkg
            check(move_pkg["state"] == "preview_only", "未阻断几何变更")
            call(
                "t30_apply_copy",
                True,
                job_id=move_pkg["job_id"],
                plan_sha256=mp["plan_sha256"],
            )
            check(
                call("t30_job_status", job_id=move_pkg["job_id"])["state"] == "preview_only",
                "写入阻断后错误变更状态",
            )
            transfer = prepare(flow, fp["plan_sha256"], "flow")
            check(transfer["state"] == "staged" and not transfer["executed"], "未确认不应改量")
            report["flow_job"] = transfer
            fixture = "demo-a"
            demo_version = inventories[fixture]["sha256"]
            entry = call("t30_find_objects", source=fixture, kind="text", layer="H01-WYE", contains="T1")
            check(entry["matches"] == 1, "普通样件目标不唯一")
            handle = entry["items"][0]["handle"]
            sample = dict(
                source=fixture,
                expected_sha256=demo_version,
                handle=handle,
                change=dict(op="set_text", text="T1 三通复核"),
            )
            preview = call("t30_preview_edit", **sample)
            key = preview["plan_sha256"]
            call("t30_stage_edit", True, **sample, plan_sha256="0" * 64, request_id=request_id)
            stage = prepare(sample, key, "label")
            check(prepare(sample, key, "label")["reused"] is True, "重复准备未复用")
            args = dict(job_id=stage["job_id"], plan_sha256=key)
            call("t30_apply_copy", True, **args, confirmation="CREATE_DEMO_COPY")
            call("t30_apply_copy", True, **args, command="no")
            check(
                call("t30_job_status", job_id=stage["job_id"])["state"] == "staged", "多余参数触发写入"
            )
            result = call("t30_apply_copy", **args)
            check(result["verified_output"] and result["receipt"]["source_unchanged"], "输出未核验")
            call("t30_apply_copy", True, **args)
            check(call("t30_job_status", job_id=result["job_id"]) == result, "结果被改写")
            report["demo"] = result
            t = call(
                "t30_compare_objects",
                source=fixture,
                candidate=result["result_path"],
                source_sha256=demo_version,
                candidate_sha256=result["receipt"]["result_sha256"],
                allowed_handles=[handle],
            )
            check(t["observed_scope_matches"] and t["changed_count"] == 1, "越界修改")
            report["comparison"] = t
            final = call(
                "t30_read_object",
                source=result["result_path"],
                expected_sha256=result["receipt"]["result_sha256"],
                handle=handle,
            )
            check(final["object"]["text"] == sample["change"]["text"], "改后文字不符")
            report["demo_reopen"] = final["object"]
        check(
            sha(CFG) == initial and all(sha(root / n) == h for n, h in before.items()), "基准或配置漂移"
        )
        report.update(
            positive_local=sorted(success & (RO | RW)),
            not_called=sorted((RO | RW) - success),
            expected_rejections=sum(r["expect_rejection"] for r in log),
            baseline_unchanged=True,
            config_unchanged=True,
            passed=True,
        )
        return report
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=8)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--demo", action="store_true")
    args = p.parse_args()
    print(json.dumps(test(args.live, args.demo), ensure_ascii=False, indent=2))
