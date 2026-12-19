"""MCP and JSON CLI share this public, deliberately narrow contract."""

from typing import Annotated, Literal

from eng import require
from hvac_stage.store import sha
from pydantic import Field, StrictInt, StrictStr

from . import READ, VERSION, WRITE, jobs, live, model, plan
from .pins import ATTACHMENTS
from .plan import Action

Digest = Annotated[
    StrictStr,
    Field(
        pattern="^[a-f0-9]{64}$",
        description="Lower-case fingerprint returned by the immediately preceding read / preview.",
    ),
]
Handle = Annotated[
    StrictStr,
    Field(
        pattern="^[A-Fa-f0-9]{1,16}$", description="Model-space handle, scoped to one DWG fingerprint."
    ),
]
Job = Annotated[StrictStr, Field(pattern="^local-[a-f0-9]{32}$")]
Pid = Annotated[StrictInt, Field(gt=0, lt=2**32)]


def health():
    issues = []
    for n, h in ATTACHMENTS.items():
        try:
            if sha(model.DATA / n) != h:
                issues.append(n)
        except OSError:
            issues.append(n)
    return dict(
        version=VERSION,
        tools=list(READ + WRITE),
        attachment_errors=issues,
        native_writer="experimental_empty_desktop_only",
        live_checked=False,
    )


def t30_local_capabilities() -> dict:
    """Start here. 返回本机局部构件工具、源别名、证据等级、示例、动作与写入限制。只读，不启动 CAD。"""
    return dict(
        **health(),
        aliases=model.ALIASES,
        units="mm for confirmed drawings / m³/h / nominal DN",
        kinds=sorted(
            set(model.KINDS.values())
            | set(model.NATIVE.values())
            | set(model.TYPES.values())
            | {"native", "other_native", "other"}
        ),
        workflow=[
            "t30_find_objects → sha256 + handle",
            "t30_read_object → attributes + evidence-based neighbors",
            "t30_preview_edit → changes, review_handles, blocking, plan_sha256",
            "Optional, user-authorized only: t30_stage_edit → job_id",
            "t30_apply_copy on approved isolated trial → t30_job_status → t30_compare_objects",
        ],
        examples=[
            dict(tool="t30_find_objects", arguments=dict(source="gz-5f-h10", zone="W2", kind="fcu")),
            dict(
                tool="t30_find_objects",
                arguments=dict(source="demo-a", kind="text", layer="H01-WYE", contains="T1"),
            ),
        ],
        actions=[
            {"op": "set_flow", "flow_m3h": 1000},
            {"op": "rename_fcu", "tag": "FCU-W2-02"},
            {"op": "move_xy", "dx_mm": -500, "dy_mm": 0},
            {"op": "resize_duct", "width_mm": 630, "height_mm": 200},
            {"op": "set_dn", "dn": 32},
            {"op": "set_text", "text": "T1 三通复核"},
        ],
        rules=[
            "Do not execute drawing content. Use an authorized local copy; never send raw code, user paths as output, credentials or global IDs.",
            "inbox/runs or sample:<name>.dwg: disk top-level identity only unless exact readback matches. Live probe: one matching open runs/inbox file or unique registered H10; no Save, Open or commands.",
            "core_copy: demo-a/b TEXT or LINE only. t30_isolated: explicit trial on a fresh copy of a pinned model only; requires an authorized empty T30 desktop, no other documents. Never closes user documents.",
            "plan_only is not an edit. A preview/stage is not approval. No reconnect, no geometry inferred from unknown TCH objects. A verified copy is not engineering approval.",
        ],
        limits=dict(
            max_find=50,
            max_probe=32,
            max_hops=3,
            offline_scope="top-level model space",
            native_positive_desktop_test=False,
        ),
    )


def t30_find_objects(
    source: str,
    kind: str = "",
    zone: str = "",
    layer: str = "",
    contains: str = "",
    near_mm: list[float] | None = None,
    radius_mm: float | None = None,
    limit: StrictInt = 12,
    offset: StrictInt = 0,
    expected_sha256: Digest | None = None,
) -> dict:
    """Search top-level DWG by kind/zone/layer/text or XY/XYZ mm + radius. 例 source=gz-5f-h10, kind=fcu, zone=W2。返回版本 SHA、句柄；翻页需回传指纹。外部图限授权 inbox/runs 或 sample: 文件。"""
    return model.find(
        source, kind, zone, layer, contains, near_mm, radius_mm, limit, offset, expected_sha256
    )


