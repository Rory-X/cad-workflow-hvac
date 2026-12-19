"""Read-only, drawing-scoped hydraulic reference and twin-plan queries. No live or file actions."""

from copy import deepcopy
import json
from typing import Literal
from eng import require
from pydantic import StrictBool, StrictStr, StrictInt
from t30_local.bridge import Handle, Digest
from t30_local.model import fingerprint as fp
from . import VERSION, views

Inventory = Literal[
    "summary",
    "groups",
    "fcus",
    "offsets",
    "end_review",
    "mixed",
    "boundaries",
    "device_refs",
    "equipment",
    "other_refs",
    "valves",
    "valve_review",
    "unread",
    "titles",
]
Trace = Literal[
    "members", "links", "ends", "issues", "fcus", "valves", "auxiliary", "device_refs", "annotations"
]
Scope = "仅完整指纹对应的 AC1032 模型顶层局部互指图。Unitless 不作单位转换；DN 标签、设备提示点、同层图窗配准、辅助引用、方向和几何试筛均非端口实测、根源认证、选型或工程核定。"


def reply(data, *sources):
    for name, idx in sources:
        require(views.guard(name, idx.s.key) == idx.s.path, "来源变化")
    answer = dict(
        version=VERSION,
        source_sha256=sources[0][1].s.key,
        files=[i.meta for _, i in sources],
        result=data,
        disk_only=True,
        can_write=False,
        executed=False,
        can_stage=False,
        can_repair=False,
        live_read=False,
        water_connection_proved=False,
        complete_network=False,
        engineering_clearance=False,
        scope=Scope,
    )
    answer["page_sha256"] = fp(answer)
    require(
        len(json.dumps(answer, ensure_ascii=False, allow_nan=False).encode()) <= 480000,
        "返回过大，减小范围或页长",
    )
    return deepcopy(answer)


def t30_hydro_inventory(
    source: StrictStr,
    expected_sha256: Digest,
    view: Inventory = "summary",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """查本版水管及盘管覆盖。含混合服务、单向引用、阀件轴线、三口同向偏移、未分配端与他组 XY 交会。仅图内线索。"""
    x = views.read(source, expected_sha256)
    return reply(x.survey_page(view, offset, limit), (source, x))


def t30_hydro_trace(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    view: Trace = "members",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """从模型顶层水管或管件查互指且三维同点的局部组、各端、附加线索、盘管和多管标注；不因平面相交而跨组。"""
    x = views.read(source, expected_sha256)
    return reply(x.trace(handle, view, offset, limit), (source, x))


def t30_hydro_path(
    source: StrictStr,
    expected_sha256: Digest,
    component_sha256: Digest,
    from_fitting: Handle,
    to_fitting: Handle,
) -> dict:
    """按刚取得的组摘要在同服务、无环、证据完整的局部组中求两管件之间的路径。按请求顺序列直段、三通旁支、阀及轴长，不推断实际流向。"""
    x = views.read(source, expected_sha256)
    return reply(x.route(from_fitting, to_fitting, component_sha256), (source, x))


def t30_hydro_fcu(source: StrictStr, expected_sha256: Digest, fcu: Handle) -> dict:
    """盘管三水口与送风口的证据分级。列起点候选、首分支、另一盘管或未分配端；只在显式唯一条件下推演到组边界。"""
    x = views.read(source, expected_sha256)
    return reply(x.fcu(fcu), (source, x))


def t30_hydro_pair(
    source: StrictStr,
    expected_sha256: Digest,
    air_area: dict,
    water_area: dict,
    reference_layer: StrictStr,
    view: Literal["pairs", "unassigned_candidates", "reference_lines"] = "pairs",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """同图同层的风水两图窗分别给 {title,relative_box,title_handle?}，以指定参考层直线与盘管独立平移交叉核对。列风量、设备字段及水路冲突，不移植身份。"""
    x = views.read(source, expected_sha256)
    return reply(x.sheets(air_area, water_area, reference_layer, view, offset, limit), (source, x))


def t30_hydro_compare(
    source: StrictStr,
    expected_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    same_lineage: StrictBool,
    view: Literal["all", "changed", "unpaired"] = "changed",
    focus: Handle | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """仅对已确认同源的原版至另存版或两份另存版，区分水路结构、盘管定位线索、辅助引用和记录字节变化。非实测回执。"""
    require(same_lineage is True and candidate_sha256 != expected_sha256, "请核实两版同源且内容不同")
    a = views.read(source, expected_sha256)
    b = views.read(candidate, candidate_sha256)
    return reply(views.compare(a, b, view, focus, offset, limit), (source, a), (candidate, b))


READ = (
    t30_hydro_inventory,
    t30_hydro_trace,
    t30_hydro_path,
    t30_hydro_fcu,
    t30_hydro_pair,
    t30_hydro_compare,
)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        model = tool.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = model.model_json_schema(by_alias=True)
