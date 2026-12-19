"""Bound source reads and versioned topology proposals. There is deliberately no CAD/job adapter."""

from copy import deepcopy
from pathlib import Path
import math
from eng import require, BASE
from hvac_stage.store import closed, short_id
from t30_local import model
from t30_engine import air, versions
from t30_intent import scene
from t30_labels import store as labels
from t30_disk import store, evidence
from t30_project import records
from t30_multizone import handoff, pressure, analysis
from t30_systems import loss
from . import VERSION, solve, geometry, dependent, reader

fp = model.fingerprint


def guard(source, key):
    reader.require_parent()
    require(
        type(source) is str
        and 0 < len(source) < 500
        and not any(
            part.lower().startswith(("branch-", "stretch-", "project-")) for part in Path(source).parts
        ),
        "不读取试验工作区",
    )
    p = handoff.guard(source, key)
    if any(p.is_relative_to(BASE / n) for n in ("runs", "inbox")):
        parts = p.relative_to(BASE).parts
        require(
            not any(n.lower().startswith(("branch-", "stretch-", "project-")) for n in parts),
            "不接受任务工作目录",
        )
    return p


def book_for(disk, heads, layers):
    extra = {h for r in disk.values() for h in r.get("other_references", [])}
    for h, v in heads.items():
        if any(k not in heads for k in v["outgoing"]):
            extra.update(k for k in v["outgoing"] if k not in heads)
    return dict(disk=disk, heads=heads, layers=layers, other_incoming=extra)


def read_indices(source, key):
    p = guard(source, key)
    raw = store.load(source, key)
    summary = raw["summary"]
    require(
        summary["units"] == "Millimeters"
        and summary["version"] == "AC1032"
        and not summary["other_classes"]
        and not summary["unmapped_selected"]
        and summary["tch"] == len(raw["rows"]),
        "非完整覆盖的 AC1032 毫米版",
    )
    heads = labels.load(source, key)
    scan = records.scan(source, key)
    require(
        raw["summary"]["top"] == scan["top"]
        and raw["summary"]["tch"] == scan["native"]
        and not any(scan[k] for k in records.EXTERNAL),
        "图纸含外部内容、块内专业对象、代理或读数不一致",
    )
    book = book_for(raw["rows"], heads["heads"], {n: [flag, on] for n, flag, on in scan["layers"]})
    require(guard(source, key) == p, "读取期间文件改变")
    return raw, book, scan


def load(source, key):
    raw, book, scan = read_indices(source, key)
    m, roots, _ = evidence.projection_basis(raw)
    return m, roots, book, scan


def inventory(source, key, root):
    m, roots, book, raw = load(source, key)
    scope = [model.handle(root)] if root is not None else sorted(roots)
    require(set(scope) <= set(roots), "非送风树根")
    entries = []
    for k in scope:
        n = air.network(m, k)
        items, excluded = solve.discover(n, book)
        entries.append(solve.summary(n, items, excluded))
    require(
        sum(len(v["eligible"]) + len(v["excluded"]) for v in entries) <= 256, "范围过大，请指定单根"
    )
    guard(source, key)
    return dict(
        roots_total=len(roots),
        trees=entries,
        scanned=records.describe(raw),
        eligible_count=sum(len(v["eligible"]) for v in entries),
        excluded_count=sum(len(v["excluded"]) for v in entries),
        can_infer_redundancy_from_scan=False,
    )


def requirements(ctx, criteria, z):
    if ctx is not None:
        require(criteria is None, "有本版台账不允许覆盖限速和档位")
        zone = next(v for v in ctx["master"]["zones"] if v["id"] == z)
        c = {k: zone[k] for k in ("main_ms", "branch_ms", "widths_mm")}
    else:
        c = closed(criteria, ["basis_id", "main_ms", "branch_ms", "widths_mm"], ["air"])
        short_id(c["basis_id"])
        require(type(c["widths_mm"]) is list, "请明确本版净宽候选")
        if "air" in c:
            require(
                c["air"] is not None
                and loss.model(c["air"], "Air")
                and c["air"]["basis_id"] == c["basis_id"],
                "直管工况不完整",
            )
    air.check_inputs(c["main_ms"], c["branch_ms"], c["widths_mm"], {})
    return deepcopy(c)


