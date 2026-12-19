import os
# ruff: noqa: E402
"""Paired independent disk-only regression; this runner contains the test fixture pins, not the product."""

from pathlib import Path
from collections import Counter
import sys
import json

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from t30_resave import bridge as api, store, query, compare
from t30_local.model import fingerprint
from hvac_stage.store import sha
from t30_engine import jobs
from eng import require

G = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
K = "3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654"
F = E / "runs/verify-gz-8105529f4ed6/Full.dwg"
B = E / "runs/verify-recovered-3a2d6077cb54/Recovered.dwg"
ORIG = dict(source=F.as_posix(), expected_sha256=G)
SAVED = dict(source=B.as_posix(), expected_sha256=K)
PAIR = dict(
    source=F.as_posix(), source_sha256=G, candidate=B.as_posix(), candidate_sha256=K, same_lineage=True
)
AREA = dict(title="四层空调风系统平面图", relative_box=[-45000, 0, 45000, 40000])
REF = "3b7097b45501e1935c69c85625b4bad90caab5b50cf9c5b9dff147646d38548e"


def validate():
    require(
        not sys.flags.optimize
        and sys.flags.isolated
        and sys.dont_write_bytecode
        and sha(F) == G
        and sha(B) == K
        and B.stat().st_nlink == 1
        and B.stat().st_file_attributes & 1
        and not F.samefile(B),
        "copy pins",
    )
    for p in (B, F):
        require(
            p.resolve() == p and not any(z.lstat().st_file_attributes & 1024 for z in (p, *p.parents)),
            "links",
        )
    require(sha(E / "validation/releases/spot-1_13-20261214/installed.json") == REF, "baseline drift")
    c = json.loads((HERE / "controls.json").read_bytes())
    require(len(c) == 8 and all(sha(E / n) == k for n, k in c.items()), "witness drift")


def each(view, expect):
    items = []
    first = None
    offset = 0
    while True:
        x = api.t30_resave_compare(**PAIR, view=view, limit=32, offset=offset)
        if not first:
            first = x
        require(
            x["matched"] == expect
            and x["review_sha256"] == first["review_sha256"]
            and x["ordered_set_sha256"] == first["ordered_set_sha256"],
            "unstable pages",
        )
        items.extend(x["items"])
        offset = x["next_offset"]
        if offset is None:
            break
    require(len(items) == expect, "partial")
    return items


