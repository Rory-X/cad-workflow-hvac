import os
# ruff: noqa: E402
"""Fixed post-save evidence audit. Explicit, disk-only; no open documents or new jobs."""

from pathlib import Path
from collections import Counter
import hashlib
import json
import sys

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))
from eng import require
from t30_local.model import fingerprint
from t30_resave import store, compare, query
from t30_recovery.compare import same_scope
from t30_circuit import views
from t30_engine import jobs
from t30_spot import plan

A = E / "runs/verify-recovered-3a2d6077cb54/Recovered.dwg"
B = E / "runs/GZ-Recovered/示例项目综合办公楼-恢复版.dwg"
BACK = B.with_suffix(".bak")
OLD = "3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654"
NEW = "cb0168dfcb024701209a89540a6731c3c04961f4ad860a322fd4d2a9e3444f24"
PIN = "0bba3ee530d3dddb0da4a566f52ca7ddefe3acb6d9de624351172da6fdd7c45d"


def sha(p):
    require(
        p.is_file()
        and p.resolve() == p
        and p.stat().st_nlink == 1
        and not any(q.lstat().st_file_attributes & 1024 for q in (p, *p.parents)),
        "not independent",
    )
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check():
    require(
        sha(E / "validation/releases/intentfix-1_16_1-20261214/installed.json") == PIN,
        "use a matching source release",
    )
    jobs.validate_installation()
    require(
        not A.samefile(B)
        and not A.samefile(BACK)
        and not B.samefile(BACK)
        and sha(A) == sha(BACK) == OLD
        and sha(B) == NEW,
        "previous backup, current version or lineage not verified",
    )
    require(not any(B.parent.glob("*.dwl*")), "working drawing has a lock")
    return {
        k: dict(sha256=sha(p), size=p.stat().st_size, mtime_ns=p.stat().st_mtime_ns)
        for k, p in [("old", A), ("backup", BACK), ("current", B)]
    }


