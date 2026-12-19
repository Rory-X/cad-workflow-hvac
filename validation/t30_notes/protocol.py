import os
# ruff: noqa: E402
"""Bound stdio client. Only the six read-only names; standalone or freshly registered stdio, never desktop."""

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
CLI = (HERE.parent if DEV else E / "tools") / "t30_notes/reader.py"
ORIG = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
SAVED = "3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654"
A = E / "runs/verify-gz-8105529f4ed6/Full.dwg"
B = E / "runs/verify-recovered-3a2d6077cb54/Recovered.dwg"
C = E / "runs/GZ-Recovered/示例项目综合办公楼-恢复版.dwg"
NEW = "cb0168dfcb024701209a89540a6731c3c04961f4ad860a322fd4d2a9e3444f24"
INV, FIND, LINKS, SHEET, EQUIP, PAIR = TOOLS = tuple(
    "t30_notes_" + k for k in ("inventory", "find", "links", "schedule", "equipment", "compare")
)


def copies():
    require(
        sys.argv[1:] == ["--copies", ORIG, SAVED, NEW]
        and sha(A) == ORIG
        and sha(B) == sha(C.with_suffix(".bak")) == SAVED
        and sha(C) == NEW,
        "explicit validated copies required",
    )
    return [dict(source=p.as_posix(), expected_sha256=h) for p, h in ((A, ORIG), (B, SAVED), (C, NEW))]


def test(registered=False):
    a, b, c = copies()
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

    def ask(name, params, reject=False, **kwargs):
        require(name in TOOLS, "not allowed")
        r = rpc("tools/call", dict(name=name, arguments=params | kwargs))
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
                clientInfo=dict(name="notes-audit", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        if registered:
            require(
                len(tools) == len({v["name"] for v in tools}) == 131
                and sum(v["annotations"]["readOnlyHint"] for v in tools) == 120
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
                and fingerprint(
                    {
                        v["name"]: v
                        for v in tools
                        if v["name"] not in TOOLS
                        and v["name"]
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
                == "f8eaff5a4ed1b21b9730759b41aa1dd8db4a7d058d4adb61aaffdbd656e72e8a",
                "unexpected parent service",
            )
            tools = [v for v in tools if v["name"] in TOOLS]
        spec = {t["name"]: t for t in tools}
        require(
            fingerprint(spec) == "c1abbac075bce22ee4bc84d6fa4c45b1089cf61a2878b362102a99c94fa87486",
            "changed notes schema",
        )
        require(
            init["serverInfo"]["name"] == ("autocad_hvac" if registered else "t30_notes_readonly")
            and len(tools) == len(spec) == 6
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
        for bad in (
            dict(execute=True),
            dict(limit=True),
            dict(offset=-1),
            dict(limit=33),
            dict(expected_sha256=NEW.upper()),
            dict(expected_sha256=ORIG),
            dict(source="h13-04"),
            dict(source="CAD_WORKFLOW_ROOT/inbox/../runs/x.dwg"),
        ):
            ask(INV, c, True, **bad)
        saved = ask(INV, c, limit=2)
        require(
            saved["matched"] == 162
            and saved["summary"]["supplemental_evidence"] == 1301
            and saved["next_offset"] == 2,
            "supplemental coverage",
        )
        require(
            ask(FIND, c, focus="569df")["items"][0]["literals"] == ["方形散流器\r\n360×360\r\n共4个"],
            "UTF16",
        )
        require(ask(FIND, c, kind="TCH_TEXT", scope="definition")["matched"] == 5, "scope")
        require(ask(FIND, c, contains="BPT15-33H45")["matched"] > 0, "needle")
        for args in (
            dict(contains=""),
            dict(kind="TEXT"),
            dict(focus="0001"),
            dict(focus="569DF", offset=1),
            dict(contains="x" * 97),
        ):
            ask(FIND, c, True, **args)
        lk = ask(LINKS, c, focus="5613D")
        require(
            [x["target"] for x in lk["items"]] == ["45A6E", "45A6D", "45A6C"]
            and all(x["status"] == "outgoing_only" for x in lk["items"]),
            "reference slots",
        )
        require(ask(LINKS, c, relation="dimension", focus="45A6E")["matched"] > 0, "reverse")
        require(
            ask(LINKS, c, relation="equipment", focus="48F12")["items"][0]["pipe_port_slots"] == ["1"],
            "port reference",
        )
        ask(LINKS, c, True, focus="569DF")
        ask(LINKS, c, True, focus="48F12", relation="dimension")
        require(
            ask(SHEET, c, contains="风机盘管")["matched"] == 4
            and ask(SHEET, c, offset=112)["items"][0]["serial"] == "113",
            "sheets",
        )
        ask(SHEET, c, True, serial=True)
        ask(SHEET, c, True, sheet="5613D")
        fan = ask(EQUIP, c, sheet="5DA45", serial=15)
        require(
            fan["single_flow_token"] == "531920"
            and fan["matched"] == 4
            and not fan["ratings_verified"]
            and not fan["quantity_verified"],
            "fan",
        )
        fcu = ask(EQUIP, c, sheet="5DA45", serial=18, offset=70)
        require(
            fcu["matched"] == 72
            and fcu["groups_count"] == 10
            and fcu["declared_slot4_count"] == 36
            and fcu["raw_flow_summary"]["EquParm_AirCap_Mid"]["observed"] == {"1652": 50, "1530": 22}
            and len(fcu["items"]) == 2,
            "fcu",
        )
        ask(EQUIP, c, True, sheet="5DA45", serial=21)
        ask(EQUIP, c, True, sheet="5DA45", serial=59)
        require(
            ask(EQUIP, c, sheet="5DA45", serial=11)["s4_only_candidates"]["records"] == 20,
            "S4 is not S5",
        )
        ask(EQUIP, c, True, sheet="5DA41", serial=1)
        search = dict(
            source=b["source"],
            source_sha256=SAVED,
            candidate=c["source"],
            candidate_sha256=NEW,
            same_lineage=True,
        )
        for bad in (
            dict(same_lineage=False),
            dict(same_lineage=1),
            dict(candidate_sha256=SAVED),
            dict(candidate_sha256=ORIG),
        ):
            ask(PAIR, search, True, **bad)
        x = ask(PAIR, search)
        require(
            x["counts"] == {"matching_projection": 1301, "unverified": 154}
            and x["raw_changed"] == 1455
            and x["matched"] == 0
            and not x["verified_equivalence"]
            and not x["prior_plan_usable"],
            "saved pair",
        )
        require(
            ask(PAIR, search, view="all", focus="5da41")["items"][0]["result"] == "matching_projection",
            "focus",
        )
        y = ask(PAIR, search, source=a["source"], source_sha256=ORIG, view="unverified", limit=1)
        require(
            y["matched"] == 158 and y["counts"] == {"matching_projection": 1297, "unverified": 158},
            "source comparison",
        )
        require(ask(FIND, a, focus="5FA26")["items"][0]["state"] == "rejected", "marker guard")
        require(ask(INV, c, limit=2)["page_sha256"] == saved["page_sha256"], "repeat")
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
            saved_pair=x,
            source_pair=y,
        )
    finally:
        p.stdin.close()
        p.wait(timeout=30)


if __name__ == "__main__":
    registered = sys.argv[1:2] == ["--registered"]
    if registered:
        sys.argv.pop(1)
    print(json.dumps(test(registered), ensure_ascii=False, allow_nan=False, indent=2))
