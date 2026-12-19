import os
# ruff: noqa: E402
"""Read fixed ordinary controls and authorized snapshots, no GUI or DWG writes."""

import sys
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools"]
from t30_recovery import bridge as b, store
from t30_local.model import fingerprint
from hvac_stage.store import sha

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
LAB = E / "runs/layer-witness-91d5f304cf5a"
FULL = "CAD_WORKFLOW_ROOT/runs/verify-gz-8105529f4ed6/Full.dwg"
K = "8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6"
HY = "82b57ec60d02e44a9ebb475e2999b049e8dfb4fea7e0417bfd60cf2d962161ee"
HY2 = "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c"
H10 = "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397"
Q = HERE / "controls.json"
PIN = "097de755e9a9efd3d883bfe34e70b2b70148d013b50e3b254cb1a8c0d9b6ecaa"


def controls():
    assert sha(Q) == PIN
    d = json.loads(Q.read_bytes())
    assert len(d) == 41
    for n, v in d.items():
        assert sha(store.checked(E / n)) == v
    return d


def control(n):
    p = LAB / n / "Result.dwg"
    return p.as_posix(), controls()[p.relative_to(E).as_posix()]


def check():
    assert not sys.flags.optimize
    logs = {}
    d = controls()
    for x, r, lv, col in [
        ("layer", "readLayer", "0", 2),
        ("color", "readColor", "0", 4),
        ("back", "readBack", "TEST_HATCH", 2),
        ("other", "readOther", "TEST_HATCH", 4),
    ]:
        f = LAB / r
        st = json.loads((f / "status.json").read_bytes())
        assert st["exit"] == 0 and st["input"] == control(x)[1] and st["ok"] and st["result"] is None
        s = (f / "stdout.log").read_bytes().decode("utf-16-le")
        assert f"(BEFORE 33 HATCH {lv} {col} 2)" in s and "(FINISH Test.dwg 0)" in s
        logs[x] = dict(layer=lv, color=col, insertions=2, sha256=st["input"])
    samples = {}
    for name, expect in [
        ("back", "same_payload_except_pointer"),
        ("other", "additional_payload_difference"),
        ("seed", "unproved"),
    ]:
        res = b.t30_recovery_compare(*control("layer"), *control(name), True, focus="33")
        entry = res["items"][0]
        assert (
            entry["layer_evidence"] == expect
            and entry["source"]["direct_insert_count"] == entry["candidate"]["direct_insert_count"] == 2
            and res["summary"]["entity_changes"] == 1
            and not res["summary"]["mapped_records_only_layer_redirects"]
        )
        samples[name] = res
    hyd = b.t30_recovery_compare("hydro", HY, "h13-03", HY2, True, "native")
    r = hyd["items"][0]
    assert (
        r["handle"] == "137"
        and "fields.S5" in r["changed_fields"]
        and r["old_fields"]["fields"]["S5"] == "FP-204"
        and r["new_fields"]["fields"]["S5"] == "FP-204-H13"
        and hyd["matched"] == 1
        and hyd["summary"]["raw_records"]["other_changes"] == 2
    )
    group = b.t30_layer_refs("gz-5f-h10", H10)
    assert (
        group["matched"] == 0
        and group["summary"]["model"] == 69328
        and group["summary"]["entity_templates"] == 133300
    )
    own = b.t30_layer_refs(FULL, K, view="owners")
    s = own["summary"]
    assert (
        s["records"],
        s["owned_entities"],
        s["entity_templates"],
        s["model"],
        s["all_native"],
        s["model_native"],
    ) == (109894, 95586, 105605, 30396, 10547, 7601)
    assert [
        (o["owner"], o["issues"], o["direct_inserts"], o["header_inserts"]) for o in own["items"]
    ] == [("C9F3", 182, 0, 0), ("CC9D", 36, 0, 0)]
    items = []
    offset = 0
    while offset is not None:
        p = b.t30_layer_refs(FULL, K, offset=offset, limit=40)
        items.extend(p["items"])
        offset = p["next_offset"]
    assert len(items) == len({x["handle"] for x in items}) == 218 and all(
        row["kind"] == "HATCH"
        and row["issue"] == "null_reference"
        and row["raw_layer_handle"] == "0"
        and row["resolved_layer_handle"] == "7"
        and row["resolved_layer"] == "0"
        and row["simple_hatch_evidence"]
        for row in items
    )
    assert {"14BD1", "14BD2"} <= {t["handle"] for t in items}
    legit = b.t30_layer_refs(FULL, K, focus="1C8A4")["items"][0]
    assert legit["issue"] is None and legit["raw_layer_handle"] == "7" and legit["resolved_layer"] == "0"
    f = store.load(FULL, K)
    native = b.compare.read_native(FULL, f)
    assert len(native) == 10547
    p = b.compare.compare(f, f, native, native, "original_issues", limit=1)
    assert (
        p["summary"]["flagged_reference_fates"] == {"still_invalid": 218}
        and p["summary"]["native"]["before"] == {"decoded": 9084, "rejected": 8, "unsupported": 1455}
        and not p["summary"]["mapped_records_only_layer_redirects"]
        and p["summary"]["checks"]["same_bytes"]
        and p["summary"]["raw_records"]["unchanged"] == 109894
    )
    old = {
        h: b.compare.reduced(native[h])
        for h in ["2446A", "55E68", "24463", "24467", "24CFC", "24ECB", "24ECC", "56886", "564C9"]
    }
    assert old["2446A"]["fields"]["R3"] == 250 and old["55E68"]["fields"]["S1"].startswith("320×120mm")
    assert (
        old["24ECB"]["fields"]["R27"] + old["24ECC"]["fields"]["R27"] - old["24CFC"]["fields"]["R27"]
        == 99
    )
    assert sha(Path(FULL)) == K and controls() == d
    obj = dict(
        ordinary_readbacks=logs,
        ordinary_comparisons=samples,
        archived_native=hyd,
        control_floor=group,
        original=own,
        issues=items,
        legitimate_zero=legit,
        same_file_negative=p,
        native_sample=old,
    )
    return dict(
        evidence_sha256=fingerprint(obj),
        passed=True,
        desktop_used=False,
        cad_started=False,
        recovered_project_verified=False,
        **obj,
    )


if __name__ == "__main__":
    assert sys.argv[1:] == ["--copy", FULL, K] and not sys.flags.optimize
    print(json.dumps(check(), ensure_ascii=False, indent=2))
