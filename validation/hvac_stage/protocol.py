import os
"""Exercise a fresh registered MCP instance via hidden stdio. No existing service is restarted."""

import argparse
import datetime
import hashlib
import json
import queue
import subprocess
import threading
import time
from pathlib import Path

import tomllib

ROOT = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
PY = ROOT / "venv/Scripts/python.exe"
CFG = Path.home() / ".codex/config.toml"
server = [str(PY), "-I", "-B", "-X", "utf8", str(ROOT / "tools/server.py")]
READ = {
    "t30_dimchain_find",
    "t30_dimchain_read",
    "t30_dimchain_terminal",
    "t30_dimchain_compare",
    "t30_multizone_floor",
    "t30_multizone_control",
    "t30_multizone_plan",
    "t30_multizone_pressure",
    "t30_multizone_equipment",
    "t30_flow_review",
    "t30_flow_compare",

    "t30_notes_inventory",
    "t30_notes_find",
    "t30_notes_links",
    "t30_notes_schedule",
    "t30_notes_equipment",
    "t30_notes_compare",

    "t30_circuit_inventory",
    "t30_circuit_trace",
    "t30_circuit_path",
    "t30_circuit_forecast",
    "t30_circuit_transfer",

    "t30_resave_inventory",
    "t30_resave_read",
    "t30_resave_issues",
    "t30_resave_water",
    "t30_resave_compare",

    "t30_spot_plan",
    "t30_spot_replay",
    "t30_spot_live",

    "t30_layer_refs",
    "t30_recovery_compare",
    "t30_shift_session",
    "t30_shift_status",
    "t30_trial_compare",
    "t30_trial_review",

    "t30_block_pick",
    "t30_metric_audit",
    "t30_plan_window",

    "t30_block_align",
    "t30_block_find",
    "t30_block_read",
    "t30_block_scope",
    "t30_issue_compare",
    "t30_issue_locate",
    "t30_issue_plan",

    "t30_family32_labels",
    "t30_family32_read",
    "t30_label_compare",
    "t30_label_impact",
    "t30_label_links",
    "t30_label_preview",
    "t30_label_schedule",

    "t30_project_compare",
    "t30_project_review",
    "t30_project_session",
    "t30_project_status",

    "t30_intent_audit",
    "t30_intent_handback",
    "t30_intent_plan",
    "t30_intent_resolve",
    "t30_intent_transfer",

    "t30_route_anchors",
    "t30_route_compare",
    "t30_route_direction",
    "t30_route_plan",

    "t30_system_balance",
    "t30_system_bind",
    "t30_system_change",
    "t30_system_equipment",
    "t30_system_move",
    "t30_system_plant",
    "t30_system_review",
    "t30_system_segment",
    "t30_system_space",
    "t30_system_zone",

    "t30_disk_compare",
    "t30_disk_find",
    "t30_disk_inventory",
    "t30_disk_labels",
    "t30_disk_network",
    "t30_disk_read",
    "t30_disk_repair_check",
    "t30_disk_water",

    "t30_contract_reducer",
    "t30_engine_catalog",
    "t30_engine_read",
    "t30_engine_status",
    "t30_equipment_screen",
    "t30_floor_crosscheck",
    "t30_network_resize",
    "t30_plan_reconnect",
    "t30_recover_edge",
    "t30_scope_dwg",
    "t30_trace_live",
    "t30_trace_network",

    "cad_doctor",
    "search_hvac",
    "inspect_dwg",
    "read_v3",
    "check_airflow",
    "check_water",
    "check_peak",
    "check_air_state",
    "hvac_stage_index",
    "review_hvac_floor",
    "diff_hvac_floors",
    "plan_t30_zone",
    "audit_t30_network",
    "verify_hvac_release",
    "compare_dwg_base",
    "t30_session_status",
    "t30_compare_live",
    "t30_local_capabilities",
    "t30_find_objects",
    "t30_read_object",
    "t30_probe_local",
    "t30_preview_edit",
    "t30_compare_objects",
    "t30_job_status",
}
WRITE = {"t30_shift_stage","t30_shift_apply", "t30_project_stage", "t30_project_apply", "t30_stage_branch", "t30_apply_branch", "make_air_sheet", "run_SampleProject", "prepare_t30_overlay", "t30_stage_edit", "t30_apply_copy"}


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    return json.loads(p.read_text("utf-8-sig"))


def check(condition, label):
    if not condition:
        raise RuntimeError(label)


