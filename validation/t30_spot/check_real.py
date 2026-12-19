import os
# ruff: noqa: E402
"""Recompute batches from authorized drawing records. Read only the already captured host logs."""

import json
import sys
import re
from pathlib import Path
from collections import Counter

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from t30_spot import bridge as b, plan, desktop as desk, assess
from t30_disk.store import disk_source
from t30_local.model import fingerprint
from t30_recovery import store
from hvac_stage.store import sha

FULL = "CAD_WORKFLOW_ROOT/runs/verify-gz-8105529f4ed6/Full.dwg"
K = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
TITLE = "四层空调风系统平面图"
RECT = [-45000, 0, 45000, 40000]
AREA = dict(title=TITLE, relative_box=RECT)
BROAD = dict(bounds=[-1000000, -1000000, 1000000, 1000000])
ISSUES = ["55E68", "24CFC", "24D08", "24D13", "24D1F", "24D2B"]
PIN = "827acb935c440a3d6d7250c88f40efdb8d634af0de7af0e3606cbaad24d6355c"


def controls():
    f = HERE / "controls.json"
    assert sha(f) == PIN
    v = json.loads(f.read_bytes())
    assert len(v) == 16 and all(sha(store.checked(E / n)) == k for n, k in v.items())
    return v


def study_headers():
    controls()
    o = {}
    for tag, top, unit in [
        ("control", 3, 4),
        ("header", 3, 4),
        ("header-plain", 89, 4),
        ("header-unitless", 2307, 0),
    ]:
        path = E / "runs" / ("spot-" + tag + "-91d5f304cf5a")
        p = path / "Sample.dwg"
        s = (path / "stdout.log").read_bytes().decode("utf-16-le")
        markers = "\n".join(q for q in s.splitlines() if q.startswith(("(GX ", "(NR ")))
        assert (
            f"(NR {top})" in markers
            and f"(GX INSUNITS {unit})" in markers
            and "(GX DBMOD 0)" in markers
            and "(GX FULLOPEN 1)" in markers
            and "(GX WRITESTAT 0)" in markers
            and "_.QUIT" in s
            and "ERROR:" not in s
        )
        if tag == "control":
            assert "(GX FINGERPRINTGUID nil)" in markers and "(GX VERSIONGUID nil)" in markers
            o[tag] = dict(status="variables_not_available_in_core_control", markers=markers)
            continue
        key = sha(p)
        fr = store.load(p.as_posix(), key)
        hd = desk.hints(p, key, fr.family, fr.units)
        vals = {k: float(v) for k, v in re.findall(r"\(GX (TDUCREATE|TDUUPDATE) (\d+\.\d+)\)", markers)}
        assert (
            len(vals) == 2
            and all(abs(vals[k] - hd[k]) < 2e-8 for k in vals)
            and fr.top == top
            and plan.UNITS[fr.units] == unit
        )
        compare = {
            k: [float(v) for v in re.search(r"\(GX " + k + r" \(([-.e+0-9 ]+)\)\)", markers)[1].split()]
            for k in ("EXTMIN", "EXTMAX", "INSBASE")
        }
        assert all(
            len(x) == 3 and max(abs(i - j) for i, j in zip(x, hd[k])) < 0.0001
            for k, x in compare.items()
        )
        o[tag] = dict(
            status="read_only_control_not_T30",
            units=fr.units,
            model=top,
            source=key,
            stored_times={k: hd[k] for k in vals},
            observed_times=vals,
            stored_points={k: hd[k] for k in compare},
            console_points=compare,
        )
    return o


def archive():
    out = {}
    count = 0
    checks = 0
    classes = Counter()
    for n in ("h13-02", "h13-03", "h13-04"):
        key = disk_source(n)[1]
        frames = []
        ids = []
        off = 0
        while off is not None:
            p = b.t30_spot_plan(n, key, area=BROAD, offset=off)
            assert not p["disk_only"] and not p["live_read"]
            batch = p["property_candidates"]
            ids += batch
            r = b.t30_spot_replay(n, key, batch, p["batch_sha256"])
            frames.append(r)
            assert (
                not r["live_read"]
                and not r["can_write"]
                and r["count"] == len(batch) <= 32
                and r["evidence"] == "archived_reopen"
                and not r["ports_confirmed"]
                and not r["comparison"].get("differences")
            )
            classes.update(r["comparison"])
            checks += r["checks"]
            off = p["next_offset"]
        assert len(set(ids)) == len(ids) == p["total"] == {"h13-02": 1, "h13-03": 50, "h13-04": 36}[n]
        count += len(ids)
        out[n] = frames
    assert count == 87 and checks == 548 and classes == {"identity_only": 8, "partial_match": 79}
    for q in ["h13-03", "h13-04"]:
        allitems = {i["handle"]: i for f in out[q] for i in f["items"]}
        flex = allitems["1C4"]["not_equated"]["fields.R2"]
        assert flex["disk"] == 1.3 and flex["observed"] == 1300
        assert (
            "fields.R2" in allitems["1C5"]["only_in_observation"]
            and allitems["1C5"]["observed"]["fields"]["R2"] == 1300
        )
    return dict(total=count, checks=checks, categories=dict(classes), batches=out)


