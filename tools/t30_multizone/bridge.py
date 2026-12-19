"""Seven offline queries. Every pressure read recomputes the entire bound proposal."""

from pathlib import Path
from typing import Literal
from copy import deepcopy
import json
from pydantic import StrictInt, StrictStr, StrictBool
from eng import BASE, require
from t30_local.bridge import Digest
from t30_local.model import fingerprint
from t30_disk import store
from t30_recovery.store import checked
from t30_systems import bind
from . import VERSION, analysis, reader

Policy = Literal["existing", "minimum", "same_total", "manual"]
SCOPE = "仅核同版磁盘与台账。共用等温送风、无再热、固定分配比例的必要条件，非热舒适仿真。室内折算循环风量与直管风量按原输入数值比较，未核实际状态转换、产品、消防或天正现场。文字仅作资料。"


def guard(source, expected):
    reader.require_parent()
    require(
        type(source) is str
        and 0 < len(source) < 500
        and ".." not in Path(source).parts
        and (
            source in (bind.H10, "hydro")
            or any(Path(source).is_relative_to(BASE / k) for k in ("inbox", "runs"))
        ),
        "仅已授权的毫米副本或登记样件",
    )
    path, key = store.disk_source(source, expected)
    checked(path)
    require(
        key == expected
        and path.stat().st_size <= 64 * 1024**2
        and not any(path.with_suffix(ext).exists() for ext in (".dwl", ".dwl2")),
        "版本或文件锁不符",
    )
    return path


def load(source, key, master, options):
    p = guard(source, key)
    require(source == bind.H10 or master is not None, "需要完整同版台账")
    x = analysis.load(source, key, master, options)
    require(guard(source, key) == p, "源文件发生变化")
    return x


def reply(inputs, data):
    ctx, m, res, cfg = inputs
    require(
        ctx["sha256"] == res["source_sha256"] == m["sha256"]
        and ctx["master_sha256"] == res["master_sha256"] == fingerprint(ctx["master"]),
        "模型与台账不一致",
    )
    guard(ctx["source"], ctx["sha256"])
    out = dict(
        version=VERSION,
        source_sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        study_sha256=res["study_sha256"],
        options_sha256=fingerprint(cfg),
        mode=res["mode"],
        scope=SCOPE,
        can_write=False,
        can_stage=False,
        live_read=False,
        engineering_clearance=False,
        selection_verified=False,
        disk_only=True,
        result=data,
    )
    out["page_sha256"] = fingerprint(out)
    require(
        len(json.dumps(out, ensure_ascii=False, allow_nan=False).encode("utf8")) <= 480000,
        "输出过大；按更小的已核图纸单元重查",
    )
    return deepcopy(out)


def t30_multizone_floor(
    source: StrictStr,
    expected_sha256: Digest,
    master: dict | None = None,
    options: dict | None = None,
    step_m3h: StrictInt = 50,
) -> dict:
    """全层共控、设备短接、房间逐时冲突和分风改配总览。H10 仅历史试算，其他需同版完整台账。"""
    data = load(source, expected_sha256, master, options)
    ctx, _, study, cfg = data
    zones = {z: analysis.summary(ctx, study, cfg, z, step_m3h) for z in sorted(ctx["zones"])}
    return reply(
        data,
        dict(
            summary=ctx["summary"],
            zones=zones,
            registered_ducts=len(ctx["ducts"]),
            registered_outlets=len(ctx["outlets"]),
            above_neck=[z for z, row in zones.items() if row["throat"]["excess_m3h"] > 0],
            fixed_fraction_conflicts=[z for z, r in zones.items() if r["share_conflict_hours"]],
            unknown_hourly=[z for z, r in zones.items() if r["share_conflict_hours"] is None],
            actual_selection=None,
        ),
    )


def t30_multizone_control(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    master: dict | None = None,
    options: dict | None = None,
    step_m3h: StrictInt = 50,
) -> dict:
    """单区逐时显热带、共用送风比值矛盾、固定总量候选及分组试算。只核必要条件；分组不代表能落地。"""
    data = load(source, expected_sha256, master, options)
    ctx, _, study, cfg = data
    return reply(data, analysis.zone_control(ctx, study, cfg, zone, step_m3h))


