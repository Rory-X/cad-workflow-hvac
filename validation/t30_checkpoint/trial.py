import os
# ruff: noqa: E402
"""Read installed type metadata, field schedule and previous snapshots. Never issues a trial request."""

from pathlib import Path
from collections import Counter
from copy import deepcopy
import sys
import json
import math

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.append(str(E / "tools"))
from t30_checkpoint import contract as c, ledger, QUEUE, MANIFEST, REVIEW
from t30_engine import jobs, desktop
from t30_engine.versions import source
from t30_stretch.evidence import build
from t30_local.model import fingerprint
from hvac_stage.store import run_locked, sha
from localcad import SHELL
from eng import require


def archived_baseline():
    root, m, p, want = jobs.verified(jobs.JOB)
    require(
        not jobs.fresh(root)
        and jobs.retired.details(root)["evidence_intact"]
        and sha(root / "manifest.json") == MANIFEST
        and len(m["frame"]) == 36
        and len(m["rows"]) == 69,
        "非封存 H14 基准",
    )
    return root, m, p, want


def main():
    root, m, p, want = archived_baseline()
    queue = desktop.write_sequence(p, m)
    require(fingerprint(queue) == QUEUE and build("h14").review["review_sha256"] == REVIEW, "scope")
    require(c.attest(m, queue) == ledger.BINDINGS, "declarations")
    lib = run_locked([str(SHELL), "-NoProfile", "-NonInteractive", "-File", str(c.BRIDGE)], seconds=25)
    require(fingerprint(lib) == c.META, "drift")
    fields = []
    faults = Counter()
    for change in queue:
        ref = m["rows"][change["handle"]]
        v = c.inspect(lib, ref, change)
        fields.append(v)
        for mode in [
            "wrong_disposition",
            "misaligned_type",
            "wrong_id",
            "missing_setter",
            "multiple_getters",
            "unexpected_guid",
        ]:
            d = deepcopy(lib)
            a = next(t for z in d.values() for t in z["types"] if t["name"] == v["interface"])
            members = a["members"]
            put = next(
                m for m in members if m["name"] == v["member"] and m["invoke"] == "INVOKE_PROPERTYPUT"
            )
            if mode == "wrong_disposition":
                put["invoke"] = "INVOKE_PROPERTYPUTREF"
            if mode == "misaligned_type":
                put["parameters"][0]["type"] = "VT_I4"
            if mode == "wrong_id":
                put["dispid"] += 101
            if mode == "missing_setter":
                members.remove(put)
            if mode == "multiple_getters":
                members.append(
                    next(
                        m
                        for m in members
                        if m["name"] == v["member"] and m["invoke"] == "INVOKE_PROPERTYGET"
                    )
                )
            if mode == "unexpected_guid":
                a["guid"] = "unexpected"
            try:
                c.inspect(d, ref, change)
            except ValueError:
                faults[mode] += 1
            else:
                raise AssertionError(mode)
    require(sum(faults.values()) == 204 and len(fields) == 34, "signatures")
    derived = queue[2]
    require(
        derived["field"] == "fields.R28"
        and queue[1]["field"] == "geometry.PT2"
        and queue[1]["handle"] == derived["handle"] == "1D7",
        "wrong R28 sequence",
    )
    comparisons = []
    for name, key, side, frame in [
        (
            "air-a",
            "3919a7a042abb6eef47a86c41d13fc5cb42d32e95c230b170a1f2b0948e0d3d1",
            "before",
            m["frame"],
        ),
        ("air-b", "95c0657750092e068cddc6778fabdd03e171a4da26091ce3f67c192dc4754227", "after", want),
    ]:
        measure = source(name, key)["rows"]["1D7"]["fields"]["R28"]
        g = frame["1D7"]["geometry"]
        length = round(math.dist(g["PT0"], g["PT2"]), 6)
        require(abs(measure - length) <= 0.002 and length == derived[side], "length")
        comparisons.append(
            dict(
                side=side,
                geometry_length=length,
                reference=name,
                reference_sha256=key,
                historical_R28=measure,
            )
        )
    result = dict(
        version=ledger.VERSION,
        status="stopped_check_files",
        source=jobs.SEED,
        plan=jobs.PLAN,
        review=REVIEW,
        projection=p["projected_frame_sha256"],
        manifest=MANIFEST,
        queue=QUEUE,
        bindings=ledger.BINDINGS,
        scope_before=len(m["frame"]),
        top=len(m["rows"]),
        expected_selection=len(want),
        fields=len(fields),
        types=dict(Counter(a["declared"] for a in fields)),
        unique_pairs=len({(a["member"], a["interface"]) for a in fields}),
        checks=fields,
        library_sha256={k: z["sha256"] for k, z in lib.items()},
        lengths=comparisons,
        negative_checks=dict(faults),
        can_execute=False,
    )
    require(
        archived_baseline()[0] == root and jobs.status(jobs.JOB)["state"] == "stopped_check_files",
        "changed trial",
    )
    return dict(
        passed=True, desktop_used=False, real_setters=0, signature=fingerprint(result), proof=result
    )


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, allow_nan=False, indent=2))
