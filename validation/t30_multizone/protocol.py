# ruff: noqa: E402
"""Fresh processes: five offline tools and four baseline reads. No connection to CAD or write requests."""

from pathlib import Path
import json
import queue
import sys
import subprocess
import threading
from collections import Counter
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_multizone import (
    E,
    reader,
    api,
    bind,
    fingerprint,
    synthetic,
    synthetic_loads,
    returns,
    packet,
    machines,
    fan,
    hydro_ledger,
)
from eng import require
from hvac_stage.store import sha

FLOOR, CONTROL, PLAN, LOSS, SCREEN = SIDE = tuple(
    "t30_multizone_" + x for x in ("floor", "control", "plan", "pressure", "equipment")
)
BIND, REVIEW, ZONE, CHANGE = MAIN = tuple(
    "t30_system_" + x for x in ("bind", "review", "zone", "change")
)
ARGS = dict(source=bind.H10, expected_sha256=bind.H10_SHA)
W2 = {"5F-04": 1100, "5F-06": 1000, "5F-07": 1000}


@contextmanager
def server(primary, receipt, mode="legacy"):
    name = "autocad_hvac" if primary else "t30_multizone_readonly"
    require(mode in ("legacy", "source", "projection", "registered"), "read mode")
    permitted = {
        "legacy": MAIN if primary else SIDE,
        "registered": SIDE,
        "source": ("t30_intent_resolve", "t30_intent_plan"),
        "projection": ("t30_flow_review", "t30_flow_compare"),
    }[mode]
    cli = E / "tools/server.py" if primary else Path(reader.__file__)
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(cli)] + ([] if primary else ["--stdio"])
    if primary:
        import tomllib

        app = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))["mcp_servers"][
            "autocad_hvac"
        ]
        require(cmd == [app["command"], *app["args"]], "configured command")
    p = subprocess.Popen(
        cmd,
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    q = queue.Queue()
    diagnostics = []
    log = []
    seq = 0

    def receive():
        for line in p.stdout:
            q.put(line)
        q.put(None)

    def drain():
        for line in p.stderr:
            if len(diagnostics) < 5:
                diagnostics.append(line.decode("utf8", "replace")[:160])

    threads = [threading.Thread(target=fn, daemon=True) for fn in (receive, drain)]
    for th in threads:
        th.start()

    def rpc(method, params, notice=False):
        nonlocal seq
        seq += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not notice:
            msg["id"] = seq
        p.stdin.write((json.dumps(msg, allow_nan=False) + "\n").encode())
        p.stdin.flush()
        if not notice:
            while True:
                line = q.get(timeout=200)
                require(line, "server quit " + str(diagnostics))
                r = json.loads(line)
                if "id" not in r:
                    continue
                require(r["id"] == seq and "result" in r, "invalid RPC reply")
                return r["result"]

    def ask(tool, params=ARGS, *, reject=False, **kw):
        require(tool in permitted, "not permitted")
        r = rpc("tools/call", dict(name=tool, arguments=params | kw))
        require(bool(r.get("isError")) == reject, (tool, seq, str(r.get("content"))[:220]))
        entry = dict(name=tool, rejected=reject)
        log.append(entry)
        if reject:
            return
        v = r.get("structuredContent") or json.loads(r["content"][0]["text"])
        require(v["can_write"] is False, "permissions")
        if mode == "projection":
            require(
                v["page_sha256"] == fingerprint({k: x for k, x in v.items() if k != "page_sha256"})
                and v["source_sha256"] == params["expected_sha256"]
                and not any(
                    v[k] for k in ("can_stage", "executed", "live_read", "engineering_clearance")
                ),
                "bound reply",
            )
            entry["result_sha256"] = v["page_sha256"]
            return v
        if primary and mode != "registered":
            entry["result_sha256"] = fingerprint(v)
            return v
        require(
            all(
                v[k] is False
                for k in ("can_stage", "live_read", "engineering_clearance", "selection_verified")
            )
            and v["disk_only"],
            "not read-only",
        )
        require(
            v["page_sha256"] == fingerprint({k: x for k, x in v.items() if k != "page_sha256"})
            and v["source_sha256"] == params["expected_sha256"],
            "page fingerprint",
        )
        entry["result_sha256"] = v["page_sha256"]
        return v["result"]

    try:
        init = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="multizone-offline", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        spec = {v["name"]: v for v in tools}
        require(
            init["serverInfo"]["name"] == name
            and len(spec) == len(tools) == (131 if primary else 7)
            and set(permitted) <= spec.keys(),
            "unexpected service",
        )
        count = sum(bool(t.get("annotations", {}).get("readOnlyHint")) for t in tools)
        require(count == (120 if primary else 7), "permissions changed")
        if primary:
            require(
                fingerprint(
                    {
                        k: v
                        for k, v in spec.items()
                        if k
                        not in [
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
                    }
                )
                == "9718694df51e8c4c1ff3890f55939d5094a4b843e592ff854b0cfaa22ab4ac47",
                "parent schema",
            )
        require(
            fingerprint({k: spec[k] for k in SIDE})
            == "ef1cebfc35f5d0f1c961af5737f6db653e9ff99c90913aade53a5e0f805c2cab",
            "multizone schema",
        )
        for key in permitted:
            a = spec[key]["annotations"]
            require(
                a["readOnlyHint"]
                and not a["openWorldHint"]
                and not a["destructiveHint"]
                and spec[key]["inputSchema"]["additionalProperties"] is False,
                "schema",
            )
        yield ask
        require(p.poll() is None, "server failed")
        receipt[mode if mode != "legacy" else name] = dict(
            available=len(spec),
            readonly=count,
            schema_sha256=fingerprint(spec),
            calls=log,
            expected_rejections=sum(r["rejected"] for r in log),
            accepted=dict(Counter(r["name"] for r in log if not r["rejected"])),
        )
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=25)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)
            raise
        for th in threads:
            th.join(timeout=3)
        p.stdout.close()
        p.stderr.close()
    require(not diagnostics and p.returncode == 0, "unexpected stderr or exit " + str(diagnostics))


