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
from evidence import copies, windows, reader, E, require, sha, fp as fingerprint, SHEETS, timeline

INV, TRACE, ROUTE, FCU, PAIR, MATCH = SIDE = tuple(
    "t30_hydro_" + x for x in ("inventory", "trace", "path", "fcu", "pair", "compare")
)
RAW, WATER, WIND = MAIN = ("t30_resave_read", "t30_resave_water", "t30_circuit_trace")


@contextmanager
def server(primary, receipt):
    name = "autocad_hvac" if primary else "t30_hydronet_readonly"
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
                line = q.get(timeout=360)
                require(line, "server quit " + str(diagnostics))
                r = json.loads(line)
                if "id" not in r:
                    continue
                require(r["id"] == seq and "result" in r, "invalid RPC reply")
                return r["result"]

    def ask(tool, params, *, reject=False, **kw):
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
                    "complete_network",
                    "water_connection_proved",
                    "can_repair",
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
                clientInfo=dict(name="hydronet-offline", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        spec = {v["name"]: v for v in tools}
        require(
            init["serverInfo"]["name"] == name
            and len(spec) == len(tools) == (131 if primary else 6)
            and set(permitted) <= spec.keys(),
            "unexpected service",
        )
        count = sum(bool(t.get("annotations", {}).get("readOnlyHint")) for t in tools)
        require(count == (120 if primary else 6), "permissions changed")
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
    files = copies()
    a, b, c = files
    before = timeline(files)
    cfg = Path.home() / ".codex/config.toml"
    initial = sha(cfg)
    reader.require_parent()
    log = {}
    x = {}
    fourth = windows(*SHEETS[3])
    wind = "56886"
    water = "564C9"
    with server(True, log) as ask:
        records = ask(RAW, c, handles=[wind, water, "46018", "460D2", "460D3", "5644B", "49803"])
        out = ask(WIND, c, handle=wind, view="discrepancies")
        pipe = ask(WATER, c, handle=water)
        require(
            records["items"][-1]["status"] == "rejected" and out["items"][0]["sum_minus_duct"] == 99,
            "original evidence",
        )
        x.update(raw=records, air=out, water=pipe)
    with server(False, log) as ask:
        old = ask(INV, b)
        inv = ask(INV, c)
        x["summary"] = inv
        require(
            inv["summary"] == old["summary"] and inv["summary"]["rigid_pairs"] == 1939, "population"
        )
        for name in (
            "mixed",
            "offsets",
            "unread",
            "valve_review",
            "titles",
            "boundaries",
            "end_review",
        ):
            x[name] = ask(INV, c, view=name, limit=32)
        require(
            x["mixed"]["matched"] == 5
            and x["valve_review"]["matched"] == 24
            and x["offsets"]["matched"] == 2
            and x["end_review"]["matched"] == 153,
            "issues",
        )
        q = ask(PAIR, c, **fourth, limit=32)
        small = ask(PAIR, c, **fourth, limit=7)
        tail = ask(PAIR, c, **fourth, offset=small["next_offset"], limit=9)
        require(
            q["pair_sha256"] == small["pair_sha256"] == tail["pair_sha256"]
            and small["items"] + tail["items"] == q["items"]
            and q["matched"] == 16
            and not tail["next_offset"],
            "pagination",
        )
        x["fourth"] = q
        lin = ask(PAIR, c, **fourth, view="reference_lines", limit=3)
        require(
            lin["matched"] == 681
            and lin["ordered_set_sha256"] == q["summary"]["evidence"]["lines"]["links_sha256"],
            "registration",
        )
        x["lines"] = lin
        match = next(i for i in q["items"] if i["air_handle"] == wind)
        require(
            match["water_handle"] == water
            and match["air"]["differences"] == out["items"]
            and match["air"]["circuit_sha256"] == out["circuit_sha256"],
            "air proof",
        )
        diff = next(v for v in match["field_comparisons"] if v["field"] == "EquParm_Refri")
        require(
            [diff["air_raw"], diff["water_raw"]]
            == [v["record"]["fields"]["EquParm_Refri"] for v in records["items"][:2]]
            == ["10800", "600.00"],
            "raw values",
        )
        unit = ask(FCU, c, fcu=water)
        x["unit"] = unit
        supply = unit["slots"]["2"]
        require(
            supply["nearest"][0]["pipe"] == pipe["candidates"]["2"]["nearest"][0]["pipe"] == "46018"
            and supply["evidence"] == "one_aux_plus_xyz"
            and not supply["root_candidate"],
            "candidate grade",
        )
        for h in ("56408", "56541"):
            y = ask(FCU, c, fcu=h)
            require(
                y["offset_pattern"] and not any(v["local_span"] for v in y["slots"].values()),
                "do not snap",
            )
            x[h] = y
        f = ask(TRACE, c, handle="46018", view="links")
        x["links"] = f
        digest = f["summary"]["component_sha256"]
        require(f["matched"] == 4 and digest == supply["nearest"][0]["component_sha256"], "membership")
        for v in (
            "members",
            "ends",
            "issues",
            "fcus",
            "valves",
            "device_refs",
            "annotations",
            "auxiliary",
        ):
            ask(TRACE, c, handle="46018", view=v)
        opts = dict(component_sha256=digest, from_fitting="460D2", to_fitting="5644B")
        path = ask(ROUTE, c, **opts)
        x["path"] = path
        require(
            path["handles"] == supply["local_span"]["handles"]
            and path["axis_sum"] == supply["local_span"]["axis_sum"]
            and not path["flow_direction_verified"],
            "route",
        )
        rev = ask(ROUTE, c, component_sha256=digest, from_fitting="5644B", to_fitting="460D2")
        require(rev["handles"] == path["handles"][::-1], "reverse order")
        ask(ROUTE, b, reject=True, **opts)
        bad = ask(TRACE, c, handle="48D23")
        require("mixed_service" in bad["summary"]["blocking"], "cross service")
        ask(
            ROUTE,
            c,
            component_sha256=bad["summary"]["component_sha256"],
            from_fitting="48D23",
            to_fitting="48D23",
            reject=True,
        )
        for bad in [
            dict(to_fitting="4601E"),
            dict(component_sha256="0" * 64),
            dict(to_fitting="46018"),
            dict(approve=True),
        ]:
            ask(ROUTE, c | opts, reject=True, **bad)
        for bad in [
            dict(expected_sha256=b["expected_sha256"]),
            dict(source="CAD_WORKFLOW_ROOT/runs/branch-disabled/work.dwg"),
            dict(source="CAD_WORKFLOW_ROOT/inbox/../outside.dwg"),
            dict(execute=False),
            dict(offset=True),
            dict(limit=33),
            dict(view="unread", offset=1),
            dict(expected_sha256=c["expected_sha256"].upper()),
        ]:
            ask(INV, c, reject=True, **bad)
        for bad in [
            dict(water_area=windows(*SHEETS[2])["water_area"]),
            dict(air_area={"bounds": [0, 0, 1000, 2000]}),
            dict(reference_layer="not-a-layer"),
            dict(air_area=fourth["air_area"] | dict(shift=[1, 2])),
            dict(air_area=fourth["air_area"] | dict(title_handle="5D12C")),
            dict(observed={}),
        ]:
            ask(PAIR, c | fourth, reject=True, **bad)
        ask(FCU, c, reject=True, fcu="49803")
        ask(FCU, c, reject=True, fcu=water, repair=True)
        ask(TRACE, c, reject=True, handle=wind)
        pair = b | dict(candidate=c["source"], candidate_sha256=c["expected_sha256"], same_lineage=True)
        for bad in [
            dict(same_lineage=False),
            dict(same_lineage=1),
            dict(view="changed", focus="46018"),
            dict(candidate_sha256=b["expected_sha256"]),
        ]:
            ask(MATCH, pair, reject=True, **bad)
        different = ask(MATCH, pair)
        require(
            different["summary"]["changed"] == 0
            and different["summary"]["different_record_bytes"] > 0
            and not different["verified_equivalence"],
            "save bytes",
        )
        x["saved_pair"] = different
    reader.require_parent()
    require(before == timeline(copies()) and sha(cfg) == initial, "copy changed")
    return dict(
        passed=True,
        desktop_used=False,
        write_requests=0,
        configuration_unchanged=True,
        servers=log,
        results=x,
    )


if __name__ == "__main__":
    print(json.dumps(trace(), ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2))
