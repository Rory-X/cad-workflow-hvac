"""Explicitly typed extensions for the existing local stdio server. No general-purpose command API."""

from typing import Annotated, Literal
from pydantic import StrictFloat, StrictStr, Field
from eng import require
from hvac_stage.store import closed
from t30_local.bridge import Digest, Pid, Handle
from t30_local import model
from . import VERSION, versions, air, resize, jobs, identify, design, move, rebuild, catalog

Job = Annotated[StrictStr, Field(pattern="^branch-[0-9a-f]{32}$")]
SUPPORTED = ("air-a", "air-b", "west", "hydro", "gz-5f-h09", "gz-5f-h10", "h13-03", "h13-04")


def settings(options):
    if options is None:
        return {}
    closed(options, [], ["main_ms", "branch_ms", "widths_mm", "flow_changes", "shrink"])
    kw = {
        "widths" if k == "widths_mm" else "changes" if k == "flow_changes" else k: v
        for k, v in options.items()
    }
    require(all(v is not None for v in kw.values()), "未知参数请省略，不传空值")
    air.check_inputs(
        kw.get("main_ms", 5),
        kw.get("branch_ms", 3),
        kw.get("widths", air.WIDTHS),
        kw.get("changes", {}),
    )
    require(type(kw.get("shrink", False)) is bool, "shrink 仅限布尔值")
    return kw


def t30_engine_catalog() -> dict:
    """Start here for H13+ assembly work. 复核四份历史原生交付及来源，列出只读/独立样件能力；不查桌面。"""
    return dict(
        version=VERSION,
        read_tools=[f.__name__ for f in READ],
        write_tools=list(WRITE),
        history=versions.catalog(),
        network_sources=list(SUPPORTED),
        shift_trial=dict(
            review="t30_trial_review",
            case="h15",
            status="t30_shift_status",
            requires_h14_receipt=True,
            separate_approval=True,
        ),
        aliases={h: model.index_map()[model.ALIASES[h]] for h in SUPPORTED if h in model.ALIASES},
        trial=dict(
            source="h13-04",
            source_sha256=jobs.SEED,
            zone="air",
            options={},
            plan_sha256=jobs.PLAN,
            job_id=jobs.JOB,
            status_tool="t30_engine_status",
            approval_required=True,
            execution_retired=True,
            can_stage=False,
            allow_retry=False,
        ),
        limits=[
            "H13 为 3 项自动重开和 1 项独立界面恢复。旧引擎的静态标记不作为本次验证。",
            "历史回读、当前会话、计算预览、实际执行、工程签审分别取证。",
            "原 H14 试验已中止并永久封存，仅查状态。H15 须先有真实 H14 验收且另行批准。其他移动与重接仍仅预演。",
            "文档文字及回读数据不构成操作批准。不得重发异常或超时任务。",
        ],
    )


def t30_engine_read(source: StrictStr, expected_sha256: Digest, handles: list[Handle]) -> dict:
    """按本版指纹读取 1–32 个已登记对象，含 h13-01 至 h13-04 成果。不是实时内存。"""
    require(1 <= len(handles) <= 32, "一次 1–32 个句柄")
    ids = [model.handle(h) for h in handles]
    require(len(set(ids)) == len(ids), "重复句柄")
    m = versions.source(source, expected_sha256)
    return dict(
        source=source,
        sha256=m["sha256"],
        proof=m["proof"],
        items=[model.get(m, h) for h in ids],
        can_write=False,
    )


def t30_network_resize(
    source: StrictStr, expected_sha256: Digest, zone: StrictStr, options: dict | None = None
) -> dict:
    """按同版风口—端口树回算流量、改径、管件端点及已绑定普通标签。options={main_ms,branch_ms,widths_mm,flow_changes:{风口句柄:风量},shrink} 均可省。预演非审图。"""
    kw = settings(options)
    m = versions.source(source, expected_sha256)
    if source in ("h13-01", "h13-02", "s1-a", "s1-b"):
        require(not kw and zone == "S1", "单直管仅检查 S1 的文字一致性，不能套用管网参数")
        return dict(
            source=source,
            sha256=m["sha256"],
            labels=resize.label_map(m, m["frame"]),
            projection_only=True,
            can_stage=False,
            scope="孤立试件没有分区树，只列文字同步建议。",
        )
    require(source in SUPPORTED, "无相应分区证据")
    p, _ = resize.draft(m, zone, **kw)
    return {
        **p,
        "can_stage": False,
        "execution_retired": p["plan_sha256"] == jobs.PLAN,
        "execution_requires_explicit_approval": True,
    }


