import os
# ruff: noqa: E402
"""New process, read-only methods only. Capture the entire published schema as a digest for comparison."""

from pathlib import Path
import sys
import tomllib
import subprocess
import json
import queue
import threading

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))
from eng import require
from t30_local.model import fingerprint
from hvac_stage.store import sha

ALLOWED = {
    "cad_doctor",
    "t30_trial_review",
    "t30_engine_status",
    "t30_engine_catalog",
    "t30_network_resize",
    "t30_shift_status",
}
WRITE = {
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
PLAN = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"
JOB = "branch-" + PLAN[:32]
SEED = "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482"
SCHEMA = dict(
    version="1.15.0",
    steps=34,
    required_for="t30_apply_branch",
    desktop_verified=False,
    additional_file_actions=0,
)


def test(mode):
    require(mode in ("baseline", "candidate", "installed"), "mode")
    cfg = Path.home() / ".codex/config.toml"
    k = sha(cfg)
    config = tomllib.loads(cfg.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
    cmd = [str(E / "venv/Scripts/python.exe"), "-I", "-B", "-X", "utf8", str(E / "tools/server.py")]
    require(cmd == [config["command"], *config["args"]], "configuration drift")
    if mode == "candidate":
        cmd[-1:] = [str(HERE.parent / "admin/dev.py"), "rpc"]
    proc = subprocess.Popen(
        cmd,
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    messages = queue.Queue()
    errors = []
    log = []
    seq = 0

    def get():
        for line in proc.stdout:
            messages.put(line)
        messages.put(None)

    def drain():
        for line in proc.stderr:
            if len(errors) < 5:
                errors.append(line.decode("utf8", "replace")[:120])

    for task in (get, drain):
        threading.Thread(target=task, daemon=True).start()

    def rpc(method, params, notice=False):
        nonlocal seq
        seq += 1
        req = dict(jsonrpc="2.0", method=method, params=params)
        if not notice:
            req["id"] = seq
        proc.stdin.write((json.dumps(req, allow_nan=False) + "\n").encode())
        proc.stdin.flush()
        if notice:
            return
        while True:
            line = messages.get(timeout=165)
            require(line, "early termination " + str(errors))
            r = json.loads(line)
            if "id" not in r:
                continue
            require(r["id"] == seq and "result" in r, "RPC syntax")
            return r["result"]

    def ask(name, reject=False, **data):
        require(name in ALLOWED and name not in WRITE, "read-only validation")
        r = rpc("tools/call", dict(name=name, arguments=data))
        require(bool(r.get("isError")) == reject, name + str(r.get("content"))[:150])
        log.append(dict(tool=name, rejected=reject))
        if not reject:
            return r.get("structuredContent") or json.loads(r["content"][0]["text"])

    try:
        init = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="readonly-attestation", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        byname = {v["name"]: v for v in tools}
        require(
            len(byname) == len(tools) == 131
            and set(
                [
                    "t30_circuit_inventory",
                    "t30_circuit_trace",
                    "t30_circuit_path",
                    "t30_circuit_forecast",
                    "t30_circuit_transfer",
                ]
            )
            <= byname.keys()
            and {n for n, q in byname.items() if not q["annotations"]["readOnlyHint"]} == WRITE,
            "changed actions",
        )
        names = [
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
        ]
        flow = {n: d for n, d in byname.items() if n in names}
        parent = {n: d for n, d in byname.items() if n not in names}
        require(
            len(flow) == 11
            and fingerprint(parent)
            == "9718694df51e8c4c1ff3890f55939d5094a4b843e592ff854b0cfaa22ab4ac47"
            and all(
                t["annotations"]["readOnlyHint"]
                and not t["annotations"]["destructiveHint"]
                and not t["annotations"]["openWorldHint"]
                and t["inputSchema"]["additionalProperties"] is False
                for t in flow.values()
            ),
            "flow or parent drift",
        )
        require(
            fingerprint(
                {
                    n: flow[n]
                    for n in [
                        "t30_dimchain_find",
                        "t30_dimchain_read",
                        "t30_dimchain_terminal",
                        "t30_dimchain_compare",
                    ]
                }
            )
            == "7f5ffe121c08ca13ace2f4034973657c963cf3303a152e6c1d5dea9367cf49db"
            and fingerprint(
                {
                    n: flow[n]
                    for n in [
                        "t30_multizone_floor",
                        "t30_multizone_control",
                        "t30_multizone_plan",
                        "t30_multizone_pressure",
                        "t30_multizone_equipment",
                    ]
                }
            )
            == "ef1cebfc35f5d0f1c961af5737f6db653e9ff99c90913aade53a5e0f805c2cab",
            "changed independent schema",
        )
        notes = {n: d for n, d in byname.items() if n.startswith("t30_notes_")}
        legacy = {n: d for n, d in parent.items() if n not in notes}
        require(
            set(notes)
            == set(
                [
                    "t30_notes_inventory",
                    "t30_notes_find",
                    "t30_notes_links",
                    "t30_notes_schedule",
                    "t30_notes_equipment",
                    "t30_notes_compare",
                ]
            )
            and fingerprint(notes) == "c1abbac075bce22ee4bc84d6fa4c45b1089cf61a2878b362102a99c94fa87486"
            and fingerprint(legacy)
            == "f8eaff5a4ed1b21b9730759b41aa1dd8db4a7d058d4adb61aaffdbd656e72e8a",
            "notes or parent schema drift",
        )
        circuit_names = {
            "t30_circuit_" + t for t in ("inventory", "trace", "path", "forecast", "transfer")
        }
        extra = {n: d for n, d in byname.items() if n in circuit_names}
        require(
            fingerprint(extra) == "5cc7ea12f49cc9cd29b4a2d341f3bcb315b5e72edc1049fa8cdbc7e0dd901ccf",
            "circuit schema drift",
        )
        old = {n: d.copy() for n, d in legacy.items() if n not in circuit_names}
        require(
            old["t30_stage_branch"]["description"]
            == "原 H14 任务已中止封存，禁止重新准备。保留旧签名，只能通过 t30_engine_status 查看状态。"
            and old["t30_apply_branch"]["description"]
            == "原 H14 请求已经消耗，禁止重发。保留旧签名，不接受旧任务执行；请查 t30_engine_status。",
            "retirement warning missing",
        )
        old["t30_stage_branch"]["description"] = (
            "仅在要求准备试验时对 h13-04 锁定预演备份未改动副本。幂等，不连接 CAD。"
        )
        old["t30_apply_branch"]["description"] = (
            "仅用户明确同意有效许可、具体 H14 三室改径+文字及独占空闲天正后使用。核验新 PID 与 staged；一次性，只开任务副本，保存、只读重开及 XTXZ。出错查状态，严禁重发。"
        )
        require(
            fingerprint(old) == "071a73afbf404d7dbb20ad560dc994696bd1191f05e11ac9f6b4c24e10862cfa",
            "legacy tool contract drift",
        )
        s = byname["t30_apply_branch"]["inputSchema"]
        require(
            not s["additionalProperties"]
            and set(s["properties"])
            == set(s["required"])
            == {"expected_pid", "job_id", "plan_sha256", "confirmation"}
            and s["properties"]["confirmation"]["const"] == "H14_EXCLUSIVE_BRANCH_COPY",
            "H14 authorization schema",
        )
        # Verify the exact server process we just started (no enumeration of unrelated processes).
        if mode != "candidate":
            import psutil

            if mode == "baseline":
                extra = HERE.parent / "pending/tools"
                require((extra / "t30_checkpoint/ledger.py").is_file(), "baseline development only")
                sys.path.insert(0, str(extra))
            from t30_checkpoint.ledger import mcp_parent

            launcher = psutil.Process(proc.pid)
            workers = [
                p
                for p in [launcher, *launcher.children()]
                if Path(p.exe()) == Path(sys._base_executable)
            ]
            require(len(workers) == 1, "server identity")
            child = workers[0]
            require(mcp_parent(child.pid, child.create_time()), "process verification")
            try:
                mcp_parent(child.pid, child.create_time() + 1)
            except ValueError:
                pass
            else:
                raise AssertionError("stale server stamp")
        doc = ask("cad_doctor")
        state = doc["stage"]
        require(
            not doc["missing"]
            and not state["manifest_or_dependency_errors"]
            and state["resave"]["version"] == "1.14.0"
            and state["shift_trial"]["version"] == "1.11.0"
            and not state["live_checked"],
            "doctor failed",
        )
        require(
            state.get("h14_checkpoint") == (None if mode == "baseline" else SCHEMA),
            "checkpoint version",
        )
        require(
            state["host_identity"]
            == dict(
                version="1.16.0",
                snapshots=2,
                cache=False,
                desktop_checked=False,
                retired_h14=True,
                additional_file_actions=0,
            )
            and state["circuit"]["read_only"] == 5,
            "missing integration",
        )
        require(
            state.get("intent_replay")
            == dict(version="1.16.1", identity_is_permission=False, first="t30_intent_resolve"),
            "intent release mismatch",
        )
        require(
            state.get("notes")
            == {
                "version": "1.17.0",
                "reader": "notes-0.1.0",
                "first": "t30_notes_inventory",
                "read_only": 6,
                "can_write": False,
                "live_checked": False,
            },
            "missing notes integration",
        )
        require(
            state["flow"]
            == {
                "version": "1.18.0",
                "first": "t30_flow_review",
                "compare": "t30_flow_compare",
                "read_only": 11,
                "registered_write_actions_added": 0,
                "multizone": "multizone-0.2.0",
                "dimchain": "dimchain-0.1.0",
                "can_write": False,
                "live_checked": False,
            },
            "missing flow integration",
        )
        before = ask("t30_engine_status", job_id=JOB)
        require(
            before["state"] == "stopped_check_files"
            and before["execution_retired"] is True
            and before["retirement"]["evidence_intact"] is True
            and before["allow_retry"] is False
            and not before["verified_output"],
            "expected intact retired stop",
        )
        require(
            before["retirement"]["at"] == "read_before"
            and not before["field_progress"]["checked"]
            and before["retirement"]["work_disk_matches_base"]
            and not before["can_stage"]
            and not before["can_write"],
            "incomplete stopped job",
        )
        cat = ask("t30_engine_catalog")
        require(cat["trial"]["approval_required"] and cat["trial"]["job_id"] == JOB, "intent")
        require(
            cat["trial"]["execution_retired"]
            and not cat["trial"]["can_stage"]
            and not cat["trial"]["allow_retry"],
            "retired task presented as current",
        )
        review = ask("t30_trial_review", case="h14")
        require(
            review["review_sha256"]
            == "42cf2c7c85369139b11927aa05d22bbbecd6d3c82850916988cc3db83cac98c1",
            "review",
        )
        plan = ask("t30_network_resize", source="h13-04", expected_sha256=SEED, zone="air")
        require(
            plan["plan_sha256"] == PLAN
            and len(plan["edits"]) == 29
            and len(plan["derived_lengths"]) == 1
            and len(plan["labels"]) == 4
            and plan["projection_only"]
            and not plan["can_stage"]
            and plan["execution_retired"],
            "changed projection",
        )
        h15 = ask("t30_shift_status", job_id="retired-job-b")
        require(h15["state"] == "not_prepared", "unexpected H15 state")
        ask("t30_engine_status", True, job_id="../bad")
        ask("t30_engine_status", True, job_id=JOB, secret="not permitted")
        ask("t30_engine_status", True, job_id="branch-" + "0" * 32)
        ask("t30_trial_review", True, case="h15", apply=True)
        ask("t30_trial_review", True, case="h16")
        ask("t30_network_resize", True, source="h13-04", expected_sha256="0" * 64, zone="air")
        after = ask("t30_engine_status", job_id=JOB)
        require(
            before == after and sha(cfg) == k and not errors and proc.poll() is None,
            "mutation or stderr",
        )
        return dict(
            passed=True,
            desktop_used=False,
            server=init["serverInfo"]["name"],
            tools=len(tools),
            read_only=len(tools) - len(WRITE),
            write_capable=sorted(WRITE),
            all_schemas_sha256=fingerprint(byname),
            flow_sha256=fingerprint(flow),
            parent_sha256=fingerprint(parent),
            flow=state["flow"],
            notes_sha256=fingerprint(notes),
            previous_sha256=fingerprint(legacy),
            notes=state["notes"],
            old_contract_sha256=fingerprint(old),
            circuit_sha256=fingerprint(extra),
            host_identity=state["host_identity"],
            branch_schema=s,
            checkpoint=state.get("h14_checkpoint"),
            job=after,
            plan_sha256=PLAN,
            review_sha256=review["review_sha256"],
            h15=h15["state"],
            calls=log,
            config_unchanged=True,
            expected_rejections=sum(x["rejected"] for x in log),
        )
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--candidate"], ["--baseline"]), "unexpected arguments")
    mode = sys.argv[1][2:] if len(sys.argv) > 1 else "installed"
    print(json.dumps(test(mode), ensure_ascii=False, indent=2, allow_nan=False))
