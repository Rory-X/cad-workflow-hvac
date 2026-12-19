import os
# ruff: noqa: E402
"""Three explicitly named lineage copies plus immutable millimetre controls. No desktop calls."""

from pathlib import Path
import sys
import math
import json
from collections import Counter
from copy import deepcopy

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent if HERE.name == "tests" else E / "tools"), str(E / "tools")]
from t30_hydronet import VERSION, views, bridge, reader, pair
from t30_disk import query as legacy, store as disk
from t30_local.model import fingerprint as fp
from t30_resave import query
from eng import require
from hvac_stage.store import sha

ORIG = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
SAVED = "3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654"
A = E / "runs/verify-gz-8105529f4ed6/Full.dwg"
B = E / "runs/verify-recovered-3a2d6077cb54/Recovered.dwg"
C = E / "runs/GZ-Recovered/示例项目综合办公楼-恢复版.dwg"
NEW = "cb0168dfcb024701209a89540a6731c3c04961f4ad860a322fd4d2a9e3444f24"


def copies():
    require(
        sys.argv[1:] == ["--copies", ORIG, SAVED, NEW]
        and sha(A) == ORIG
        and sha(B) == sha(C.with_suffix(".bak")) == SAVED
        and sha(C) == NEW,
        "explicit validated copies required",
    )
    return [dict(source=p.as_posix(), expected_sha256=h) for p, h in ((A, ORIG), (B, SAVED), (C, NEW))]


SMALL = {
    "hydro": "82b57ec60d02e44a9ebb475e2999b049e8dfb4fea7e0417bfd60cf2d962161ee",
    "h13-03": "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
    "gz-5f-h10": "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397",
}
SHEETS = [
    ("一层", "5918B", "5D11C", 5, 3),
    ("负一层", "59C30", "5D124", 6, 6),
    ("二、三层", "59E58", "5D135", 18, 18),
    ("四层", "59E20", "5D12C", 18, 16),
    ("五～九层", "59E50", "5D136", 6, 6),
    ("十层", "59E3E", "5D134", 13, 13),
]


def windows(level, h, j, *unused):
    def region(n, name):
        return dict(title_handle=n, title=level + name, relative_box=[-40000, 5000, 40000, 40000])

    return dict(
        air_area=region(h, ("通风及" if level == "负一层" else "") + "空调风系统平面图"),
        water_area=region(j, "空调水系统平面图"),
        reference_layer="底图",
    )


def verify_page(p):
    require(
        p["disk_only"]
        and not any(
            p[k]
            for k in (
                "can_write",
                "can_stage",
                "executed",
                "can_repair",
                "live_read",
                "engineering_clearance",
                "complete_network",
                "water_connection_proved",
            )
        )
        and fp({k: v for k, v in p.items() if k != "page_sha256"}) == p["page_sha256"],
        "page",
    )
    return p["result"]


def timeline(copies):
    paths = [Path(t["source"]) for t in copies] + [C.with_suffix(".bak")]
    return [dict(sha256=sha(p), size=p.stat().st_size, mtime_ns=p.stat().st_mtime_ns) for p in paths]


