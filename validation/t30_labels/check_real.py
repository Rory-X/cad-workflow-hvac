import os
# ruff: noqa: E402
"""Disk-only full sample census, registration cross-check and immutable plan exercise."""

import sys
import json
import itertools
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from eng import require
from hvac_stage.store import sha, decode
from t30_disk.store import disk_source
from t30_intent import bridge as intents
from t30_labels import bridge as api, schedule, store, links, impact
from t30_local.model import fingerprint

OFFICE = "sample:实例-办公楼空调通风初步设计.dwg"
DUST = "sample:除尘风管.dwg"
FIRE = "sample:风管防排烟.dwg"
SECOND = "sample:实例-除尘风管.dwg"
BOTH = "把5F-10风口合计风量调整为1600 m³/h，按原比例分配"
SINGLE = "把 W2 区 5F-04 的风口风量改为1100 m³/h"
TRIAL = "将送风系统联动改径并同步文字"
BRANCH = "2f4eef740ca0331b79e4cbf9722da802b347929f12f4e3cbaef42c3bf6dc7ba4"
JOIN = "CAD_WORKFLOW_ROOT/runs/t30-hydro-08a3055464c74033/Joined.dwg"
JOIN_SHA = "3b646087045b15451311b8083a5050cf3da1bbda50cd906f0f639e36e246ad67"


def all_samples():
    table = E / "kb/source/dwg-hashes.json"
    require(
        sha(table) == "ee73d796745c234ba07bef1f93153d87c7e4ae41cb7c50023794d7fbfc9d0af5", "样图清单变更"
    )
    inventory = []
    all_items = []
    matrix = Counter()
    examples = {}
    checks = 0
    for name, key in sorted(decode(table).items()):
        key = key.lower()
        src = "sample:" + name
        book = store.load(src, key)
        r = links.links(book, limit=20)
        items = r["items"][:]
        n = r["next_offset"]
        while n is not None:
            res = links.links(book, offset=n, limit=20)
            items.extend(res["items"])
            n = res["next_offset"]
        require(
            len({t["dimension"] for t in items})
            == len(items)
            == r["matched"]
            == r["coverage"]["dimensions"],
            "分页漏项",
        )
        report = Counter()
        for t in items:
            status = t["agreement"]
            old = t["axis_only"]["state"]
            h = t["dimension"]
            j = t["duct"]
            report[old] += 1
            matrix[old + "/" + status] += 1
            if j:
                reverse = links.links(book, j)
                a = book["heads"][h]
                b = book["heads"][j]
                require(
                    reverse["items"] == [t]
                    and a["outgoing"] == a["raw_set"] == a["incoming"] == [j]
                    and b["outgoing"] == b["raw_set"] == b["incoming"] == [h]
                    and a["resolved"] == {j: store.DUCT}
                    and b["resolved"] == {h: store.TAG},
                    "双向引用异议",
                )
                checks += 1
            elif old == "values_agree":
                require(not t["preview_supported"], "位置相符无引用误接")
            all_items.append(dict(source=src, sha256=key, **t))
        inventory.append(
            {k: v for k, v in r.items() if k not in ("items", "focus", "focus_reference", "next_offset")}
            | dict(source=src, axis_only=dict(report))
        )
        if src == OFFICE:
            examples["rect"] = api.t30_label_preview(src, key, "5EC30", [630, 200], 0.0, 50.0)
            examples["unchanged_rejected"] = api.t30_label_compare(
                src, key, "5EC30", [630, 200], examples["rect"]["preview_sha256"], src, key, 0.0, 50.0
            )
            require(
                "no_new_version" in examples["unchanged_rejected"]["issues"]
                and not examples["unchanged_rejected"]["readable_projection_matches"],
                "原图误作结果",
            )
        if src == SECOND:
            examples["circle"] = api.t30_label_preview(src, key, "81A", [400])
            require(examples["circle"]["proposal"]["S1_after"] == "%%C400mm|||", "圆管模板")
        if src == FIRE:
            examples["geometry_only"] = api.t30_label_preview(src, key, "BBC", [800, 200])
            require(not examples["geometry_only"]["proposal"], "只靠图面误联")
        if src == DUST:
            examples["conflict"] = api.t30_label_preview(src, key, "246D", [620])
            require("value_conflict" in examples["conflict"]["blocking"], "尺寸冲突未检出")
        store.current(src, key)
    require(
        len(inventory) == len({v["sha256"] for v in inventory}) == 19
        and len(all_items) == 97
        and checks == 82
        and matrix
        == {
            "values_agree/values_agree": 41,
            "no_axis_match/values_agree": 35,
            "ambiguous/values_agree": 4,
            "ambiguous/value_conflict": 2,
            "no_axis_match/not_compared": 9,
            "values_agree/not_compared": 6,
        },
        "实图交叉表变化 " + str(matrix),
    )
    return dict(
        drawings=inventory,
        items=all_items,
        reverse_verified=checks,
        cross=dict(matrix),
        examples=examples,
    )