def verified_scope(s, base):
    if s.source not in model.ALIASES and s.source not in versions.ALIAS:
        return None
    record = versions.source(s.source, s.sha)
    n = 0
    for h, v in base["frame"].items():
        if v["kind"] not in air.AIR:
            continue
        x = record["frame"][h]
        require(
            x["kind"] == v["kind"] and x["layer"] == v["layer"] and x["ports"] == v["ports"],
            "图层类别或端口与登记不符：" + h,
        )
        if v["kind"] in ("duct", "terminal"):
            require(x["fields"]["R27"] == v["fields"]["R27"], "风量与回读不符")
        if v["kind"] == "duct":
            require(air.section(x, "1") == air.section(v, "1"), "推断截面与登记回读不同")
            require(
                all(math.dist(x["geometry"][k], v["geometry"][k]) <= air.TOL for k in ("START", "END")),
                "直段端点与回读不同",
            )
            n += 1
    return dict(
        air_members=sum(v["kind"] in air.AIR for v in base["frame"].values()),
        duct_sections_and_ends=n,
        source_sha256=s.sha,
        historical_only=True,
    )


def balance_ledger(flow, report):
    original = {e["handle"]: e for e in flow["changes"]}
    retained = {e["handle"]: e for e in report["changes"] if e["field"] == "fields.R27"}
    require(
        set(retained) == set(original) - set(report["removed"])
        and all(
            original[k][n] == e[n] for k, e in retained.items() for n in ("field", "before", "after")
        ),
        "改量范围与删并不相符",
    )
    for pair in report["merges"]:
        a, b = pair["upstream"], pair["survivor"]
        require(
            (a in original) == (b in original)
            and (a not in original or original[a]["after"] == original[b]["after"]),
            "省去直段与合并段的量不符",
        )
    return dict(
        flow_only_count=len(original),
        surviving_r27=sorted(retained),
        absorbed_r27=sorted(set(original) & set(report["removed"])),
        scope="被吸收的短直段风量项不再单列；不能把改量和删并清单相加。",
    )


