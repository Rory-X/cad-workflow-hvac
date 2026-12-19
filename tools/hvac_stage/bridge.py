"""Bind only explicit, typed operations, preserving legacy MCP names."""

from . import READ_TOOLS, VERSION, WRITE_TOOLS
from .audit import native_audit, verify_release
from .drawing import compare, prepare
from .floor import diff, plan, review
from .pins import PINNED
from .resident import call_live
from .store import BASE, index, regular, sha, stage_index


def health():
    findings = []
    for name, expected in PINNED.items():
        try:
            if sha(regular(BASE / "tools" / name)) != expected:
                findings.append(name)
        except (OSError, ValueError):
            findings.append(name)
    try:
        files = len(index()["files"])
    except (OSError, ValueError, KeyError):
        files = None
        findings.append("stage-v1/index.json")
    return dict(
        version=VERSION,
        registered_assets=files,
        manifest_or_dependency_errors=findings,
        additional_tools=list(READ_TOOLS + WRITE_TOOLS),
        live_checked=False,
        intent_replay=dict(version="1.16.1", identity_is_permission=False, first="t30_intent_resolve"),
        host_identity=dict(
            version="1.16.0",
            snapshots=2,
            cache=False,
            desktop_checked=False,
            retired_h14=True,
            additional_file_actions=0,
        ),
        flow={
            "version": "1.18.0",
            "first": "t30_flow_review",
            "compare": "t30_flow_compare",
            "read_only": 11,
            "registered_write_actions_added": 0,
            "multizone": "multizone-0.2.0",
            "dimchain": "dimchain-0.1.0",
            "can_write": False,
            "live_checked": False,
        },
        notes=dict(
            version="1.17.0",
            reader="notes-0.1.0",
            first="t30_notes_inventory",
            read_only=6,
            can_write=False,
            live_checked=False,
        ),
        circuit=dict(version="0.1.0", first="t30_circuit_inventory", read_only=5, can_write=False),
        h14_checkpoint=dict(
            version="1.15.0",
            steps=34,
            required_for="t30_apply_branch",
            desktop_verified=False,
            additional_file_actions=0,
        ),
        resave=dict(version="1.14.0", first="t30_resave_inventory", read_only=5, can_write=False),
        spot=dict(version="1.13.0", first="t30_spot_plan", read_only=3, live_verified=False),
        recovery=dict(version="1.12.0", first="t30_layer_refs", read_only=2, can_repair=False),
        shift_trial=dict(
            version="1.11.0",
            first="t30_trial_review",
            read_only=4,
            isolated_actions=2,
            live_verified=False,
        ),
        metric=dict(version="1.10.0", first="t30_metric_audit", read_only=3, live_verified=False),
        placements=dict(version="1.9.0", first="t30_block_scope", read_only=7, live_verified=False),
        label_review=dict(version="1.8.0", first="t30_label_links", read_only=7, live_verified=False),
        project_copy=dict(
            version="1.7.0",
            first="t30_project_review",
            read_only=4,
            isolated_actions=2,
            live_verified=False,
        ),
        intent=dict(version="1.6.0", first="t30_intent_resolve", read_only=5),
        routing=dict(version="1.5.0", first="t30_route_anchors", read_only=4),
        system_review=dict(version="1.4.0", first="t30_system_bind", read_only=10),
        disk_evidence=dict(version="1.3.0", first="t30_disk_inventory", read_only=8),
        assembly=dict(version="1.2.0", catalog="t30_engine_catalog", read_only=12, isolated_copy=2),
    )


def hvac_stage_index(stage: str = "") -> dict:
    """查 H01–H10 本地实测记录、阶段边界。留空看总览，指定 H01 至 H10 的一个编号才会复核该组文件摘要并返回路径。"""
    return stage_index(stage)


def review_hvac_floor(master: dict) -> dict:
    """楼层台账试算。master 为 {case:'gz-5f-h10'}、{case:'gz-5f-legacy'} 或 schema=1 的楼层对象（见 cases/stage/floor-demo.json）。汇总缺项、短接、逐时与静压。"""
    return review(master)


def diff_hvac_floors(before: dict, after: dict) -> dict:
    """按同项目同层稳定房号对照两份 review_hvac_floor 输入，区分分组拆并、顺序、风量、水径和资料补齐；不回写。"""
    return diff(before, after)


