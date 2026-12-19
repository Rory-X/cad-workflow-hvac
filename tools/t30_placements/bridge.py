"""Seven offline-only MCP tools, fixed schemas, re-read identity on return."""

from typing import Literal, Annotated
from pydantic import StrictStr, StrictInt, Field
from eng import require
from t30_local.bridge import Digest
from . import store, query, align, issues

Scope = Literal["model", "paper", "definition", "unplaced"]
Handle = Annotated[
    StrictStr,
    Field(
        pattern="^[A-Fa-f0-9]{1,16}$",
        description="DWG-local handle, not a cross-version ID. For an occurrence also use its identity hash.",
    ),
]
Policy = Literal["preserve_section", "preserve_duct", "preserve_outlets"]


def t30_block_scope(
    source: StrictStr,
    expected_sha256: Digest,
    filter: Literal["tch", "all", "unplaced_tch", "reference_gaps"] = "tch",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """只读：先 disk_inventory 取 SHA。区分模型、布局、块定义、真实 INSERT 路径与仅定义记录；不访问外参。filter 默认包含专业记录的块。"""
    w = store.load(source, expected_sha256)
    out = query.catalog(w, filter, offset, limit)
    store.check(source, w.key)
    return out


def t30_block_find(
    source: StrictStr,
    expected_sha256: Digest,
    scope: Scope = "model",
    conditions: dict | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """范围内按实例筛选天正件；例 conditions={kind:fcu,tag:FP-204}，可给 point/radius，或 kind=line 查直线。definition/unplaced 均为局部坐标，非 WCS。"""
    w = store.load(source, expected_sha256)
    out = query.find(w, scope, conditions, offset, limit)
    store.check(source, w.key)
    return out


def t30_block_read(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    scope: Scope = "model",
    identity_sha256: Digest | None = None,
) -> dict:
    """读取一个顶层或块内对象的实际插入路径、局部字段和转换点。多实例时必须回传明确选定的 identity_sha256，不把定义当作已插入设备。"""
    w = store.load(source, expected_sha256)
    out = query.read(w, handle, scope, identity_sha256)
    store.check(source, w.key)
    return out


def t30_block_align(
    source: StrictStr,
    expected_sha256: Digest,
    definition: Handle,
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """以全体定义盘管为锚点，比较未插入定义与顶层在假设平移下的几何、字段及槽位。歧义或共线拒绝。不是实际插入、血缘或年代鉴定。"""
    query.paging(offset, limit)
    w = store.load(source, expected_sha256)
    out = align.align(w, definition, offset, limit, focus)
    store.check(source, w.key)
    return out


def t30_issue_locate(
    source: StrictStr,
    expected_sha256: Digest,
    request: StrictStr | dict,
    area: dict | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """标记 32 实图中文查“盘管风量差异”或“新风尺寸标注冲突”；area 可用完整 title 和 relative_box 筛候选。仅顶层，返回选择摘要及票据，不凭位置自动改图。"""
    issues.parse(request)
    query.paging(offset, limit)
    w = store.load(source, expected_sha256)
    out = issues.locate(w, issues.book(w, source), source, request, area, offset, limit)
    store.check(source, w.key)
    return out


def t30_issue_plan(ticket: dict, choices: list[Digest], policy: Policy) -> dict:
    """复算所选 choice_sha256。保留截面只投影 S1，保留直管则按比例分风，保留风口则调整直管。给出正反字段及残差，完全不写图。"""
    return issues.restore(ticket, choices, policy)[2]


def t30_issue_compare(
    ticket: dict,
    choices: list[Digest],
    policy: Policy,
    review_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
) -> dict:
    """对用户确认同源的候选磁盘图复核同一投影：检查漏改、选集外数据流和几何或引用变化。不能认定文件等价或已真实执行、已重开。"""
    w, b, p = issues.restore(ticket, choices, policy)
    require(
        p["status"] == "simulation_only" and p["review_sha256"] == review_sha256,
        "预演与输入不一致或有阻塞",
    )
    z = store.load(candidate, candidate_sha256)
    out = issues.audit(w, b, p, z, issues.book(z, candidate))
    store.check(ticket["source"], w.key)
    store.check(candidate, z.key)
    return out


READ = (
    t30_block_scope,
    t30_block_find,
    t30_block_read,
    t30_block_align,
    t30_issue_locate,
    t30_issue_plan,
    t30_issue_compare,
)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