def project():
    issues = {}
    deltas = []
    touched = set()
    for h in ISSUES:
        r = b.t30_spot_plan(FULL, K, issue_target=h)
        lst = r["property_candidates"]
        assert (
            not set(lst) & touched
            and not r["live_read"]
            and not r["can_write"]
            and not r["complete_network"]
        )
        touched.update(lst)
        z = r["disk_evidence"]["issue"]
        assert not z["blocking"] and z["target"] == h
        if h == "55E68":
            assert (
                lst == ["2446A", "24463", "24467"]
                and r["disk_only"] == {"55E68": "no_audited_property_set"}
                and z["label"] == [320, 120]
                and z["section"] == [320, 250]
            )
        else:
            assert (
                len(lst) == 7
                and not r["disk_only"]
                and [item["kind"] for item in r["items"]]
                == ["fcu", "flange", "flex", "flange", "duct", "terminal", "terminal"]
            )
            deltas.append(z["delta"])
            rr = plan.resolve(FULL, K, lst, r["batch_sha256"])
            ab = assess.branch(rr.rows, rr.rows)
            assert len(ab) == 1 and ab[0]["delta"] == z["delta"] and ab[0]["disk_references"] == lst[5:]
        issues[h] = r
    assert deltas == [99, 92, 92, 92, 92] and len(touched) == 38
    atpoint = b.t30_spot_plan(FULL, K, point=[479399.628, 438964.986, 3500], radius=0.2)
    assert {q["handle"] for q in atpoint["items"]} == {"2446A", "55E68"} and atpoint[
        "property_candidates"
    ] == ["2446A"]
    qr = b.t30_spot_plan(FULL, K, area=AREA, filters={"kind": "fcu"})
    assert qr["total"] == 18 and qr["view"]["handle"] == "59E20" and not qr["disk_only"]
    page = 0
    pages = []
    all_items = []
    eligible = []
    off = 0
    allKinds = Counter()
    candidates = Counter()
    excluded = Counter()
    fullscan = None
    while off is not None:
        q = b.t30_spot_plan(FULL, K, area=BROAD, offset=off, limit=32)
        chunk = q["items"]
        assert (
            0 < len(chunk) <= 32
            and q["units"] == "Unitless"
            and q["total"] == 6184
            and q["counts"] == dict(top_native_considered=7601, undecoded_before_window=1417)
        )
        all_items.extend(r["handle"] for r in chunk)
        eligible.extend(q["property_candidates"])
        allKinds.update(r["kind"] for r in chunk)
        candidates.update(r["kind"] for r in chunk if not r["disk_only_reason"])
        excluded.update(r["kind"] for r in chunk if r["disk_only_reason"])
        key = q["ordered_set_sha256"]
        assert not fullscan or fullscan == key
        fullscan = key
        page += 1
        pages.append(
            dict(
                page=page,
                offset=off,
                count=len(chunk),
                eligible=len(q["property_candidates"]),
                first=chunk[0]["handle"],
                last=chunk[-1]["handle"],
                batch_sha256=q["batch_sha256"],
            )
        )
        off = q["next_offset"]
    assert (
        all_items == sorted(set(all_items), key=lambda h: int(h, 16))
        and len(all_items) == 6184
        and fingerprint(all_items) == fullscan
        and page == 194
        and len(eligible) == 5430
        and sum(excluded.values()) == 754
    )
    rejected = b.t30_spot_plan(FULL, K, handles=["24235", "251DF", "46F6B", "49803"])
    assert len(rejected["disk_only"]) == 4 and rejected["batch_sha256"] is None
    assert sha(Path(FULL)) == K
    return dict(
        issues=issues,
        by_point=atpoint,
        by_title=qr,
        unsupported=rejected,
        stats=dict(
            model=30396,
            top_native=7601,
            unpositioned_or_undecoded_before_window=1417,
            screened=len(all_items),
            eligible=len(eligible),
            no_com_mapping=sum(excluded.values()),
            disk_types=dict(allKinds),
            property_candidates=dict(candidates),
            excluded=dict(excluded),
            ordered_sha256=fullscan,
        ),
        page_index=pages,
    )


def check():
    assert not sys.flags.optimize
    bin = study_headers()
    r = archive()
    z = project()
    controls()
    x = dict(controls=bin, history=r, reference=z)
    return dict(
        passed=True,
        live_tested=False,
        desktop_read=False,
        started_CAD=False,
        evidence_sha256=fingerprint(x),
        **x,
    )


if __name__ == "__main__":
    assert sys.argv[1:] == ["--copy", FULL, K]
    print(json.dumps(check(), ensure_ascii=False, indent=2))
