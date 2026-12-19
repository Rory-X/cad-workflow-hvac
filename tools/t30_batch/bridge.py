"""Read-only MCP bridge for G10 heterogeneous whole-building batch processing."""

from typing import Any
from . import FLOOR_KINDS, VERSION
from .engine import run_batch_building


def t30_batch_capabilities() -> dict[str, Any]:
    """列出 G10 全楼异构批处理支持楼层类型与交付约束。严格只读，不生成施工签审结论。"""
    return {
        "version": VERSION,
        "supported_floor_kinds": list(FLOOR_KINDS),
        "can_write": False,
        "engineering_clearance": False,
        "rules": [
            "冷冻水 (CHW) 与冷却水 (CW) 严格分网。",
            "地下车库及机房防排烟需显式适用规范与房间用途依据，严禁从建筑消防示意图推定防烟分区。",
            "同台设备跨图出现仅计一次，逐层失败严格隔离不污染其他楼层。",
            "分开报告软件批处理回归与示例项目实际设计完成度及未核输入清单。",
        ],
    }


def t30_batch_run(payload: dict[str, Any]) -> dict[str, Any]:
    """执行异构全楼批处理、跨层立管核对、设备表去重汇总、同版计算书、目录生成及双轨分离报告。"""
    return run_batch_building(payload)


READ = (t30_batch_capabilities, t30_batch_run)


def install(app, ro) -> None:
    """Install read-only G10 tools on FastMCP app with strict schema."""
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