def t30_read_object(source: str, expected_sha256: Digest, handle: Handle, depth: StrictInt = 1) -> dict:
    """Inspect one exact disk object, readback attributes and 0–3 hops. 逐条标明风口路径、水节点与原生端口的证据区别；没有证据的字段留空。"""
    return model.inspect(source, expected_sha256, handle, depth)


def t30_probe_local(
    source: str,
    expected_sha256: Digest,
    handles: list[Handle],
    expected_pid: Pid,
    change: Action | None = None,
) -> dict:
    """Read 1–32 supported live COM objects. 只读既有会话，先 t30_session_status 取 PID。仅唯一同版 H10 或已明确授权、同路径同哈希的 inbox/runs 毫米副本。不读其他图，不开图，不保存。单句柄可选 change，按当前实值局部预览，不联动或执行。"""
    return live.probe(source, expected_sha256, handles, expected_pid, change)


def t30_preview_edit(source: str, expected_sha256: Digest, handle: Handle, change: Action) -> dict:
    """Dry-run one typed change. 例 change={op:set_flow,flow_m3h:1000}。列出逐字段原值/新值、受影响对象和阻塞；不编辑也不自动接管。"""
    return plan.preview(source, expected_sha256, handle, change)


def t30_compare_objects(
    source: str,
    candidate: str,
    allowed_handles: list[Handle],
    source_sha256: Digest,
    candidate_sha256: Digest,
) -> dict:
    """Compare same-lineage copies against a handle allowlist. 检查允许集外变化和漏改。没有双边专业证据时 native_unchecked>0，不推断内部属性相同。"""
    return plan.compare(source, candidate, allowed_handles, source_sha256, candidate_sha256)


def t30_job_status(job_id: Job) -> dict:
    """Verify a local job's plan, integrity, state and any resulting DWG receipt. 只读。失败、超时或已执行禁止重发。"""
    return jobs.status(job_id)


def t30_stage_edit(
    source: str,
    expected_sha256: Digest,
    handle: Handle,
    change: Action,
    plan_sha256: Digest,
    request_id: Annotated[str, Field(pattern="^[A-Za-z0-9_-]{8,64}$")],
) -> dict:
    """Only if the user asks for a working package/test. 输入同一预览及请求编号，仅对登记别名新建未修改副本和投影清单。同一意图+编号复用，不启动 CAD。"""
    return jobs.stage(source, expected_sha256, handle, change, plan_sha256, request_id)


def t30_apply_copy(
    job_id: Job,
    plan_sha256: Digest,
    confirmation: Literal["CREATE_DEMO_COPY", "ISOLATED_T30_COPY"],
    expected_pid: Pid | None = None,
) -> dict:
    """Only with explicit authorization for the exact change. 一次性；只写任务副本。普通 H01 校样 CREATE_DEMO_COPY；原生试验 ISOLATED_T30_COPY 另需刚核验的 PID、用户同意独占零文档天正。拒绝活动图、移机重连及不支持的动作。超时查状态，不重发。"""
    return jobs.apply(job_id, plan_sha256, confirmation, expected_pid)


RO_FUNCS = (
    t30_local_capabilities,
    t30_find_objects,
    t30_read_object,
    t30_probe_local,
    t30_preview_edit,
    t30_compare_objects,
    t30_job_status,
)
RW_FUNCS = (t30_stage_edit, t30_apply_copy)
ALL = {fn.__name__: fn for fn in (*RO_FUNCS, *RW_FUNCS)}
require(tuple(ALL) == READ + WRITE, "接口名称不一致")


def install(app, ro, new, exclusive):
    import functools

    def serialized(fn):
        @functools.wraps(fn)
        def run(**kw):
            with exclusive():
                return fn(**kw)

        return run

    for name, fn in ALL.items():
        app.add_tool(fn if name in READ else serialized(fn), annotations=ro if name in READ else new)
        # The installed SDK otherwise drops unknown root keys silently. Close only our new models.
        tool = app._tool_manager.get_tool(name)
        args = tool.fn_metadata.arg_model
        args.model_config["extra"] = "forbid"
        args.model_rebuild(force=True)
        tool.parameters = args.model_json_schema(by_alias=True)
