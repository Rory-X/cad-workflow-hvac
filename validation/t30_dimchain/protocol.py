import os
# ruff: noqa: E402
"""Bound stdio client. Offline coordinate companion, four read-only tools only. No desktop."""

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

DEV = HERE.name == "test"
PY = [sys.executable, "-I", "-B", "-X", "utf8"]
CLI = (HERE.parent if DEV else E / "tools") / "t30_dimchain/reader.py"
ORIG = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
SAVED = "3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654"
A = E / "runs/verify-gz-8105529f4ed6/Full.dwg"
B = E / "runs/verify-recovered-3a2d6077cb54/Recovered.dwg"
C = E / "runs/GZ-Recovered/示例项目综合办公楼-恢复版.dwg"
NEW = "cb0168dfcb024701209a89540a6731c3c04961f4ad860a322fd4d2a9e3444f24"
FIND, READ, TERMINAL, PAIR = TOOLS = tuple(
    "t30_dimchain_" + t for t in ("find", "read", "terminal", "compare")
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

        app = tomllib.loads(cfg.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
        cmd = PY + [str(E / "tools/server.py")]
        require(cmd == [app["command"], *app["args"]], "configured command")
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
                    "association_verified",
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
                clientInfo=dict(name="dimchain-qa", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        if registered:
            require(
                len(tools) == 131
                and len({v["name"] for v in tools}) == 131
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
                == "9718694df51e8c4c1ff3890f55939d5094a4b843e592ff854b0cfaa22ab4ac47",
                "service drift",
            )
            tools = [v for v in tools if v["name"] in TOOLS]
        spec = {t["name"]: t for t in tools}
        require(
            fingerprint(spec) == "7f5ffe121c08ca13ace2f4034973657c963cf3303a152e6c1d5dea9367cf49db",
            "dimchain schema",
        )
        require(
            init["serverInfo"]["name"] == ("autocad_hvac" if registered else "t30_dimchain_readonly")
            and len(tools) == len(spec) == 4
            and set(spec) == set(TOOLS),
            "wrong service",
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
        for bad in [
            dict(offset=-1),
            dict(view="invalid"),
            dict(limit=True),
            dict(limit=33),
            dict(expected_sha256=NEW),
            dict(scope="all", area={"bounds": [1, 1, 3, 3]}),
            dict(source="SampleProject"),
            dict(execute=True),
        ]:
            ask(FIND, a, True, **bad)
        data = ask(FIND, a, limit=2)
        require(
            data["matched"] == 140
            and data["next_offset"] == 2
            and data["inventory_before_filter"]["model"]["pairs"] == 172,
            "actual model",
        )
        require(
            ask(FIND, a, scope="definition")["matched"] == 18
            and ask(FIND, a, view="unpaired")["matched"] == 36,
            "no duplication",
        )
        require(
            ask(FIND, a, view="explicit")["matched"] == 5
            and ask(FIND, a, view="explicit", scope="definition")["matched"] == 2,
            "explicit scope",
        )
        require(
            ask(FIND, a, area={"bounds": [443566, 443933, 443567, 443934]})["items"][0]["handle"]
            == "57150",
            "xy window",
        )
        require(ask(FIND, a, view="text", contains="方形散流器")["matched"] > 0, "unicode")
        for args in (
            dict(contains=""),
            dict(contains="b" * 97),
            dict(area={"bounds": [2, 0, 1, 3]}),
            dict(area={"bounds": [1, 2, 3, 4], "command": "x"}),
        ):
            ask(FIND, a, True, **args)
        t = ask(READ, a, handle="57150")["item"]
        require(
            t["segments"][0]["terminal_pair"] == ["24DF6", "24DF8"]
            and t["segments"][0]["literal"] == "4800"
            and t["segments"][0]["stored_interval"] == 5200
            and t["attachment_indices"] == [4, 5, 6, 3, 2, 1, 0],
            "original order",
        )
        x = ask(READ, a, handle="579cb")["item"]
        require(
            [v["literal"] for v in x["segments"]] == [None, "4680", None, "3800", None, "4800", None],
            "sparse",
        )
        y = ask(READ, a, handle="572C1")["item"]
        require(
            y["segments"][0]["terminal_pair"] is None
            and y["segments"][0]["interval_minus_literal"] == 1.456253,
            "no fill",
        )
        require(ask(READ, a, handle="5FA26")["item"]["alternate_header"], "explicit header")
        look = ask(TERMINAL, a, terminal="24DF8")
        require(
            any(v["dimension"]["handle"] == "57150" and v["index0"] == 1 for v in look["items"]),
            "reverse",
        )
        ask(READ, a, True, handle="24DF8")
        ask(READ, a, True, handle="0000")
        ask(TERMINAL, a, True, terminal="57150")
        ask(READ, a, True, handle="1;save")
        current = ask(READ, c, handle="57150")["item"]
        require(
            current["anchor"] == t["anchor"]
            and current["literals"] == t["literals"]
            and current["segments"] is None
            and current["points_xy"] is None
            and current["attachment_indices"] is None,
            "no fabricated transfer",
        )
        require(
            ask(FIND, c, view="anchor_only")["matched"] == 140
            and ask(FIND, c, view="unpaired")["matched"] == 0,
            "saved shape",
        )
        require(ask(TERMINAL, c, terminal="24DF8")["anchor_only"], "start only")
        pair = dict(
            source=a["source"],
            source_sha256=ORIG,
            candidate=c["source"],
            candidate_sha256=NEW,
            same_lineage=True,
        )
        for bad in (
            dict(same_lineage=False),
            dict(same_lineage=1),
            dict(candidate_sha256=ORIG),
            dict(source_sha256=SAVED),
        ):
            ask(PAIR, pair, True, **bad)
        original = ask(PAIR, pair)
        require(
            original["by_state"] == {"same_selected_fields": 1241}
            and original["matched"] == 0
            and not original["intervals_compared"]
            and not original["prior_plan_usable"]
            and not original["verified_equivalence"],
            "comparable only",
        )
        require(ask(PAIR, pair, only_changes=False, offset=1240)["next_offset"] is None, "last page")
        saved = ask(PAIR, pair, source=b["source"], source_sha256=SAVED)
        require(
            saved["by_state"] == {"same_selected_fields": 1241} and not saved["intervals_compared"],
            "saved pair",
        )
        require(ask(READ, c, handle="57150")["item"] == current, "cache drift")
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
            saved_pair=saved,
            source_pair=original,
        )
    finally:
        p.stdin.close()
        p.wait(timeout=30)


if __name__ == "__main__":
    registered = sys.argv[1:2] == ["--registered"]
    if registered:
        sys.argv.pop(1)
    print(json.dumps(test(registered), ensure_ascii=False, allow_nan=False, indent=2))
