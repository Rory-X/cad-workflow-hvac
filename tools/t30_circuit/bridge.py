"""Five read-only tools. Established DWG integrity, registration and pair guards stay in t30_resave."""

from typing import Literal, Annotated
from threading import RLock
from pydantic import StrictBool, StrictInt, StrictFloat, StrictStr, Field
from eng import require
from t30_local.bridge import Digest
from t30_placements.bridge import Handle
from t30_recovery.store import focus_key
from t30_metric.survey import window
from t30_resave import store, compare
from t30_local.model import fingerprint
from .views import Analysis, handoff, INDEX, VIEWS
from . import VERSION

SCOPE = "本版模型顶层已解码风路；互指、风口附加引用、XY 投影和接口提示不是实测连接。引用组可含差异或未定位的来源，不代表独立系统。无单位只比图内数值。所有输出均非实写或现场票据。"
_CACHE = []
_LOCK = RLock()
Policy = Literal["retain_outlets", "retain_ducts", "change_outlets"]
Value = StrictFloat | StrictInt
Changes = Annotated[dict[Handle, Value], Field(min_length=1, max_length=32)]
Trace = Literal[
    "summary",
    "members",
    "links",
    "boundary",
    "outlets",
    "associations",
    "ducts",
    "tees",
    "orientation",
    "discrepancies",
    "blocking",
    "warnings",
]
View = Literal[
    "fcus",
    "components",
    "unresolved",
    "r27_difference",
    "boundary",
    "rigid_gap",
    "section_difference",
    "outlet_conflict",
    "service_conflict",
    "outlets",
]


def analyze(s):
    with _LOCK:
        for old, a in _CACHE:
            if old is s:
                return a
        obj = Analysis(s.top, s.meta())
        _CACHE.append((s, obj))
        if len(_CACHE) > 2:
            _CACHE.pop(0)
        return obj


def reply(data, *pairs):
    out = store.finish(
        dict(
            **data,
            circuit_version=VERSION,
            can_stage=False,
            host_verified=False,
            engineering_clearance=False,
            connection_proved=False,
            scope_circuit=SCOPE,
            coverage=[
                dict(
                    sha256=state.key,
                    unit=state.w.units,
                    decoded_top=len(state.top),
                    native_top=state.summary["model_tch"],
                    rejected_all=len(state.rejected),
                    layer_issues=state.summary["layer_issues"],
                )
                for source, state in pairs
            ],
        ),
        *pairs,
    )
    out["page_sha256"] = fingerprint(out)
    return out


def t30_circuit_inventory(
    source: StrictStr,
    expected_sha256: Digest,
    view: View = "fcus",
    area: dict | None = None,
    tag: StrictStr | None = None,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """离线按盘管、支路风量差异、单向引用、三维错位、截面或服务差异筛查。可传精确盘管代号及图名相对窗或图内 bounds；图窗仅筛盘管，关联不裁切。"""
    store.page(offset, limit)
    require(view in INDEX, "未知盘点范围")
    s = store.load(source, expected_sha256)
    area_info = window(s.w, area)
    return reply(analyze(s).index(view, offset, limit, tag, area_info), (source, s))


def t30_circuit_trace(
    source: StrictStr,
    expected_sha256: Digest,
    handle: Handle,
    view: Trace = "summary",
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """从模型顶层盘管、风口、直管或管件反查相互引用组、端面、候选末端、分风、单向边及阻塞。只有通过局部证据核对才给 R27 方向假设；不推定真实连接。"""
    store.page(offset, limit)
    require(view in VIEWS and focus_key(handle), "未知视图或句柄")
    s = store.load(source, expected_sha256)
    return reply(analyze(s).trace(handle, view, offset, limit), (source, s))


def t30_circuit_path(
    source: StrictStr,
    expected_sha256: Digest,
    from_handle: Handle,
    to_handle: Handle,
    circuit_sha256: Digest,
    offset: StrictInt = 0,
    limit: StrictInt = 12,
) -> dict:
    """沿唯一互指树按请求顺序列两点间构件和端口槽；不跨单向缺口，不定风向。风口仅作候选。先 trace 取得同版 circuit_sha256。"""
    store.page(offset, limit)
    require(focus_key(from_handle) and focus_key(to_handle), "两端必填")
    s = store.load(source, expected_sha256)
    return reply(analyze(s).route(from_handle, to_handle, circuit_sha256, offset, limit), (source, s))


def t30_circuit_forecast(
    source: StrictStr,
    expected_sha256: Digest,
    fcu: Handle,
    circuit_sha256: Digest,
    policy: Policy,
    changes: Changes | None = None,
    include_xy_only: StrictBool = False,
) -> dict:
    """按同版盘管及引用组指纹试算 R27。change_outlets 指定风口新值；已有差异用 retain_outlets 或 retain_ducts 二选一，不同时调量。无写入口或设备选型。"""
    require(
        focus_key(fcu) and policy in ("retain_outlets", "retain_ducts", "change_outlets"),
        "策略或盘管无效",
    )
    s = store.load(source, expected_sha256)
    return reply(analyze(s).impact(fcu, circuit_sha256, policy, changes, include_xy_only), (source, s))


def t30_circuit_transfer(
    source: StrictStr,
    source_sha256: Digest,
    candidate: StrictStr,
    candidate_sha256: Digest,
    handle: Handle,
    circuit_sha256: Digest,
    same_lineage: StrictBool,
) -> dict:
    """仅确认同源的标记32与另存后两版本。分别从各自磁盘重建局部风路，比较组员、差异和路径。绝不自动把旧提案或写入许可带到另一版。"""
    require(
        same_lineage is True and source_sha256 != candidate_sha256 and focus_key(handle),
        "必须先核实同源与两个版本",
    )
    p = store.stamp(source, source_sha256)
    q = store.stamp(candidate, candidate_sha256)
    require(not p.samefile(q), "文件相同")
    a = store.load(source, source_sha256)
    b = store.load(candidate, candidate_sha256)
    proof = compare.compare(a, b, "summary", None, 0, 1)
    data = handoff(analyze(a), analyze(b), handle, circuit_sha256)
    return reply(
        data | dict(lineage_review=proof["review_sha256"], prior_plan_usable=False),
        (source, a),
        (candidate, b),
    )


READ = (
    t30_circuit_inventory,
    t30_circuit_trace,
    t30_circuit_path,
    t30_circuit_forecast,
    t30_circuit_transfer,
)


def install(app, ro):
    for f in READ:
        app.add_tool(f, annotations=ro)
        spec = app._tool_manager.get_tool(f.__name__)
        params = spec.fn_metadata.arg_model
        params.model_config["extra"] = "forbid"
        params.model_rebuild(force=True)
        spec.parameters = params.model_json_schema(by_alias=True)
