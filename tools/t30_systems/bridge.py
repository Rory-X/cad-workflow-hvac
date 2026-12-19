"""Read-only system tools. Keep write operations in the separate, externally authorized job adapters."""

from pydantic import StrictStr, StrictInt, StrictFloat
from eng import require
from t30_local.bridge import Digest, Handle
from . import bind, study, space, motion, impact, equipment, boundary


def t30_system_bind(source: StrictStr, expected_sha256: Digest, master: dict | None = None) -> dict:
    """先做图账绑定。用图内盘管、唯一风口坐标和端口，重建单供单回树并核台账。gz-5f-h10 可省 master，其他须传完整 schema 1，底模异版传 {ledger,model_sha256}。仅磁盘。"""
    return bind.describe(bind.build(source, expected_sha256, master))


def t30_system_review(
    source: StrictStr, expected_sha256: Digest, master: dict | None = None, options: dict | None = None
) -> dict:
    """楼层逐时、风量、分段水量、风水阻力、最不利完整路径及缺项汇总。H10 历史试算按来源明示；新项目不套默认值。详见 systems.md。"""
    ctx = bind.build(source, expected_sha256, master)
    return study.overview(study.evaluate(ctx, options))


def t30_system_zone(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    master: dict | None = None,
    options: dict | None = None,
) -> dict:
    """给指定分区的每个房间、风口、送风直段、供回水段及局部阻力待填对象。数值为试算，未用 DN 替代内径。"""
    ctx = bind.build(source, expected_sha256, master)
    return study.zone_result(ctx, study.evaluate(ctx, options), zone)


def t30_system_segment(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    master: dict | None = None,
    options: dict | None = None,
) -> dict:
    """按直管句柄查下游房间、分区、流量与试径；水管含本段同刻逐时水量和支路预留合计。"""
    ctx = bind.build(source, expected_sha256, master)
    res = study.evaluate(ctx, options)
    h = handle.upper()
    air = h in ctx["ducts"]
    require(air or h in ctx["pipes"], "仅直风管或冷冻水直管")
    if air:
        row = res["air"]["ducts"][h]
        users = row["terminals"]
    else:
        row = res["water"]["pipes"][h]
        users = row["zones"]
    return dict(
        handle=h,
        kind="duct" if air else "pipe",
        segment=row,
        served=users,
        study_sha256=res["study_sha256"],
        source_sha256=expected_sha256,
        can_write=False,
        scope=res["scope"],
    )


def t30_system_change(
    source: StrictStr,
    expected_sha256: Digest,
    delta: dict,
    master: dict | None = None,
    options: dict | None = None,
) -> dict:
    """试算联动差异。delta={basis_id,terminal_flows?:{风口句柄:m³/h},room_hourly_kw?:{房号:[24值]},shrink?:bool}。风量不直接改水量。"""
    return impact.impact(bind.build(source, expected_sha256, master), delta, options)


def t30_system_space(
    source: StrictStr,
    expected_sha256: Digest,
    master: dict | None = None,
    envelopes: dict | None = None,
    limit: StrictInt = 15,
) -> dict:
    """比较有限正交直风管净断面与水管轴线。可传 envelopes={basis_id,air_buildout_mm,water_envelope_mm:{DNxx:总外径},min_gap_mm}。不含建筑碰撞。"""
    return space.screen(bind.build(source, expected_sha256, master), envelopes, limit)


def t30_system_move(
    expected_sha256: Digest,
    zone: StrictStr,
    dx_mm: StrictFloat,
    dy_mm: StrictFloat,
    options: dict | None = None,
    envelopes: dict | None = None,
) -> dict:
    """仅 H10 三端盘管：设备平移后风水长度、直段阻力、直管间距的同版重算。越锚点或横移不出连通结论。不是原生移动。"""
    return motion.relocate(bind.build(bind.H10, expected_sha256), zone, dx_mm, dy_mm, options, envelopes)


def t30_system_equipment(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    limits: dict,
    candidates: list[dict],
    master: dict | None = None,
    options: dict | None = None,
) -> dict:
    """按单区实际完整风水阻力和工况筛查机组候选，缺数据、异工况或异流量不推荐。输入来自真实样本才具参考意义。"""
    ctx = bind.build(source, expected_sha256, master)
    return equipment.screen(ctx, study.evaluate(ctx, options), zone, limits, candidates)


def t30_system_balance(
    source: StrictStr, expected_sha256: Digest, master: dict | None = None, paths: dict | None = None
) -> dict:
    """核每房进出、指定盘管回流、跨室转移和对外风量。无路径只列缺项，不假定吊顶、门缝可回风。详见 systems.md。"""
    return boundary.balance(bind.build(source, expected_sha256, master), paths)


def t30_system_plant(
    inputs: dict | None = None,
    source: StrictStr | None = None,
    expected_sha256: Digest | None = None,
    master: dict | None = None,
) -> dict:
    """按同一设计日逐时拆分集中/独立房间、新风、冷源额外冷量和散热。只给 H10 同版 source 与 SHA 时复核旧稿五层合计，绝非全楼冷量。"""
    require(
        (source is None) == (expected_sha256 is None) and (master is None or source is not None),
        "图纸与 SHA 必须成对；独立输入不接收楼层台账",
    )
    ctx = bind.build(source, expected_sha256, master) if source is not None else None
    if inputs is None:
        require(ctx and ctx.get("crosscheck"), "不能为新项目自动填入历史逐时输入")
        return boundary.history(ctx)
    return boundary.plant(inputs, ctx)


READ = (
    t30_system_balance,
    t30_system_plant,
    t30_system_bind,
    t30_system_review,
    t30_system_zone,
    t30_system_segment,
    t30_system_change,
    t30_system_space,
    t30_system_move,
    t30_system_equipment,
)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