def context(source, key, query):
    q = closed(
        query,
        ["requests", "review_sha256"],
        ["master", "options", "shrink", "step_m3h", "criteria", "limits", "policy"],
    )
    digest = model.valid_hash(q["review_sha256"])
    mode = q.get("policy", "required")
    step = q.get("step_m3h", 50)
    shrink = q.get("shrink", False)
    require(
        all(v is not None for v in q.values()) and mode in ("required", "compact"), "参数缺项或策略未知"
    )
    ctrl = geometry.limits(q.get("limits"))
    p = guard(source, key)
    review, s, _, res = handoff.review(
        source, key, q["requests"], q.get("master"), q.get("options"), step, shrink
    )
    require(review["review_sha256"] == digest, "复核摘要不符，先按原输入重取 t30_flow_review")
    m, roots, book, scan = load(source, key)
    root = review["flow"]["root"]
    require(root in roots and s.disk["rows"] == book["disk"], "复核树不在本次输入")
    z = review["zone"] or root
    net = air.network(m, root)
    targets = {t: r["after_m3h"] for t, r in review["flow"]["terminals"].items()}
    require(set(ctrl["fixed"]) <= net["rows"].keys(), "保护对象不在该区，不能忽略")
    require(len(net["rows"]) <= 512 and len(net["ducts"]) <= 128, "超过单区拓扑上限")
    criteria = requirements(s.floor, q.get("criteria"), z)
    eligible, excluded = solve.discover(net, book, ctrl["fixed"])
    data = solve.widths(net, criteria, targets, shrink)
    choice = solve.choose(data, eligible, mode)
    frozen = review["advisory_plan"]
    if frozen is not None:
        require(
            frozen["layout"] == data["frozen"]
            and frozen["source_sha256"] == key
            and frozen["terminal_flows"] == targets,
            "旧拓扑复算漂移",
        )
    base = dict(
        version=VERSION,
        source_sha256=key,
        root=root,
        zone=z,
        review_sha256=digest,
        tree_sha256=solve.summary(net, eligible, excluded)["tree_sha256"],
        criteria=criteria,
        limits=ctrl,
        step_m3h=step,
        shrink=shrink,
        options_sha256=fp(q.get("options")),
        flow_only=review["flow"],
        discovery=dict(eligible=eligible, excluded=excluded),
        sizing=choice,
        original_topology_plan_sha256=frozen["plan_sha256"] if frozen else None,
        fixed_geometry_verified=frozen["validated_geometry"] if frozen else None,
        as_drawn=review["as_drawn"],
        registered_readback=verified_scope(s, m),
        source_records_sha256=scan["records_sha256"],
        terminal_flows=targets,
        room_flows=frozen["room_flows"] if frozen else None,
        pressure_inventory=None,
        labels=None,
        validated_geometry=False,
        executed=False,
        can_stage=False,
        can_write=False,
        engineering_clearance=False,
        alternative_only=True,
        topology_change_authorized=False,
        section_basis="原图直管按相邻刚性端口推导，登记版另比历史回读；改后为假设截面。",
        scope="仅在当前档位、原构件族和同轴几何内试算；最少删并仅指宽度约束。只复核所选组合的几何及显式障碍，不证明其他组合无解。",
        unverified=[
            "原生改接与重开、选集",
            "全部图面及专业标注",
            "风水净距、回流通道及同档资料",
            "风量体积基准、局阻和声学",
        ],
    )

    def finish(v, alt=None, frame=None):
        scene.current(s)
        require(guard(source, key) == p, "检查期间来源改变")
        return v, dict(
            s=s,
            base=m,
            after=frame,
            alt=alt,
            res=res,
            params=res["assumptions"] if res else criteria,
            scan=scan,
            heads=book["heads"],
        )

    if not choice["selected"]:
        return finish(
            base
            | dict(
                state=choice["state"],
                plan_sha256=None,
                scope="仅比较宽度约束。没有删并候选不代表原几何、压力或设计已经通过。",
            )
        )
    try:
        after, frame, report = geometry.reconstruct(m, net, targets, book, data, choice, eligible, ctrl)
    except ValueError as err:
        return finish(base | dict(state="geometry_blocked", reason=str(err)[:256], plan_sha256=None))
    if report["obstacles"]["blocked"]:
        return finish(
            base | dict(state="obstacle_blocked", obstacles=report["obstacles"], plan_sha256=None)
        )
    sections = {k: v for k, v in data["frozen"]["sections"].items() if k in after["ducts"]}
    updated = {
        k: dict(
            role=v["role"],
            limit_ms=v["limit_ms"],
            min_width_mm=v["min_width_mm"],
            before_width_mm=v["before_width"],
            width_mm=choice["solution"][k],
            height_mm=v["height_mm"],
            flow_m3h=v["flow_m3h"],
        )
        for k, v in sections.items()
    }
    layout = dict(solution={k: v["width_mm"] for k, v in updated.items()}, sections=updated)
    throat = next(h for h in after["order"] if h in after["ducts"])
    inlet = updated[throat]
    plan = (
        base
        | report
        | dict(
            state="projected_only",
            validated_geometry=True,
            layout=layout,
            throat=dict(handle=throat, **inlet),
            analysis_options=q.get("options", {}),
            flow_reconciliation=balance_ledger(review["flow"], report),
        )
    )
    alt = dependent.dependent(s, after, frame, review, res, plan)
    plan["plan_sha256"] = fp(plan)
    return finish(plan, alt, frame)


def hydraulic(plan, data, packet, paths=None):
    require(
        plan.get("validated_geometry")
        and data["alt"] is not None
        and model.valid_hash(plan["plan_sha256"])
        == fp({k: v for k, v in plan.items() if k != "plan_sha256"}),
        "没有同一方案的可复算几何",
    )
    require(
        type(packet) is dict and packet.get("plan_sha256") == plan["plan_sha256"],
        "不能套用保留拓扑或其他版本的阻力包",
    )
    if data["s"].floor:
        result = analysis.rate(data["s"].floor, data["alt"], plan, data["res"], packet, paths)
    else:
        require(paths is None, "无台账不能核实楼层回流路径")
        require(packet.get("basis_id") == plan["criteria"]["basis_id"], "工况编号不符")
        result = pressure.benchmark(data["alt"], plan, data["params"], packet)
        blocks = list(plan["screen_blocking"])
        if result["full_max_pa"] is None:
            blocks.append("missing_external_path_loss")
        if result["status"].startswith("insufficient"):
            blocks.append("pressure_deficit")
        result.update(
            blocking=sorted(set(blocks)), actual_return_verified=False, equipment_selected=False
        )
    require(result["plan_sha256"] == plan["plan_sha256"], "复核方案变化")
    return result
