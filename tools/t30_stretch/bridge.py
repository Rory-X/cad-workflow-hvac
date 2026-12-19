"""Separate branch and three-port consent. No caller-supplied command, window, coordinates, filenames or port IDs sent to a desktop."""

from typing import Literal, Annotated
from pydantic import StrictStr, Field
from eng import require
from t30_local.bridge import Digest, Pid
from . import jobs, evidence

Case = Literal["h14", "h15"]
Job = Annotated[StrictStr, Field(pattern="^stretch-[0-9a-f]{32}$")]


def t30_trial_review(case: Case) -> dict:
    """独立复算 h14 三室改径与原文字、或 h15 固定盘管三端同轴试移的保护集、端点、实值基准和预期选集；不接触 CAD，不是授权。"""
    return evidence.build(case).review


def t30_trial_compare(
    case: Case, review_sha256: Digest, candidate: StrictStr, candidate_sha256: Digest
) -> dict:
    """仅明确同源的已授权副本。对照 h14 或 h15 预案逐项查实体原始变化、未改对象、已解码字段、管网和端点，不能替代原生重开或操作回执。"""
    trial = evidence.build(case)
    require(trial.review["review_sha256"] == review_sha256, "复核摘要不符")
    return evidence.comparison(trial, candidate, candidate_sha256)


def t30_shift_status(job_id: Job) -> dict:
    """仅复核 H15 固定试件文件、消耗状态、双选集、重开回执及源图；无图纸动作。未知或失败不重发。"""
    return jobs.status(job_id)


def t30_shift_session(job_id: Job, review_sha256: Digest, expected_pid: Pid) -> dict:
    """等 H14 验收后，仅在用户明确同意有效许可、独占零文档天正和本次 H15 三端试移全部操作后核刚取得的 PID、签发短效确认。不是操作许可。"""
    return jobs.permit(job_id, review_sha256, expected_pid)


READ = (t30_trial_review, t30_trial_compare, t30_shift_status, t30_shift_session)
WRITE = ("t30_shift_stage", "t30_shift_apply")


def install(app, ro, new, exclusive):
    for fn in READ:
        app.add_tool(fn, annotations=ro)

    @app.tool(annotations=new)
    def t30_shift_stage(
        expected_sha256: Digest,
        plan_sha256: Digest,
        review_sha256: Digest,
        confirmation: Literal["H15_PREPARE_3PORT_SHIFT_COPY"],
    ) -> dict:
        """仅用户要求准备三端同轴试移副本时创建独立未修改工作包。只限 h13-03 盘管 137 沿 X -50 mm，不能用于工程。不开 CAD。"""
        with exclusive():
            return jobs.stage(expected_sha256, plan_sha256, review_sha256, confirmation)

    @app.tool(annotations=new)
    def t30_shift_apply(
        job_id: Job,
        review_sha256: Digest,
        expected_pid: Pid,
        fresh_challenge: dict,
        challenge_sha256: Digest,
        confirmation: Literal["H15_LICENSED_EXCLUSIVE_3PORT_SHIFT_COPY"],
    ) -> dict:
        """仅 H14 通过后另获明确同意：许可有效、独占空闲零文档天正、不干预，固定 H15 试件 17 件三端同轴伸缩、保存关闭任务副本、只读重开及风水 XTXZ。仅一次，出错只查状态，禁止重发。"""
        with exclusive():
            return jobs.dispatch(
                job_id, review_sha256, expected_pid, fresh_challenge, challenge_sha256, confirmation
            )

    for name in [fn.__name__ for fn in READ] + list(WRITE):
        tool = app._tool_manager.get_tool(name)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
