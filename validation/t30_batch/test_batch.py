import os
# ruff: noqa: E402
"""Comprehensive G10 tests: heterogeneous floors, riser reconciliation, equipment deduplication,
smoke-control code gate, per-floor failure isolation, and SampleProject completeness separation.
"""

from copy import deepcopy
import json
import sys
from pathlib import Path

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))

from t30_batch.engine import run_batch_building
from t30_batch.floors import (
    process_b1_chiller_plant,
    process_b1_smoke_control,
    process_roof_cooling_tower,
    process_standard_office,
)


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _expect_reject(fn, payload, desc: str) -> None:
    try:
        fn(payload)
    except ValueError:
        return
    raise AssertionError(f"Expected ValueError rejection for: {desc}")


def _h24(peak_hr: int, peak_val: float, base: float = 0.4) -> list[float]:
    return [peak_val if i == peak_hr else (round(peak_val * base, 4) if 8 <= i <= 18 else 0.0) for i in range(24)]


def _valid_building_payload() -> dict:
    return {
        "project_id": "GZ-OFFICE-2026",
        "calc_book_version": "CB-2026-R01",
        "floors": [
            {
                "floor_id": "B1-PLANT",
                "kind": "b1_chiller_plant",
                "elevation_m": -4.8,
                "chw_loop": {"loop_id": "CHW-7-12", "supply_c": 7.0, "return_c": 12.0, "design_flow_m3h": 20.0},
                "cw_loop": {"loop_id": "CW-32-37", "supply_c": 32.0, "return_c": 37.0, "design_flow_m3h": 24.0},
                "additional_cooling_kw": [2.0] * 24,
                "rejection_add_kw": [12.0] * 24,
                "equipment": [
                    {"tag": "CH-1", "kind": "chiller", "sheet_ref": "HV-B1-M", "model": "SC-600", "cooling_kw": 120.0, "curve_verified": False},
                    {"tag": "CHWP-1", "kind": "pump", "sheet_ref": "HV-B1-M", "water_m3h": 20.0, "curve_verified": False},
                ],
                "riser_ports": [
                    {"riser_id": "R-CHW-1", "service": "CHW", "direction": "main_source", "flow_m3h": 15.0, "dn_label": "DN65"},
                    {"riser_id": "R-CW-1", "service": "CW", "direction": "main_source", "flow_m3h": 24.0, "dn_label": "DN80"},
                ],
                "sheets": [
                    {"sheet_no": "N-B1-M-01", "title": "地下一层制冷机房平面图", "discipline": "plant_smoke"},
                ],
            },
            {
                "floor_id": "B1-SMOKE",
                "kind": "b1_smoke_control",
                "elevation_m": -4.8,
                "zones": [
                    {
                        "zone_id": "BF-1",
                        "space_use": "地下车库(40车位)",
                        "area_m2": 1663.6,
                        "clear_height_m": 3.8,
                        "code_basis": "GB 55037-2022 §8.2.4 / GB 51251-2017 §4.2.4",
                        "source_type": "explicit_code_calculation",
                        "smoke_exhaust_m3h": 40000.0,
                        "makeup_air_m3h": 24000.0,
                        "damper_linkage": "280°C常闭排烟防火阀连锁启停",
                    }
                ],
                "equipment": [
                    {"tag": "PYF-B1-01", "kind": "smoke_fan", "sheet_ref": "HV-B1-S", "airflow_m3h": 40000.0, "curve_verified": False},
                ],
                "sheets": [
                    {"sheet_no": "N-B1-S-01", "title": "地下一层防排烟平面图", "discipline": "plant_smoke"},
                ],
            },
            {
                "floor_id": "1F",
                "kind": "dining_split_1f",
                "elevation_m": 0.0,
                "rooms": [
                    {
                        "room_id": "1F-OFFICE",
                        "system_type": "central",
                        "fresh_mode": "central_net",
                        "hourly_kw": _h24(14, 25.0),
                        "net_oa_kw": _h24(14, 5.0),
                    },
                    {
                        "room_id": "1F-DINING",
                        "system_type": "split_ac",
                        "fresh_mode": "central_net",
                        "hourly_kw": _h24(12, 30.0),
                        "net_oa_kw": _h24(12, 10.0),
                    },
                ],
                "equipment": [
                    {"tag": "FCU-1F-01", "kind": "fcu", "sheet_ref": "N-1F-A-01", "airflow_m3h": 3050.0, "curve_verified": False},
                    {"tag": "SAC-1F-01", "kind": "split_ac", "sheet_ref": "N-1F-A-01", "cooling_kw": 30.0, "curve_verified": False},
                ],
                "riser_ports": [
                    {"riser_id": "R-CHW-1", "service": "CHW", "direction": "tap_off", "flow_m3h": 5.0, "dn_label": "DN32"},
                ],
                "sheets": [
                    {"sheet_no": "N-1F-A-01", "title": "首层空调风管平面图", "discipline": "supply_air"},
                    {"sheet_no": "N-1F-W-01", "title": "首层冷冻水管平面图", "discipline": "chilled_water"},
                ],
            },
            {
                "floor_id": "5F",
                "kind": "standard_office",
                "elevation_m": 17.1,
                "rooms": [
                    {
                        "room_id": "5F-10",
                        "system_type": "central",
                        "fresh_mode": "central_net",
                        "terminals": [{"flow_m3h": 675.0}, {"flow_m3h": 675.0}],
                        "room_flow_m3h": 1350.0,
                        "hourly_kw": _h24(14, 40.0),
                        "net_oa_kw": _h24(14, 15.0),
                    }
                ],
                "equipment": [
                    # Intentionally listed on BOTH N-5F-A-01 and N-5F-W-01 -> must deduplicate to quantity=1
                    {"tag": "FCU-5F-C2", "kind": "fcu", "sheet_ref": "N-5F-A-01", "airflow_m3h": 1350.0, "cooling_kw": 10.0, "curve_verified": False},
                    {"tag": "FCU-5F-C2", "kind": "fcu", "sheet_ref": "N-5F-W-01", "airflow_m3h": 1350.0, "cooling_kw": 10.0, "curve_verified": False},
                ],
                "riser_ports": [
                    {"riser_id": "R-CHW-1", "service": "CHW", "direction": "tap_off", "flow_m3h": 10.0, "dn_label": "DN40"},
                ],
                "sheets": [
                    {"sheet_no": "N-5F-A-01", "title": "五层风管平面图", "discipline": "supply_air"},
                    {"sheet_no": "N-5F-W-01", "title": "五层冷冻水管平面图", "discipline": "chilled_water"},
                ],
            },
            {
                "floor_id": "RF",
                "kind": "roof_cooling_tower",
                "elevation_m": 37.5,
                "cw_supply_c": 32.0,
                "cw_return_c": 37.0,
                "design_cw_flow_m3h": 24.0,
                "structural_load_checked": True,
                "drift_intake_distance_m": 16.0,
                "equipment": [
                    {"tag": "CT-1", "kind": "cooling_tower", "sheet_ref": "N-RF-W-01", "water_m3h": 24.0, "curve_verified": False},
                ],
                "riser_ports": [
                    {"riser_id": "R-CW-1", "service": "CW", "direction": "main_sink", "flow_m3h": 24.0, "dn_label": "DN80"},
                ],
                "sheets": [
                    {"sheet_no": "N-RF-W-01", "title": "屋顶层冷却塔及冷却水管道平面图", "discipline": "condenser_water"},
                ],
            },
        ],
    }


