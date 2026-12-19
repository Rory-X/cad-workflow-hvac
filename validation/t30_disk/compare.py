"""Independent comparison to native COM-reopen snapshots. Frame is loaded only *after* decoding."""

# ruff: noqa: E402
from pathlib import Path
import json
import sys
import math
import collections

W = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(W), "CAD_WORKFLOW_ROOT/tools"]
from t30_disk import evidence as ev, store, query
from t30_engine import versions, resize
from eng import require


def assess(name, idx):
    m = versions.source(name, idx["summary"]["sha256"])
    f = m["frame"]
    rows = idx["rows"]
    errors = []
    counts = collections.Counter()
    worst = 0.0
    maxhandle = None
    missing = collections.Counter()
    extra = {}
    require(set(f) == set(rows), "coverage " + name)
    for h, ref in f.items():
        t = rows[h]
        props = t["fields"]
        g = t["geometry"]
        k = t["kind"]
        counts["objects"] += 1
        for field in ("kind", "dxf_class", "layer"):
            if ref[field] != t[field]:
                errors.append([h, field, t[field], ref[field]])
        if k in ("pipe", "pipe_fitting"):
            peers = {v["handle"] for v in m["rows"][h]["neighbors"] if v["basis"] == "water_node_xyz"}
            if peers != set(t["ports"].values()):
                errors.append([h, "water", list(t["ports"].values()), sorted(peers)])
            counts["node_references"] += len(peers)
            if k == "pipe":
                a, b = g["START"], g["END"]
                g = {"lo": list(map(min, a, b)), "hi": list(map(max, a, b))}
                props = {
                    **props,
                    "DNDIAMETER": t["inferred"]["DNDIAMETER"]["value"],
                    "LENGTH": math.dist(a, b),
                    "SELEVATION": a[2],
                    "EELEVATION": b[2],
                }
            else:
                g = {"lo": g["PT0"], "hi": g["PT0"]}
                props = {**props, "INUMBER": len(t["ports"])}
        else:
            if ref["ports"] != t["ports"]:
                errors.append([h, "ports", t["ports"], ref["ports"]])
            counts["port_references"] += len(t["ports"])
        for key, v in ref["fields"].items():
            derived = False
            if k in ("duct", "flex") and key in ("R2", "R3"):
                if "section" not in t["inferred"]:
                    missing["isolated_section"] += 1
                    continue
                a = t["inferred"]["section"]["value"][int(key == "R3")]
                derived = True
            elif key not in props:
                missing[key] += 1
                continue
            else:
                a = props[key]
                derived = key in ("INUMBER", "DNDIAMETER", "LENGTH", "SELEVATION", "EELEVATION")
            if type(a) in (int, float) and type(v) in (int, float):
                same = (
                    abs(a - v) <= 0.15
                    if key in ("LENGTH", "SELEVATION", "EELEVATION")
                    else abs(a - v) <= 0.001
                )
            else:
                same = a == v
            if not same:
                errors.append([h, key, a, v])
            counts["inferred_fields" if derived else "direct_fields"] += 1
        for key, pt in ref["geometry"].items():
            if key not in g:
                errors.append([h, key, "missing"])
                continue
            gap = math.dist(g[key], pt)
            counts["xyz"] += 1
            if gap > worst:
                worst = gap
                maxhandle = h
            if gap > 0.15:
                errors.append([h, key, g[key], pt])
    if m["paths"]:
        mm, trees, proof = ev.projection_basis(idx)
        extra["trees"] = len(trees)
        extra["terminals"] = len(mm["paths"])
        extra["root_by_zone"] = {m["rows"][root]["zone"]: root for root in trees}
        extra["estimates"] = len(proof)
        if {t: p[1] for t, p in m["paths"].items()} != {t: p[1] for t, p in mm["paths"].items()}:
            errors.append(["route"])
        for root in trees:
            zone = m["rows"][root]["zone"]
            a, _ = resize.draft(mm, root)
            b, _ = resize.draft(m, zone)

            def c(x):
                return [
                    (p["handle"], p["width_before"], p["width_after"], p["flow_after"])
                    for p in x["sizing"]
                ]

            if c(a) != c(b):
                errors.append([zone, "sizing"])
    return dict(
        source=name,
        sha256=m["sha256"],
        counts=dict(counts),
        not_compared=dict(missing),
        max_gap_mm=round(worst, 6),
        worst_handle=maxhandle,
        errors=errors,
        **extra,
    )


