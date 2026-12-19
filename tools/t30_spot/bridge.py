from typing import Literal, Annotated
from pydantic import StrictInt, StrictStr, StrictFloat, Field
from t30_local.bridge import Digest, Pid
from t30_placements.bridge import Handle
from . import plan, history, desktop

Handles = Annotated[list[Handle], Field(min_length=1, max_length=32)]


def t30_spot_plan(
    source: StrictStr,
    expected_sha256: Digest,
    handles: Handles | None = None,
    area: dict | None = None,
    point: list[StrictFloat | StrictInt] | None = None,
    radius: StrictFloat | StrictInt | None = None,
    filters: dict | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 32,
    issue_target: Handle | None = None,
) -> dict:
    """只读 AC1032 顶层分批抽样：明确句柄、已有差异目标 issue_target、点半径，或 area={bounds:[...]} / {title,relative_box}。filters 限 kind/layer/system/tag。无单位只按图内值；不接管 CAD。"""
    return plan.prepare(
        source, expected_sha256, handles, area, point, radius, filters, offset, limit, issue_target
    ).meta


def t30_spot_replay(
    source: Literal["h13-02", "h13-03", "h13-04"],
    expected_sha256: Digest,
    handles: Handles,
    batch_sha256: Digest,
) -> dict:
    """仅按原顺序用三份已核历史重开结果复算局部字段；不是当前内存，不验证端口身份。"""
    return history.replay(source, expected_sha256, handles, batch_sha256)


def t30_spot_live(
    path: StrictStr,
    expected_sha256: Digest,
    handles: Handles,
    batch_sha256: Digest,
    expected_pid: Pid,
    confirmation: Literal["READ_NAMED_SAVED_COPY_ONLY"],
) -> dict:
    """仅用户明确指定唯一已只读打开、已保存的独立 inbox/runs 副本。先核会话 PID、同版计划和顺序。读 1–32 件两次，毫米/无单位只取原值；无活动命令，无开图、切换、保存或端口身份判断。"""
    return desktop.submit(path, expected_sha256, handles, batch_sha256, expected_pid, confirmation)


OFFLINE = (t30_spot_plan, t30_spot_replay)
READ = (*OFFLINE, t30_spot_live)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        t = app._tool_manager.get_tool(fn.__name__)
        args = t.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        t.parameters = args.model_json_schema(by_alias=True)
