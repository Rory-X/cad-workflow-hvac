# ruff: noqa: E402
"""Read-only server boundary, distinct processes. No desktop and no modification requests."""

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
from evidence import args, G, c2, pressures, reader, E, require, sha, fp as fingerprint

INVENTORY, PLAN, LOSS, MATCH = SIDE = tuple(
    "t30_splice_" + x for x in ("inventory", "plan", "pressure", "compare")
)
RESOLVE, INTENT, JOINT = MAIN = ("t30_intent_resolve", "t30_intent_plan", "t30_flow_review")
ARGS = args(G)


@contextmanager
def server(primary, receipt):
    name = "autocad_hvac" if primary else "t30_splice_readonly"
    permitted = MAIN if primary else SIDE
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
        entry["result_sha256"] = fingerprint(v)
        if primary:
            return v
        require(
            v["page_sha256"] == fingerprint({k: x for k, x in v.items() if k != "page_sha256"})
            and v["source_sha256"] == params["expected_sha256"]
            and not any(
                v[k]
                for k in (
                    "can_stage",
                    "executed",
                    "live_read",
                    "engineering_clearance",
                    "selection_verified",
                )
            )
            and v["disk_only"],
            "scope",
        )
        entry["page_sha256"] = v["page_sha256"]
        return v["result"]

    try:
        init = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="splice-offline", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        spec = {v["name"]: v for v in tools}
        require(
            init["serverInfo"]["name"] == name
            and len(spec) == len(tools) == (131 if primary else 4)
            and set(permitted) <= spec.keys(),
            "unexpected service",
        )
        count = sum(bool(t.get("annotations", {}).get("readOnlyHint")) for t in tools)
        require(count == (120 if primary else 4), "permissions changed")
        if primary:
            require(
                fingerprint(spec) == "bb69c0d659cc79a4f0b160989b4b9b87b933c366dd91cb0308e5c4fadd545ae0",
                "parent schema changed",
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
        receipt[name] = dict(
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


def trace():
    cfg = Path.home() / ".codex/config.toml"
    initial = sha(cfg)
    reader.require_parent()
    log = {}
    tests = {}
    cases = {}
    reviews = {}
    with server(True, log) as ask:
        miss = ask(RESOLVE, request="把5F-10风口风量调到750 m³/h")
        require(
            miss["status"] == "needs_choice" and miss["matches"] == 2 and not miss["ticket"],
            "ambiguous",
        )
        for code, lines in [("left", c2(750)), ("both", c2(720, 720)), ("over", c2(765.0001))]:
            items = []
            for line in lines:
                r = ask(RESOLVE, request=line)
                require(r["status"] == "resolved", "identity")
                t = r["ticket"]
                plan = ask(INTENT, dict(ticket=t))
                require(plan["status"] == "projection" and not plan["executed"], "intent")
                items.append(dict(ticket=t, plan_sha256=plan["plan_sha256"]))
            v = ask(JOINT, requests=items)
            require(
                v["field_scope"] == "R27_only"
                and not v["advisory_plan"]["validated_geometry"]
                and not v["executed"],
                "scope",
            )
            reviews[code] = v["review_sha256"]
            cases[code] = ARGS | dict(query=dict(requests=items, review_sha256=v["review_sha256"]))
            if code == "left":
                old = v["advisory_plan"]["plan_sha256"]
    with server(False, log) as ask:
        inv = ask(INVENTORY)
        require(inv["eligible_count"] == 10 and inv["excluded_count"] == 7, "population")
        require(ask(INVENTORY, root="3BE1B")["eligible_count"] == 2, "root")
        for bad in [
            dict(execute=True),
            dict(root="3BEB8"),
            dict(expected_sha256="0" * 64),
            dict(source="CAD_WORKFLOW_ROOT/runs/branch-invalid/work.dwg"),
        ]:
            ask(INVENTORY, reject=True, **bad)
        for code, kw in cases.items():
            tests[code] = ask(PLAN, kw)
        v = tests["left"]
        kw = cases["left"]
        q = kw["query"]
        require(
            v["projected_frame_sha256"]
            == "85b6ec68bced0f2f73788387be03c2d07c0a47ce54d7b2546a23e42e66492016"
            and v["review_sha256"] == reviews["left"]
            and v["original_topology_plan_sha256"] == old
            and not v["executed"]
            and v["validated_geometry"],
            "left match",
        )
        require(
            tests["over"]["state"] == "blocked"
            and not tests["over"]["plan_sha256"]
            and len(tests["both"]["removed"]) == 8,
            "limits",
        )
        z = cases["both"]["query"]
        require(
            ask(PLAN, cases["both"], query=z | dict(requests=z["requests"][::-1])) == tests["both"],
            "order",
        )
        for bad in [
            dict(execute=True),
            dict(observed={}),
            dict(review_sha256="b" * 64),
            dict(requests=q["requests"] * 2),
            dict(policy="always"),
            dict(shrink=0),
            dict(step_m3h=True),
            dict(criteria={}),
            dict(limits=dict(min_run_mm=0)),
        ]:
            ask(PLAN, kw, query=q | bad, reject=True)
        ask(PLAN, kw, confirm=True, reject=True)
        wall = dict(
            basis_id="SIM",
            clearance_mm=20,
            insulation_mm=30,
            boxes=[dict(id="COLUMN", min_mm=[6105000, -100460, 2950], max_mm=[6105010, -100450, 3050])],
        )
        denied = ask(PLAN, kw, query=q | dict(limits=dict(obstacles=wall)))
        require(
            denied["state"] == "obstacle_blocked"
            and not denied["plan_sha256"]
            and denied["obstacles"]["blocked"],
            "obstruction",
        )
        tests["obstacle"] = denied["obstacles"]
        packet = pressures(v)
        sample = ask(LOSS, kw, packet=packet)
        require(
            sample["status"] == "missing_paths"
            and sample["full_max_pa"] is None
            and sample["margin_pa"] is None,
            "no made up losses",
        )
        tests["missing_pressure"] = sample
        for bad in [
            dict(plan_sha256=old),
            dict(plan_sha256=reviews["left"]),
            dict(parts={"3BEB8:2>1": dict(source_id="SIM", pa=0)}),
            dict(operating_m3h=1424),
        ]:
            ask(LOSS, kw, reject=True, packet=packet | bad)
        opt = kw | dict(
            plan_sha256=v["plan_sha256"],
            same_lineage=True,
            candidate=G,
            candidate_sha256=kw["expected_sha256"],
        )
        for bad in [
            dict(same_lineage=1),
            dict(same_lineage=False),
            dict(observed={}),
            dict(plan_sha256=old),
            dict(candidate_sha256="f" * 64),
        ]:
            ask(MATCH, opt, reject=True, **bad)
        result = ask(MATCH, opt)
        require(
            result["status"] == "unchanged_source"
            and not result["confirmed_output"]
            and not result["supply"]["matches"],
            "unchanged negative",
        )
        tests["original"] = result
    reader.require_parent()
    require(sha(cfg) == initial, "registration")
    return dict(
        passed=True,
        desktop_used=False,
        write_requests=0,
        configuration_unchanged=True,
        servers=log,
        inputs=cases,
        reviews=reviews,
        results=tests,
    )


if __name__ == "__main__":
    require(len(sys.argv) == 1, "arguments")
    print(json.dumps(trace(), ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2))