def test_positive_heterogeneous_batch() -> dict:
    payload = _valid_building_payload()
    res = run_batch_building(payload)
    require(res["can_write"] is False and res["engineering_clearance"] is False, "read-only flags")
    require(len(res["floor_results"]) == 5 and len(res["isolated_failures"]) == 0, "all 5 floors must succeed")

    # Riser reconciliation: R-CHW-1 (15 = 5 + 10) and R-CW-1 (24 = 24)
    rr = res["riser_reconciliation"]
    require(rr["all_reconciled"] is True and rr["riser_count"] == 2, f"riser reconcile failed: {rr}")
    require(rr["risers"]["R-CHW-1"]["service"] == "CHW" and rr["risers"]["R-CW-1"]["service"] == "CW", "CHW vs CW")

    # Deduplicated equipment schedule: FCU-5F-C2 counted once with 2 sheet_refs
    eq = res["equipment_schedule"]
    require(eq["deduplicated_cross_sheet_refs"] == 1, "FCU-5F-C2 must be deduplicated once")
    c2 = next(x for x in eq["items"] if x["tag"] == "FCU-5F-C2")
    require(c2["quantity"] == 1 and sorted(c2["sheet_refs"]) == ["N-5F-A-01", "N-5F-W-01"], "dedup refs mismatch")

    # Calc book coincident cooling: at h=14: 1F central(25+5+4=34) + 5F central(40+15=55) = 89 kW
    # Split AC peak at h=12 = 30 kW (excluded from central!)
    # Chiller = 89 + 2 = 91 kW; Cooling tower = 91 + 12 = 103 kW
    cb = res["calc_book_summary"]
    require(abs(cb["central_coincident_peak_kw"] - 89.0) <= 1e-4, f"central peak mismatch: {cb}")
    require(abs(cb["split_ac_peak_kw"] - 30.0) <= 1e-4, "split AC peak mismatch")
    require(abs(cb["chiller_peak_kw"] - 91.0) <= 1e-4, "chiller peak mismatch")
    require(abs(cb["cooling_tower_rejection_peak_kw"] - 103.0) <= 1e-4, "tower rejection mismatch")

    # Separation report: software PASS vs SampleProject real design INCOMPLETE
    sep = res["separation_report"]
    require(sep["software_batch_regression"]["status"] == "PASS", "software regression status")
    gz = sep["SampleProject_real_design_completeness"]
    require(
        gz["status"] == "INCOMPLETE_PENDING_INPUTS"
        and gz["graduation_design_complete"] is False
        and gz["fire_review_passed"] is False
        and gz["construction_ready"] is False
        and len(gz["unresolved_input_checklist"]) >= 5,
        "SampleProject completeness separation failed",
    )
    return {
        "floors_succeeded": len(res["floor_results"]),
        "unique_equipment": eq["unique_equipment_count"],
        "central_peak_kw": cb["central_coincident_peak_kw"],
        "software_status": sep["software_batch_regression"]["status"],
        "SampleProject_status": gz["status"],
    }