def t30_multizone_plan(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    master: dict | None = None,
    options: dict | None = None,
    policy: Policy = "existing",
    room_flows: dict | None = None,
    step_m3h: StrictInt = 50,
    shrink: StrictBool = False,
) -> dict:
    """按全区分风候选推演风管、三通、弯头、变径和风口并按方向列出局阻待填清单。保留固定喉口，不改水量或 DWG。"""
    data = load(source, expected_sha256, master, options)
    _, proposal = analysis.preview(*data, zone, step_m3h, policy, room_flows, shrink)
    return reply(data, proposal)


def t30_multizone_pressure(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    packet: dict,
    master: dict | None = None,
    options: dict | None = None,
    policy: Policy = "existing",
    room_flows: dict | None = None,
    step_m3h: StrictInt = 50,
    shrink: StrictBool = False,
    paths: dict | None = None,
) -> dict:
    """复算同工况有向局阻、临界路径、机外同口径裕量和全层回流。packet 必须绑定刚才的 plan_sha256。缺值不填零。"""
    data = load(source, expected_sha256, master, options)
    alt, proposal = analysis.preview(*data, zone, step_m3h, policy, room_flows, shrink)
    return reply(data, analysis.rate(data[0], alt, proposal, data[2], packet, paths))


def t30_multizone_equipment(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    packet: dict,
    limits: dict,
    candidates: list[dict],
    water: dict,
    master: dict | None = None,
    options: dict | None = None,
    policy: Policy = "existing",
    room_flows: dict | None = None,
    step_m3h: StrictInt = 50,
    shrink: StrictBool = False,
    paths: dict | None = None,
) -> dict:
    """联核单区设备、完整机外损失、同档候选、回流和水侧；不接收旧机可用压差，投影未重开不列选机结果。"""
    data = load(source, expected_sha256, master, options)
    alt, proposal = analysis.preview(*data, zone, step_m3h, policy, room_flows, shrink)
    return reply(
        data, analysis.select(data[0], alt, data[2], proposal, packet, paths, limits, candidates, water)
    )


def t30_flow_review(
    source: StrictStr,
    expected_sha256: Digest,
    requests: list[dict],
    master: dict | None = None,
    options: dict | None = None,
    step_m3h: StrictInt = 50,
    shrink: StrictBool = False,
    packet: dict | None = None,
    paths: dict | None = None,
    equipment: dict | None = None,
) -> dict:
    """同版同盘管 1–12 个已消歧改量意图，requests=[{ticket,plan_sha256}]。逐口保留、共段抵消、图字与改径分开。可附同方案压力和设备复核资料。只读。"""
    from . import handoff
    from hvac_stage.store import closed

    require(
        packet is not None or paths is None and equipment is None,
        "无同版压力数据，不接受回流或设备输入",
    )
    r, s, alt, res = handoff.review(
        source, expected_sha256, requests, master, options, step_m3h, shrink
    )
    if packet is not None:
        require(alt is not None and res is not None, "缺同版图账或有效截面投影")
        plan = r["advisory_plan"]
        if equipment is not None:
            closed(equipment, ["limits", "candidates", "water"])
            r["operating_point"] = analysis.select(s.floor, alt, res, plan, packet, paths, **equipment)
        else:
            r["operating_point"] = analysis.rate(s.floor, alt, plan, res, packet, paths)
        handoff.guard(source, expected_sha256)
    return handoff.result(r)


def t30_flow_compare(
    source: StrictStr,
    expected_sha256: Digest,
    requests: list[dict],
    review_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    same_lineage: StrictBool,
    master: dict | None = None,
    options: dict | None = None,
    step_m3h: StrictInt = 50,
    shrink: StrictBool = False,
) -> dict:
    """按刚复核的改量交接单检查同源保存副本的字段、全体风口、图面、原始实体及改径假设。只读；不把文字建议当许可，不接受自报实测。"""
    from . import handoff

    return handoff.result(
        handoff.compare(
            source,
            expected_sha256,
            requests,
            review_sha256,
            candidate,
            candidate_sha256,
            same_lineage,
            master,
            options,
            step_m3h,
            shrink,
        )
    )


READ = (
    t30_multizone_floor,
    t30_multizone_control,
    t30_multizone_plan,
    t30_multizone_pressure,
    t30_multizone_equipment,
    t30_flow_review,
    t30_flow_compare,
)


def install(app, ro):
    for f in READ:
        app.add_tool(f, annotations=ro)
        spec = app._tool_manager.get_tool(f.__name__)
        params = spec.fn_metadata.arg_model
        params.model_config["extra"] = "forbid"
        params.model_rebuild(force=True)
        spec.parameters = params.model_json_schema(by_alias=True)