def check(registered=False):
    reader.require_parent()
    cfg = Path.home() / ".codex/config.toml"
    initial = sha(cfg)
    ctx, _, study, _ = api.load(bind.H10, bind.H10_SHA, None, None)
    log = {}
    plans = {}
    with server(registered, log, "registered" if registered else "legacy") as ask:
        for tool in SIDE:
            ask(tool, {}, reject=True, execute=True)
        for bad in [
            dict(step_m3h=True),
            dict(step_m3h=0),
            dict(step_m3h=1001),
            dict(expected_sha256="a" * 64),
            dict(execute=True),
            dict(options={"extra": 1}),
            dict(source="SampleProject"),
        ]:
            ask(FLOOR, reject=True, **bad)
        for bad in [
            dict(zone="BAD"),
            dict(zone="W1", policy="same_total"),
            dict(zone="W1", policy="unknown"),
            dict(zone="C2", shrink=1),
            dict(zone="W2", policy="manual", room_flows={"5F-04": 1100}),
            dict(zone="C2", room_flows={"5F-10": 1350}),
        ]:
            ask(PLAN, reject=True, **bad)
        f = ask(FLOOR)
        require(
            f["above_neck"] == ["E1", "W1", "W2"]
            and f["fixed_fraction_conflicts"] == ["C1", "C3", "W1"]
            and not f["unknown_hourly"],
            "zone flags",
        )
        require(
            f["zones"]["E1"]["volume_sensitivity"]["comparison_flips"]
            and f["registered_ducts"] == 52
            and f["registered_outlets"] == 17,
            "volume basis",
        )
        t = ask(CONTROL, zone="W1")
        require(
            t["split_test"]["any_fixed_split_excluded"]
            and t["current"]["share_conflict_hours"] == [10, 11, 12]
            and t["control_sha256"] == f["zones"]["W1"]["control_sha256"],
            "share witness",
        )
        require(
            not ask(CONTROL, zone="W1", options={"tolerance_kw": 0.05})["split_test"][
                "any_fixed_split_excluded"
            ],
            "sensitivity",
        )
        for z in ("C1", "C3", "W2"):
            params = ARGS | dict(zone=z, policy="same_total", shrink=True)
            if z == "W2":
                params.update(policy="manual", room_flows=W2)
            p = ask(PLAN, params)
            require(
                p["validated_geometry"]
                and not p["water_change"]
                and not p["design_clearance"]
                and len(p["changes"]) == (27 if z == "W2" else 4),
                "projection",
            )
            plans[z] = p
        args = ARGS | dict(zone="C1", policy="same_total", shrink=True)
        require(ask(PLAN, args) == plans["C1"], "not repeatable")
        foreign = synthetic(ask(PLAN, zone="C1"))
        current = synthetic(plans["C1"])
        for bad in [
            foreign,
            current | dict(operating_m3h=1250),
            current | dict(pressure_basis="raw_esp"),
            current | dict(available=fan(1100, 55)),
            current | dict(parts={"FFFF:1>2": {"pa": 2, "source_id": "SIM"}}),
        ]:
            ask(LOSS, args, reject=True, packet=bad)
        q = ask(LOSS, args, packet=current | dict(parts={}, ends={}))
        require(
            q["margin_pa"] is None
            and q["full_max_pa"] is None
            and q["known_max_pa"] == 3.427557
            and q["status"] == "missing_paths",
            "incomplete evidence",
        )
        path = returns(ctx) | dict(basis_id="SIM")
        ask(LOSS, args, packet=current, paths=path | dict(basis_id="other"), reject=True)
        stale = ask(LOSS, args, packet=current, paths=path)
        require("return_flow_unverified" in stale["blocking"], "changed return")
        w2 = plans["W2"]
        demo = synthetic(w2)
        demo["parts"]["3BEF5:3>1"] = dict(coefficient=2, reference="outlet", source_id="SIM")
        demo["available"] = fan(3100, 5)
        trial = ask(LOSS, zone="W2", policy="manual", room_flows=W2, shrink=True, packet=demo)
        require(
            trial["margin_pa"] < 0
            and trial["paths_crosschecked"] == 3
            and "pressure_deficit" in trial["blocking"],
            "fan deficit",
        )
        ctx2 = ARGS | dict(zone="C2", options=synthetic_loads(ctx))
        p2 = ask(PLAN, ctx2)
        require(
            len(p2["room_flows"]) == 1 and list(p2["terminal_flows"].values()) == [675, 675],
            "same room",
        )
        opt = packet(ctx, study)
        limits, candidates = machines(ctx)
        test = ctx2 | dict(
            paths=path,
            water={k: opt[k] for k in ("water", "water_budget")}
            | dict(water_extra={"C2": opt["water_extra"]["C2"]}),
            packet=synthetic(p2),
            limits=limits | dict(day_id="SIM-24"),
            candidates=candidates,
        )
        for wrong in [
            dict(limits=limits),
            dict(water={}, candidates=[candidates[0] | dict(water_pa=-2)]),
            dict(packet=test["packet"] | dict(available=fan(1350, 90))),
        ]:
            ask(SCREEN, test, reject=True, **wrong)
        out = ask(SCREEN, test)
        require(
            not out["manufacturer_verified"]
            and out["selected"] is None
            and out["screened_candidates"] == [["FAKE1", "M"]],
            "synthetic comparison only",
        )
        require(not ask(SCREEN, test, water={})["screened_candidates"], "water evidence absent")
        ledger = hydro_ledger()
        other = dict(source="hydro", expected_sha256=ledger["source_sha256"], master=ledger)
        ask(FLOOR, other, reject=True, master=None)
        require(ask(FLOOR, other)["unknown_hourly"] == ["Z"], "historical input leakage")
        ask(PLAN, other, reject=True, zone="Z", policy="minimum")
        require(
            "missing_straight_losses" in ask(PLAN, other, zone="Z")["screen_blocking"],
            "invented properties",
        )
    cross = {}
    with server(True, log) as ask:
        bound = ask(BIND)
        overview = ask(REVIEW)
        require(
            bound["master_sha256"] == ctx["master_sha256"]
            and bound["duct_count"] == 52
            and bound["pipe_count"] == 54
            and overview["study_sha256"] == study["study_sha256"],
            "baseline",
        )
        for z in f["zones"]:
            b = ask(ZONE, zone=z)
            require(
                b["air_pressure"] == f["zones"][z]["air_pressure"]
                and b["handle"] == f["zones"][z]["fcu"]
                and set(b["air_routes"]) == set(f["zones"][z]["terminals"]),
                "route drift",
            )
            if z not in plans:
                continue
            p = plans[z]
            edits = {
                h: v for h, v in p["terminal_flows"].items() if v != b["air_routes"][h]["flow_m3h"]
            }
            delta = dict(basis_id="TRIAL-ONLY", terminal_flows=edits, shrink=False)
            old = ask(CHANGE, delta=delta)
            a = old["devices"][z]
            require(
                not old["water_segments"]
                and old["before"] == study["study_sha256"]
                and list(old["devices"]) == [z],
                "device drift",
            )
            require(
                a["native_changes"] == [e for e in p["changes"] if e["field"] != "fields.R28"],
                "projected changes differ",
            )
            lengths = {e["handle"]: e for e in p["changes"] if e["field"] == "fields.R28"}
            require(set(lengths) == {e["handle"] for e in a["lengths"]}, "R28 coverage")
            for e in a["lengths"]:
                require(
                    all(
                        abs(e[k + "_mm"] - lengths[e["handle"]][k]) <= 0.00001
                        for k in ("before", "after")
                    ),
                    "R28 value",
                )
            require(set(a["pressure_paths_to_revisit"]) == set(p["terminal_flows"]), "affected paths")
            for item in old["air_routes"][z]:
                h = item["terminal"]
                require(
                    item["straight_after_pa"] == p["trial_air"]["paths"][h]["straight_pa"]
                    and item["straight_before_pa"] == b["air_routes"][h]["straight_pa"],
                    "Pa mismatch",
                )
            cross[z] = dict(
                plan_sha256=p["plan_sha256"],
                shared_changes=len(a["native_changes"]),
                length_crosschecks=len(lengths),
                paths=len(old["air_routes"][z]),
                water_changes=0,
            )
    reader.require_parent()
    require(sha(cfg) == initial, "configuration changed")
    return dict(
        passed=True,
        configuration_unchanged=True,
        desktop_used=False,
        write_requests=0,
        servers=log,
        crosscheck=cross,
        synthetic_only=["pressure", "returns", "duty", "water", "equipment", "H07 ledger"],
        selected=None,
    )


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--registered"]), "unexpected mode")
    print(json.dumps(check(bool(sys.argv[1:])), ensure_ascii=False, allow_nan=False, indent=2))
