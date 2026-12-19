# ruff: noqa: E402
"""Size is an inference, checked against earlier host frames, not a disk value or live measurement."""

import sys
import json
from pathlib import Path
from collections import Counter

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools"]
from eng import require
from t30_engine.versions import source
from t30_local.model import fingerprint
from t30_resave import bridge, store

PINS = {
    "h13-02": "99dc02edfe0b54cd288819c1e70ee1456a868d38fae142d41d351ce1893c1e07",
    "h13-03": "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
    "h13-04": "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482",
    "gz-5f-h10": "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397",
}


def check():
    cases = {}
    ct = Counter()
    total = 0
    for name, k in PINS.items():
        state = store.load(name, k)
        history = source(name, k)["frame"]
        require(
            history.keys() == state.top.keys() and not state.rejected and state.w.units == "Millimeters",
            "scope mismatch",
        )
        rows = []
        total += len(history)
        ids = store.order(h for h, r in history.items() if r["kind"] == "duct")
        indirect = []
        for i in range(0, len(ids), 32):
            out = bridge.t30_resave_read(name, k, handles=ids[i : i + 32])
            require(not out["can_write"] and not out["live_read"], "wrong permission")
            indirect.extend(out["items"])
        for v in indirect:
            r = v["record"]
            h = r["handle"]
            f = r["fields"]
            datum = v["inferred_only"].get("section")
            prior = history[h]["fields"]
            require(
                "R2" not in f
                and "R3" not in f
                and "section" not in r["inferred"]
                and r["storage_variant"] == "indirect_section"
                and f["R27"] == prior["R27"]
                and f["S3"] == prior["S3"]
                and r["ports"] == history[h]["ports"],
                "cannot treat inferred as raw",
            )
            if not datum:
                require(name == "h13-02" and h == "B8", "unexplained lack of rigid size")
            else:
                require(
                    datum["value"] == [prior["R2"], prior["R3"]]
                    and datum["basis"] == "matching_rigid_ports"
                    and all(
                        any(
                            q["handle"] == j and q["basis"] == "reciprocal_xyz" for q in v["model_links"]
                        )
                        for j in datum["peers"]
                    ),
                    "historical size mismatch",
                )
            strength = "none" if not datum else "two" if len(datum["peers"]) == 2 else "one"
            ct[strength] += 1
            rows.append(
                dict(
                    handle=h,
                    flow=f["R27"],
                    inferred=datum,
                    archive=[prior["R2"], prior["R3"]],
                    evidence=strength,
                )
            )
        cases[name] = dict(
            sha256=k, objects=len(history), sections=rows, projection_sha256=fingerprint(state.rows)
        )
        store.stamp(name, k)
    require(total == 407 and ct == {"two": 46, "one": 24, "none": 1}, "unexpected checks")
    return dict(
        passed=True,
        desktop_used=False,
        object_records=total,
        checks=dict(ct),
        cases=cases,
        evidence_sha256=fingerprint(cases),
    )


if __name__ == "__main__":
    print(json.dumps(check(), ensure_ascii=False, allow_nan=False))