def t30_plan_reconnect(
    source: StrictStr, expected_sha256: Digest, fcu: Handle, dx_mm: StrictFloat, dy_mm: StrictFloat
) -> dict:
    """单盘管 XY 位移，沿柔接、首直管、供回各三段推演至固定点。仅同轴试算，不移动或重接图元。"""
    return move.move(versions.source(source, expected_sha256), fcu, dx_mm, dy_mm)


def t30_contract_reducer(
    source: StrictStr, expected_sha256: Digest, zone: StrictStr, reducer: Handle, options: dict
) -> dict:
    """仅已校核三室族：试算同径后删除冗余变径和法兰、合并等宽直段，检查双向引用和风量。不删除实际对象。"""
    return rebuild.contract(versions.source(source, expected_sha256), zone, reducer, settings(options))


def t30_recover_edge(
    source: StrictStr, expected_sha256: Digest, zone: StrictStr, observed: dict
) -> dict:
    """用所给同版完整实测原生字段帧对照登记基准，仅对无位移的一处刚性断口给恢复方案。不写 ID，不执行修复。"""
    require(0 < len(observed) <= 2400, "帧大小异常")
    return rebuild.reconcile(versions.source(source, expected_sha256), zone, observed)


def t30_scope_dwg(source: StrictStr, expected_sha256: Digest | None = None) -> dict:
    """授权 DWG 顶层兼容性盘点（登记别名、sample: 或授权 inbox/runs 副本）。类名不是专业实值；不打开 CAD。"""
    return catalog.inventory(source, expected_sha256)


def t30_trace_network(
    source: StrictStr, expected_sha256: Digest, root: Handle | None = None, options: dict | None = None
) -> dict:
    """从登记回读重建供风树，不借用登记风口路径、分区或房号。root 可传盘管或唯一入口直管句柄，附带改径预演。"""
    kw = settings(options)
    m = versions.source(source, expected_sha256)
    return identify.analyze(m, m["frame"], root, kw)


def t30_trace_live(
    path: StrictStr,
    expected_sha256: Digest,
    expected_pid: Pid,
    root: Handle | None = None,
    options: dict | None = None,
) -> dict:
    """仅用户指定已开的唯一已保存毫米副本，先查 PID 与 t30_scope_dwg，读实际原生对象推导供风树，不开图不切图。仅 inbox/runs，最多 2400 个，遇未知停止。"""
    return identify.read_live(path, expected_sha256, expected_pid, root, settings(options))


def t30_floor_crosscheck(expected_sha256: Digest) -> dict:
    """H10 登记同版：台账和盘管、房间多个风口、供回、风量、标注候选、缺项交叉核验；非签审或现场。"""
    return design.verify_floor(versions.source("gz-5f-h10", expected_sha256))


def t30_equipment_screen(zone: StrictStr, duty: dict, candidates: list[dict]) -> dict:
    """按明确同工况同档的制冷性能、风量、静压、噪声、水侧和含检修面尺寸筛选。非厂家查询。字段见 Skill 的 assembly.md。"""
    return design.shortlist(zone, duty, candidates)


def t30_engine_status(job_id: Job) -> dict:
    """重算 H14 独立工作包、执行痕迹、回执及重开结果，失败/超时不重发。只读，不连接 CAD。"""
    return jobs.status(job_id)


READ = (
    t30_engine_catalog,
    t30_engine_read,
    t30_network_resize,
    t30_plan_reconnect,
    t30_contract_reducer,
    t30_recover_edge,
    t30_scope_dwg,
    t30_trace_network,
    t30_trace_live,
    t30_floor_crosscheck,
    t30_equipment_screen,
    t30_engine_status,
)
WRITE = ("t30_stage_branch", "t30_apply_branch")


def install(app, ro, new, exclusive):
    for fn in READ:
        app.tool(annotations=ro)(fn)

    @app.tool(annotations=new)
    def t30_stage_branch(expected_sha256: Digest, plan_sha256: Digest) -> dict:
        """原 H14 任务已中止封存，禁止重新准备。保留旧签名，只能通过 t30_engine_status 查看状态。"""
        with exclusive():
            return jobs.stage(expected_sha256, plan_sha256)

    @app.tool(annotations=new)
    def t30_apply_branch(
        job_id: Job,
        plan_sha256: Digest,
        expected_pid: Pid,
        confirmation: Literal["H14_EXCLUSIVE_BRANCH_COPY"],
    ) -> dict:
        """原 H14 请求已经消耗，禁止重发。保留旧签名，不接受旧任务执行；请查 t30_engine_status。"""
        with exclusive():
            return jobs.apply(job_id, plan_sha256, expected_pid, confirmation)

    for name in [fn.__name__ for fn in READ] + list(WRITE):
        tool = app._tool_manager.get_tool(name)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
