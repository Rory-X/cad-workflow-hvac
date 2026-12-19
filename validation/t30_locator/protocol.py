import os
# ruff: noqa: E402
"""Fresh stdio MCP protocol verification for t30_locator_readonly. Zero CAD, zero mutations."""

from contextlib import contextmanager
from collections import Counter
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))

from eng import require
from t30_local.model import fingerprint as fp
from t30_systems import bind
from t30_locator import reader, g07_ref

TOOLS = (
    "t30_locator_matrix",
    "t30_locator_find",
    "t30_locator_inspect",
    "t30_locator_topology",
    "t30_locator_cosim",
    "t30_locator_g07_ref",
)


def sha_file(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


@contextmanager
def locator_server(receipt):
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(reader.__file__)), "--stdio"]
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
            if len(diagnostics) < 8:
                diagnostics.append(line.decode("utf8", "replace")[:200])

    threads = [threading.Thread(target=fn, daemon=True) for fn in (receive, drain)]
    for th in threads:
        th.start()

    def rpc(method, params, notice=False):
        nonlocal seq
        seq += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not notice:
            msg["id"] = seq
        p.stdin.write((json.dumps(msg, allow_nan=False) + "\n").encode("utf-8"))
        p.stdin.flush()
        if not notice:
            while True:
                line = q.get(timeout=360)
                require(line, "server quit: " + str(diagnostics))
                r = json.loads(line)
                if "id" not in r:
                    continue
                require(r["id"] == seq and "result" in r, "invalid RPC reply")
                return r["result"]

    def ask(tool, arguments=None, *, reject=False):
        require(tool in TOOLS, "unknown tool: " + tool)
        r = rpc("tools/call", dict(name=tool, arguments=arguments or {}))
        is_err = bool(r.get("isError"))
        require(is_err == reject, f"{tool} error mismatch: {str(r.get('content'))[:240]}")
        entry = dict(name=tool, rejected=reject)
        log.append(entry)
        if reject:
            return None
        v = r.get("structuredContent") or json.loads(r["content"][0]["text"])
        require(
            v["disk_only"] is True
            and v["can_write"] is False
            and v["executed"] is False
            and v["can_stage"] is False
            and v["can_repair"] is False
            and v["live_read"] is False
            and v["engineering_clearance"] is False
            and v["page_sha256"] == fp({k: x for k, x in v.items() if k != "page_sha256"}),
            "scope or page_sha256 check failed",
        )
        entry["page_sha256"] = v["page_sha256"]
        return v["result"]

    try:
        init = rpc(
            "initialize",
            dict(
                protocolVersion="2025-03-26",
                capabilities={},
                clientInfo=dict(name="t30-locator-protocol", version="1"),
            ),
        )
        rpc("notifications/initialized", {}, True)
        tools = rpc("tools/list", {})["tools"]
        spec = {t["name"]: t for t in tools}
        require(
            init["serverInfo"]["name"] == "t30_locator_readonly"
            and set(spec) == set(TOOLS)
            and len(tools) == 6,
            "unexpected server tools",
        )
        for name in TOOLS:
            a = spec[name]["annotations"]
            require(
                a["readOnlyHint"] is True
                and a["destructiveHint"] is False
                and a["openWorldHint"] is False
                and spec[name]["inputSchema"]["additionalProperties"] is False,
                "invalid tool annotations or open schema: " + name,
            )
        yield ask
        require(p.poll() is None, "server exited early")
        receipt.update(
            server=init["serverInfo"]["name"],
            tools_count=len(tools),
            schema_sha256=fp(spec),
            calls=log,
            accepted=dict(Counter(c["name"] for c in log if not c["rejected"])),
            expected_rejections=sum(c["rejected"] for c in log),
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
    require(not diagnostics and p.returncode == 0, "stderr or non-zero exit: " + str(diagnostics))


def run():
    reader.require_parent()
    before_hashes = {c["label"]: sha_file(c["source"]) for c in g07_ref.DEFAULT_COPIES}
    receipt = {}
    summary = {}
    with locator_server(receipt) as ask:
        # 1. G01 14-type matrix
        m = ask("t30_locator_matrix")
        require(m["count"] == 14 and m["defaults_all_writable"] is False, "14-type matrix")
        summary["matrix_count"] = m["count"]

        # 2. G01 5F-10 ambiguity -> needs_choice -> leftmost -> 1425 -> whole room 1600
        amb = ask(
            "t30_locator_find",
            dict(source=bind.H10, expected_sha256=bind.H10_SHA, request="5F-10 风口调到 750"),
        )
        require(amb["status"] == "needs_choice" and amb["matches"] == 2 and amb["ticket"] is None, "5F-10 ambiguous")
        summary["ambiguous_5f10"] = dict(status=amb["status"], matches=amb["matches"])

        insp = ask(
            "t30_locator_inspect",
            dict(source=bind.H10, expected_sha256=bind.H10_SHA, handle="3BE7C", expected_version="AC1032"),
        )
        require(insp["object"]["type_14"] == "terminal" and insp["unit"] == "Millimeters", "inspect 3BE7C")

        # 3. G02 H10 topology & W2 / C1 co-sim
        topo = ask("t30_locator_topology", dict(source=bind.H10, expected_sha256=bind.H10_SHA))
        require(
            topo["zones_count"] == 7
            and topo["air_branches_count"] == 17
            and topo["fcu_count"] == 7
            and topo["supply_return_paths_count"] == 14,
            "H10 topology counts",
        )
        summary["h10_topology"] = {
            k: topo[k]
            for k in ("zones_count", "air_branches_count", "fcu_count", "supply_return_paths_count")
        }

        w2 = ask(
            "t30_locator_cosim",
            dict(
                source=bind.H10,
                expected_sha256=bind.H10_SHA,
                requests=["把 W2 区 5F-04 的风口风量改为1100 m³/h"],
            ),
        )
        require(
            w2["before_m3h"] == 2950.0
            and w2["after_m3h"] == 3100.0
            and w2["flow_changes_count"] == 6
            and w2["text_suggestions_count"] == 5
            and w2["resize_projections_count"] == 27,
            "W2 co-sim mismatch",
        )
        summary["w2_cosim"] = {
            k: w2[k]
            for k in (
                "before_m3h",
                "after_m3h",
                "flow_changes_count",
                "text_suggestions_count",
                "resize_projections_count",
            )
        }

        c1 = ask(
            "t30_locator_cosim",
            dict(
                source=bind.H10,
                expected_sha256=bind.H10_SHA,
                requests=["把5F-08风口风量改为375m³/h", "把5F-09风口风量改为825m³/h"],
            ),
        )
        require(c1["before_m3h"] == 1200.0 and c1["after_m3h"] == 1200.0 and len(c1["shared_cancelled"]) == 2, "C1")
        summary["c1_cosim"] = dict(before=c1["before_m3h"], after=c1["after_m3h"], shared_cancelled=c1["shared_cancelled"])

        # 4. G07-ref 3-copy regression
        g07 = ask("t30_locator_g07_ref")
        require(
            g07["copies_checked"] == 3
            and g07["distinct_projects"] == 1
            and g07["three_copies_not_three_projects"] is True
            and g07["coil_records_per_window"] == 66
            and g07["xy_pair_candidates"] == 62
            and g07["port_geometry_and_z_consistent"] == 61
            and g07["unit"] == "Unitless"
            and g07["coerced_to_mm"] is False,
            "G07-ref mismatch",
        )
        summary["g07_ref"] = {
            k: g07[k]
            for k in (
                "copies_checked",
                "distinct_projects",
                "three_copies_not_three_projects",
                "coil_records_per_window",
                "xy_pair_candidates",
                "port_geometry_and_z_consistent",
                "unit",
                "coerced_to_mm",
            )
        }

        # 5. Adversarial MCP rejections
        ask("t30_locator_find", dict(source=bind.H10, expected_sha256="0" * 64, request="查看5F-10风口"), reject=True)
        ask(
            "t30_locator_find",
            dict(source=bind.H10, expected_sha256=bind.H10_SHA, request="查看5F-10风口", expected_version="AC1018"),
            reject=True,
        )
        ask(
            "t30_locator_find",
            dict(source=bind.H10, expected_sha256=bind.H10_SHA, request="查看5F-10风口", execute=True),
            reject=True,
        )
        ask(
            "t30_locator_inspect",
            dict(
                source=g07_ref.DEFAULT_COPIES[2]["source"],
                expected_sha256=g07_ref.DEFAULT_COPIES[2]["expected_sha256"],
                handle="3BE7C",
            ),
            reject=True,
        )
        ask(
            "t30_locator_topology",
            dict(
                source=g07_ref.DEFAULT_COPIES[2]["source"],
                expected_sha256=g07_ref.DEFAULT_COPIES[2]["expected_sha256"],
            ),
            reject=True,
        )

    after_hashes = {c["label"]: sha_file(c["source"]) for c in g07_ref.DEFAULT_COPIES}
    require(before_hashes == after_hashes, "reference copies modified")
    # Verify non-isolated Python invocation is rejected without creating __pycache__
    ni = subprocess.run(
        [sys.executable, str(Path(reader.__file__)), "--list"],
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        capture_output=True,
        text=True,
        timeout=30,
    )
    require(ni.returncode == 2, f"non-isolated python must exit 2, got {ni.returncode}")
    pycache_hits = [
        str(p)
        for root in (E / "tools/t30_locator", E / "validation/t30_locator")
        for p in root.rglob("__pycache__")
    ]
    require(not pycache_hits, f"unexpected __pycache__ created: {pycache_hits}")
    reader.require_parent()
    return dict(
        passed=True,
        desktop_used=False,
        write_requests=0,
        copies_unchanged=True,
        non_isolated_rejected=True,
        pycache_clean=True,
        receipt=receipt,
        summary=summary,
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True))
