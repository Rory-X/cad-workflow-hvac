# ruff: noqa: E402
"""Three explicitly fingerprinted local DWGs. No project data from other drawings or console commands."""

from pathlib import Path
import sys
import json
import math
from collections import Counter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import protocol as client
from eng import require
from t30_local.model import fingerprint
from hvac_stage.store import sha

if client.DEV:
    sys.path.append(str(HERE.parent))
from t30_dimchain import core, reader, primitive as prim, VERSION


def sha_input(files):
    a = [Path(x["source"]) for x in files] + [client.C.with_suffix(".bak")]
    return [dict(sha256=sha(k), mtime=k.stat().st_mtime_ns, size=k.stat().st_size) for k in a]


def check(frame):
    s = frame.s
    require(
        len(frame.rows) == 1241
        and all(v["supported"] for v in frame.rows.values())
        and s.frame.units == "Unitless",
        "coverage",
    )
    require(
        Counter(v["scope"] for v in frame.rows.values()) == {"model": 1199, "definition": 42}, "scope"
    )
    terminals = {
        h: (s.w.headers[h][0], v["geometry"]["PT0"])
        for h, v in s.rows.items()
        if v["kind"] == "terminal"
    }
    distance = []
    hits = 0
    for h, v in frame.rows.items():
        require(
            h in s.frame.native
            and s.w.headers[h][:3] == (v["owner"], v["dxf_class"], v["layer"])
            and v["record_sha256"] == s.frame.hashes[h],
            "header",
        )
        if v["dxf_class"] != prim.DIM:
            continue
        if s.profile == "resaved":
            require(
                all(
                    v[k] is None
                    for k in [
                        "angle_rad",
                        "segments",
                        "points_xy",
                        "flags",
                        "attachment_indices",
                        "offset_raw",
                    ]
                )
                and len(v["xy_checks"]) == 1,
                "borrowed interval",
            )
        else:
            require(
                len(v["segments"]) + 1 == len(v["xy_checks"])
                and len(v["points_xy"]) == len(v["xy_checks"]),
                "point count",
            )
            for i, t in enumerate(v["segments"]):
                a, b = v["points_xy"][i : i + 2]
                require(abs(math.dist(a, b) - t["stored_interval"]) < 0.000003, "geometry disagreement")
                if t["terminal_pair"]:
                    f, g = t["terminal_pair"]
                    raw = math.dist(terminals[f][1][:2], terminals[g][1][:2])
                    err = abs(raw - t["stored_interval"])
                    distance.append(err)
                    require(
                        err < 0.000003 and abs(raw - t["terminal_xy_distance"]) < 0.000001,
                        "terminal projection",
                    )
                else:
                    require(t["terminal_xy_distance"] is None, "unproven estimate")
        for j, x in enumerate(v["xy_checks"]):
            # Independent exhaustive search to check the production spatial index and its owner isolation.
            seen = sorted(
                h1
                for h1, (owner, point) in terminals.items()
                if owner == v["owner"]
                and math.hypot(point[0] - x["xy"][0], point[1] - x["xy"][1]) <= 0.15
            )
            require(seen == sorted(z["handle"] for z in x["hits"]), "candidate index disagreement")
            hits += len(seen)
    return dict(
        **frame.meta(),
        inventory=frame.inventory,
        xy_witnesses=hits,
        checked_lengths=len(distance),
        max_gap=max(distance, default=None),
    )


