"""Four read-only queries for same-source offline supply topology trials."""

import json
from copy import deepcopy
from pydantic import StrictStr, StrictBool
from eng import require
from t30_local.bridge import Digest, Handle
from t30_local.model import fingerprint
from . import core, compare, VERSION


def reply(source, key, data):
    core.guard(source, key)
    out = dict(
        version=VERSION,
        source_sha256=key,
        can_write=False,
        can_stage=False,
        executed=False,
        disk_only=True,
        live_read=False,
        engineering_clearance=False,
        selection_verified=False,
        result=data,
        scope="仅离线供风树和投影。指定改量不授权删并、改字或保存；不推断实机、设备可用性或设计合格。",
    )
    out["page_sha256"] = fingerprint(out)
    require(
        len(json.dumps(out, allow_nan=False, ensure_ascii=False).encode()) <= 480000,
        "回包过大，请缩小查询范围",
    )
    return deepcopy(out)


def t30_splice_inventory(
    source: StrictStr, expected_sha256: Digest, root: Handle | None = None
) -> dict:
    """只读 AC1032 毫米同版副本。按送风端口和直段识别同轴等高变径及排除项。候选不表示可省去。"""
    return reply(source, expected_sha256, core.inventory(source, expected_sha256, root))


def t30_splice_plan(source: StrictStr, expected_sha256: Digest, query: dict) -> dict:
    """query={requests,review_sha256,master?,options?,step_m3h?,shrink?,policy?,limits?,criteria?}；先原样重算 t30_flow_review。无台账须给 criteria。required 或 compact 只做几何和阻力路径试算。"""
    plan, _ = core.context(source, expected_sha256, query)
    return reply(source, expected_sha256, plan)


def t30_splice_pressure(
    source: StrictStr, expected_sha256: Digest, query: dict, packet: dict, paths: dict | None = None
) -> dict:
    """按原 query 和新 plan_sha256 的 packet 重算各有向管件、未改末端与机外压力；资料不全不报余压。"""
    plan, data = core.context(source, expected_sha256, query)
    return reply(source, expected_sha256, core.hydraulic(plan, data, packet, paths))


def t30_splice_compare(
    source: StrictStr,
    expected_sha256: Digest,
    query: dict,
    plan_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    same_lineage: StrictBool,
) -> dict:
    """核实同源后只读比较另存图的预期省去件、保留端口、可见字段、原始记录和重建风路。邻件截面推断不当实测。"""
    return reply(
        source,
        expected_sha256,
        compare.compare(
            source, expected_sha256, query, plan_sha256, candidate, candidate_sha256, same_lineage
        ),
    )


READ = (t30_splice_inventory, t30_splice_plan, t30_splice_pressure, t30_splice_compare)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        model = tool.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = model.model_json_schema(by_alias=True)
