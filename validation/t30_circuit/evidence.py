import os
# ruff: noqa: E402
"""Fresh DWG reads. Rebuild the graph first. Only then load archival paths for independent comparison."""

from collections import Counter
from pathlib import Path
from decimal import Decimal
import json
import sys

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE), str(HERE.parent if HERE.name == "tests" else E / "tools"), str(E / "tools")]
from protocol import PINS, copies
from t30_circuit import views
from t30_resave import store, compare, query
from t30_local.model import fingerprint
from t30_engine import versions
from eng import require


def inspect_snapshot(source, key):
    s = store.load(source, key)
    before = fingerprint(s.top)
    a = views.Analysis(s.top, s.meta())
    g = a.graph
    index = [a.circuit(k) for k in g.components]
    digest = fingerprint(index)
    # Independent reciprocal reference walk, not the circuit traversal.
    neighbors = {h: set() for h in g.nodes}
    for h, x in neighbors.items():
        for e in s.top[h]["links"]:
            if e["reciprocal"] and e["handle"] in neighbors:
                x.add(e["handle"])
    require(
        {k: frozenset(x) for k, x in g.adj.items()} == {k: frozenset(x) for k, x in neighbors.items()},
        "edge discrepancy",
    )
    require(sum(map(len, neighbors.values())) == len(g.edges) * 2, "pair count")
    require(before == fingerprint(s.top), "unexpected mutation")
    store.stamp(source, key)
    return s, a, index, digest