def main():
    validate()
    job = jobs.status(jobs.JOB)
    require(job["state"] == "stopped_check_files" and job["execution_retired"] and job["retirement"]["evidence_intact"] and not job["allow_retry"], "state changed")
    proof = {}
    sides = []
    for side, args in [("original", ORIG), ("saved", SAVED)]:
        inv = api.t30_resave_inventory(**args)
        s = store.load(args["source"], args["expected_sha256"])
        v = inv["summary"]
        require(
            v == s.summary
            and v["decoded"] == 9084
            and v["unsupported"] == 1455
            and v["rejected"] == 8
            and v["model_decoded"] == 6184,
            "wrong scope",
        )
        side_rows = {}
        for h in store.order(s.frame.native):
            q = s.rows.get(h)
            side_rows[h] = dict(
                owner=s.w.headers[h][0],
                dxf_class=s.w.headers[h][1],
                status="decoded" if q else "rejected" if h in s.rejected else "unsupported",
                **({k: q[k] for k in compare.PARTS if k in q} if q else {}),
            )
        signatures = dict(
            all=fingerprint(side_rows),
            reactors=fingerprint(s.book["heads"]),
            inserts=fingerprint(s.w.ins),
            rejected=store.order(s.rejected),
            directed_gap=query.gap_rows(s),
        )
        sides.append(s)
        items = []
        for request in ("新风尺寸标注冲突", "盘管风量差异", "接口错位"):
            data = api.t30_resave_issues(**args, request=request, limit=32)
            items.append(data["items"])
        require(
            [len(q) for q in items] == [1, 5, 1] and items[2][0]["delta"] == [0, 0, 4300],
            "unexpected issue set",
        )
        proof[side] = dict(summary=v, signatures=signatures, issues=items)
    expected = api.t30_resave_compare(**PAIR)
    q = expected["summary"]
    require(
        q["states"] == {"matched_projection": 8943, "unverified": 1463, "observed_difference": 141}
        and q["same_geometry"] == q["same_fields"] == q["same_port_maps"] == 9084
        and q["changed_components"] == {"auxiliary": 141},
        "diff",
    )
    a, b = sides
    require(
        a.w.ins == b.w.ins
        and a.book["heads"] == b.book["heads"]
        and a.rejected.keys() == b.rejected.keys()
        and proof["original"]["issues"] == proof["saved"]["issues"],
        "key drift",
    )
    require(
        all(not (compare.changes(old, b.rows[h]).keys() - {"auxiliary"}) for h, old in a.rows.items()),
        "semantic drift",
    )
    aux = each("auxiliary", 143)
    redirects = each("layer_issues", 218)
    other = each("other_records", 101)
    ordinary = each("ordinary", 334)
    updates = each("changes", 141)
    require(
        len({v["handle"] for v in redirects}) == 218
        and all(
            v["verified_pointer_only"]
            and v["destination_is_new_layer"]
            and not v["named_zero"]
            and v["destination"] == "$AUDIT_BAD_LAYER1"
            for v in redirects
        ),
        "redirection mismatch",
    )
    require(
        len({q["handle"] for q in ordinary}) == 334
        and len({q["pipe"] for q in aux}) == 141
        and len({q["device"] for q in aux}) == 62
        and len({q["handle"] for q in updates}) == 141
        and len({q["handle"] for q in other}) == 101
        and all(
            v["peer_same_scope"]
            and v["pipe_slots_match"]
            and v["candidate_device"]["device_auxiliary"]
            and v["connected"] is None
            for v in aux
        )
        and sum(bool(v["candidate_device"]["slots"]) for v in aux) == 17,
        "auxiliary changed",
    )
    sample = api.t30_resave_read(
        **SAVED,
        handles=["2446A", "55E68", "23AE2", "23AE4", "24CFC", "24ECB", "24ECC", "46F6B", "23A9A"],
    )
    require(
        sample["items"][7]["status"] == "rejected"
        and sample["items"][-1]["coordinates"] == "definition_local",
        "scope mixup",
    )
    water = [
        api.t30_resave_water(**SAVED, handle=h)
        for h in ["56405", "56408", "4672F", "46735", "3CF7C", "45A78"]
    ]
    require(
        [x["nearest"][0]["gap"] for t in water[:2] for x in t["candidates"].values()]
        == [0.000141] * 3 + [906.999975] * 3,
        "anchor drift",
    )
    require(
        len(water[2]["relationships"]) == 2 and len(water[3]["relationships"]) == 2,
        "multiple equipment missing",
    )
    layers = Counter(v["source"]["owner"] for v in redirects)
    require(layers == {"C9F3": 182, "CC9D": 36}, "layer groups")
    require(sha(B) == K and sha(F) == G and jobs.status(jobs.JOB) == job, "changed input")
    validate()
    proof.update(
        summary=q,
        review_sha256=expected["review_sha256"],
        water=water,
        sample=sample,
        all_aux=aux,
        all_redirects=redirects,
        other_sha256=fingerprint(other),
        ordinary_sha256=fingerprint(ordinary),
        diff_handles=[q["handle"] for q in updates],
    )
    return dict(
        passed=True,
        desktop_used=False,
        source_files_unchanged=True,
        stage_h14=job["state"],
        evidence_sha256=fingerprint(proof),
        evidence=proof,
    )


if __name__ == "__main__":
    require(sys.argv[1:] == ["--copies", G, K], "仅固定的已授权双版核验")
    print(json.dumps(main(), ensure_ascii=False, allow_nan=False))