def sheet_reviews(x):
    checked = {}
    wind = set()
    water = set()
    lrefs = set()
    sums = Counter()
    zissues = []
    nums = Counter()
    findings = []
    for sheet in SHEETS:
        name, _, _, n, expected = sheet
        r = pair.pair(x, **windows(*sheet))
        s = r["summary"]
        lines = r.pop("reference_lines")
        e = s["evidence"]
        proof = e["lines"]
        require(
            s["air_records"] == s["water_records"] == n
            and expected == s["matched_xy"]
            and not e["block"]
            and fp(lines) == proof["links_sha256"],
            "pair " + name,
        )
        require(
            len(lines) == proof["matched"]
            and len(lines) >= proof["required_support"]
            and len({v["air_line"] for v in lines})
            == len({v["water_line"] for v in lines})
            == len(lines),
            "one-to-one lines",
        )
        for row in lines:
            h = row["air_line"]
            j = row["water_line"]
            require(not lrefs.intersection((h, j)) and h != j, "line reused")
            lrefs.update((h, j))
            a = x.s.w.objects[h]["geometry"]
            b = x.s.w.objects[j]["geometry"]
            xy = [*proof["translation_xy"], 0]
            p, q = ([u + d for u, d in zip(a[k], xy, strict=True)] for k in ("START", "END"))
            u, v = b["START"], b["END"]
            require(
                min(max(math.dist(p, u), math.dist(q, v)), max(math.dist(p, v), math.dist(q, u)))
                <= 0.15,
                "translated endpoints",
            )
        for item in r["pairs"]:
            a = item["air_handle"]
            b = item["water_handle"]
            require(
                a not in wind
                and b not in water
                and "4" in x.g.rows[a]["ports"]
                and "4" not in x.g.rows[b]["ports"]
                and not item["equipment_identity_proved"],
                "duplicate or role",
            )
            wind.add(a)
            water.add(b)
            sums[item["air"]["state"]] += 1
            if item["air"]["differences"]:
                findings.append([a, b, item["air"]["differences"]])
            if not item["hint_alignment"]:
                zissues.append([a, b, item["base_delta"][2]])
        require(
            not wind.intersection(s["unpaired_air"]) and not water.intersection(s["unpaired_water"]),
            "used twice",
        )
        wind.update(s["unpaired_air"])
        water.update(s["unpaired_water"])
        nums.update(s["field_numeric_differences"])
        r["line_examples"] = lines[:3]
        checked[name] = r
    require(
        len(wind) == len(water) == 66 and not wind & water and wind | water == set(x.survey.fcus),
        "windows",
    )
    require(
        zissues == [["56877", "56406", 3860.0]]
        and len(findings) == 5
        and sums == dict(r27_equal=56, r27_difference=5, unresolved=1),
        "height or air flow",
    )
    require(
        nums == dict(EquParm_Refri=59, EquParm_WtrRes=6, EquParm_Refri_Mid=1), "fields " + str(nums)
    )
    return dict(
        reviews=checked,
        reference_line_pairs=len(lrefs) // 2,
        matched=sum(sums.values()),
        aligned_tips=sum(s["summary"]["same_interface_geometry"] for s in checked.values()),
        mismatched_height=zissues,
        air_states=dict(sums),
        numeric_differences=dict(nums),
        air_differences=findings,
        air_count=len(wind),
        water_count=len(water),
        water_handles=sorted(water),
    )


def every_link(x):
    g = x.g
    s = x.s
    src = s.top
    other = []
    for h, v in src.items():
        if v["kind"] != "pipe":
            continue
        for link in v["links"]:
            if link["basis"] == "reciprocal_xyz":
                other.append((h, link["slot"], link["handle"], link["peer_slot"]))
    actual = [(r["handle"], r["slot"], r["peer"], r["back_slot"]) for r in g.links]
    require(
        len(actual) == len(set(actual)) and sorted(actual) == sorted(other),
        "reciprocal graph versus existing disk evidence",
    )
    for pipe, i, fit, j in actual:
        a = src[pipe]
        b = src[fit]
        p = a["geometry"]["START" if i == "1" else "END"]
        q = b["geometry"]["PT0"]
        require(
            a["ports"][i] == fit
            and b["ports"][j] == pipe
            and math.dist(p, q) <= 0.15
            and g.group[pipe] == g.group[fit],
            "points and slots",
        )
    return fp(sorted(actual))