def run():
    initial = check()
    a = store.load(A.as_posix(), OLD)
    b = store.load(B.as_posix(), NEW)
    x = a.frame
    y = b.frame
    require(
        a.profile == b.profile == "resaved" and x.key == a.key == OLD and y.key == b.key == NEW,
        "saved versions only",
    )
    overlap = same_scope(x, y)
    native = x.native | y.native
    linked = sum(x.rows[k][:2] == y.rows[k][:2] for k in x.native & y.native)
    require(linked >= 0.8 * max(len(x.native), len(y.native)) and linked, "class/owner mismatch")
    raw = []
    counts = Counter()
    cols = Counter()
    states = Counter()
    wrong = []
    equal = []
    unsupported = []
    observed = []
    extra = []
    for h in store.order(x.hashes.keys() | y.hashes.keys()):
        before_hash, after_hash = x.hashes.get(h), y.hashes.get(h)
        if before_hash != after_hash:
            kind = "added" if not before_hash else "removed" if not after_hash else "changed"
            cls = (
                "native"
                if h in native
                else "other_entity"
                if h in x.rows or h in y.rows
                else "other_record"
            )
            counts[cls + "_" + kind] += 1
            raw.append(
                dict(
                    handle=h,
                    status=kind,
                    scope=cls,
                    class_before=x.rows[h][0] if h in x.rows else None,
                    class_after=y.rows[h][0] if h in y.rows else None,
                    before=before_hash,
                    after=after_hash,
                )
            )
        if h not in native:
            continue
        t = compare.one(a, b, h)
        states[t["status"]] += 1
        if not t["comparable"]:
            unsupported.append(h)
        elif t["change_keys"]:
            cols.update(t["change_keys"])
            wrong.append(t)
        else:
            equal.append(h)
        if t["comparable"]:
            if fingerprint(a.rows[h]) != fingerprint(b.rows[h]):
                observed.append(h)
            if a.rows[h].get("kind") == "pipe" and b.rows[h].get("kind") == "pipe":
                extra += compare.water_items(a, b, h)
    require(
        len(native) == sum(states.values()) == len(equal) + len(unsupported) + len(wrong),
        "native count",
    )
    ac = views.Analysis(a.top, a.meta())
    bc = views.Analysis(b.top, b.meta())
    baseline = [ac.circuit(c) for c in ac.graph.components]
    target = [bc.circuit(c) for c in bc.graph.components]
    transfers = [views.handoff(ac, bc, h, ac.token(h)) for h in ac.graph.components]
    checks = [z for z in transfers if not z["same_projection"]]
    require(all(not z["verified_equivalence"] for z in transfers), "projection not equivalence")

    def issues(s):
        return {
            k: query.inspect(s, k, None, None, 0, 32)
            for k in ["盘管风量差异", "新风尺寸标注冲突", "接口错位"]
        }

    left = issues(a)
    right = issues(b)
    ids = bc.index("r27_difference", limit=32)
    conflicts = []
    for item in ids["items"]:
        k = item["handle"]
        link = bc.circuit(item["component"])
        token = item["circuit_sha256"]
        require(not item["blocking"] and len(link["ducts"]) == 1, "not the expected simple duct")
        z = link["ducts"][0]
        heads = z["terminal_handles"]
        j = z["duct"]
        require(
            k in ac.graph.group
            and ac.token(ac.graph.group[k]) != token
            and set(b.rows[j]["other_references"]) == set(heads),
            "old token or attribution",
        )
        conflicts.append(
            dict(
                fcu=k,
                duct=j,
                point=item["point"],
                tag=item["tag"],
                terminals=heads,
                original=z["raw_R27"],
                total=z["terminal_sum"],
                diff=z["sum_minus_duct"],
                latest_token=token,
                keep_duct=bc.impact(k, token, "retain_ducts")["fields"],
                keep_outlets=bc.impact(k, token, "retain_outlets")["fields"],
            )
        )
    require(
        not ids["next_offset"]
        and {(x["fcu"], x["duct"], x["diff"]) for x in conflicts}
        == {(x["fcu"], x["target"], x["delta"]) for x in right["盘管风量差异"]["items"]},
        "wind audit mismatch",
    )
    unassigned = [
        c["summary"]
        for c in target
        if c["summary"]["declared_slot4_count"] and not c["summary"]["comparable"]
    ]
    require(
        set(a.w.records) == set(b.w.records)
        and set(a.rows) == set(b.rows)
        and set(a.rejected) == set(b.rejected),
        "selected set changed",
    )
    require(
        x.native == y.native and x.hashes.keys() == y.hashes.keys() and x.rows.keys() == y.rows.keys(),
        "unexplained added or removed records",
    )
    changed_payload = store.order(h for h in a.w.records if a.w.records[h] != b.w.records[h])
    note = {}
    for h in unsupported:
        note[h] = dict(
            class_name=y.rows[h][0],
            scope=y.location(h),
            cause=b.rejected.get(h, {}).get("reason", "unsupported_class"),
            selected=h in b.w.records,
        )
    require(len(note) == len(y.native) - len(b.rows), "omissions mismatch")
    batches = []
    for v in conflicts:
        h = v["fcu"]
        cid = bc.graph.group[h]
        picks = [h] + [x for x in bc.graph.components[cid] if x != h] + v["terminals"]
        expected = next(w for w in right["盘管风量差异"]["items"] if w["fcu"] == h)
        require(
            set(picks) == set(expected["members"]) and len(picks) == 7, "unexpected group membership"
        )
        batches.append(("盘管风量差异", h, picks))
    for z in right["新风尺寸标注冲突"]["items"]:
        batches.append(("新风尺寸标注冲突", z["target"], [z["target"], z["duct"], *z["adjacent"]]))
    for z in right["接口错位"]["items"]:
        batches.append(("接口错位", z["target"], [z["target"], z["peer"]]))
    prepared = []
    for topic, h, handles in batches:
        res = plan.prepare(B.as_posix(), NEW, handles=handles).meta
        require(
            res["can_write"] is False
            and not res["live_read"]
            and set(res["property_candidates"]) | set(res["disk_only"]) == set(handles),
            "not a disk plan",
        )
        prepared.append(
            dict(
                topic=topic,
                focus=h,
                handles=handles,
                candidates=res["property_candidates"],
                omitted=res["disk_only"],
                live_read=res["live_read"],
                can_write=res["can_write"],
            )
        )
    require(
        len(prepared) == 7 and all(left[k]["items"] == right[k]["items"] for k in right),
        "issues changed",
    )
    require(initial == check(), "input changed")
    return dict(
        version="1.16.1",
        disk_only=True,
        source_history=initial,
        no_writes=True,
        native_equivalence_proved=False,
        live_read=False,
        approved=False,
        old=a.meta(),
        current=b.meta(),
        model_class_overlap=overlap,
        native_owner_overlap=linked,
        old_hashes=len(x.hashes),
        new_hashes=len(y.hashes),
        old_layers=len(x.layers),
        new_layers=len(y.layers),
        old_layers_issues=len(x.issues),
        new_layer_issues=len(y.issues),
        native_states=dict(states),
        selected_count=len(a.w.records),
        changed_selected_payloads=len(changed_payload),
        different_payload_handles_sha256=fingerprint(changed_payload),
        rejected_before=len(a.rejected),
        rejected_after=len(b.rejected),
        unsupported_class_after=len(y.native) - len(b.w.records),
        unsupported_inventory=note,
        raw_native_by_class=dict(
            sorted(Counter(y.rows[h][0] for h in y.native if x.hashes[h] != y.hashes[h]).items())
        ),
        ordinary_diff_count=sum(1 for h in y.rows if h not in y.native and x.hashes[h] != y.hashes[h]),
        changed_keys=dict(cols),
        exact_known_field_deltas=observed,
        changed_native=wrong,
        unsupported_count=len(unsupported),
        unsupported_sha256=fingerprint(unsupported),
        pipe_aux_changes=extra,
        raw_counts=dict(counts),
        raw=raw,
        air_before=ac.index()["counts_before_filter"],
        air_after=bc.index()["counts_before_filter"],
        old_circuit_fingerprint=fingerprint(baseline),
        latest_circuit_fingerprint=fingerprint(target),
        transfer_count=len(transfers),
        same_projection_count=len(transfers) - len(checks),
        different=checks,
        transfer_sha256=fingerprint(transfers),
        latest_conflicts=conflicts,
        latest_blockers=unassigned,
        old_issues=left,
        current_issues=right,
        desktop_eligibility=False,
        exclusions=["包含 .bak 的工作目录不能用作独立只读现场副本，未生成现场请求。"],
        disk_plan=prepared,
    )


if __name__ == "__main__":
    require(
        sys.flags.isolated
        and sys.dont_write_bytecode
        and not sys.flags.optimize
        and sys.argv[1:] == ["--pair", OLD, NEW],
        "explicit copy pair required",
    )
    record = run()
    print(
        json.dumps(
            dict(**record, report_sha256=fingerprint(record)),
            allow_nan=False,
            indent=2,
            ensure_ascii=False,
        )
    )
