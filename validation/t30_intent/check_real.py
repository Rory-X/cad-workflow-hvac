import os
# ruff: noqa: E402
"""Before opening any result alias, resolve every input and retain a sealed version-specific plan."""

from pathlib import Path
import json
import sys

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from t30_intent import scene, planner, transfer, bridge as api
from t30_local.model import fingerprint
from t30_disk import store
from eng import require

# No handle, pre-resolved ID, outcome, reference flow path or assumed building transformation.
INPUT = [
    ("s1-a", "将直风管的截面改为630×200毫米"),
    ("s1-a", "把直风管的风量调整为2000 m³/h"),
    ("hydro", "把盘管 FP-204 的代号改为 FP-204-H13"),
    ("air-a", "把办公室 A 的风口风量改为800立方米每小时"),
]
ROOM = "把5F-10风口风量调到750 m³/h"
BOTH = "把5F-10风口合计风量调整为1600 m³/h，按原比例分配"
SINGLE = "把 W2 区 5F-04 的风口风量改为1100 m³/h"


def freeze():
    all_cases = []
    for name, command in INPUT:
        out = api.t30_intent_resolve(name, command)
        require(out["status"] == "resolved", "目标不明确")
        plan = api.t30_intent_plan(out["ticket"])
        require(
            plan["status"] == "projection" and not plan["executed"] and plan["family"] == "fields",
            "未形成有效预演",
        )
        all_cases.append(dict(resolution=out, plan=plan))
    return dict(engine="source_only", cases=all_cases, seal=fingerprint(all_cases))


def replay(frozen):
    require(frozen["seal"] == fingerprint(frozen["cases"]) and len(frozen["cases"]) == 4, "意图集被改动")
    reports = []
    for idx, case in enumerate(frozen["cases"], 1):
        a = case["resolution"]
        plan = case["plan"]
        dst = "h13-%02d" % idx
        sha = store.disk_source(dst)[1]
        t = a["ticket"]
        args = dict(ticket=t, plan_sha256=plan["plan_sha256"], candidate=dst, candidate_sha256=sha)
        out = api.t30_intent_audit(**args)
        require(
            out["exact_reopen_confirmed"]
            and out["proof"]["backend_match"]
            and out["proof"]["original_job_auto_success"] == (idx != 1)
            and out["visible_index"]["mismatch_count"] == 0
            and not out["can_write"],
            "实际重开结果不匹配 " + dst,
        )
        back = api.t30_intent_handback(**args)
        require(
            not back["executed"] and back["restore"]["baseline_sha256"] == t["source_sha256"], "基准不符"
        )
        reports.append(dict(case=dst, audit=out, restore=back["restore"], auditable_call=args))
    require(
        sum(v["audit"]["reopen_comparison"]["covered"] for v in reports) == 7
        and reports[0]["audit"]["disk_native"]["unseen_count"] == 1
        and reports[3]["audit"]["airflow"]["total_m3h"] == 2000,
        "交叉核对异常",
    )
    return dict(input_seal=frozen["seal"], reports=reports, executed=False)


def test_transfer(src, dst):
    out = []
    for phrase in [SINGLE, "把5F-10最左侧风口风量改为750 m³/h", BOTH]:
        res = scene.resolve(src, phrase)
        mapped = transfer.map_request(src, res["ticket"], res["semantic"], dst)
        require(mapped["ticket"] and mapped["alignment"]["mapped_terminals"] == 17, "平移失败")
        before = planner.project(src, res["ticket"], res["semantic"])
        after = planner.project(dst, mapped["ticket"], mapped["ticket"]["request"])
        require(
            before["plan_sha256"] != after["plan_sha256"]
            and before["status"] == after["status"] == "projection",
            "未重新规划",
        )
        out.append(
            dict(
                phrase=phrase, old_ticket=res["ticket"], old_plan=before, mapping=mapped, new_plan=after
            )
        )
    return out