def checks(x, boards):
    z = x.survey
    s = x.s
    g = x.g
    count = Counter()
    deviations = Counter()
    xy = Counter()
    fcus = {}
    offsets = {}
    traces = {}
    stops = []
    for h in boards["water_handles"]:
        a = x.fcu(h)
        prior = query.water(s, h)
        require("4" not in s.top[h]["ports"] and not a["air"], "not a separate drawing")
        if a["offset_pattern"]:
            offsets[h] = a["offset_pattern"]
        brief = z.brief(h)
        fcus[h] = brief
        traces[h] = {}
        for k, d in a["slots"].items():
            y = prior["candidates"][k]
            nearest = d["nearest"][0]
            count[d["evidence"]] += 1
            require(
                nearest["pipe"] == y["nearest"][0]["pipe"]
                and nearest["gap"] == y["nearest"][0]["gap"]
                and y["close_count"] == d["close_endpoints"],
                "independent near-end check",
            )
            if d["blocking"]:
                require(
                    d["state"] == "far" and not d["local_span"] and not d["root_candidate"], "must stop"
                )
                traces[h][k] = dict(evidence=d["evidence"], nearest=nearest, stop=None)
                continue
            span = d["local_span"]
            path = span["handles"]
            start, end = path[0], path[-1]
            cid = g.group[start]
            stop = d["stop"]
            cross = stop.get("other_group_xy", [])
            require(
                start == d["cap"]
                and span == g.walk(start, end)
                and all(len(g.adj[j]) == 2 for j in path[1:-1])
                and stop["handle"] == end
                and not stop["source_proved"],
                "first branch",
            )
            require(
                not d["root_candidate"]
                or (d["evidence"] == "declared_plus_xyz" and k != "1" and d["route_to_boundary"]),
                "no proximity-only roots",
            )
            if stop["kind"] == "unclaimed_end":
                xy["unclaimed"] += 1
                xy["with_xy"] += bool(cross)
                xy["xyz"] += any(c["near_xyz"] for c in cross)
                xy["multi"] += len(cross) > 1
                stops.append(
                    dict(
                        fcu=h,
                        slot=k,
                        service=d["service"],
                        end=end,
                        point=g.rows[end]["geometry"]["PT0"],
                        others=cross,
                    )
                )
            xy[stop["kind"]] += 1
            for c in cross:
                require(
                    c["group"] != cid
                    and not c["connected_by_this_test"]
                    and g.service[c["peer"]] == d["service"]
                    and c["gap_xy"] <= 0.15
                    and c["gap_3d"] > 0.15,
                    "plan crossing is not connection",
                )
                deviations[
                    str(round(abs(c["delta_z_at_projection"]), 1))
                    if c["delta_z_at_projection"] is not None
                    else "vertical"
                ] += 1
            traces[h][k] = dict(
                evidence=d["evidence"],
                nearest=nearest,
                stop=stop,
                local=span,
                route_candidate=d["route_to_boundary"],
                component_sha256=x.group_token(cid),
            )
    require(
        set(offsets) == {"56408", "56541"}
        and xy["with_xy"] == 150
        and xy["xyz"] == 0
        and xy["unclaimed"] == 153
        and xy["branch"] == 15
        and xy["other_fcu_hint"] == 24,
        "boundary review " + str(xy),
    )
    return dict(
        by_tip=dict(count),
        end_checks=dict(xy),
        z_gap_by_hit=dict(deviations),
        outliers=offsets,
        fcus=fcus,
        traces=traces,
        unclaimed=stops,
    )


def small_controls():
    pairs = {}
    total = 0
    for name, key in SMALL.items():
        idx = views.read(name, key)
        g = idx.g
        z = idx.survey
        closed = {}
        d = disk.load(name, key)
        every_link(idx)
        for h in z.fcus:
            f = idx.fcu(h)
            paths = legacy.water(d, h)["water"]
            closed[h] = {}
            require(
                f["source_hypothesis_slots"] == ["2", "3"] and f["states"]["1"] == "no_service_pipe",
                "condensate evidence",
            )
            for slot, other in paths.items():
                u = f["slots"][slot]
                path = u["route_to_boundary"]
                segs = path["segments"]
                seq = path["handles"]
                require(
                    u["root_candidate"] == other["root_candidate"]
                    and seq == other["path"]
                    and abs(path["axis_sum"] / 1000 - other["length_m"]) <= 0.000002
                    and u["assigned_fcus"] == other["attached_fcus"],
                    "existing water path",
                )
                require(
                    all(
                        row["pipe"] == item["handle"]
                        and row["start_to_end"] == item["start_to_end"]
                        and row["dn_text"] == item["dn_label"]
                        for row, item in zip(segs, other["segments"], strict=True)
                    ),
                    "segment direction",
                )
                rev = g.walk(seq[-1], seq[0])
                require(
                    rev["handles"] == seq[::-1]
                    and all(
                        a["start_to_end"] != b["start_to_end"]
                        for a, b in zip(segs, reversed(rev["segments"]), strict=True)
                    ),
                    "reversed route",
                )
                closed[h][slot] = dict(
                    old_path_sha256=fp(other),
                    projection=path,
                    root_candidate=u["root_candidate"],
                    orientation=u["orientation"],
                    matches_legacy=True,
                )
                total += 1
        require(views.guard(name, key) == idx.s.path, "changed")
        pairs[name] = dict(source_sha256=key, overview=idx.overview, results=closed)
    require(total == 18, "mm controls")
    return dict(compared=total, fixtures=pairs)