from hvac_stage.store import decode, sha
from eng import BASE

NAMES = [
    "s1-a",
    "s1-b",
    "air-a",
    "air-b",
    "h13-01",
    "h13-02",
    "h13-03",
    "h13-04",
    "hydro",
    "water",
    "west",
    "gz-5f-h09",
    "gz-5f-h10",
]


def suite():
    results = {}
    samples = {}
    examples = {}
    registered = {}
    water = {}
    totals = collections.Counter()
    unavailable = collections.Counter()
    for n in NAMES:
        decoded = store.load(n)
        registered[n] = decoded["summary"]
        res = assess(n, decoded)
        require(not res["errors"], n + " " + str(res["errors"][:2]))
        results[n] = res
        totals.update(res["counts"])
        unavailable.update(res["not_compared"])
        for h, r in decoded["rows"].items():
            if r["kind"] == "fcu" and "2" in r["ports"]:
                o = query.water(decoded, h)
                water[n + "_" + h] = o
        if n == "gz-5f-h10":
            examples["W2_find"] = query.search(decoded, kind="fcu", contains="W2")
            examples["W2_duct"] = query.neighborhood(decoded, "3BE27", 1)
            examples["W2_water"] = water["gz-5f-h10_3BE2B"]
            examples["floor"] = query.network(decoded, "3BE2B")
        if n == "h13-04":
            examples["H14"] = query.network(decoded, "137")
            examples["H14_reducer"] = query.neighborhood(decoded, "1D7", 1)
            examples["H13-04_change"] = query.compare(store.load("air-a"), decoded)
        if n == "h13-01":
            examples["unread_width"] = query.compare(store.load("s1-a"), decoded)
        print(
            n,
            "compared",
            res["counts"]["objects"],
            "losses",
            res["not_compared"],
            file=sys.stderr,
            flush=True,
        )
    dims = {}
    for name, key in decode(BASE / "kb/source/dwg-hashes.json").items():
        key = key.lower()
        n = "sample:" + name
        idx = store.load(n, key)
        s = idx["summary"]
        samples[n] = s
        if "hvac_dimension" in s["kinds"]:
            dims[name] = query.labels(idx)
        if name == "空调水路.dwg":
            examples["sample_611"] = query.neighborhood(idx, "611", 1)
        if name == "实例-办公楼空调通风初步设计.dwg":
            examples["sample_fcu"] = query.search(idx, kind="fcu", contains="FP-34", limit=3)
            examples["sample_fresh"] = query.search(idx, kind="duct", system="新风系统", limit=3)
            examples["sample_duct"] = query.neighborhood(idx, "2C187", 1)
            examples["sample_dim"] = query.labels(idx, "9F202")
        require(sha(store.disk_source(n, key)[0]) == key, n + " fingerprint drift")
        print(name, s["parsed"], s["unmapped_selected"], file=sys.stderr, flush=True)
    summary = dict(
        matched=dict(totals),
        missing=dict(unavailable),
        drawings=len(results),
        districts=sum(t.get("trees", 0) for t in results.values()),
        paths=sum(t.get("terminals", 0) for t in results.values()),
        sample_count=len(samples),
        sample_tch=sum(s["tch"] for s in samples.values()),
        sample_selected=sum(s["selected_records"] for s in samples.values()),
        sample_parsed=sum(s["parsed"] for s in samples.values()),
        rejected=sum(s["unmapped_selected"] for s in samples.values()),
        labels=sum(s["count"] for s in dims.values()),
        water_paths=len(water) * 2,
        max_gap_mm=max(t["max_gap_mm"] for t in results.values()),
        real_desktop_opened=False,
    )
    return dict(
        summary=summary,
        comparison=results,
        samples=samples,
        registered=registered,
        dimensions=dims,
        equipment_water=water,
        examples=examples,
        scope="历史同版回读独立核对；19 份样图无现场实测真值。未使用 COM，未将推导量当图内明示信息。",
    )


if __name__ == "__main__":
    print(json.dumps(suite(), indent=2, ensure_ascii=False, allow_nan=False))