def run():
    reader.require_parent()
    paths = client.copies()
    before = sha_input(paths)
    a, b, c = [core.load(x["source"], x["expected_sha256"]) for x in paths]
    require(a.s.profile == "map32" and b.s.profile == c.s.profile == "resaved", "layout order")
    results = [check(x) for x in (a, b, c)]
    pairs = []
    for x, y in ((a, b), (a, c), (b, c)):
        proof, items = core.compare(x, y)
        require(
            proof["by_state"] == {"same_selected_fields": 1241}
            and not proof["intervals_compared"]
            and not proof["verified_equivalence"],
            "paired",
        )
        pairs.append(dict(source=x.s.key, candidate=y.s.key, **proof))
    refs = []
    dims = []
    lookup = []
    totals = Counter()
    variants = []
    gaps = []
    for h, v in a.rows.items():
        prior = b.rows[h]
        current = c.rows[h]
        profile = v["dxf_class"]
        require(
            v["anchor"] == prior["anchor"] == current["anchor"]
            and v["literals"] == prior["literals"] == current["literals"],
            "field pair",
        )
        identity = dict(
            handle=h,
            dxf_class=profile,
            scope=v["scope"],
            owner=v["owner"],
            layer=v["layer"],
            alternate=v["alternate_header"],
            anchor=v["anchor"],
            slots=len(v["literals"]),
            nonempty=sum(bool(t) for t in v["literals"]),
            literal_sha256=fingerprint(v["literals"]),
            source_sha256=v["record_sha256"],
            saved_sha256=current["record_sha256"],
            no_notes_fields=current["state"] == "no_literal_or_target",
        )
        lookup.append(identity)
        if v["alternate_header"]:
            variants.append(h)
        if profile != prim.DIM:
            continue
        require(
            len(v["segments"]) == prior["shape_count_hint"] == current["shape_count_hint"]
            and v["aux_xy"] == prior["aux_xy"] == current["aux_xy"],
            "inconsistent metadata",
        )
        dims.append(
            dict(
                **identity,
                original_intervals=len(v["segments"]),
                original_angle=v["angle_rad"],
                original_indices=v["attachment_indices"],
                source_points=v["points_xy"],
                saved_anchor_only=True,
                aux_xy=v["aux_xy"],
                literals=v["literals"],
            )
        )
        for j, x in enumerate(v["xy_checks"]):
            if len(x["hits"]) != 1:
                gaps.append(
                    dict(handle=h, scope=v["scope"], index0=j, xy=x["xy"], candidates=len(x["hits"]))
                )
        for j, t in enumerate(v["segments"]):
            p, q = v["xy_checks"][j : j + 2]
            row = dict(handle=h, owner=v["owner"], scope=v["scope"], layer=v["layer"], **t, a=p, b=q)
            refs.append(row)
            totals["segments"] += 1
            if t["literal"] is not None:
                totals["literal"] += 1
                if t["terminal_pair"]:
                    totals["literal_xy"] += 1
                if t["service_match"] is True:
                    totals["literal_service"] += 1
                if abs(t["interval_minus_literal"]) >= 100:
                    totals["literal_gap_ge100"] += 1
            if t["terminal_pair"]:
                totals["pair"] += 1
            if t["service_match"] is False:
                totals["cross_service"] += 1
    require(
        set(variants) == {"5FA26", "5FB29", "5FB38", "5FB4E"}
        and len(dims) == 158
        and len(refs) == 249
        and len(gaps) == 43,
        "unexpected frame",
    )
    require(
        totals["pair"] == 203
        and totals["literal"] == 38
        and totals["literal_xy"] == 37
        and totals["cross_service"] == 73,
        "witnesses changed",
    )
    require(
        sum(v["no_notes_fields"] for v in lookup) == 152
        and sum(v["no_notes_fields"] for v in dims) == 151,
        "do not replace original coverage",
    )
    require(
        [t["literal"] for t in refs if t["handle"] == "579CB"]
        == [None, "4680", None, "3800", None, "4800", None],
        "sparse index handling",
    )
    require(before == sha_input(client.copies()), "copy drift")
    for f in [a, b, c]:
        require(core.store.stamp(f.s.path.as_posix(), f.s.key) == f.s.path, "stamp")
    reader.require_parent()
    return dict(
        passed=True,
        version=VERSION,
        files=before,
        frames=results,
        pairs=pairs,
        counts=totals,
        alternate_headers=variants,
        anchors=lookup,
        source_dimensions=dims,
        source_intervals=refs,
        source_unmatched_points=gaps,
        desktop_used=False,
        can_write=False,
        units_confirmed=False,
        engineering_clearance=False,
        original_values_transferred=False,
        measurement_verified=False,
        association_verified=False,
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, allow_nan=False, indent=2))