def test_negative_domain_guards() -> dict:
    # 1. Forbid inferring smoke zones from architectural fire-alarm schematic
    _expect_reject(
        process_b1_smoke_control,
        {
            "floor_id": "B1-SMOKE",
            "kind": "b1_smoke_control",
            "elevation_m": -4.8,
            "inferred_from_fire_alarm_schematic": True,
            "zones": [
                {
                    "zone_id": "BF-1",
                    "space_use": "车库",
                    "area_m2": 1600,
                    "clear_height_m": 3.8,
                    "code_basis": "GB 51251",
                    "source_type": "architectural_fire_alarm_schematic",
                    "smoke_exhaust_m3h": 40000,
                    "makeup_air_m3h": 24000,
                    "damper_linkage": "280°C",
                }
            ],
            "equipment": [],
            "sheets": [],
        },
        "inferring smoke zone from fire alarm schematic",
    )

    # 2. Forbid mixing CHW riser into rooftop cooling tower floor
    _expect_reject(
        process_roof_cooling_tower,
        {
            "floor_id": "RF",
            "kind": "roof_cooling_tower",
            "elevation_m": 37.5,
            "cw_supply_c": 32.0,
            "cw_return_c": 37.0,
            "design_cw_flow_m3h": 24.0,
            "equipment": [],
            "riser_ports": [{"riser_id": "R-CHW-1", "service": "CHW", "direction": "main_sink", "flow_m3h": 24.0, "dn_label": "DN80"}],
            "sheets": [],
        },
        "CHW mixed onto roof cooling tower",
    )

    # 3. Forbid CHW/CW temperature/loop collision on chiller plant
    _expect_reject(
        process_b1_chiller_plant,
        {
            "floor_id": "B1-PLANT",
            "kind": "b1_chiller_plant",
            "elevation_m": -4.8,
            "chw_loop": {"loop_id": "SAME-LOOP", "supply_c": 7.0, "return_c": 12.0, "design_flow_m3h": 20.0},
            "cw_loop": {"loop_id": "SAME-LOOP", "supply_c": 32.0, "return_c": 37.0, "design_flow_m3h": 24.0},
            "additional_cooling_kw": [0.0] * 24,
            "rejection_add_kw": [0.0] * 24,
            "equipment": [],
            "riser_ports": [],
            "sheets": [],
        },
        "shared CHW/CW loop_id",
    )

    # 4. Forbid floor_peak_multiplier shortcut
    _expect_reject(
        process_standard_office,
        {
            "floor_id": "7F",
            "kind": "standard_office",
            "elevation_m": 25.5,
            "floor_peak_multiplier": 5,
            "rooms": [],
            "equipment": [],
            "riser_ports": [],
            "sheets": [],
        },
        "floor_peak_multiplier on office floor",
    )

    # 5. Forbid smoke exhaust with makeup_air < 50% and no natural_makeup_exemption
    _expect_reject(
        process_b1_smoke_control,
        {
            "floor_id": "B1-SMOKE",
            "kind": "b1_smoke_control",
            "elevation_m": -4.8,
            "zones": [
                {
                    "zone_id": "BF-1",
                    "space_use": "地下车库",
                    "area_m2": 1663.6,
                    "clear_height_m": 3.8,
                    "code_basis": "GB 51251-2017 §4.5.2",
                    "source_type": "explicit_code_calculation",
                    "smoke_exhaust_m3h": 40000.0,
                    "makeup_air_m3h": 0.0,
                    "damper_linkage": "280°C",
                }
            ],
            "equipment": [],
            "sheets": [],
        },
        "smoke makeup ratio < 50% without exemption",
    )

    # 5b. Verify explicit natural_makeup_exemption IS accepted when opening basis is provided
    exemp_ok = process_b1_smoke_control(
        {
            "floor_id": "B1-SMOKE-NAT",
            "kind": "b1_smoke_control",
            "elevation_m": -4.8,
            "zones": [
                {
                    "zone_id": "BF-RAMP",
                    "space_use": "地下车库坡道区",
                    "area_m2": 800.0,
                    "clear_height_m": 3.8,
                    "code_basis": "GB 51251-2017 §4.5.2",
                    "source_type": "explicit_code_calculation",
                    "smoke_exhaust_m3h": 20000.0,
                    "makeup_air_m3h": 0.0,
                    "damper_linkage": "280°C",
                    "natural_makeup_exemption": {"basis_id": "RAMP-OPEN-1", "opening_area_m2": 15.0},
                }
            ],
            "equipment": [],
            "sheets": [],
        }
    )
    require(exemp_ok["status"] == "ok", "explicit natural makeup exemption should pass")

    # 6. Forbid inverted chiller plant ΔT (return_c <= supply_c)
    _expect_reject(
        process_b1_chiller_plant,
        {
            "floor_id": "B1-PLANT",
            "kind": "b1_chiller_plant",
            "elevation_m": -4.8,
            "chw_loop": {"loop_id": "CHW-1", "supply_c": 12.0, "return_c": 7.0, "design_flow_m3h": 20.0},
            "cw_loop": {"loop_id": "CW-1", "supply_c": 32.0, "return_c": 37.0, "design_flow_m3h": 24.0},
            "additional_cooling_kw": [0.0] * 24,
            "rejection_add_kw": [0.0] * 24,
            "equipment": [],
            "riser_ports": [
                {"riser_id": "R-CHW-1", "service": "CHW", "direction": "main_source", "flow_m3h": 20.0, "dn_label": "DN65"},
                {"riser_id": "R-CW-1", "service": "CW", "direction": "main_source", "flow_m3h": 24.0, "dn_label": "DN80"},
            ],
            "sheets": [],
        },
        "inverted CHW supply/return temperature",
    )

    # 7. Verify roof unchecked structural load / missing drift distance surface in separation_report
    roof_warn_payload = _valid_building_payload()
    roof_warn_payload["floors"][4]["structural_load_checked"] = False
    roof_warn_payload["floors"][4].pop("drift_intake_distance_m", None)
    roof_res = run_batch_building(roof_warn_payload)
    gz_issues = roof_res["separation_report"]["SampleProject_real_design_completeness"]["floor_issues"]
    checklist = roof_res["separation_report"]["SampleProject_real_design_completeness"]["unresolved_input_checklist"]
    require(
        len(gz_issues) == 2
        and all(item in checklist for item in gz_issues)
        and any("结构荷载" in s for s in gz_issues)
        and any("采风口" in s for s in gz_issues),
        f"roof issues not surfaced into separation_report/checklist: {gz_issues}",
    )

    # 8. Forbid silent drop of split_ac rooms in standard_office floor (must explicitly reject)
    _expect_reject(
        process_standard_office,
        {
            "floor_id": "5F-MIX",
            "kind": "standard_office",
            "elevation_m": 17.1,
            "rooms": [
                {
                    "room_id": "5F-SERVER",
                    "system_type": "split_ac",
                    "fresh_mode": "offplant",
                    "hourly_kw": _h24(14, 10.0),
                }
            ],
            "equipment": [],
            "riser_ports": [],
            "sheets": [],
        },
        "split_ac mixed into standard_office floor",
    )
    return {"negative_guards": "all 8 domain rejections & roof surfacing verified"}


