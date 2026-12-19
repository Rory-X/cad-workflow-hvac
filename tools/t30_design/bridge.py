"""Read-only MCP tool bridge for G09 traceable HVAC design calculators and H10 audit."""

from typing import Any
from pydantic import StrictStr

from . import G09_CATEGORIES
from .air_balance import calc_return_exhaust_path
from .clearance import calc_ceiling_clearance, calc_maintenance_access
from .condensate import calc_condensate_sizing
from .duct_loss import calc_duct_full_path_loss
from .equipment import screen_equipment
from .esp_noise import calc_esp_check, calc_noise_check
from .h10_audit import audit_h10_boundaries
from .hydronics import calc_hydronic_flow_balance
from .loads import calc_hourly_cooling_load
from .psychro import calc_airflow_psychrometrics
from .valves import calc_valve_selection


def t30_design_capabilities() -> dict[str, Any]:
    """列出 G09 十二类可追溯暖通复算工具与示例项目 5F H10 专项复核入口。严格只读，缺项不补零。"""
    return {
        "categories": list(G09_CATEGORIES),
        "h10_audit_tool": "t30_design_h10_audit",
        "can_write": False,
        "engineering_clearance": False,
        "rules": [
            "缺厂家曲线、内径、局阻或建筑净空数据时标记待核，绝不填零或编造性能曲线。",
            "严禁用单层峰值乘楼层数估算整栋逐时冷负荷。",
            "严禁凭端点坐标顺序反改 H10 6段争议水管 FLOWDIR。",
        ],
    }


def t30_design_hourly_load(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 1: 逐时负荷复算（同室多风口不重复、FAU拆分、分体机剔除、冷机与冷却塔散热）。"""
    return calc_hourly_cooling_load(payload)


def t30_design_psychrometrics(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 2: 风量与热湿复算（python-hvac HumidAir + PsychroLib SI + CoolProp）。"""
    return calc_airflow_psychrometrics(payload)


def t30_design_duct_loss(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 3: 风管及管件全路径阻力复算（python-hvac Duct + 局部阻力系数，共用段不重算）。"""
    return calc_duct_full_path_loss(payload)


def t30_design_esp_check(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 4: 同工况同风量机外余压校核（缺项或异工况拒绝裕量）。"""
    return calc_esp_check(payload)


def t30_design_noise_check(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 5: 室内多声源对数叠加与噪声限值校核。"""
    return calc_noise_check(payload)


def t30_design_equipment_screen(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 6: 同工况设备候选筛选（缺厂家曲线时标 pending_manufacturer_curves）。"""
    return screen_equipment(payload)


def t30_design_hydronics(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 7: 冷冻水流量、实际内径 Darcy-Weisbach 阻力及水力平衡复算（冷热/冷源/冷却水严格分设）。"""
    return calc_hydronic_flow_balance(payload)


def t30_design_air_balance(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 8: 回流与排风守恒及显式开口面风速校核（禁止默认吊顶/门缝回风）。"""
    return calc_return_exhaust_path(payload)


def t30_design_condensate(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 9: 凝结水管径、坡度（>=1%）及水封高度校核。"""
    return calc_condensate_sizing(payload)


def t30_design_valves(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 10: 调节阀 Kv/阀权度、平衡/关断阀及 70°C/280°C 防火排烟阀核对。"""
    return calc_valve_selection(payload)


def t30_design_ceiling_clearance(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 11: 梁底至吊顶净空与管线保温/支吊架叠高核对。"""
    return calc_ceiling_clearance(payload)


def t30_design_maintenance_access(payload: dict[str, Any]) -> dict[str, Any]:
    """Category 12: 设备抽管/滤网检修包络、检修口、排水及隔声确认核对。"""
    return calc_maintenance_access(payload)


def t30_design_h10_audit(
    source: StrictStr,
    expected_sha256: StrictStr,
    proposed_flowdir_policy: StrictStr | None = None,
) -> dict[str, Any]:
    """示例项目 5F H10 专项只读核查：W1 共控、W1/W2/E1 短接风险、6段争议水管流向。"""
    payload: dict[str, Any] = {"source": source, "expected_sha256": expected_sha256}
    if proposed_flowdir_policy is not None:
        payload["proposed_flowdir_policy"] = proposed_flowdir_policy
    return audit_h10_boundaries(payload)


READ = (
    t30_design_capabilities,
    t30_design_hourly_load,
    t30_design_psychrometrics,
    t30_design_duct_loss,
    t30_design_esp_check,
    t30_design_noise_check,
    t30_design_equipment_screen,
    t30_design_hydronics,
    t30_design_air_balance,
    t30_design_condensate,
    t30_design_valves,
    t30_design_ceiling_clearance,
    t30_design_maintenance_access,
    t30_design_h10_audit,
)


def install(app, ro) -> None:
    """Install all read-only G09 tools on FastMCP app with strict extra-field rejection."""
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