def run():
    reader.require_parent()
    files = copies()
    before = timeline(files)
    cfg = Path.home() / ".codex/config.toml"
    original = sha(cfg)
    cases = {}
    comparisons = {}
    previous = None
    previous_name = ""
    master = []
    for label, params in zip(("raw", "prior", "saved"), files, strict=True):
        x = views.read(params["source"], params["expected_sha256"])
        g = x.g
        v = x.overview
        require(
            v["pipe_count"] == 997
            and v["fitting_count"] == 1313
            and v["rigid_pairs"] == 1939
            and v["reference_groups"] == 371
            and v["path_groups"] == 302
            and v["mixed_fittings"] == 5
            and v["valves"] == dict(axis_candidate=173, axis_miss=14, no_reference=10)
            and v["unmapped_water_or_equipment"] == 1
            and v["fcu_all_three_candidates"] == 64
            and v["pipe_to_pipe_other"] == 245
            and len(g.external) == 55,
            "population " + label,
        )
        require(
            x.s.w.units == "Unitless" and len(x.excluded) == 1 and x.excluded[0]["handle"] == "49803",
            "coverage",
        )
        boards = sheet_reviews(x)
        traced = checks(x, boards)
        edges = every_link(x)
        cases[label] = dict(
            meta=x.meta,
            summary=v,
            edges=edges,
            unread=x.excluded,
            xy=traced["end_checks"],
            by_tip=traced["by_tip"],
            z_gap_by_hit=traced["z_gap_by_hit"],
            outliers=traced["outliers"],
            matched_xy=boards["matched"],
            line_pairs=boards["reference_line_pairs"],
            air_differences=boards["air_differences"],
            numeric_differences=boards["numeric_differences"],
        )
        normalized = deepcopy(boards)
        for panel in normalized["reviews"].values():
            panel.pop("pair_sha256")
            for q in panel["pairs"]:
                q["air"].pop("circuit_sha256")
                q["water"].pop("states")
        master.append(fp(normalized))
        if previous:
            diff = views.compare(previous, x, "changed", None, 0, 32)
            comparisons[previous_name + "-" + label] = diff
            require(
                diff["summary"]["auxiliary_removed"] == (143 if label == "prior" else 0)
                and diff["summary"]["fields"].get("rigid_neighbors", 0) == 0
                and diff["summary"]["fields"].get("ports", 0) == 0
                and not diff["verified_equivalence"],
                "scoped comparison",
            )
            if label == "saved":
                require(not diff["summary"]["changed"], "saved drift")
        if label == "saved":
            details = dict(
                pairs=boards,
                water=traced,
                views={k: x.survey_page(k, 0, 12)["items"] for k in ("mixed", "offsets", "unread")},
                groups=[x.group_row(i) for i in g.groups],
                boundaries=g.boundary,
                valves=g.valve_evidence,
                other_refs=g.others,
                device_refs=x.device_refs,
                notes=[dict(pipe=k, links=v) for k, v in sorted(g.ann.items())],
            )
            example = verify_page(bridge.t30_hydro_pair(**params, **windows(*SHEETS[3]), limit=32))
            require(example["items"] == boards["reviews"]["四层"]["pairs"], "exposed sheet page")
            examples = dict(
                fourth=example,
                unit=verify_page(bridge.t30_hydro_fcu(**params, fcu="564C9")),
                path=verify_page(
                    bridge.t30_hydro_path(
                        **params,
                        component_sha256=x.group_token(g.group["46018"]),
                        from_fitting="460D2",
                        to_fitting="5644B",
                    )
                ),
            )
        require(views.guard(params["source"], params["expected_sha256"]) == x.s.path, "source changed")
        previous = x
        previous_name = label
    require(
        len(set(master)) == 1 and len({t["edges"] for t in cases.values()}) == 1,
        "cross-version geometry and paired fields",
    )
    controls = small_controls()
    reader.require_parent()
    require(before == timeline(copies()) and original == sha(cfg), "fingerprint or time changed")
    return dict(
        passed=True,
        version=VERSION,
        inputs=before,
        versions=cases,
        views=details,
        examples=examples,
        comparisons=comparisons,
        common_pair_projection=master[0],
        controls=controls,
        registration_unchanged=True,
        desktop_used=False,
        write_requests=0,
        connection_proved=False,
        engineering_clearance=False,
        scope="三版为同一工程，专业图纸面核对；毫米样件另做独立路径交叉检查。未做实图连接、改字或设备选型。",
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
