"""G07-ref regression verifier for SampleProject Complex Office Building 3 same-lineage copies."""

from collections import Counter
from copy import deepcopy
from eng import require
from t30_local.model import fingerprint as fp
from t30_hydronet import views as hydro_views, pair as hydro_pair
from . import VERSION, guard

DEFAULT_COPIES = (
    dict(
        label="Original",
        source="CAD_WORKFLOW_ROOT/runs/verify-gz-8105529f4ed6/Full.dwg",
        expected_sha256="8105529f4ed678af55f391da816cca5adddaabaf76c27ec5b9208c5bab1080a6",
    ),
    dict(
        label="Recovered",
        source="CAD_WORKFLOW_ROOT/runs/verify-recovered-3a2d6077cb54/Recovered.dwg",
        expected_sha256="3a2d6077cb54593ddcb65ad19374acce6aeaa0f4203e2a8549dcee9f27a73654",
    ),
    dict(
        label="Resaved",
        source="CAD_WORKFLOW_ROOT/runs/GZ-Recovered/示例项目综合办公楼-恢复版.dwg",
        expected_sha256="cb0168dfcb024701209a89540a6731c3c04961f4ad860a322fd4d2a9e3444f24",
    ),
)

SHEETS = (
    ("一层", "5918B", "5D11C", 5, 3),
    ("负一层", "59C30", "5D124", 6, 6),
    ("二、三层", "59E58", "5D135", 18, 18),
    ("四层", "59E20", "5D12C", 18, 16),
    ("五～九层", "59E50", "5D136", 6, 6),
    ("十层", "59E3E", "5D134", 13, 13),
)


def _sheet_args(level, h, j):
    def region(title_handle, suffix):
        return dict(title_handle=title_handle, title=level + suffix, relative_box=[-40000, 5000, 40000, 40000])

    return dict(
        air_area=region(h, ("通风及" if level == "负一层" else "") + "空调风系统平面图"),
        water_area=region(j, "空调水系统平面图"),
        reference_layer="底图",
    )


def verify_copy(source, expected_sha256, *, label="copy"):
    """Verify one SampleProject Complex Office Building copy across all 6 sheet windows."""
    guard.guard(source, expected_sha256)
    idx = hydro_views.read(source, expected_sha256)
    require(idx.s.w.units == "Unitless", "参考图单位应为 Unitless，禁止改写或强转毫米")

    air_handles = set()
    water_handles = set()
    matched_xy = 0
    same_interface_geometry = 0
    unpaired_air = []
    unpaired_water = []
    z_conflicts = []
    air_flow_diffs = []
    air_states = Counter()
    numeric_diffs = Counter()
    unassigned_all = []
    normalized_sheets = {}

    for level, air_th, water_th, expected_n, expected_matched in SHEETS:
        res = hydro_pair.pair(idx, **_sheet_args(level, air_th, water_th))
        s = res["summary"]
        e = s["evidence"]
        require(not e["block"], f"{level} 配准阻塞：{e['block']}")
        require(s["air_records"] == s["water_records"] == expected_n, f"{level} 盘管记录数不符")
        require(s["matched_xy"] == expected_matched, f"{level} XY 候选配对数不符")

        matched_xy += s["matched_xy"]
        same_interface_geometry += s["same_interface_geometry"]
        unpaired_air.extend(s["unpaired_air"])
        unpaired_water.extend(s["unpaired_water"])
        numeric_diffs.update(s["field_numeric_differences"])

        for cand in res["unassigned_candidates"]:
            require(cand["assigned"] is False, "未配对候选不得按最近点强配")
            unassigned_all.append(cand)

        for item in res["pairs"]:
            a_h = item["air_handle"]
            b_h = item["water_handle"]
            require(a_h not in air_handles and b_h not in water_handles, "盘管重复配对")
            air_handles.add(a_h)
            water_handles.add(b_h)
            air_states[item["air"]["state"]] += 1
            if item["air"]["differences"]:
                air_flow_diffs.append([a_h, b_h, item["air"]["differences"]])
            if not item["hint_alignment"]:
                z_conflicts.append([a_h, b_h, item["base_delta"][2], item["review"]])

        air_handles.update(s["unpaired_air"])
        water_handles.update(s["unpaired_water"])

        norm = deepcopy(res)
        norm.pop("pair_sha256", None)
        for p in norm["pairs"]:
            p["air"].pop("circuit_sha256", None)
            p["water"].pop("states", None)
        normalized_sheets[level] = norm

    require(len(air_handles) == 66 and len(water_handles) == 66, "每侧图窗应覆盖 66 条盘管记录")
    require(not (air_handles & water_handles), "风侧与水侧句柄不应重叠")
    require(matched_xy == 62, f"XY 候选应为 62 对，实测 {matched_xy}")
    require(same_interface_geometry == 61, f"端口几何与标高一致应为 61 对，实测 {same_interface_geometry}")

    edges = sorted(
        (r["handle"], r["slot"], r["peer"], r["back_slot"]) for r in idx.g.links
    )

    return dict(
        label=label,
        source=source,
        source_sha256=expected_sha256,
        profile=idx.s.profile,
        source_version="AC1032",
        unit=idx.s.w.units,
        coerced_to_mm=False,
        air_records_per_window=len(air_handles),
        water_records_per_window=len(water_handles),
        matched_xy_candidates=matched_xy,
        port_geometry_and_z_consistent=same_interface_geometry,
        unpaired_air=sorted(unpaired_air),
        unpaired_water=sorted(unpaired_water),
        unassigned_candidates_preserved=len(unassigned_all),
        nearest_point_forced=False,
        z_conflicts=z_conflicts,
        air_flow_differences=air_flow_diffs,
        air_states=dict(sorted(air_states.items())),
        numeric_differences=dict(sorted(numeric_diffs.items())),
        edges_sha256=fp(edges),
        projection_sha256=fp(normalized_sheets),
        overview=idx.overview,
        _idx=idx,
    )