def layout_check(plan):
    tags = plan["items"]
    require(
        len(tags) == len({t["duct"] for t in tags})
        and not plan["can_write"]
        and not plan["created_dimensions"],
        "试排重复或状态不符",
    )
    new = []
    notes = []
    ducts = {
        e["duct"]: schedule.xy_box(
            e["axis_wcs_mm"]["START"], e["axis_wcs_mm"]["END"], e["section_mm"][0] / 2
        )
        for e in tags
    }
    for t in tags:
        p = t["placement"]
        h = t["duct"]
        if p["center"] is None:
            notes.append(h)
            continue
        for kind, b in [("label", p["estimated_xy_box"])] + [
            ("leader", b) for b in p.get("leader_boxes", [])
        ]:
            require(
                not any(
                    schedule.overlap(b, bx) for name, bx in ducts.items() if kind == "label" or name != h
                ),
                "字框或引线与管带冲突 " + h,
            )
            new.append((h, kind, b))
    conflicts = [
        (a, b)
        for a, b in itertools.combinations(new, 2)
        if a[0] != b[0] and schedule.overlap(a[2], b[2])
    ]
    require(not conflicts, "新标注之间冲突")
    return dict(
        new_rectangles=len(new),
        pairs_tested=sum(a[0] != b[0] for a, b in itertools.combinations(new, 2)),
        overlaps=conflicts,
        manual=notes,
    )


def intent(source, command):
    t = intents.t30_intent_resolve(source, command)["ticket"]
    p = intents.t30_intent_plan(t)
    result = api.t30_label_impact(t, p["plan_sha256"])
    require(
        not result["can_write"]
        and not result["executed"]
        and not result["professional_count"]
        and intents.t30_intent_plan(t) == p,
        "复核修改了计划",
    )
    return dict(ticket=t, plan=p, impact=result)


def integrated():
    cases = {}
    for key, source, phrase, n in [
        ("whole", impact.H10, BOTH, 6),
        ("single", impact.H10, SINGLE, 5),
        ("unequal", impact.H10, BOTH.replace("1600", "1600.0001"), 6),
        ("trial", "h13-04", TRIAL, 4),
        ("a", "air-a", "把办公室A的风口风量改为800m³/h", 3),
        ("plain", "s1-a", "将直风管的截面改为630×200毫米", 1),
        ("hydro", "hydro", "把盘管 FP-204 的代号改为 FP-204-H13", 1),
    ]:
        case = cases[key] = intent(source, phrase)
        r = case["impact"]
        require(
            r["ordinary_count"] == n and r["included_in_original"] == (4 if key == "trial" else 0),
            "普通文字误判 " + key + " " + str(r["ordinary_count"]),
        )
    full = cases["whole"]["impact"]
    require(
        full["details"]["proposed_flow_m3h"] == 15450
        and full["details"]["checked_count"] == 39
        and len(full["details"]["unbound_plain_size_handles"]) == 21
        and full["original_event_count"] == 10,
        "H10 图账异常",
    )
    require(
        any("按图面 X 递增" in t["suggested"] for t in cases["unequal"]["impact"]["ordinary"]),
        "不等分未改说明",
    )
    require(
        cases["trial"]["impact"]["backend_plan_sha256"] == BRANCH
        and cases["trial"]["impact"]["original_event_count"] == 34,
        "分支预演变更",
    )
    return cases


def layout():
    h = impact.H10
    k = impact.H10_SHA
    args = dict(source=h, expected_sha256=k)
    all_seven = api.t30_label_schedule(**args)
    require(
        len(all_seven["items"]) == 52
        and len(all_seven["roots"]) == 7
        and all_seven["total_m3h"] == 15200,
        "H10 现状计数",
    )
    groups = {}
    local = []
    for root, z in all_seven["roots"].items():
        r = api.t30_label_schedule(**args, root=root)
        require(r["zone"] == z, "分区错配")
        groups[z] = r["summary"]
        local.extend(
            [
                (v["duct"], v["placement"]["estimated_xy_box"])
                for v in r["items"]
                if v["placement"]["center"]
            ]
        )
    collisions = [
        (a[0], b[0]) for a, b in itertools.combinations(local, 2) if schedule.overlap(a[1], b[1])
    ]
    require(len(collisions) > 0, "回归缺少单独排放反例")
    trial = api.t30_label_schedule("h13-04", disk_source("h13-04")[1], "137", 50, {})
    require(
        trial["registered_resize_sha256"] == BRANCH
        and len(trial["ordinary_resize_hints"]) == 4
        and trial["tch_dimensions"] == 0,
        "工作包或说明变化",
    )
    unknown = api.t30_label_schedule(JOIN, JOIN_SHA, scale=50)
    require(
        unknown["section_basis"] == "adjacent_sections_inferred_from_disk"
        and len(unknown["items"]) == 9
        and "137" in unknown["roots"],
        "无登记图失败",
    )
    c2 = api.t30_label_schedule(
        **args, root="3BE1B", options={"flow_changes": {"3BE7B": 800, "3BE7C": 800}}
    )
    require(c2["blocking"] and c2["total_m3h"] == 1600 and not c2["can_stage"], "尺寸阻塞丢失")
    return dict(
        floor=all_seven,
        individual=groups,
        separate_label_overlap=collisions,
        global_checks=layout_check(all_seven),
        trial=trial,
        trial_checks=layout_check(trial),
        unregistered=unknown,
        unknown_checks=layout_check(unknown),
        c2_resize_diagnostic=c2,
    )


def main():
    samples = all_samples()
    lay = layout()
    cases = integrated()
    out = dict(
        samples=samples, layout=lay, intents=cases, desktop_used=False, dwg_written=False, passed=True
    )
    return out | dict(evidence_sha256=fingerprint(out))


if __name__ == "__main__":
    print(json.dumps(main(), ensure_ascii=False, indent=2, allow_nan=False))
