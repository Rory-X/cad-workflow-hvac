"""Read-only cross-layout MCP methods. No registration in any write or live service."""

from typing import Literal, Annotated
from pydantic import StrictInt, StrictFloat, StrictStr, StrictBool, Field
from eng import require
from t30_local.bridge import Digest
from t30_placements.bridge import Handle
from . import store, query, compare

Handles = Annotated[list[Handle], Field(min_length=1, max_length=32)]
View = Literal[
    "summary", "changes", "auxiliary", "unsupported", "all", "layer_issues", "ordinary", "other_records"
]


def t30_resave_inventory(
    source: StrictStr,
    expected_sha256: Digest,
    view: Literal["summary", "rejected", "unsupported", "decoded", "all", "titles"] = "summary",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """单版 AC1032 顶层和定义只读盘点。区别标记 32 与另存后的 22072/21816。view=titles 查图名，rejected 查结构拒识，unsupported 为未支持类。"""
    store.page(offset, limit)
    s = store.load(source, expected_sha256)
    return store.finish(query.inventory(s, view, offset, limit), (source, s))


def t30_resave_read(
    source: StrictStr,
    expected_sha256: Digest,
    handles: Handles | None = None,
    area: dict | None = None,
    point: list[StrictFloat | StrictInt] | None = None,
    radius: StrictFloat | StrictInt | None = None,
    filters: dict | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 32,
) -> dict:
    """跨记录族查一个版本的字段。三选一：1–32 个句柄（块内为定义局部值）、点和半径、图名相对窗或 bounds。位置仅模型顶层。无任何现场或执行票据。"""
    store.page(offset, limit)
    if handles is not None:
        query.plan.explicit(handles)
    s = store.load(source, expected_sha256)
    return store.finish(query.read(s, handles, area, point, radius, filters, offset, limit), (source, s))


def t30_resave_issues(
    source: StrictStr,
    expected_sha256: Digest,
    request: StrictStr,
    area: dict | None = None,
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """只读按‘盘管风量差异’‘新风尺寸标注冲突’‘接口错位’筛查模型顶层，返回关联成员，不改图；区分单向引用、几何与端口。"""
    store.page(offset, limit)
    if request not in ("gap", "接口错位", "接口标高差异"):
        query.issues.parse(request)
    s = store.load(source, expected_sha256)
    return store.finish(query.inspect(s, request, area, focus, offset, limit), (source, s))


def t30_resave_water(source: StrictStr, expected_sha256: Digest, handle: Handle) -> dict:
    """只读核同版水管或设备的辅助引用、显式槽号；盘管另查三水口同服务最近端、候选计数和端点的实际引用。距离只按图内值，不作修复、通断或 DN 推定。"""
    store.layer.focus_key(handle)
    s = store.load(source, expected_sha256)
    return store.finish(query.water(s, handle), (source, s))


def t30_resave_compare(
    source: StrictStr,
    source_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    same_lineage: StrictBool,
    view: View = "summary",
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """仅已明确同源：32 → 22072/21816。区分投影变化、拒识、空引用转层、其他实体与记录。auxiliary 按管或设备查引用差异。不是修复证明或实测重开。"""
    require(same_lineage is True and source_sha256 != candidate_sha256, "先核实同源，须为两个独立版次")
    store.page(offset, limit)
    store.layer.focus_key(focus)
    left = store.stamp(source, source_sha256)
    right = store.stamp(candidate, candidate_sha256)
    require(not left.samefile(right), "输入须为不同文件")
    a = store.load(source, source_sha256)
    b = store.load(candidate, candidate_sha256)
    return store.finish(compare.compare(a, b, view, focus, offset, limit), (source, a), (candidate, b))


READ = (t30_resave_inventory, t30_resave_read, t30_resave_issues, t30_resave_water, t30_resave_compare)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        t = app._tool_manager.get_tool(fn.__name__)
        args = t.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        t.parameters = args.model_json_schema(by_alias=True)
