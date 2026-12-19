import os
# ruff: noqa: E402
"""Verify open-scope boundaries and the author-created INSERT fixture. No CAD connection or output files."""

import sys
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from t30_placements import store, query, bridge, align, issues
from t30_disk.store import disk_source
from t30_local.model import fingerprint
from hvac_stage.store import decode, sha, regular
from eng import require

FIX = E / "runs/placement-test-18d943b8508a"
DIGEST = "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853"
FIXTURES = {
    "fixture.dwg": DIGEST,
    "expected.json": "969a84e7b6ac00bb20fbb61f581426e8d7e47b8195d572e674a7b3fad5144f8d",
    "case.dxf": "da24620077676ce11700568c786cd94d87b6c503598cb6a8dca18c6e6d97adb2",
    "create.log": "91ecbe434dc8a8eec3604af6938ea627f068a15d497f64b27f61b0269a922227",
}
FIXTURES.update(
    {
        "single/read.log": "9d80845eff1a6384c30507aa948963ad556b5782343a627e11a0a72aca584e14",
        "single/result.txt": "bc228dc591e1921c0696b3e7259ab1baf6555341e640c2cc88d9c72f861d96c5",
        "single/Read.scr": "768508b085568033329ec8b8c9403ce505858a85aa00d5674cce35a744758fd0",
        "single/temporary.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    }
)
FLOW = "找出盘管风量差异"
DIM = "核对新风尺寸标注冲突"
WIN = dict(title="一层空调风系统平面图", relative_box=[-45000, 0, 45000, 40000])
FOUR = WIN | dict(title="四层空调风系统平面图")


def fixture():
    for f, k in FIXTURES.items():
        require(sha(regular(FIX / f)) == k, "独立样件变动 " + f)
    host = (FIX / "single/read.log").read_bytes().decode("utf-16le", "replace")
    require("(MEASURED 6)" in host and "_.QUIT" in host, "无真实回读")
    coords = []
    for line in (FIX / "single/result.txt").read_text("ascii").splitlines():
        k, *nums = line.split("|")
        p = list(map(float, nums))
        require(len(p) == 6, "坐标遗漏")
        coords.append((k, (p[:3], p[3:])))
    expected = decode(FIX / "expected.json")
    path = (FIX / "fixture.dwg").as_posix()
    s = store.load(path, DIGEST)
    scope = query.catalog(s, "all")
    leaf = next(v for v in scope["items"] if v["name"] == "CHECK_LEAF")
    require(
        (leaf["model_paths"], leaf["paper_paths"], leaf["incoming_insert_handles"]) == (12, 1, 9),
        "实例计数错误",
    )
    placed = (
        query.find(s, "model", dict(kind="line"), limit=40)["items"]
        + query.find(s, "paper", dict(kind="line"))["items"]
    )
    require(
        len(placed) == len(expected) == 13 and len(set(v["identity_sha256"] for v in placed)) == 13,
        "唯一实例或阵列错误",
    )
    line = placed[0]["handle"]
    require(
        len(set(v["handle"] for v in placed)) == 1 and query.read(s, line)["status"] == "needs_choice",
        "共享定义未消歧",
    )
    checks = []
    selected = set()
    proofs = set()

    def errors(value, truth):
        return max(math.dist(value["points"][k], p) for k, p in zip(("START", "END"), truth))

    for row in placed:
        matches = [
            (i, errors(row, d["xyz"]))
            for i, d in enumerate(expected)
            if row["effective_layer"] == d["layer"]
            and row["space"] == d["root"]
            and errors(row, d["xyz"]) < 1e-5
        ]
        require(len(matches) == 1 and matches[0][0] not in selected, "独立 DXF 坐标未核成")
        i, err = matches[0]
        selected.add(i)
        obj = query.read(s, line, row["scope"], row["identity_sha256"])
        require(
            obj["object"] == row
            and obj["owner_definition_shared"]
            and all(e["reverse_header"] for e in obj["insert_evidence"]),
            "反查不符",
        )
        actual = [(h, errors(row, c)) for h, c in coords if errors(row, c) < 1e-5]
        host_basis = (
            "model_non_array"
            if row["scope"] == "model" and row["effective_layer"] != "ARRAY"
            else "dxf_only"
        )
        require(len(actual) == (1 if host_basis == "model_non_array" else 0), "主机展开数值不符")
        if actual:
            proofs.add(actual[0][0])
        checks.append(
            dict(occurrence=row, dxf_error=err, autocad_endpoints=actual, confirmed_by=host_basis)
        )
    require(
        len(proofs) == 6
        and len(selected) == 13
        and not query.find(s, "model", {"kind": "line", "layer": "SPARE"})["matched"],
        "闲置定义污染计数",
    )
    return dict(
        file=path,
        sha256=DIGEST,
        scope=scope,
        checks=checks,
        autocad_verified=6,
        independent_dxf=13,
        scope_note="合成普通块；多重插入及布局只对照 DXF，不能冒充天正专业实测。",
    )


def evaluate_copy(source, key):
    w = store.load(source, key)
    q = query.catalog(w, limit=40)
    s = q["summary"]
    unplaced = query.catalog(w, "unplaced_tch", limit=40)
    gaps = query.catalog(w, "reference_gaps", limit=40)
    require(
        not q["next_offset"]
        and s["total"] == 95586
        and s["stored_insert_records"] == 9420
        and s["owned_entity_mismatch_blocks"] == 0
        and s["tch_in_unplaced_definitions"] == s["tch_without_direct_or_inverse_use"] == 2946
        and s["tch_model_top"] == 7601
        and s["tch_layout_placements"] == s["tch_model_nested_placements"] == 0
        and unplaced["matched"] == 20
        and all(
            not x["incoming_insert_handles"] and not x["header_insert_handles"]
            for x in unplaced["items"]
        ),
        "块覆盖异常",
    )
    model = query.find(w, "model", dict(kind="fcu"))
    inactive = query.find(w, "unplaced", dict(kind="fcu"))
    require(
        model["matched"] == 132 and inactive["matched"] == 86 and s["stored_counts"]["fcu"] == 218,
        "盘管串入或漏读",
    )

    def all_rows(scope, kind):
        a = []
        page = 0
        while page is not None:
            r = query.find(w, scope, dict(kind=kind), page, 40)
            a += r["items"]
            page = r["next_offset"]
        require(len({x["identity_sha256"] for x in a}) == len(a), "翻页重复")
        return a

    live = all_rows("model", "fcu")
    definitions = all_rows("unplaced", "fcu")
    titles = all_rows("model", "drawing_name")
    hidden_title = all_rows("unplaced", "drawing_name")
    require(len(titles) == 17 and len(hidden_title) == 1, "图名串入")
    require(
        bridge.t30_block_read(source, key, definitions[0]["handle"])["status"]
        == "not_in_selected_scope",
        "定义误判为模型",
    )
    # Derive definition addresses and clash selections without knowing entity IDs or a shift.
    best = hidden_title[0]["owner"]
    matches = []
    at = 0
    while at is not None:
        aligned = align.align(w, best, at, 40)
        matches.extend(aligned["items"])
        at = aligned["next_offset"]
    require(
        aligned["projection"]["count"] == 5
        and aligned["unique_matches"] == len(matches) == 496
        and len(set(r["model"] for r in matches)) == 496
        and not aligned["changed_fields"]
        and not aligned["layer_differences"]
        and aligned["port_totals"] == {"same_slot": 301, "only_model": 420},
        "配准或反例改变",
    )
    rejects = []
    for row in unplaced["items"]:
        if row["definition"] == best or not row["by_kind"].get("fcu"):
            continue
        trial = align.align(w, row["definition"])
        require(not trial["projection"], "不充分的定义误配")
        rejects.append(trial)
    b = issues.book(w, source)
    flow = issues.locate(w, b, source, FLOW, FOUR)
    dim = issues.locate(w, b, source, DIM, WIN)
    require(flow["matched"] == 5 and dim["matched"] == 1, "按图名查询失败")
    entry = dim["items"][0]
    require(entry["target"] == "55E68" and entry["duct"] == "2446A", "冲突位置变化")
    special = [v for v in matches if v["model"] in {entry["target"], entry["duct"], *entry["adjacent"]}]
    require(len(special) == 4 and all(not x["field_deltas"] for x in special), "异构双重核验失败")
    plans = {}
    for name, row, policy in [
        ("label", dim, "preserve_section"),
        ("duct", flow, "preserve_duct"),
        ("outlets", flow, "preserve_outlets"),
        ("partial", flow, "preserve_outlets"),
    ]:
        choices = [v["choice_sha256"] for v in row["items"] if name != "partial" or v["delta"] == 99]
        p = issues.select(w, b, row["ticket"], choices, policy)
        require(
            p["simulated_roundtrip"]
            and not p["can_stage"]
            and not p["can_execute"]
            and len(p["projection"]) == {"label": 1, "duct": 10, "outlets": 5, "partial": 1}[name]
            and len(p["remaining_in_window"]) == (4 if name == "partial" else 0),
            "未满足差异范围",
        )
        plans[name] = p
    require(
        plans["label"]["projection"][0]["after"] == "320×250mm|||"
        and sum(v["after"] - v["before"] for v in plans["outlets"]["projection"]) == 467
        and sum(v["after"] - v["before"] for v in plans["duct"]["projection"]) == -467,
        "字段投影算术不符",
    )
    protected_bits = {
        e["handle"]: issues.masked(w.streams[e["handle"]], e["field"], e["before"])
        for name, plan in plans.items()
        if name != "partial"
        for e in plan["projection"]
    }
    require(len(protected_bits) == 16, "未核实目标原始位流")
    hold = issues.audit(w, b, plans["outlets"], w, b)
    require(not hold["selected_projection_matches"] and len(hold["missing"]) == 5, "原图冒充改稿")
    store.check(source, key)
    return dict(
        catalog=q,
        reference_gaps=gaps,
        live=live,
        definitions=definitions,
        titles=titles,
        local_titles=hidden_title,
        alignment={**aligned, "items": matches},
        unresolved=rejects,
        special=special,
        dimension=dim,
        flow=flow,
        choices=plans,
        target_stream_masks=protected_bits,
        unchanged_rejected=hold,
        real_write=False,
        real_reopen=False,
    )


def historical():
    path = E / "kb/source/dwg-hashes.json"
    require(
        sha(path) == "ee73d796745c234ba07bef1f93153d87c7e4ae41cb7c50023794d7fbfc9d0af5", "样图清单更改"
    )
    snapshots = []
    for src in ["SampleProject", "gz-5f-h10", "h13-04"] + ["sample:" + n for n in sorted(decode(path))]:
        key = disk_source(src)[1]
        s = store.load(src, key)
        b = store.store.load(src, key)["summary"]
        require(s.top == b["top"] and s.summary["tch_model_top"] == b["tch"], "双索引非同版")
        if src == "gz-5f-h10":
            require(
                s.summary["placed_counts"]["fcu"] == 7
                and s.summary["suppressed_paths"] == {"clipped": 8},
                "H10 证据变化",
            )
        snapshots.append(dict(source=src, summary=s.summary))
    require(
        sum(v["summary"]["tch_model_top"] for v in snapshots[3:]) == 20746 and len(snapshots) == 22,
        "样图数量异常",
    )
    return snapshots


if __name__ == "__main__":
    if sys.argv[1:]:
        require(len(sys.argv) == 4 and sys.argv[1] == "--copy", "明确指定 --copy、验证副本与 SHA")
        out = dict(full=evaluate_copy(*sys.argv[2:]))
    else:
        out = dict(control=fixture(), history=historical())
    print(
        json.dumps(
            dict(**out, passed=True, desktop_used=False, evidence_sha256=fingerprint(out)),
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    )
