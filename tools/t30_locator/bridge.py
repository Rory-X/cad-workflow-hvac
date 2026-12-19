"""Read-only FastMCP and JSON CLI bridge for t30_locator."""

from copy import deepcopy
import json
from eng import require
from pydantic import StrictBool, StrictInt, StrictStr
from t30_local.bridge import Digest, Handle
from t30_local.model import fingerprint as fp
from . import VERSION, guard, matrix, locate, network, g07_ref

SCOPE = (
    "仅完整指纹对应的已核 DWG 磁盘快照，只读。14 类权限矩阵显式区分可读、可推断、可写与拒绝条件；"
    "Unitless 绝不强转毫米；平面/异高交叉、单向引用与混服务绝不推成通路；三版同源不算三个工程。"
)


def _reply(data, source_sha256=None):
    answer = dict(
        version=VERSION,
        source_sha256=source_sha256,
        result=data,
        disk_only=True,
        can_write=False,
        executed=False,
        can_stage=False,
        can_repair=False,
        live_read=False,
        engineering_clearance=False,
        scope=SCOPE,
    )
    answer["page_sha256"] = fp(answer)
    require(
        len(json.dumps(answer, ensure_ascii=False, allow_nan=False).encode("utf8")) <= 480000,
        "返回过大，请缩小范围或页长",
    )
    return deepcopy(answer)


def t30_locator_matrix(type_filter: StrictStr | None = None) -> dict:
    """返回显式 14 类构件能力与权限矩阵（盘管/风管/风口/柔接/法兰/弯头/三通/变径/水管/水管件/阀件/标注/块/表格），列明可读、可推断、可写及拒绝条件。只读。"""
    from . import reader

    reader.require_parent()
    return _reply(matrix.list_matrix(type_filter))


def t30_locator_find(
    source: StrictStr,
    expected_sha256: Digest,
    request: StrictStr | dict,
    master: dict | None = None,
    pick: dict | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
    expected_version: StrictStr | None = None,
    require_model_scope: StrictBool = False,
) -> dict:
    """统一中文自然语言或结构化定位（楼层/房号/分区/图层/句柄/坐标/设备代号/单个风口），返回版本、单位、原始属性、可读性、邻接与证据等级；多候选必须停止。"""
    res = locate.locate(
        source,
        expected_sha256,
        request,
        master=master,
        pick=pick,
        offset=offset,
        limit=limit,
        expected_version=expected_version,
        require_model_scope=require_model_scope,
    )
    return _reply(res, expected_sha256)


def t30_locator_inspect(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    expected_version: StrictStr | None = None,
    expected_block_name: StrictStr | None = None,
    expected_scope: StrictStr | None = None,
) -> dict:
    """按精确句柄检查单个构件、块实例、标注或表格，核验作用域（模型/布局/未插入定义）与块名，返回 14 类权限评估与邻接证据。只读。"""
    res = locate.inspect_object(
        source,
        expected_sha256,
        handle,
        expected_version=expected_version,
        expected_block_name=expected_block_name,
        expected_scope=expected_scope,
    )
    return _reply(res, expected_sha256)


def t30_locator_topology(
    source: StrictStr,
    expected_sha256: Digest,
    master: dict | None = None,
    expected_version: StrictStr | None = None,
) -> dict:
    """独立重建风树（风源至末端）与水树（供回水至盘管），核验风量守恒、变径长度、接口约束及交叉/单向/混服务隔离。只读。"""
    res = network.rebuild_topology(
        source,
        expected_sha256,
        master=master,
        expected_version=expected_version,
    )
    return _reply(res, expected_sha256)


def t30_locator_cosim(
    source: StrictStr,
    expected_sha256: Digest,
    requests: list[StrictStr | dict],
    master: dict | None = None,
    step_m3h: StrictInt = 50,
    shrink: StrictBool = False,
    pressure_packet: dict | None = None,
    expected_version: StrictStr | None = None,
) -> dict:
    """风水联动试算校验：风量守恒、共段去重、下游试径、变径长度、最不利路径阻力（缺资料不补零）及水侧接口保护。绝不改图。"""
    res = network.cosimulate(
        source,
        expected_sha256,
        requests,
        master=master,
        step_m3h=step_m3h,
        shrink=shrink,
        pressure_packet=pressure_packet,
        expected_version=expected_version,
    )
    return _reply(res, expected_sha256)


def t30_locator_g07_ref(copies: list[dict] | None = None) -> dict:
    """G07-ref 示例项目综合办公楼三版同源（原版/恢复版/再保存版）跨风水分图窗配准回归校验。只读，不把 Unitless 强转毫米，三版同源不算三个工程。"""
    res = g07_ref.verify_three_copies(copies)
    return _reply(res, res["copies"][0]["source_sha256"])


READ = (
    t30_locator_matrix,
    t30_locator_find,
    t30_locator_inspect,
    t30_locator_topology,
    t30_locator_cosim,
    t30_locator_g07_ref,
)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        model = tool.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = model.model_json_schema(by_alias=True)
