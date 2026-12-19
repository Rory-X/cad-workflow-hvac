import os
# ruff: noqa: E402
"""Disk and historical COM evidence only. Never create a production stage or connect to the desktop."""

from pathlib import Path
import sys
import json

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from eng import require
from hvac_stage.store import sha, regular, decode
from t30_engine import versions
from t30_intent import scene, planner
from t30_disk import store
from t30_local import model
from t30_project import records, intake, evidence

JOIN = "runs/t30-hydro-08a3055464c74033/Joined.dwg"
AIR = "runs/t30-branch-ba344700dc4c4f23/Air-A.dwg"
BAD = "runs/H04-20261212-185331-05b6d/Hydro-A.dwg"
PIN = {
    JOIN: "3b646087045b15451311b8083a5050cf3da1bbda50cd906f0f639e36e246ad67",
    AIR: "721f35a99a7a817ce65d45c90e1bc4cd41a54e82a1f8c9a9bb80f04e1a59c53f",
    BAD: "4243caabc0e4cdbfb864fbf4f794a4b0718d33164ea8aa517a1c3325c7d49969",
    "runs/t30-hydro-08a3055464c74033/result.json": "d5dfdefeeec3071efb36c4d06071fe86a4e348787f3c350c116723fa7c7b4c1e",
    "runs/t30-hydro-08a3055464c74033/reopened.json": "ce022e45b3e221f0e9435022bf42f278312a51f20da6165ddfbe673775e8fdcd",
}


def getscene(source):
    return scene.load(source, store.disk_source(source)[1], need_top=True)


def case(s, text):
    hit = scene.resolve(s, text)
    require(hit["status"] == "resolved", "不能唯一定位")
    p = planner.project(s, hit["ticket"], hit["semantic"])
    require(p["status"] == "projection" and not p["executed"], "未得到预演")
    return hit["ticket"], p


def run():
    require(all(sha(regular(E / n)) == v for n, v in PIN.items()), "原试件已变化")
    raw = []
    history = []
    for code in ("01", "02", "03", "04"):
        target, spec, b, a, result = versions.proof(code)
        name = spec["source"]
        cand = "h13-" + code
        h = spec["source_sha256"]
        k = sha(target)
        ra = records.scan(name, h)
        rb = records.scan(cand, k)
        ids = sorted({q["handle"] for q in spec["changes"]})
        diff = records.compare(ra, rb, ids)
        require(
            diff["raw_change_set_matches"]
            and not diff["same_file"]
            and diff["changed"] == ids
            and not diff["truncated"],
            "原始签名未对齐",
        )
        raw.append(dict(code=code, summary=diff, handles=ids, archived_route=result["route"]))
        if code in ("03", "04"):
            src = getscene(name)
            dest = getscene(cand)
            ticket, p = case(
                src,
                "把盘管FP-204的代号改为FP-204-H13" if code == "03" else "把办公室A风口风量改为800m3/h",
            )
            verified = intake.review(ticket, p["plan_sha256"])
            require(not verified["can_prepare"] and verified["blocking"], "旧试件不得通过新入口")
            # H13 did not retain a standalone pre-save changed frame. Do not fabricate one to pass the new report gate.
            start = evidence.compare_frame(src.disk, b)
            end = evidence.compare_frame(dest.disk, a)
            expected, tree = evidence.patch(b, p)
            require(
                expected == a and end["tree_sha256"] == tree and not p["executed"], "历史重开核实失败"
            )
            history.append(
                dict(
                    code=code,
                    preview=verified,
                    initial=start,
                    reopened=end,
                    original_grade="H13 historical only",
                    new_receipt=False,
                    changed_frame_present=False,
                )
            )
    require([v["summary"]["changed_count"] for v in raw] == [1, 1, 1, 4], "四版变化数不符")
    full = getscene("gz-5f-h10")
    records.scan(full.source, full.sha)
    ticket, p = case(full, "把5F-10风口合计风量改为1600m3/h，按原比例分配")
    whole = intake.review(ticket, p["plan_sha256"])
    v = whole["independent_recalculation"]
    require(
        len(whole["changes"]) == 10
        and v["to_m3h"] == 1600
        and not whole["can_prepare"]
        and v["guard"]["entities"] == 116917
        and v["guard"]["model"] == 69328
        and v["guard"]["native"] == 320,
        "全层与普通对象统计变化",
    )
    result = []
    for source in (JOIN, AIR):
        key = PIN[source]
        name = str(E / source)
        s = scene.load(name, key, need_top=True)
        require(model.by_sha(key) is None and not s.top["meta"]["readback_objects"], "不是独立读盘样件")
        cases = []
        for prompt in ("把最左侧风口风量改为800m³/h", "把盘管FP-204的代号改为FP-204-P"):
            ticket, p = case(s, prompt)
            rv = intake.review(ticket, p["plan_sha256"])
            require(not rv["can_prepare"] and len(rv["changes"]) in (1, 4), "历史运行副本不允许直接升级")
            cases.append(dict(prompt=prompt, ticket=ticket, review=rv))
        result.append(
            dict(
                sha256=key,
                name=source,
                changes=cases,
                readback_objects_attached=s.top["meta"]["readback_objects"],
                fcu_arms=evidence.covered(s.disk)[2],
            )
        )
    # Validate the separate saved water IDs only *after* identification, never use them to select a pipe.
    base = (E / JOIN).parent
    r = decode(base / "result.json")
    w = decode(base / "reopened.json")
    root = r["shared_equipment"]
    arms = result[0]["fcu_arms"][root]
    require(
        r["ok"]
        and r["reopened"]
        and r["sha256"] == PIN[JOIN]
        and r["post"] == w["fcu"]
        and arms["2"][-2] == r["post"]["2"]
        and arms["3"][1] == r["post"]["3"],
        "水管证据不符",
    )
    bad = scene.load(str(E / BAD), PIN[BAD])
    q = scene.resolve(bad, "把最左侧风口风量改为800m³/h")
    require(q["status"] == "evidence_only" and q["ticket"] is None, "未覆盖图不应返回预演")
    ng = records.compare_files(
        "air-a",
        raw[3]["summary"]["source_sha256"],
        "h13-04",
        raw[3]["summary"]["candidate_sha256"],
        [raw[3]["handles"][0]],
    )
    require(
        ng["unexpected_count"] == 3 and not ng["raw_change_set_matches"], "仅批准风口不应通过上游变化"
    )
    data = dict(
        version="1.7.0",
        archived_pairs=raw,
        reopened_rechecks=history,
        whole=whole,
        standalone=result,
        hydro_reference=r,
        negative_extra=ng,
        negative_unknown=dict(
            status=q["status"], unmapped=bad.disk["summary"]["unmapped_selected"], ticket=q["ticket"]
        ),
        desktop_connections=0,
        production_jobs_created=0,
        scope="验证现有不同版本的磁盘与既有实测重开记录；不等于新项目执行验证。",
    )
    return {**data, "study_sha256": model.fingerprint(data)}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, allow_nan=False, indent=2))
