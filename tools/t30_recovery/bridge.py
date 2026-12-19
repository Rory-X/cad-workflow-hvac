"""Closed, read-only endpoints. No AutoCAD session calls or patch payloads."""

from pydantic import StrictInt, StrictStr, StrictBool
from typing import Literal
from eng import require
from t30_local.bridge import Digest
from t30_placements.bridge import Handle
from . import store, compare


def t30_layer_refs(
    source: StrictStr,
    expected_sha256: Digest,
    view: Literal["issues", "owners", "all"] = "issues",
    owner: Handle | None = None,
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """AC1032 磁盘只读：核原始图层引用与回退显示，0 句柄不是 0 图层。owners 分块，focus 查单件；不打开或修复图纸。"""
    store.paging(offset, limit)
    store.focus_key(focus)
    store.focus_key(owner)
    f = store.load(source, expected_sha256)
    result = store.audit(f, view, owner, focus, offset, limit)
    store.guard(source, f.key)
    return result


def t30_recovery_compare(
    source: StrictStr,
    source_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    same_lineage: StrictBool,
    view: Literal[
        "changes", "original_issues", "new_issues", "native", "other_records", "outside"
    ] = "changes",
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """仅已确认同源 AC1032 副本，逐件核空引用去向、填充额外改动、天正字段和全句柄变动；不打开、保存、清理或认证恢复成果。"""
    require(same_lineage is True, "先确认同源；同名不代表同源")
    store.paging(offset, limit)
    store.focus_key(focus)
    store.guard(source, source_sha256)
    store.guard(candidate, candidate_sha256)
    a = store.load(source, source_sha256)
    b = store.load(candidate, candidate_sha256)
    compare.same_scope(a, b)
    prior = compare.read_native(source, a)
    later = prior if a.key == b.key else compare.read_native(candidate, b)
    result = compare.compare(a, b, prior, later, view, focus, offset, limit)
    store.guard(source, a.key)
    store.guard(candidate, b.key)
    return result


READ = (t30_layer_refs, t30_recovery_compare)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
