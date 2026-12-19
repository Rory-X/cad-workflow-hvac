from pydantic import StrictStr, StrictFloat
from t30_local.bridge import Digest
from . import geometry, solver, directions


def t30_route_anchors(
    source: StrictStr, expected_sha256: Digest, zone: StrictStr, master: dict | None = None
) -> dict:
    """同版楼层先查盘管、风路共段、两条设备支路及固定水节点。H10 可省 master；其他按 t30_system_bind 给台账。"""
    return geometry.anchors(geometry.route_model(source, expected_sha256, zone, master))


def t30_route_plan(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    dx_mm: StrictFloat,
    dy_mm: StrictFloat,
    master: dict | None = None,
    limits: dict | None = None,
) -> dict:
    """三端重布投影。刚体平移、越首锚伸缩、同截面双弯、水支绕移。limits 见 routing.md；@ 只是虚拟角色，不生成或写入构件。"""
    return solver.solve(
        geometry.route_model(source, expected_sha256, zone, master), dx_mm, dy_mm, limits
    )[0]


def t30_route_compare(
    source: StrictStr,
    expected_sha256: Digest,
    zone: StrictStr,
    dx_mm: StrictFloat,
    dy_mm: StrictFloat,
    plan_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    master: dict | None = None,
    limits: dict | None = None,
    created: dict | None = None,
) -> dict:
    """按完全相同输入重算预案，对照同源候选 DWG 可读专业字段及保护集。created={@角色:候选句柄}。不代表天正重开或图纸其余内容相同。"""
    return solver.compare(
        geometry.route_model(source, expected_sha256, zone, master),
        dx_mm,
        dy_mm,
        limits,
        plan_sha256,
        candidate,
        candidate_sha256,
        created,
    )


def t30_route_direction(expected_sha256: Digest, observations: dict | None = None) -> dict:
    """仅 H10。比对保存前后、重开 FLOWDIR、磁盘口序与拓扑。可按句柄传实核端点及箭头所指整段起止，另报冲突；不改图。"""
    return directions.trace(expected_sha256, observations)


READ = (t30_route_anchors, t30_route_plan, t30_route_compare, t30_route_direction)


def install(app, ro):
    for fn in READ:
        app.add_tool(fn, annotations=ro)
        tool = app._tool_manager.get_tool(fn.__name__)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
