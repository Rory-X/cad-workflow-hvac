"""Stateless MCP boundary. Do not add a command string, arbitrary file writer, or permission shortcut."""

from pydantic import StrictInt, StrictStr
from eng import require
from t30_disk import store
from t30_local.bridge import Digest
from . import scene, planner, transfer, audit, language


def t30_intent_resolve(
    source: StrictStr,
    request: StrictStr | dict,
    expected_sha256: Digest | None = None,
    master: dict | None = None,
    pick: dict | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """从明确图纸和中文单句或 {select,change} 定位。例：查看5F-10风口、把办公室A的风口风量改为800m³/h。歧义返回 pick，不默认第一项。继续选择或翻页须传原 SHA。只读。"""
    language.parse(request)
    if expected_sha256 is None:
        require(offset == 0 and pick is None, "分页或消歧必须提供首轮版次")
        expected_sha256 = store.disk_source(source)[1]
    s = scene.scene_for(source, expected_sha256, request, master)
    r = scene.resolve(s, request, pick, offset, limit)
    scene.current(s)
    return r


def t30_intent_plan(ticket: dict, master: dict | None = None, limits: dict | None = None) -> dict:
    """复算同版 ticket，读取局部、整室分风、联改、改名、三端移位或已登记网络改径。返回独立预案指纹与原适配器指纹。limits 仅用于三端重布。不执行。"""
    return planner.plan(ticket, master, limits)


def t30_intent_transfer(
    ticket: dict,
    target: StrictStr,
    target_sha256: Digest,
    master: dict | None = None,
    target_master: dict | None = None,
) -> dict:
    """已确认同楼层的两个版本：用目标以外的三个以上非共线单口房配准，再对全部风口逐个复核。只移交风口意图并重查路径，不继承句柄或旧预案。"""
    return transfer.transfer(ticket, target, target_sha256, master, target_master)


def t30_intent_audit(
    ticket: dict,
    plan_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    master: dict | None = None,
    limits: dict | None = None,
    created: dict | None = None,
    job_id: StrictStr | None = None,
) -> dict:
    """以同一 ticket 及同源成果复核可见图元、专业差异、漏改和越界。真实重开仅认可独立归档或核验后的任务回执。移位新增件按角色传 created。"""
    return audit.audit(ticket, plan_sha256, candidate, candidate_sha256, master, limits, created, job_id)


def t30_intent_handback(
    ticket: dict,
    plan_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    job_id: StrictStr | None = None,
    master: dict | None = None,
    limits: dict | None = None,
    returned: StrictStr | None = None,
    returned_sha256: Digest | None = None,
) -> dict:
    """仅有同版实测重开时取得已核原始基准及反向字段清单。可用另存的独立授权副本复核整版回退。不会写图、覆盖、关闭当前文档或触发撤销。"""
    return audit.recover(
        ticket,
        plan_sha256,
        candidate,
        candidate_sha256,
        job_id,
        master,
        limits,
        returned,
        returned_sha256,
    )


READ = (t30_intent_resolve, t30_intent_plan, t30_intent_transfer, t30_intent_audit, t30_intent_handback)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
