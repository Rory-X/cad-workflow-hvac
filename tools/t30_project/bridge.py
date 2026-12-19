from typing import Literal, Annotated
from pydantic import StrictStr, Field
from . import intake, jobs, records
from t30_local.bridge import Digest, Pid

Job = Annotated[StrictStr, Field(pattern="^project-[0-9a-f]{40}$")]


def t30_project_compare(
    source: StrictStr,
    source_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    allowed_handles: list[StrictStr],
) -> dict:
    """同源 AC1032 毫米图：比较模型、块定义和布局内每个已读实体的原始记录签名，检查允许集外变化和遗漏。不等于所有数据库字段或属性已核实。"""
    return records.compare_files(source, source_sha256, candidate, candidate_sha256, allowed_handles)


def t30_project_review(ticket: dict, plan_sha256: Digest, master: dict | None = None) -> dict:
    """重新核对 t30_intent 的唯一目标、供风拓扑和实体签名；仅新项目可信 inbox 专用目录的独立副本可准备。只读，不验证许可。"""
    return intake.review(ticket, plan_sha256, master)


def t30_project_status(job_id: Job) -> dict:
    """复算 H16 工作包、执行痕迹、整图实体变动、专业实值与重开回执。终止、超时、证据缺失均禁止重发。"""
    return jobs.status(job_id)


def t30_project_session(job_id: Job, review_sha256: Digest, expected_pid: Pid) -> dict:
    """仅在明确同意本次新工程副本独占试验后，传刚核实的零文档天正 PID；只读复查并生成 90 秒任务确认，不是许可。"""
    return jobs.permit(job_id, review_sha256, expected_pid)


READ = (t30_project_compare, t30_project_review, t30_project_status, t30_project_session)
WRITE = ("t30_project_stage", "t30_project_apply")


def install(app, ro, new, exclusive):
    for fn in READ:
        app.add_tool(fn, annotations=ro)

    @app.tool(annotations=new)
    def t30_project_stage(
        ticket: dict,
        plan_sha256: Digest,
        review_sha256: Digest,
        confirmation: Literal["H16_PREPARE_TRUSTED_PROJECT_COPY"] | None = None,
        master: dict | None = None,
    ) -> dict:
        """准备可信新工程工作包。项目工作区完成一次授权后可省略内部 confirmation；不接管 CAD。同源同改动复用，不能另开重试。"""
        with exclusive():
            return jobs.stage(ticket, plan_sha256, review_sha256, confirmation, master)

    @app.tool(annotations=new)
    def t30_project_apply(
        job_id: Job,
        review_sha256: Digest,
        expected_pid: Pid,
        fresh_challenge: dict,
        challenge_sha256: Digest,
        confirmation: Literal["H16_AUTHORIZED_EMPTY_T30_PROPERTY_COPY"] | None = None,
    ) -> dict:
        """新工程原生写入入口。项目工作区完成一次授权后可省略内部 confirmation；仍要求合法软件、可信副本、独占空闲零文档、保存关闭及只读重开。不得用于旧试件。错误或超时只查状态严禁重发。"""
        with exclusive():
            return jobs.dispatch(
                job_id, review_sha256, expected_pid, fresh_challenge, challenge_sha256, confirmation
            )

    for name in [f.__name__ for f in READ] + list(WRITE):
        tool = app._tool_manager.get_tool(name)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