def full():
    freeze_data = freeze()
    results = replay(freeze_data)
    base = freeze_data["cases"][0]
    args = results["reports"][1]["auditable_call"] | dict(
        ticket=base["resolution"]["ticket"], plan_sha256=base["plan"]["plan_sha256"]
    )
    wrong = api.t30_intent_audit(**args)
    require(
        wrong["status"] == "mismatch" and wrong["reopen_comparison"]["mismatch_count"] == 2,
        "同句柄错结果未拦截",
    )
    a = scene.load("gz-5f-h09", store.disk_source("gz-5f-h09")[1])
    b = scene.load("gz-5f-h10", store.disk_source("gz-5f-h10")[1])
    pairs = test_transfer(a, b)
    sample = pairs[0]["mapping"]
    require(
        sample["alignment"]["translation_mm"] == [6064000, -110000, 0]
        and len(sample["retraced"][0]["old_ducts"]) == 4
        and len(sample["retraced"][0]["new_ducts"]) == 5,
        "未重新寻路",
    )
    ask = scene.resolve(b, ROOM)
    require(
        ask["status"] == "needs_choice" and ask["ticket"] is None and ask["matches"] == 2,
        "未按同房多风口停下",
    )
    choices = []
    for v in ask["items"]:
        res = scene.resolve(b, ROOM, v["pick"])
        plan = planner.project(b, res["ticket"], res["semantic"])
        require(
            plan["details"]["new_m3h"] == 1425 and len(plan["details"]["new_per_outlet"]) == 1,
            "选错目标",
        )
        choices.append(dict(ticket=res["ticket"], plan=plan))
    agg = pairs[-1]["new_plan"]
    require(
        agg["details"]["new_m3h"] == 1600
        and len(agg["changes"]) == 10
        and len(agg["details"]["new_per_outlet"]) == 2,
        "同房共享段重复或漏改",
    )
    move = scene.resolve(b, "将W2区的风机盘管移动X+300，Y+500mm")
    project = planner.project(b, move["ticket"], move["semantic"])
    require(
        project["details"]["ledger"]["existing_changed"] == 27
        and project["adapter"]["preview_tool"] == "t30_route_plan",
        "重布移交失败",
    )
    scene.current(a)
    scene.current(b)
    c = api.t30_intent_resolve("h13-04", "将送风系统联动改径并同步文字")
    net = api.t30_intent_plan(c["ticket"])
    require(
        len(net["changes"]) == 34 and net["adapter"]["exact_trial_plan"] and not net["can_write"],
        "H14 计划未复现",
    )
    sample_results = []
    for name, phrase in [
        ("风管防排烟", "查看专业标注"),
        ("空调水路", "查看水阀"),
        ("实例-办公楼空调通风初步设计", "查看风机盘管"),
    ]:
        name = "sample:" + name + ".dwg"
        r = api.t30_intent_resolve(name, phrase, limit=3)
        require(r["status"] == "needs_choice" and r["units"] == "Unitless", "旧版样图不可默认为毫米")
        inspected = []
        for item in r["items"]:
            x = api.t30_intent_resolve(
                name, phrase, expected_sha256=r["source_sha256"], pick=item["pick"]
            )
            detail = api.t30_intent_plan(x["ticket"])
            require(detail["status"] == "read_only" and not detail["can_write"], "只读样图")
            inspected.append(dict(explicit_test_pick=x["ticket"], read=detail))
        sample_results.append(dict(source=name, overview=r, first_page_reads=inspected))
    report = dict(
        frozen=freeze_data,
        archived=results,
        wrong_candidate=wrong,
        transfer=pairs,
        disambiguation=dict(initial=ask, options=choices),
        route=dict(ticket=move["ticket"], plan=project),
        branch=dict(ticket=c["ticket"], plan=net),
        legacy=sample_results,
        desktop=False,
        solely_historical=True,
    )
    return dict(**report, study_sha256=fingerprint(report))


def guard(event, args):
    if event == "open" and args and isinstance(args[0], str):
        name = args[0].replace(chr(92), "/").lower()
        if "/validation/t30_h13/" in name or "/outputs/h13" in name:
            raise RuntimeError("source-only phase cannot open result evidence")


if __name__ == "__main__":
    if sys.argv[1:] == ["--freeze"]:
        sys.addaudithook(guard)
    mode = sys.argv[1:]
    require(mode in ([], ["--freeze"], ["--replay"]), "错误参数")
    data = (
        freeze()
        if mode == ["--freeze"]
        else replay(json.load(sys.stdin))
        if mode == ["--replay"]
        else full()
    )
    print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