def test_per_floor_failure_isolation() -> dict:
    payload = _valid_building_payload()
    # Corrupt B1-SMOKE to use schematic inference, and corrupt 1F rooms list; keep B1-PLANT, 5F, RF valid.
    snapshot_5f = deepcopy(payload["floors"][3])
    payload["floors"][1]["inferred_from_fire_alarm_schematic"] = True
    payload["floors"][2]["rooms"] = []  # invalid empty rooms on 1F

    res = run_batch_building(payload)
    failed_ids = sorted(f["floor_id"] for f in res["isolated_failures"])
    ok_ids = sorted(f["floor_id"] for f in res["floor_results"])
    require(failed_ids == ["1F", "B1-SMOKE"], f"expected isolated failures [1F, B1-SMOKE], got {failed_ids}")
    require(ok_ids == ["5F", "B1-PLANT", "RF"], f"valid floors corrupted: {ok_ids}")
    # Verify 5F input dict was not mutated and 5F output remained exact (40 + 15 = 55 kW)
    require(payload["floors"][3] == snapshot_5f, "input payload mutated across floors")
    require(
        res["calc_book_summary"]["central_coincident_peak_kw"] == 55.0,
        f"5F isolated output corrupted: {res['calc_book_summary']}",
    )
    require(
        res["separation_report"]["software_batch_regression"]["status"] == "PARTIAL_WITH_ISOLATED_FLOOR_FAILURES",
        "unexpected status after isolated failures",
    )
    return {"failed_isolated": failed_ids, "succeeded_untouched": ok_ids}


def main() -> None:
    pos = test_positive_heterogeneous_batch()
    neg = test_negative_domain_guards()
    iso = test_per_floor_failure_isolation()
    print(
        json.dumps(
            {"passed": True, "positive": pos, "negative": neg, "isolation": iso},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