def run(live=False, copy=False):
    saved = digest(CFG)
    cfg = tomllib.loads(CFG.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
    check([cfg["command"], *cfg["args"]] == server, "注册内容与本机预期不符")
    data = ROOT / "projects/SampleProject"
    before = digest(data / "building.dwg")
    current = read(data / "stage-v1/index.json")
    check(before == current["original_sha256"], "底图已变更")
    log = []
    success = set()
    report = {
        "checks": log,
        "started": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    q = queue.Queue()
    errs = []
    seq = 0
    proc = subprocess.Popen(
        server,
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
            if len(errs) < 5:
                errs.append(line.decode("utf8", "replace")[:200])

    for fn in (receive, diag):
        threading.Thread(target=fn, daemon=True).start()

    def rpc(method, params, notification=False):
        nonlocal seq
        seq += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not notification:
            msg["id"] = seq
        proc.stdin.write((json.dumps(msg, ensure_ascii=True, allow_nan=False) + "\n").encode())
        proc.stdin.flush()
        if notification:
            return
        while True:
            raw = q.get(timeout=145)
            check(raw is not None, "服务提前结束: " + str(errs))
            reply = json.loads(raw)
            if "id" not in reply:
                continue
            check(reply["id"] == seq and "result" in reply, "协议响应失败: " + str(reply)[:220])
            return reply["result"]

    def call(tool, bad=False, **kw):
        start = time.monotonic()
        response = rpc("tools/call", {"name": tool, "arguments": kw})
        failed = bool(response.get("isError", False))
        check(failed == bad, tool + " 输出不符: " + str(response.get("content"))[:310])
        log.append(
            {
                "tool": tool,
                "outcome": "rejected" if bad else "ok",
                "seconds": round(time.monotonic() - start, 3),
            }
        )
        if bad:
            return
        success.add(tool)
        return response.get("structuredContent") or json.loads(response["content"][0]["text"])

    try:
        hello = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="local-hvac-qa", version="1.0"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        check(
            hello["serverInfo"]["name"] == "autocad_hvac"
            and len(tools) == len(READ | WRITE) == 131
            and {t["name"] for t in tools} == READ | WRITE,
            "工具集不符",
        )
        check(
            all(
                t["annotations"]["readOnlyHint"] == (t["name"] in READ)
                and t["annotations"]["destructiveHint"] is False
                and t["annotations"]["openWorldHint"] is False
                for t in tools
            ),
            "工具标注不符",
        )
        report.update(
            server=hello["serverInfo"]["name"],
            protocol=hello["protocolVersion"],
            tools=sorted(READ | WRITE),
            read_only=len(READ),
            write_capable=sorted(WRITE),
            new_directory=sorted(WRITE-{"t30_shift_apply","t30_project_apply","t30_apply_copy","t30_apply_branch"}),
        )
        health = call("cad_doctor")
        check(
            health["reader_hash_ok"]
            and health["profile_R243_THvac30V1"]
            and not health["missing"]
            and not health["project_snapshot_changed"]
            and not health["stage"]["manifest_or_dependency_errors"]
            and health["stage"]["registered_assets"] == 72
            and not health["local_edit"]["attachment_errors"]
            and health["kb_items"] >= 205
            and len(health["skills"]) >= 10,
            "环境或索引异常",
        )
        report["environment"] = {k: health[k] for k in ("skills", "kb_items", "menu_items", "stage")}
        for key, title in [("FGSL", "风管水力"), ("ＳＧＳＬ", "水管水力")]:
            check(
                call("search_hvac", query=key, section="天正命令")["items"][0]["title"] == title,
                "旧命令不可用",
            )
        for n in range(1, 11):
            stage = f"H{n:02d}"
            check(
                any(
                    it.get("tag") == "阶段 · " + stage
                    for it in call("search_hvac", query=stage, section="项目经验")["items"]
                ),
                "条目缺失 " + stage,
            )
            audit = call("hvac_stage_index", stage=stage)["stages"]
            check(
                len(audit) == 1
                and audit[0]["assets"]
                == len(audit[0]["files"])
                == len(current["stages"][stage]["assets"]),
                "归档计数错误",
            )
        check(call("hvac_stage_index")["archive_files"] == 72, "索引异常")
        call("hvac_stage_index", bad=True, stage="H00")
        src = call("inspect_dwg", source="SampleProject", layer="通风空调系统")
        check(
            src["totalRecords"] == 68635 and src["sha256"].lower() == before and src["unchanged"],
            "读图异常",
        )

        def case(name):
            return read(ROOT / "cases" / (name + ".json"))

        check(
            call("read_v3", source="SampleProject") == call("check_airflow", config=case("office")),
            "V3 未对齐",
        )
        check(not call("check_water", graph=case("water"))["issues"], "水路旧例不符")
        check(call("check_peak", zones=case("peak"))["peak_kw"] == 40, "逐时旧例不符")
        check(
            abs(call("check_air_state", **case("state"))["friction_pa"] - 10.4651) < 0.03, "沿程旧例不符"
        )
        m = {"case": "gz-5f-h10"}
        old = {"case": "gz-5f-legacy"}
        report["floor"] = call("review_hvac_floor", master=m)
        check(report["floor"]["supply_m3h"] == 15200, "分区风量合计错误")
        demo = case("stage/floor-demo")
        check(call("review_hvac_floor", master=demo)["zones"][0]["margin_pa"] == -4, "缺少负压差警示")
        call("review_hvac_floor", master={**demo, "script": "not-allowed"}, bad=True)
        call("diff_hvac_floors", before=demo, after=m, bad=True)
        report["changes"] = call("diff_hvac_floors", before=old, after=m)
        check(len(report["changes"]["flow_changed_rooms"]) == 14, "版本差异不符")
        report["plan"] = call("plan_t30_zone", master=m, zone="W2")
        check(
            not report["plan"]["execution"]
            and report["plan"]["equipment_wcs_mm"] == [6077250, -100146.12, 2897],
            "坐标异常",
        )
        check(
            report["plan"]["layout_inputs_complete"]
            and not report["plan"]["engineering_clearance"]
            and report["plan"]["missing_air_by_field"]["fresh_m3h"] == []
            and len(report["plan"]["missing_air_by_field"]["exhaust_m3h"]) == 3,
            "有定位不等于有工程放行或完整回流证据",
        )
        call("plan_t30_zone", bad=True, master=m, zone="W9")
        snapshot = call("audit_t30_network", snapshot=m)
        check(snapshot["water_selected"] == 61 and snapshot["exceedance_count"] == 3, "网络核验有误")
        call("audit_t30_network", snapshot={"air": {}, "readback": {}}, bad=True)
        call("verify_hvac_release", case=old["case"], bad=True)
        report["release"] = call("verify_hvac_release", case=m["case"])
        check(
            report["release"]["network"] == snapshot
            and report["release"]["integrity"]
            and not report["release"]["engineering_clearance"],
            "清单核验有误",
        )
        call(
            "compare_dwg_base",
            source="SampleProject",
            candidate="CAD_WORKFLOW_ROOT/projects/../bin/no.dwg",
            bad=True,
        )
        result = call("compare_dwg_base", source="SampleProject", candidate=m["case"])
        report["dwg"] = result
        check(
            result["matched"] == 68635
            and result["missing"] == result["layer_or_type_changes"] == 0
            and result["candidate"]["top"] == 69328
            and result["candidate"]["sha256"] == current["dwg_sha256"]
            and result["layout_names_match"]
            and result["text_insert_only"] == 1
            and result["small_alignment_z_only"] == 8
            and result["sampled_differences"] == 9,
            "原图基线差异",
        )
        if copy:
            params = dict(source="SampleProject", master=m, zone="W2")
            call("prepare_t30_overlay", bad=True, expected_sha256="0" * 64, **params)
            pkg = call("prepare_t30_overlay", expected_sha256=before, **params)
            folder = Path(pkg["folder"])
            check(
                folder.parent == ROOT / "runs"
                and folder.resolve() == folder
                and not pkg["cad_opened"]
                and not pkg["approved"],
                "工作包状态不符",
            )
            check(
                {f.name for f in folder.iterdir()}
                == {"base-copy.dwg", "manifest.json", "master.json", "zone-plan.json"}
                and all(digest(folder / name) == v for name, v in pkg["files"].items())
                and pkg["files"]["base-copy.dwg"] == before,
                "工作包文件不符",
            )
            check(
                read(folder / "zone-plan.json") == report["plan"]
                and read(folder / "manifest.json") == {k: v for k, v in pkg.items() if k != "folder"},
                "工作包计划不一致",
            )
            report["copy"] = pkg
        if live:
            status = call("t30_session_status")
            report["session"] = status
            check(not status["write_allowed"], "只读标志错误")
            if status.get("readable"):
                denied = call("t30_compare_live", expected_pid=status["pid"] + 1)
                check(not denied["readable"] and "sample_matches" not in denied, "过期 PID 未阻断")
                checked = call("t30_compare_live", expected_pid=status["pid"])
                report["live"] = checked
                check(
                    checked.get("pre_post_match")
                    and checked["sample_matches"]
                    and checked["port_checks"] == 21
                    and checked["sampled"] == 130
                    and not checked["write_allowed"],
                    "未能复核当前副本",
                )
                check(call("t30_session_status") == status, "会话发生变化")
            else:
                report["live"] = {"skipped": True, "reason": status["reason"]}
        check(saved == digest(CFG) and before == digest(data / "building.dwg"), "配置或原图发生变化")
        report.update(
            source_unchanged=True,
            config_unchanged=True,
            positive_calls=sorted(success),
            not_executed=sorted((READ | WRITE) - success),
            count=len(log),
            rejections=sum(it["outcome"] == "rejected" for it in log),
            completed=True,
        )
        return report
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=12)
        except subprocess.TimeoutExpired:
            # This handle belongs only to the child server created by this run.
            proc.terminate()
            proc.wait(timeout=6)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--copy", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.live, args.copy), ensure_ascii=False, indent=2))