def verify_three_copies(copies=None):
    """Run G07-ref cross-copy regression across Original, Recovered, and Resaved copies."""
    targets = list(copies) if copies is not None else list(DEFAULT_COPIES)
    require(len(targets) == 3, "G07-ref 需传入原版、恢复版、再保存版 3 份同源副本")

    results = []
    for entry in targets:
        res = verify_copy(entry["source"], entry["expected_sha256"], label=entry.get("label", "copy"))
        results.append(res)

    # Lineage comparisons across the 3 copies
    comparisons = {}
    prev = None
    for res in results:
        if prev is not None:
            diff = hydro_views.compare(prev["_idx"], res["_idx"], "changed", None, 0, 32)
            key = f"{prev['label']}->{res['label']}"
            comparisons[key] = dict(
                summary=diff["summary"],
                native_overlap=diff["native_overlap"],
                verified_equivalence=diff["verified_equivalence"],
            )
            require(
                diff["summary"]["fields"].get("rigid_neighbors", 0) == 0
                and diff["summary"]["fields"].get("ports", 0) == 0
                and not diff["verified_equivalence"],
                f"{key} 不应出现拓扑/端口变更",
            )
            if res["label"] == "Recovered":
                require(diff["summary"]["auxiliary_removed"] == 143, f"{key} 辅助引用移除数应为 143")
            elif res["label"] == "Resaved":
                require(diff["summary"]["changed"] == 0, f"{key} 公开语义字段不应变化")
        prev = res

    proj_hashes = {r["projection_sha256"] for r in results}
    edge_hashes = {r["edges_sha256"] for r in results}
    require(len(proj_hashes) == 1 and len(edge_hashes) == 1, "三份同源副本投影或拓扑不一致")

    for r in results:
        r.pop("_idx", None)

    return dict(
        version=VERSION,
        regression="G07-ref",
        copies_checked=len(results),
        same_lineage_copies=len(results),
        distinct_projects=1,
        three_copies_not_three_projects=True,
        unit="Unitless",
        coerced_to_mm=False,
        coil_records_per_window=66,
        xy_pair_candidates=62,
        port_geometry_and_z_consistent=61,
        unpaired_preserved=True,
        conflicts_preserved=True,
        nearest_point_forced=False,
        common_projection_sha256=next(iter(proj_hashes)),
        common_edges_sha256=next(iter(edge_hashes)),
        comparisons=comparisons,
        copies=results,
        can_write=False,
        executed=False,
        disk_only=True,
    )
