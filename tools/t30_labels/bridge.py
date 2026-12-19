"""Seven strictly read-only MCP endpoints, no command strings, stages, files or desktop."""

from pydantic import StrictStr, StrictInt, StrictFloat
from t30_local.bridge import Digest, Handle
from . import store, links, check, schedule, impact


def t30_label_links(
    source: StrictStr,
    expected_sha256: Digest,
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """先查 disk_inventory。逐条核直管与专业标注的双向公共头引用、几何、图层、文字与断面。focus 可从直管反查。不是天正自动更新证据。"""
    out = links.links(store.load(source, expected_sha256), focus, offset, limit)
    store.current(source, expected_sha256)
    return out


def t30_label_preview(
    source: StrictStr,
    expected_sha256: Digest,
    focus: Handle,
    section_values: list[StrictInt],
    dx: StrictFloat = 0.0,
    dy: StrictFloat = 0.0,
) -> dict:
    """对证据一致的旧版互指标注作只读假设投影。section_values=[直径] 或 [宽,高]，dx/dy 整体平移。均为图内数值，不改变单位或接管，不改图。"""
    out = links.preview(store.load(source, expected_sha256), focus, section_values, dx, dy)
    store.current(source, expected_sha256)
    return out


def t30_label_compare(
    source: StrictStr,
    source_sha256: Digest,
    focus: Handle,
    section_values: list[StrictInt],
    preview_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    dx: StrictFloat = 0.0,
    dy: StrictFloat = 0.0,
) -> dict:
    """仅用户已知同源副本。重算同输入预演，核已读专业字段、引用和遗漏。未核全文件、未重开，不是实写证明。"""
    a = store.load(source, source_sha256)
    b = store.load(candidate, candidate_sha256)
    out = check.compare(a, b, focus, section_values, dx, dy, preview_sha256)
    store.current(source, source_sha256)
    store.current(candidate, candidate_sha256)
    return out


def t30_label_schedule(
    source: StrictStr,
    expected_sha256: Digest,
    root: Handle | None = None,
    scale: StrictInt = 150,
    options: dict | None = None,
) -> dict:
    """AC1032 毫米供风树。省略 root 合排各区现状，单根才可试算。按直段列标注内容和 WCS 试排框。省略 options 只看现状，给 {} 才试算改径。按比例分母 scale，非全图避让。"""
    out = schedule.schedule(store.load(source, expected_sha256), source, root, scale, options)
    store.current(source, expected_sha256)
    return out


def t30_label_impact(ticket: dict, plan_sha256: Digest, master: dict | None = None) -> dict:
    """接中文定位与计划。核示例项目 H10 送风量的 39 条普通文字及已登记试件提示，区分建议与原计划内改字；不追加计划，不写图。"""
    return impact.impact(ticket, plan_sha256, master)


def t30_family32_read(
    source: StrictStr,
    expected_sha256: Digest,
    focus: Handle | None = None,
    kind: StrictStr = "",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """AC1032 标记 32 的独立只读入口。先 disk_inventory 取 SHA。kind 可筛 fcu、duct、terminal、pipe 等；focus 单件可复核盘管风支路和水口或直管标注。非 COM。"""
    from . import evaluate

    out = evaluate.lookup(evaluate.load(source, expected_sha256), focus, kind, offset, limit)
    store.current(source, expected_sha256)
    return out


def t30_family32_labels(
    source: StrictStr,
    expected_sha256: Digest,
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """AC1032 标记 32 顶层专业标注。按双向公共头、仅风管单指、冲突分列，比较 S1 与 I0/R2/R3、PT7 轴线。单向不作绑定，禁止执行。"""
    from . import evaluate
    from collections import Counter
    from eng import require

    require(
        type(offset) is int and 0 <= offset <= 10000 and type(limit) is int and 1 <= limit <= 40,
        "分页范围",
    )
    b = evaluate.load(source, expected_sha256)
    rows = evaluate.sizes(b, focus)
    out = dict(
        **links.meta(b),
        matched=len(rows),
        summary=dict(Counter(t["reference"] + ":" + t["status"] for t in rows)),
        items=rows[offset : offset + limit],
        next_offset=offset + limit if offset + limit < len(rows) else None,
    )
    store.current(source, expected_sha256)
    return out


READ = (
    t30_family32_read,
    t30_family32_labels,
    t30_label_links,
    t30_label_preview,
    t30_label_compare,
    t30_label_schedule,
    t30_label_impact,
)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
