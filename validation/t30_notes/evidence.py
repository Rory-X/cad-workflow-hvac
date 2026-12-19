# ruff: noqa: E402
"""Post-save third-pass review strictly on already-authorized, immutable working copies. JSON to stdout."""

from collections import Counter
from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import protocol as p
from eng import require
from hvac_stage.store import sha
from t30_local.model import fingerprint
from t30_circuit.views import Analysis
from t30_resave.compare import one

if p.DEV:
    sys.path.append(str(HERE.parent))
from t30_notes import store, query, reader, codec, VERSION


def inventory(a):
    return dict(
        **a.meta(), summary=a.summary, rejected=[v for v in query.issues(a) if v["state"] == "rejected"]
    )


def collect(x, y):
    d = query.compare(x, y, "different", None, 0, 32)
    require(
        not d["matched"] and not d["verified_equivalence"] and not d["prior_plan_usable"],
        "check changes first",
    )
    return dict(before=x.meta(), after=y.meta(), **d)


def record(h, a):
    v = a.notes[h]
    return query.small(v) | dict(
        literal_slots=len(v["literals"]),
        nonempty=sum(bool(x) for x in v["literals"]),
        sheet_lines=len(v["lines"]),
        references=len(v["links"]),
        selected_sha256=fingerprint({k: v[k] for k in ("literals", "lines", "links", "reactors")}),
    )


def run():
    reader.require_parent()
    files = p.copies()
    q = [Path(k["source"]) for k in files] + [p.C.with_suffix(".bak")]

    def inspect():
        return [dict(sha256=sha(t), bytes=t.stat().st_size, mtime_ns=t.stat().st_mtime_ns) for t in q]

    before = inspect()
    a, b, c = [store.load(t["source"], t["expected_sha256"]) for t in files]
    require(
        all(x.s.frame.units == "Unitless" and len(x.s.frame.native) == 10547 for x in (a, b, c)),
        "scope",
    )
    basepair = collect(a, b)
    newpair = collect(b, c)
    whole = collect(a, c)
    require(
        whole["counts"] == basepair["counts"] == {"matching_projection": 1297, "unverified": 158}
        and newpair["counts"] == {"matching_projection": 1301, "unverified": 154},
        "evidence coverage",
    )
    old = Counter(one(b.s, c.s, h)["status"] for h in c.s.rows)
    require(
        len(c.s.rows) == 9084
        and old == {"matched_projection": 9084}
        and set(b.s.rows) == set(c.s.rows),
        "prior fields",
    )
    deltas = [h for h in c.s.frame.native if b.s.frame.hashes[h] != c.s.frame.hashes[h]]
    require(len(deltas) == 10547, "raw scope")
    rows = query.lines(c, scope="model")
    require(
        [str(i) for i in range(1, 114)] == [r["serial"] for r in rows]
        and sum(bool(r["legend_handle"]) for r in rows) == 111,
        "schedule rows",
    )
    require(rows == query.lines(a, scope="model") == query.lines(b, scope="model"), "tables change")
    eq = {}
    samples = []
    for row in rows:
        if not query.is_equipment(row):
            continue
        n = row["serial"]
        f = query.compare_row(c, row["sheet"], int(n), 0, 32)
        require(
            not f["quantity_verified"] and not f["ratings_verified"] and not f["groups_truncated"],
            "limitations",
        )
        eq[n] = {k: v for k, v in f.items() if k not in ("items", "next_offset")}
        items = f["items"]
        while f["next_offset"]:
            f = query.compare_row(c, row["sheet"], int(n), f["next_offset"], 32)
            items.extend(f["items"])
        require(len(items) == len({x["handle"] for x in items}) == f["matched"], "pagination")
        for v in items:
            samples.append(dict(serial=n, sheet=row["sheet"], **v))
    require(all(eq[str(n)]["same_count_number"] for n in (17, 18, 19, 20)), "schedule/profile review")
    require(
        len(eq) == 20 and eq["11"]["s4_only_candidates"]["records"] == 20 and eq["11"]["matched"] == 0,
        "S4 excluded from S5",
    )
    require(
        eq["18"]["raw_flow_summary"]["EquParm_AirCap_Mid"]["observed"] == {"1652": 50, "1530": 22}
        and eq["18"]["groups_count"] == 10
        and eq["18"]["declared_slot4_count"] == 36,
        "FCU groups",
    )
    fans = [r for r in samples if r["kind"] == "fcu"]
    require(len(fans) == 132 and sum(v["has_slot4"] for v in fans) == 66, "do not double count")
    index = {v["handle"]: v for v in fans}
    air = Analysis(c.s.top, c.s.meta())
    conflicts = []
    for item in air.index("r27_difference", limit=32)["items"]:
        h = item["handle"]
        ev = air.circuit(item["component"])
        require(h in index and not item["blocking"] and len(ev["ducts"]) == 1, "circuit")
        duct = ev["ducts"][0]
        tag = index[h]["serial"]
        raw = index[h]["raw_fields"]
        ref = eq[tag]
        require(item["tag"] == raw["S5"] == ref["row"]["spec"] and tag == "18", "equipment S5")
        conflicts.append(
            dict(
                fcu=h,
                sheet=ref["row"]["sheet"],
                serial=tag,
                raw_fields=raw,
                schedule_flow_token=ref["single_flow_token"],
                duct=duct["duct"],
                raw_R27=duct["raw_R27"],
                terminals=duct["terminal_handles"],
                terminal_sum=duct["terminal_sum"],
                difference=duct["sum_minus_duct"],
                circuit_sha256=item["circuit_sha256"],
            )
        )
    require(len(conflicts) == 5, "conflict count")
    refs = []
    for offset in range(0, 339, 32):
        refs.extend(query.references(c, None, "all", offset, 32)["items"])
    require(
        Counter(v["status"] for v in refs) == {"outgoing_only": 284, "port_backref": 55}
        and len(refs) == 339
        and len({(v["origin"]["handle"], v["target"]) for v in refs}) == 339,
        "reference evidence",
    )
    require(
        all(
            (v["origin"]["dxf_class"] == codec.MULTI) == (v["status"] == "outgoing_only") for v in refs
        ),
        "reference types",
    )
    for h in set(v["target"] for v in refs):
        r = query.references(c, h, "all", 0, 32)
        require(
            not r["next_offset"] and r["items"] == [v for v in refs if v["target"] == h],
            "reverse lookup",
        )
    unknown = query.issues(c)
    require(len(unknown) == 162 and len({v["handle"] for v in unknown}) == 162, "gaps")
    heads = [record(h, c) for h in c.notes]
    require(len(heads) == 1455 and set(c.notes).isdisjoint(c.s.rows), "record scopes")
    for x in (a, b, c):
        require(store.stamp(x.s.path.as_posix(), x.s.key) == x.s.path, "file drift")
    p.copies()
    reader.require_parent()
    require(inspect() == before, "drawing or backup changed")
    return dict(
        passed=True,
        version=VERSION,
        disk_only=True,
        desktop_used=False,
        can_write=False,
        engineering_clearance=False,
        quantity_verified=False,
        host_verified=False,
        inputs_unchanged=True,
        drawing_and_backup=before,
        source=inventory(a),
        previous=inventory(b),
        saved=inventory(c),
        pairs=dict(original_to_previous=basepair, original_to_saved=whole, previous_to_saved=newpair),
        prior_readable=old,
        raw_changed=len(deltas),
        supplemental=heads,
        schedule=rows,
        model_comparison=eq,
        model_records=samples,
        air_conflicts=conflicts,
        links=refs,
        unverified=unknown,
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, allow_nan=False, indent=2))