def archive():
    values = {}
    cases = {}
    all_routes = []
    changed = 0
    counts = Counter()
    proof = {}
    for name, key in PINS.items():
        s, a, circuits, digest = inspect_snapshot(name, key)
        t = a.graph
        paths = {}
        widths = {}
        forecasts = []
        q = []
        for c in circuits:
            x = c["summary"]
            require(
                x["state"] == "r27_equal" and not x["blocking"] and len(x["fcu"]) == 1,
                "no directed evidence",
            )
            f = x["fcu"][0]
            q.append(x["conditional_terminal_sum"])
            token = a.token(x["component"])
            counts["roots"] += 1
            counts["tees"] += len(c["tees"])
            for d in c["ducts"]:
                require(
                    d["section"]["basis"] == "inferred_from_rigid_peers" and not d["sum_minus_duct"],
                    "size inference missing",
                )
                widths[d["duct"]] = d["section"]["pair"]
                counts["ducts"] += 1
            for j in c["outlets"]:
                h = j["terminal"]
                require(h not in paths, "duplicate branch")
                seq = j["duct_path"]
                paths[h] = seq
                counts["outlets"] += 1
                counts[j["basis"]] += 1
                direct = a.route(f, h, token, 0, 32)
                chain = direct["items"]
                if direct["next_offset"] is not None:
                    chain += a.route(f, h, token, 32, 32)["items"]
                require(
                    [q["handle"] for q in chain if q["kind"] == "duct"] == seq
                    and len(chain) == direct["matched"],
                    "path disagreement",
                )
                delta = 50
                adjust = a.impact(f, token, "change_outlets", {h: j["R27"] + delta}, True)
                require(
                    {z["handle"] for z in adjust["fields"]} == set([h] + seq)
                    and all(z["delta"] == delta for z in adjust["fields"]),
                    "wrong upstream impact",
                )
                forecasts.append(
                    dict(
                        outlet=h,
                        fcu=f,
                        basis=j["basis"],
                        sequence=seq,
                        affected=[z["handle"] for z in adjust["fields"]],
                        sum_before=adjust["sum_before"],
                        sum_after=adjust["sum_after"],
                    )
                )
                all_routes.append((name, h))
        baseline = versions.source(name, key)
        require(
            paths == {h: seq[1] for h, seq in baseline["paths"].items()}, "historical path mismatch"
        )
        for h, sz in widths.items():
            data = baseline["frame"][h]["fields"]
            require(
                sz == [data["R2"], data["R3"]] and t.rows[h]["fields"]["R27"] == data["R27"],
                "readback discrepancy",
            )
        values[name] = dict(
            sha256=key,
            groups=len(circuits),
            path_count=len(paths),
            duct_count=len(widths),
            total_R27=sum(q),
            digest=digest,
            checked_paths=forecasts,
        )
        if name in ("air-a", "h13-04"):
            cases[name] = (a, baseline)
        if name == "h13-04":
            proof["three_room"] = circuits[0]
    start, old = cases["air-a"]
    _, after = cases["h13-04"]
    tok = start.trace("137")["circuit_sha256"]
    delta = start.impact("137", tok, "change_outlets", {"142": 800})
    # Historical snapshots have different coordinate precision. Compare only the two
    # measured frames from the *same* H13 experiment for the exhaustive whitelist.
    before = versions.read("证据/04/before.json")
    reopened = versions.read("证据/04/reopened.json")
    require(
        len(before) == 36
        and set(before) == set(reopened) == set(old["frame"])
        and fingerprint(reopened) == fingerprint(after["frame"]),
        "archive mismatch",
    )
    offsets = {}
    for h, row in old["frame"].items():
        fresh = before[h]
        require(row | {"geometry": fresh["geometry"]} == fresh, "unexplained baseline fields")
        if row["geometry"] != fresh["geometry"]:
            require(row["geometry"].keys() == fresh["geometry"].keys(), "geometry keys")
            offsets[h] = float(
                max(
                    abs(Decimal(str(v)) - Decimal(str(w)))
                    for key, pt in row["geometry"].items()
                    for v, w in zip(pt, fresh["geometry"][key], strict=True)
                )
            )
    require(
        set(offsets) == {"137", "1D6", "1D7", "1D8"} and max(offsets.values()) == 0.000323,
        "reference precision",
    )
    proof["evidence_sources"] = dict(
        baseline_sha256=fingerprint(old["frame"]),
        before_sha256=fingerprint(before),
        reopened_sha256=fingerprint(reopened),
        separate_baseline_max_component_delta=offsets,
        compared_frames=["证据/04/before.json", "证据/04/reopened.json"],
    )
    expected = {q["handle"]: q for q in delta["fields"]}
    require(len(delta["fields"]) == 4 and set(expected) == {"142", "1C5", "1D8", "1E5"}, "changed set")
    for h, x in before.items():
        y = reopened[h]
        if h not in expected:
            require(fingerprint(x) == fingerprint(y), "unexpected archived change: " + h)
            continue
        d = expected[h]
        require(
            d["field"] == "R27"
            and x["fields"]["R27"] == d["before"]
            and y["fields"]["R27"] == d["after"]
            and fingerprint(x | {"fields": x["fields"] | {"R27": y["fields"]["R27"]}})
            == fingerprint(y),
            "unexplained historical change: " + h,
        )
        changed += 1
    require(len(delta["fields"]) == changed == 4, "archived delta")
    proof["actual_earlier_change_reconstructed"] = delta
    require(
        len(all_routes) == len(set(all_routes)) == 29
        and counts["roots"] == 11
        and counts["ducts"] == 88
        and counts["tees"] == 18,
        "unexpected fixture coverage",
    )
    return dict(samples=values, counts=dict(counts), archived_countercheck=proof, live_read=False)


