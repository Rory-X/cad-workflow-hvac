import os
# ruff: noqa: E402
"""Bound stdio client. Only the five read-only names, no registered CAD connection or Desktop calls."""

from pathlib import Path
from collections import Counter
import queue
import threading
import sys
import json
import subprocess

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))
from t30_local.model import fingerprint
from eng import require
from hvac_stage.store import sha

DEV = HERE.name == "tests"
PY = [sys.executable, "-I", "-B", "-X", "utf8"]
CLI = (HERE.parent if DEV else E / "tools") / "t30_circuit/reader.py"
PINS = {
    "h13-03": "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
    "h13-04": "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482",
    "gz-5f-h10": "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397",
    "air-a": "3919a7a042abb6eef47a86c41d13fc5cb42d32e95c230b170a1f2b0948e0d3d1",
    "air-b": "95c0657750092e068cddc6778fabdd03e171a4da26091ce3f67c192dc4754227",
}
ORIG = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
SAVED = "3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654"
A = E / "runs/verify-gz-8105529f4ed6/Full.dwg"
B = E / "runs/verify-recovered-3a2d6077cb54/Recovered.dwg"
FIX = dict(source="h13-04", expected_sha256=PINS["h13-04"])
FLOOR = dict(source="gz-5f-h10", expected_sha256=PINS["gz-5f-h10"])
INV, TRACE, PATH, FLOW, PAIR = TOOLS = tuple(
    "t30_circuit_" + k for k in ("inventory", "trace", "path", "forecast", "transfer")
)


def copies():
    require(
        sys.argv[1:] == ["--copies", ORIG, SAVED]
        and not A.samefile(B)
        and sha(A) == ORIG
        and sha(B) == SAVED,
        "explicit validated pair required",
    )
    return dict(source=A.as_posix(), expected_sha256=ORIG), dict(
        source=B.as_posix(), expected_sha256=SAVED
    )


