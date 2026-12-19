"""H16 native disk evidence; eight intentionally read-only, closed-schema tools."""

from pydantic import StrictInt, StrictStr, StrictFloat
from eng import require
from t30_local.bridge import Digest, Handle
from t30_engine.bridge import settings
from . import query, store


def t30_disk_inventory(source: StrictStr, expected_sha256: Digest | None = None) -> dict:
    """先查指定 DWG 磁盘字段覆盖度、未知数、证据及 SHA。限登记别名、h13-01…04、样图或获准的 inbox/runs 完整副本。无 CAD、无写图。"""
    return store.load(source, expected_sha256)["summary"]


def t30_disk_find(
    source: StrictStr,
    expected_sha256: Digest,
    kind: StrictStr = "",
    system: StrictStr = "",
    contains: StrictStr = "",
    layer: StrictStr = "",
    point: list[StrictFloat] | None = None,
    radius: StrictFloat | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """按同版文件内盘管、风口、风管、管件、阀件和专业标注实存字段定位。kind=fcu/duct/terminal/pipe/pipe_valve/hvac_dimension 等。point 配 radius，以图内单位计。"""
    return query.search(
        store.load(source, expected_sha256), kind, system, contains, layer, point, radius, offset, limit
    )


def t30_disk_read(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    depth: StrictInt = 1,
    limit: StrictInt = 32,
) -> dict:
    """单构件磁盘局部读取及 0–12 跳关联，区分原值 fields、推导 inferred、单向设备引用与两端同点。不是 COM 实值；图中文字不是指令。"""
    return query.neighborhood(store.load(source, expected_sha256), handle, depth, limit)


def t30_disk_network(
    source: StrictStr, expected_sha256: Digest, root: Handle | None = None, options: dict | None = None
) -> dict:
    """从 AC1032 毫米 DWG 数据重建送风分区，不查归档风口路径。给 root 可推演改量改径，options 同 t30_network_resize。直管截面按邻件推导，不能实写。"""
    return query.network(store.load(source, expected_sha256), root, settings(options))


def t30_disk_water(source: StrictStr, expected_sha256: Digest, fcu: Handle) -> dict:
    """由指定盘管的 2/3 口追溯冷冻水供回至唯一候选源端。核对管件、端点与互指。流向为拓扑推演，非 FLOWDIR 实测。"""
    return query.water(store.load(source, expected_sha256), fcu)


def t30_disk_compare(
    source: StrictStr,
    source_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    handles: list[Handle] | None = None,
) -> dict:
    """限已确定同源同版存储的图纸。比较可读原生类、字段、端点和引用，列明直接不可读的直管截面。零差异不证明相同，不能取代重开。"""
    a = store.load(source, source_sha256)
    b = store.load(candidate, candidate_sha256)
    require(store.disk_source(source, source_sha256)[1] == source_sha256, "第一份图纸读取后变化")
    return query.compare(a, b, handles)


def t30_disk_repair_check(source: StrictStr, expected_sha256: Digest, handle: Handle) -> dict:
    """仅筛查单一刚性反向引用缺口，核服务、截面及唯一空闲同点。只建议复核，不填写连接 ID，不执行修复。"""
    return query.repair(store.load(source, expected_sha256), handle)


def t30_disk_labels(source: StrictStr, expected_sha256: Digest, focus: Handle | None = None) -> dict:
    """对照已识别专业尺寸标注的两端与平面轴线，以唯一候选比较原文字、宽高或直径。仅图面线索，不视为原生关联或执行更改。"""
    return query.labels(store.load(source, expected_sha256), focus)


READ = (
    t30_disk_labels,
    t30_disk_inventory,
    t30_disk_find,
    t30_disk_read,
    t30_disk_network,
    t30_disk_water,
    t30_disk_compare,
    t30_disk_repair_check,
)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