def full():
    left, right = copies()
    evidence = {}
    frames = []
    for k, param in [("original", left), ("saved", right)]:
        s, a, circuits, digest = inspect_snapshot(param["source"], param["expected_sha256"])
        frames.append((s, a))
        g = a.graph
        inv = a.index()
        stats = inv["counts_before_filter"]
        require(
            digest == "53b8169c98b040f4d8d7536728ca411459f2966be3f9115f26b6b598729a2d59"
            and len(circuits) == 662
            and stats["with_slot4"] == 66
            and stats["fcu"] == 132
            and stats["by_status_for_slot4"] == {"r27_equal": 59, "r27_difference": 5, "unresolved": 2},
            "unknown source statistics",
        )
        units = []
        mismatch = []
        valid = []
        warnings = []
        blocked = []
        resolved_count = 0
        for c in circuits:
            t = c["summary"]
            f = t["fcu"]
            if not f:
                continue
            require(len(f) == 1, "cross-connected source")
            h = f[0]
            token = a.token(t["component"])
            if not t["declared_slot4_count"]:
                continue
            units.append(
                dict(
                    fcu=h,
                    tag=g.rows[h]["fields"]["S5"],
                    point=g.rows[h]["geometry"]["PT0"],
                    summary=t,
                    ducts=c["ducts"],
                    terminals=[j["terminal"] for j in c["outlets"]],
                    token=token,
                )
            )
            if t["warnings"].get("hint_section_difference"):
                warnings.append(h)
            if not t["comparable"]:
                blocked.append(c)
                continue
            require(
                len(c["ducts"]) == 1 and all(v["basis"] == "ref_and_xy" for v in c["outlets"]),
                "unverified fixture terminal",
            )
            resolved_count += len(c["outlets"])
            d = c["ducts"][0]
            direct = g.rows[d["duct"]]
            refs = direct["other_references"]
            require(
                len(refs) == len(set(refs)) and set(refs) == set(d["terminal_handles"]),
                "independent terminal set",
            )
            sum0 = sum(Decimal(str(g.rows[h]["fields"]["R27"])) for h in refs)
            delta = sum0 - Decimal(str(direct["fields"]["R27"]))
            require(
                float(sum0) == d["terminal_sum"] and float(delta) == d["sum_minus_duct"],
                "independent arithmetic",
            )
            if t["state"] == "r27_difference":
                mismatch.append(
                    dict(
                        fcu=h,
                        duct=d["duct"],
                        outlets=d["terminal_handles"],
                        sum_R27=d["terminal_sum"],
                        duct_R27=d["raw_R27"],
                        delta=d["sum_minus_duct"],
                        retain_outlets=a.impact(h, token, "retain_outlets"),
                        retain_ducts=a.impact(h, token, "retain_ducts"),
                    )
                )
            else:
                valid.append(h)
        prior = query.inspect(s, "盘管风量差异", None, None, 0, 32)
        require(
            {(q["fcu"], q["target"], q["delta"]) for q in prior["items"]}
            == {(q["fcu"], q["duct"], q["delta"]) for q in mismatch},
            "old/new issue mismatch",
        )
        require(
            len(mismatch) == 5
            and len(valid) == 59
            and len(warnings) == 21
            and resolved_count == 114
            and {q["summary"]["fcu"][0] for q in blocked} == {"2459C", "56879"},
            "counterexample drift",
        )
        seen = []
        for h, row in g.rows.items():
            if row["kind"] != "tee":
                continue
            f = row["fields"]
            if f.get("R8", f["R3"]) == f["R3"]:
                continue
            for j, (slot, other, link) in g.adj[h].items():
                peer = g.rows[j]
                if slot != "2" or peer["kind"] not in ("flange", "duct") or link["near"] is not True:
                    continue
                sx = peer["fields"]
                require(
                    link["section_equal"]
                    and [sx["R2"], sx["R3"]] == [f["R7"], f["R8"]]
                    and f["R3"] != sx["R3"],
                    "incorrect height mapping",
                )
                seen.append(
                    dict(
                        tee=h,
                        peer=j,
                        peer_kind=peer["kind"],
                        slot=slot,
                        width=f["R7"],
                        height=f["R8"],
                        peer_height=sx["R3"],
                        other_height=f["R3"],
                    )
                )
        require(len(seen) == 27 and sum(u["peer_kind"] == "duct" for u in seen) == 2, "paired heights")
        z = a.trace("2393B")
        require(
            z["summary"]["reference_members"] == 214 and not z["summary"]["comparable"],
            "unsupported network",
        )
        pages = [a.route("240EE", "23957", z["circuit_sha256"], off, 12) for off in (0, 12, 24)]
        path = sum([v["items"] for v in pages], [])
        require(
            [t["next_offset"] for t in pages] == [12, 24, None]
            and len(path) == 36
            and path[0]["handle"] == "240EE"
            and path[-1]["handle"] == "23957"
            and len({v["ordered_set_sha256"] for v in pages}) == 1,
            "page coverage",
        )
        require(
            all(
                t["following"] == v["handle"]
                and g.rows[v["handle"]]["ports"][t["following_slot"]] == t["handle"]
                for t, v in zip(path[:-1], path[1:], strict=True)
            ),
            "path backrefs",
        )
        require(
            a.index("rigid_gap")["matched"] == 1
            and len(a.index("section_difference", limit=32)["items"]) == 19,
            "gap/size diagnostics",
        )
        section = [
            q
            for q in a.index("section_difference", limit=32)["items"]
            if q["services"][0] != q["services"][1]
        ]
        require(set(g.nodes).isdisjoint(g.outlets), "nodes overlap")
        result = dict(
            meta=s.meta(),
            digest=digest,
            stats=stats,
            counts={name: a.index(name)["matched"] for name in views.INDEX},
            verified_by_other_issues=len(mismatch),
            all_slot4=units,
            compared_outlets=resolved_count,
            needs_hint_review=warnings,
            unresolved=blocked,
            conflicts=mismatch,
            spots=dict(
                multi=z["summary"],
                path36=path,
                rigid_gap=a.index("rigid_gap")["items"],
                section_difference=a.index("section_difference", limit=32)["items"],
                mixed_service_sections=section,
                tee_height_evidence=seen,
            ),
            complete_network=False,
            host_verified=False,
        )
        evidence[k] = result
        store.stamp(param["source"], param["expected_sha256"])
    (old, left_analysis), (new, r) = frames
    prior = compare.compare(old, new, "summary", None, 0, 1)
    require(prior["summary"]["paired_count"] == 9084, "lineage")
    require(
        evidence["original"]["digest"] == evidence["saved"]["digest"]
        and left_analysis.graph.group == r.graph.group
        and left_analysis.graph.taps == r.graph.taps,
        "local projection changed",
    )
    moved = [
        views.handoff(left_analysis, r, cid, left_analysis.token(cid))
        for cid in left_analysis.graph.components
    ]
    require(
        len(moved) == 662
        and all(t["same_projection"] and not t["verified_equivalence"] for t in moved),
        "transfer",
    )
    stable = set(left_analysis.graph.nodes) | set(left_analysis.graph.outlets)
    require(len(stable) == 3352, "node set")
    for h in stable:
        x, y = old.top[h], new.top[h]
        require(
            x["layout_tag"] != y["layout_tag"] and (x | dict(layout_tag=y["layout_tag"])) == y,
            "air record field discrepancy",
        )
    copies()
    return dict(
        saved=evidence["saved"],
        original={k: evidence["original"][k] for k in ["meta", "counts", "stats", "digest"]},
        checked_records_excluding_tag=len(stable),
        matched_local_projections=len(moved),
        sample=views.handoff(left_analysis, r, "24ECB", left_analysis.trace("24ECB")["circuit_sha256"]),
        lineage_sha256=prior["review_sha256"],
        transfer_digest=fingerprint(moved),
        not_an_equivalence_proof=True,
    )


if __name__ == "__main__":
    require(
        not sys.flags.optimize and sys.flags.isolated and sys.dont_write_bytecode,
        "isolated python only",
    )
    data = {"archive": archive()} if sys.argv[1:] == ["--archives"] else {"actual": full()}
    print(
        json.dumps(
            dict(passed=True, desktop_used=False, disk_only=True, signature=fingerprint(data), **data),
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        )
    )