def test(registered=False):
    a, b = copies()
    cfg = Path.home() / ".codex/config.toml"
    key = sha(cfg)
    cmd = PY + [str(CLI), "--stdio"]
    if registered:
        import tomllib

        config = tomllib.loads(cfg.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
        cmd = PY + [str(E / "tools/server.py")]
        require(cmd == [config["command"], *config["args"]], "configuration drift")
    p = subprocess.Popen(
        cmd,
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    inbox = queue.Queue()
    errors = []
    seq = 0
    log = []

    def read():
        for line in p.stdout:
            inbox.put(line)
        inbox.put(None)

    def drain():
        for v in p.stderr:
            if len(errors) < 4:
                errors.append(v.decode("utf8", "replace")[:240])

    for fn in read, drain:
        threading.Thread(target=fn, daemon=True).start()

    def rpc(method, args, notice=False):
        nonlocal seq
        seq += 1
        d = dict(jsonrpc="2.0", method=method, params=args)
        if not notice:
            d["id"] = seq
        p.stdin.write((json.dumps(d, allow_nan=False) + "\n").encode())
        p.stdin.flush()
        if notice:
            return
        while True:
            raw = inbox.get(timeout=320)
            require(raw, "server terminated " + str(errors))
            q = json.loads(raw)
            if "id" not in q:
                continue
            require(q["id"] == seq and "result" in q, "rpc failure")
            return q["result"]

    def ask(name, scope, reject=False, **kwargs):
        require(name in TOOLS, "not allowed")
        r = rpc("tools/call", dict(name=name, arguments=scope | kwargs))
        bad = bool(r.get("isError"))
        require(bad == reject, (seq, name, str(r.get("content"))[:205]))
        if reject:
            log.append(dict(name=name, rejected=True))
            return
        v = r.get("structuredContent") or json.loads(r["content"][0]["text"])
        require(
            v["disk_only"]
            and all(
                v[k] is False
                for k in [
                    "can_write",
                    "can_repair",
                    "can_stage",
                    "host_verified",
                    "engineering_clearance",
                    "connection_proved",
                    "live_read",
                    "complete_network",
                ]
            ),
            "permission drift",
        )
        require(
            v["page_sha256"] == fingerprint({k: x for k, x in v.items() if k != "page_sha256"}),
            "page hash",
        )
        log.append(dict(name=name, rejected=False, page_sha256=v["page_sha256"]))
        return v

    try:
        init = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="circuit-audit", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        if registered:
            require(
                init["serverInfo"]["name"] == "autocad_hvac"
                and len(tools) == 131
                and len({t["name"] for t in tools}) == 131
                and sum(not t["annotations"]["readOnlyHint"] for t in tools) == 11
                and fingerprint(
                    {
                        v["name"]: v
                        for v in tools
                        if v["name"]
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
                == "9718694df51e8c4c1ff3890f55939d5094a4b843e592ff854b0cfaa22ab4ac47"
                and fingerprint({t["name"]: t for t in tools if t["name"].startswith("t30_notes_")})
                == "c1abbac075bce22ee4bc84d6fa4c45b1089cf61a2878b362102a99c94fa87486",
                "wrong registered app",
            )
            tools = [t for t in tools if t["name"] in TOOLS]
        spec = {t["name"]: t for t in tools}
        require(
            init["serverInfo"]["name"] == ("autocad_hvac" if registered else "t30_circuit_readonly")
            and len(tools) == len(spec) == 5
            and set(spec) == set(TOOLS),
            "wrong application",
        )
        require(
            all(
                t["annotations"]["readOnlyHint"]
                and not t["annotations"]["openWorldHint"]
                and not t["annotations"]["destructiveHint"]
                and t["inputSchema"]["additionalProperties"] is False
                for t in tools
            ),
            "not closed",
        )
        for name in TOOLS:
            ask(name, {}, True, execute=True)
        for args in [
            dict(offset=-1),
            dict(limit=True),
            dict(limit=33),
            dict(view="bad"),
            dict(source="D:/wrong.dwg"),
            dict(expected_sha256="0" * 64),
            dict(expected_sha256="A" * 64),
            dict(tag=""),
            dict(area={"bounds": [4, 4, 1, 1]}),
        ]:
            ask(INV, FIX, True, **args)
        for h in ["000137", "137.0", "BAD0", "1Z", ""]:
            ask(TRACE, FIX, True, handle=h)
        idx = ask(INV, FIX)
        require(idx["matched"] == 1, "one fcu")
        f = idx["items"][0]["handle"]
        token = idx["items"][0]["circuit_sha256"]
        u = ask(TRACE, FIX, handle=f, view="outlets")
        require(len(u["items"]) == 3 and u["summary"]["conditional_terminal_sum"] == 2000, "outlets")
        c = ask(TRACE, FIX, handle="142")
        require(c["circuit_sha256"] == token, "member binding")
        for view in (
            "links",
            "members",
            "boundary",
            "associations",
            "ducts",
            "tees",
            "orientation",
            "discrepancies",
            "blocking",
            "warnings",
        ):
            ask(TRACE, FIX, handle="1d8", view=view)
        item = dict(from_handle="142", to_handle="1F1", circuit_sha256=token)
        chain = ask(PATH, FIX, **item, limit=32)
        require(
            chain["items"][0]["handle"] == "1E5" and chain["items"][-1]["handle"] == "1E4",
            "wrong leaf chain",
        )
        ask(PATH, FIX, True, **(item | dict(to_handle="142")))
        ask(PATH, FIX, True, **(item | dict(circuit_sha256="0" * 64)))
        request = dict(
            fcu=f, circuit_sha256=token, policy="change_outlets", changes={"142": 750, "143": 750}
        )
        multi = ask(FLOW, FIX, **request)
        require(
            multi["sum_after"] == 2000 and "1D8" in multi["unchanged_ducts"],
            "cancelled changes should not rewrite common duct",
        )
        for bad in [
            dict(changes={"137": 2}),
            dict(changes={}),
            dict(changes={"142": True}),
            dict(changes={"142": 0}),
            dict(changes={"142": -2}),
            dict(changes={"142": "100"}),
            dict(changes={"142": 666.1234567}),
            dict(changes={"142": 800}),
            dict(changes={"1F1": 1, "1f1": 2}),
            dict(circuit_sha256="1" * 64),
            dict(fcu="1D8"),
            dict(policy="retain_ducts"),
            dict(policy="other"),
            dict(allow_write=True),
            dict(include_xy_only="true"),
        ]:
            ask(FLOW, FIX, True, **(request | bad))
        floor = ask(TRACE, FLOOR, handle="3BE7F")
        opts = dict(
            fcu="3BE2B",
            circuit_sha256=floor["circuit_sha256"],
            policy="change_outlets",
            changes={"3BE7F": 1050},
        )
        ask(FLOW, FLOOR, True, **opts)
        ask(FLOW, FLOOR, **opts, include_xy_only=True)
        ask(
            PATH,
            FLOOR,
            True,
            from_handle="3BE7F",
            to_handle="3BE34",
            circuit_sha256=floor["circuit_sha256"],
        )
        old = ask(INV, a, view="r27_difference", limit=2)
        new = ask(INV, b, view="r27_difference", limit=2)
        require(old["matched"] == new["matched"] == 5, "wrong difference set")
        for v in (
            "components",
            "boundary",
            "rigid_gap",
            "section_difference",
            "outlet_conflict",
            "service_conflict",
            "outlets",
            "unresolved",
        ):
            ask(INV, b, view=v, limit=8)
        nextpage = ask(INV, b, view="r27_difference", offset=new["next_offset"])
        require(
            nextpage["ordered_set_sha256"] == new["ordered_set_sha256"] and len(nextpage["items"]) == 3,
            "page drift",
        )
        scope = ask(
            INV,
            b,
            view="r27_difference",
            area=dict(title="四层空调风系统平面图", relative_box=[-50000, 0, 50000, 40000]),
            tag="FP-204",
        )
        require(scope["matched"] == 5, "window drift")
        q = ask(TRACE, a, handle="24ECB")
        r = ask(TRACE, b, handle="24ECB", view="discrepancies")
        require(
            q["circuit_sha256"] != r["circuit_sha256"] and r["items"][0]["sum_minus_duct"] == 99,
            "version lock",
        )
        z = dict(fcu="56886", circuit_sha256=r["circuit_sha256"])
        v1 = ask(FLOW, b, **z, policy="retain_outlets")
        v2 = ask(FLOW, b, **z, policy="retain_ducts")
        require(
            [i["after"] for i in v1["fields"]] == [1533]
            and [i["after"] for i in v2["fields"]] == [717, 717],
            "comparison",
        )
        ask(FLOW, a, True, **z, policy="retain_ducts")
        ask(FLOW, b, True, **z, policy="change_outlets", changes={"24ECB": 717})
        ask(
            PATH,
            b,
            True,
            from_handle="24121",
            to_handle="24124",
            circuit_sha256=ask(TRACE, b, handle="24121")["circuit_sha256"],
        )
        link = dict(
            source=a["source"],
            candidate=b["source"],
            source_sha256=ORIG,
            candidate_sha256=SAVED,
            same_lineage=True,
            handle="24ECB",
            circuit_sha256=q["circuit_sha256"],
        )
        for bad in [
            dict(same_lineage=False),
            dict(same_lineage=1),
            dict(candidate_sha256=ORIG),
            dict(handle="BAD0"),
            dict(circuit_sha256=r["circuit_sha256"]),
        ]:
            ask(PAIR, link, True, **bad)
        x = ask(PAIR, link)
        require(
            x["same_projection"] and not x["verified_equivalence"] and not x["prior_plan_usable"],
            "transfer not scoped",
        )
        copies()
        require(sha(cfg) == key and p.poll() is None and not errors, "unexpected state: " + str(errors))
        return dict(
            passed=True,
            read_only=True,
            desktop_used=False,
            write_requests=0,
            configuration_unchanged=True,
            server=init["serverInfo"]["name"],
            tools=list(TOOLS),
            schemas_sha256=fingerprint(spec),
            calls=log,
            expected_rejections=sum(v["rejected"] for v in log),
            accepted_by_tool=dict(Counter(v["name"] for v in log if not v["rejected"])),
            transfer=x,
        )
    finally:
        p.stdin.close()
        p.wait(timeout=30)


if __name__ == "__main__":
    reg = sys.argv[1:2] == ["--registered"]
    if reg:
        sys.argv.pop(1)
    print(json.dumps(test(reg), ensure_ascii=False, allow_nan=False, indent=2))
