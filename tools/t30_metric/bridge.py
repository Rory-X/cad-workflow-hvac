"""Only expose three bounded read functions. No session, DWG write or unit selection."""

from pydantic import StrictInt, StrictFloat, StrictStr
from typing import Literal
from t30_local.bridge import Digest
from t30_placements.bridge import Handle
from t30_placements import store
from . import locate, survey


def t30_metric_audit(
    source: StrictStr,
    expected_sha256: Digest,
    area: dict | None = None,
    filter: Literal["review", "all", "explicit", "unresolved"] = "review",
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """按顶层普通对齐和线性标注的平面几何、缓存整数、显式文字复核。area={bounds:[xmin,ymin,xmax,ymax]} 或图名相对窗。两端均入窗。单查请给 filter=all 与标注句柄 focus。不能推定物理单位。"""
    w, raw = survey.load(source, expected_sha256)
    out = survey.audit(w, raw, area, filter, focus, offset, limit)
    survey.guard(source, w.key)
    return out


def t30_plan_window(
    source: StrictStr,
    expected_sha256: Digest,
    area: dict,
    category: Literal["all", "outlines", "native", "lines"] = "all",
    layer: StrictStr | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """按绝对 bounds 或完整 title 与 relative_box 取模型顶层直线、轻量多段线直边和天正已读图内点。坐标为原值，不连交点，不代表打印结果。"""
    w, raw = survey.load(source, expected_sha256)
    out = locate.view(w, raw, area, category, layer, offset, limit)
    survey.guard(source, w.key)
    return out


def t30_block_pick(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    point: list[StrictInt | StrictFloat],
    radius: StrictInt | StrictFloat,
    scope: Literal["model", "paper"] = "model",
    root: Handle | None = None,
    parents: list[Handle] | None = None,
) -> dict:
    """只读：以已有叶句柄和图内 XY/XYZ 反查实例及行列；parents 为可选完整 INSERT 链，由内到外，布局要求 root。多候选不按最近项代选；不是桌面点击。"""
    w = store.load(source, expected_sha256)
    out = locate.pick(w, handle, point, radius, scope, root, parents)
    store.check(source, w.key)
    return out


READ = (t30_metric_audit, t30_plan_window, t30_block_pick)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