def plan_t30_zone(master: dict, zone: str) -> dict:
    """将楼层对象某分区（如 W2）的局部点位平移至 WCS，给出顺序风管试算和缺项。不是端口寻路，不接触 CAD。"""
    return plan(master, zone)


def audit_t30_network(snapshot: dict, limit_ms: float = 5.0) -> dict:
    """离线复核双向风路、分风点、供回及设备选集。snapshot={case:'gz-5f-h10'} 或 {air:风系统端口映射,readback:天正重开回读}；阈值为试算比较值。"""
    return native_audit(snapshot, limit_ms)


def verify_hvac_release(case: str) -> dict:
    """仅 gz-5f-h10：重新校验登记清单、PDF 标记、明细和原生回读；不是内存、实时天正选集或工程签审。"""
    return verify_release(case)


def compare_dwg_base(source: str, candidate: str) -> dict:
    """本地只读比较两个 DWG 的模型顶层句柄、类、图层、布局名及抽样字段。例：SampleProject 对 gz-5f-h10，或授权 inbox 副本绝对路径。"""
    return compare(source, candidate)


def t30_session_status() -> dict:
    """只读查询已运行的本机桌面 CAD/天正、模块及唯一登记副本状态；不启动、不发命令、不保存或关闭。readable=false 时停止内存检查。"""
    return call_live()


def t30_compare_live(expected_pid: int) -> dict:
    """使用刚查询的 PID，只读比对唯一 runs 中 H10 磁盘同版副本的内存对象与盘管接口。未保存时不准写入；未返回 sample_matches 即未核成。"""
    return call_live(expected_pid)


def install(app, ro, new, exclusive):
    # Register the separate 1.2 assembly API without changing the frozen 1.1 single-object contract.
    from t30_engine.bridge import install as install_assembly

    install_assembly(app, ro, new, exclusive)
    from t30_disk.bridge import install as install_disk

    install_disk(app, ro)
    from t30_systems.bridge import install as install_systems

    install_systems(app, ro)
    from t30_routing.bridge import install as install_routing

    install_routing(app, ro)
    from t30_intent.bridge import install as install_intent

    install_intent(app, ro)
    from t30_project.bridge import install as install_project

    install_project(app, ro, new, exclusive)
    from t30_labels.bridge import install as install_labels

    install_labels(app, ro)
    from t30_placements.bridge import install as install_placements

    install_placements(app, ro)
    from t30_metric.bridge import install as install_metric

    install_metric(app, ro)
    from t30_stretch.bridge import install as install_stretch

    install_stretch(app, ro, new, exclusive)
    from t30_recovery.bridge import install as install_recovery

    install_recovery(app, ro)
    from t30_spot.bridge import install as install_spot

    install_spot(app, ro)
    from t30_resave.bridge import install as install_resave

    install_resave(app, ro)
    from t30_circuit.bridge import install as install_circuit

    install_circuit(app, ro)
    from t30_notes.bridge import install as install_notes

    install_notes(app, ro)
    from t30_dimchain.bridge import install as install_dims
    from t30_multizone.bridge import install as install_multizone

    install_dims(app, ro)
    install_multizone(app, ro)
    for action in READ_ACTIONS.values():
        app.tool(annotations=ro)(action)

    @app.tool(annotations=new)
    def prepare_t30_overlay(source: str, expected_sha256: str, master: dict, zone: str) -> dict:
        """仅明确要求准备套绘副本或验证时调用。核对底图、明确给定的小写 SHA256 与楼层输入，另建 runs 目录放底图副本、JSON 计划和清单。不会打开 CAD 或生成原生构件。"""
        with exclusive():
            return prepare(source, expected_sha256, master, zone)


READ_ACTIONS = {
    fn.__name__: fn
    for fn in (
        hvac_stage_index,
        review_hvac_floor,
        diff_hvac_floors,
        plan_t30_zone,
        audit_t30_network,
        verify_hvac_release,
        compare_dwg_base,
        t30_session_status,
        t30_compare_live,
    )
}
if tuple(READ_ACTIONS) != READ_TOOLS:
    raise RuntimeError("只读工具清单与接口不一致")
