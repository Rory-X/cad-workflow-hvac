import os
# ruff: noqa: E402
"""Comprehensive G09 tests: >=1 independent verifiable positive + >=1 missing-data/adversarial negative case
for all 12 G09 categories, plus SampleProject 5F H10 audit verification.
"""

import json
import math
import sys
from pathlib import Path

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(E / "tools"))

from t30_design import G09_CATEGORIES
from t30_design.air_balance import calc_return_exhaust_path
from t30_design.clearance import calc_ceiling_clearance, calc_maintenance_access
from t30_design.condensate import calc_condensate_sizing
from t30_design.duct_loss import calc_duct_full_path_loss
from t30_design.equipment import screen_equipment
from t30_design.esp_noise import calc_esp_check, calc_noise_check
from t30_design.h10_audit import H10_SHA256, H10_SOURCE, audit_h10_boundaries
from t30_design.hydronics import calc_hydronic_flow_balance
from t30_design.loads import calc_hourly_cooling_load
from t30_design.psychro import calc_airflow_psychrometrics
from t30_design.valves import calc_valve_selection


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(msg)


def _expect_reject(fn, payload, desc: str) -> None:
    try:
        fn(payload)
    except ValueError:
        return
    raise AssertionError(f"Expected ValueError rejection for: {desc}")


def _assert_traceable(res: dict, category: str) -> None:
    require(res["category"] == category, f"category mismatch: {res['category']} != {category}")
    require(res["can_write"] is False, "can_write must be False")
    require(res["engineering_clearance"] is False, "engineering_clearance must be False")
    for k in ("formula", "input_source", "units", "tolerance", "result_sha256"):
        require(bool(res.get(k)), f"{category} missing traceability field {k}")


def test_01_hourly_cooling_load() -> dict:
    # Positive: dual-terminal room (counted once), central_coil FAU credit, split AC excluded, distinct peaks, chiller & tower
    h24 = lambda peak_hr, val: [val if i == peak_hr else (val * 0.5 if 9 <= i <= 17 else 0.0) for i in range(24)]
    pos = calc_hourly_cooling_load(
        {
            "basis_id": "G09-LOAD-POS",
            "day_id": "SUM-0715",
            "rooms": [
                {
                    "room_id": "5F-10",
                    "system_type": "central",
                    "fresh_mode": "central_net",
                    "terminals": [{"flow_m3h": 675}, {"flow_m3h": 675}],
                    "room_flow_m3h": 1350,
                    "hourly_kw": h24(14, 10.0),
                    "net_oa_kw": h24(14, 4.0),
                },
                {
                    "room_id": "5F-17",
                    "system_type": "central",
                    "fresh_mode": "central_coil",
                    "hourly_kw": h24(10, 8.0),
                    "oa_coil_kw": h24(10, 5.0),
                    "room_credit_kw": h24(10, 2.0),
                },
                {
                    "room_id": "1F-DINING",
                    "system_type": "split_ac",
                    "fresh_mode": "central_net",
                    "hourly_kw": h24(12, 12.0),
                    "net_oa_kw": h24(12, 6.0),
                },
            ],
            "additional_cooling_kw": [1.0] * 24,
            "rejection_add_kw": [4.0] * 24,
        }
    )
    _assert_traceable(pos, "hourly_cooling_load")
    require(pos["status"] == "ok", f"expected ok, got {pos['status']}")
    r = pos["result"]
    # Independent check at h=14:
    # 5F-10 room(10) + FAU(4) = 14; 5F-17 room_eff(4-1=3) + FAU(2.5) = 5.5; 1F-DINING split excluded, FAU(3) included
    # Total central at h=14 = 14 + 5.5 + 3 = 22.5 kW
    # At h=10: 5F-10(5+2=7) + 5F-17((8-2)+5=11) + 1F-DINING FAU(3) = 21.0 kW
    # At h=12: 5F-10(7) + 5F-17(5.5) + 1F-DINING FAU(6) = 18.5 kW
    require(abs(r["central_plant"]["peak_kw"] - 22.5) <= 1e-5, "central coincident peak mismatch")
    require(r["central_plant"]["peak_hours"] == [14], "central peak hour mismatch")
    require(abs(r["split_ac_excluded"]["peak_kw"] - 12.0) <= 1e-5, "split AC peak mismatch")
    require(r["split_ac_excluded"]["peak_hours"] == [12], "split AC peak hour mismatch")
    require(abs(r["chiller_load"]["peak_kw"] - 23.5) <= 1e-5, "chiller peak mismatch")
    require(abs(r["cooling_tower_rejection"]["peak_kw"] - 27.5) <= 1e-5, "tower rejection mismatch")
    require(r["rooms"][0]["terminal_count"] == 2 and r["rooms"][0]["load_counted_once"] is True, "dual terminal check")

    # Negative 1: missing chiller additional_cooling_kw / rejection_add_kw -> pending, NOT zero-filled
    neg_missing = calc_hourly_cooling_load(
        {
            "basis_id": "G09-LOAD-NEG",
            "day_id": "SUM-0715",
            "rooms": [
                {
                    "room_id": "5F-01",
                    "system_type": "central",
                    "fresh_mode": "offplant",
                    "hourly_kw": h24(14, 5.0),
                }
            ],
        }
    )
    _assert_traceable(neg_missing, "hourly_cooling_load")
    require(neg_missing["status"] == "pending_missing_data", "missing chiller/tower add must be pending")
    require(neg_missing["result"]["chiller_load"] is None, "chiller_load must stay None when additional_cooling_kw missing")
    require(neg_missing["result"]["cooling_tower_rejection"] is None, "tower must stay None")

    # Negative 2: floor_peak * floor_count shortcut forbidden
    _expect_reject(
        calc_hourly_cooling_load,
        {
            "basis_id": "G09-FORBID",
            "day_id": "SUM-0715",
            "floor_peak_multiplier_attempt": 9,
            "rooms": [{"room_id": "5F-01", "system_type": "central", "fresh_mode": "offplant"}],
        },
        "floor_peak * floor_count shortcut",
    )
    return {"category": "hourly_cooling_load", "positive_peak_kw": r["central_plant"]["peak_kw"], "negative": "pending+rejected"}


def test_02_airflow_psychrometrics() -> dict:
    # Positive: 26°C / 65% RH room -> 16°C / 90% RH leaving, 101325 Pa, Q_sens = 10 kW
    pos = calc_airflow_psychrometrics(
        {
            "basis_id": "G09-PSY-POS",
            "pressure_pa": 101325.0,
            "entering_state": {"dry_bulb_c": 26.0, "rh_pct": 65.0},
            "leaving_state": {"dry_bulb_c": 16.0, "rh_pct": 90.0},
            "room_state": {"dry_bulb_c": 26.0, "rh_pct": 65.0},
            "airflow_m3h": 3250.0,
            "sensible_load_kw": 10.0,
            "latent_load_kw": 2.0,
        }
    )
    _assert_traceable(pos, "airflow_psychrometrics")
    require(pos["status"] == "ok", f"expected ok, got {pos['status']}")
    r = pos["result"]
    # Independent PsychroLib check
    import psychrolib as psy

    psy.SetUnitSystem(psy.SI)
    w_in = psy.GetHumRatioFromRelHum(26.0, 0.65, 101325.0)
    h_in = psy.GetMoistAirEnthalpy(26.0, w_in) / 1000.0
    v_in = psy.GetMoistAirVolume(26.0, w_in, 101325.0)
    w_out = psy.GetHumRatioFromRelHum(16.0, 0.90, 101325.0)
    h_out = psy.GetMoistAirEnthalpy(16.0, w_out) / 1000.0
    ind_q = (3250.0 / (3600.0 * v_in)) * (h_in - h_out)
    require(abs(r["enthalpy_total_cooling_kw"] - ind_q) <= 0.15, "enthalpy cooling independent check")
    require(
        abs((r["sensible_cooling_kw"] + r["latent_cooling_kw"]) - r["enthalpy_total_cooling_kw"]) <= 1e-3,
        f"energy non-conservation: {r['sensible_cooling_kw']} + {r['latent_cooling_kw']} != {r['enthalpy_total_cooling_kw']}",
    )
    require(r["entering"]["psychrolib_cross_check"]["tdp_diff_c"] <= 0.1, "dewpoint cross-check")

    # Negative 1: missing pressure_pa & humidity -> pending, NOT defaulted to 101325/SampleProject
    neg = calc_airflow_psychrometrics({"basis_id": "G09-PSY-NEG", "entering_state": {"dry_bulb_c": 26.0}})
    _assert_traceable(neg, "airflow_psychrometrics")
    require(neg["status"] == "pending_missing_data" and neg["result"]["entering"] is None, "must stay pending")

    # Negative 2: over-constrained state with both rh_pct and wet_bulb_c -> rejected
    _expect_reject(
        calc_airflow_psychrometrics,
        {
            "basis_id": "G09-PSY-OVER",
            "pressure_pa": 101325.0,
            "entering_state": {"dry_bulb_c": 26.0, "rh_pct": 65.0, "wet_bulb_c": 21.0},
        },
        "over-constrained dual humidity state",
    )
    return {"category": "airflow_psychrometrics", "enthalpy_kw": r["enthalpy_total_cooling_kw"]}


def test_03_duct_full_path_loss() -> dict:
    # Positive: 2 branches sharing S1; S1 counted once per path, worst path = max(P1, P2)
    pos = calc_duct_full_path_loss(
        {
            "basis_id": "G09-DUCT-POS",
            "air": {"temperature_c": 16.0, "pressure_pa": 101325.0, "roughness_mm": 0.15},
            "segments": {
                "S1": {"flow_m3h": 2000.0, "width_mm": 500.0, "height_mm": 250.0, "length_m": 10.0, "limit_ms": 5.0},
                "B1": {"flow_m3h": 1000.0, "width_mm": 400.0, "height_mm": 250.0, "length_m": 5.0, "limit_ms": 3.0},
                "B2": {"flow_m3h": 1000.0, "width_mm": 400.0, "height_mm": 250.0, "length_m": 12.0, "limit_ms": 3.0},
            },
            "fittings": {
                "T1-S": {"source_id": "ASHRAE-ED3", "coefficient": 0.3, "ref_flow_m3h": 2000.0, "ref_width_mm": 500.0, "ref_height_mm": 250.0},
                "T1-B": {"source_id": "ASHRAE-ED3", "coefficient": 0.8, "ref_flow_m3h": 1000.0, "ref_width_mm": 400.0, "ref_height_mm": 250.0},
                "EL-2": {"source_id": "ASHRAE-ED3", "pa": 6.5},
            },
            "paths": [
                {"path_id": "P1", "segments": ["S1", "B1"], "fittings": ["T1-B"], "terminal_pa": 15.0, "return_path_pa": 8.0, "misc_external_pa": 5.0},
                {"path_id": "P2", "segments": ["S1", "B2"], "fittings": ["T1-S", "EL-2"], "terminal_pa": 15.0, "return_path_pa": 8.0, "misc_external_pa": 5.0},
            ],
        }
    )
    _assert_traceable(pos, "duct_full_path_loss")
    require(pos["status"] == "ok", f"expected ok, got {pos['status']}")
    r = pos["result"]
    p1 = r["paths"][0]["full_path_pa"]
    p2 = r["paths"][1]["full_path_pa"]
    require(abs(r["worst_complete_loss_pa"] - max(p1, p2)) <= 1e-6, "worst path must be max, not sum")

    # Independent Colebrook check for S1
    rho = r["segments"]["S1"]["density_kg_m3"]
    v = 2000.0 / 3600.0 / (0.5 * 0.25)
    dh = 2 * 0.5 * 0.25 / (0.5 + 0.25)
    re_val = rho * v * dh / 1.80e-5
    inv = 7.0
    for _ in range(40):
        inv = -2.0 * math.log10((0.00015 / dh) / 3.7 + 2.51 * inv / re_val)
    ind_dp = (1.0 / inv**2) * (10.0 / dh) * (0.5 * rho * v**2)
    require(abs(r["segments"]["S1"]["straight_pa"] - ind_dp) / ind_dp <= 0.02, "independent Colebrook check")

    # Negative: missing fitting loss & return_path_pa -> pending, NOT 0
    neg = calc_duct_full_path_loss(
        {
            "basis_id": "G09-DUCT-NEG",
            "air": {"temperature_c": 16.0, "pressure_pa": 101325.0, "roughness_mm": 0.15},
            "segments": {"S1": {"flow_m3h": 2000.0, "width_mm": 500.0, "height_mm": 250.0, "length_m": 10.0}},
            "fittings": {"T1": {"missing": True}},
            "paths": [{"path_id": "P1", "segments": ["S1"], "fittings": ["T1"], "terminal_pa": 15.0}],
        }
    )
    _assert_traceable(neg, "duct_full_path_loss")
    require(neg["status"] == "pending_missing_data" and neg["result"]["worst_complete_loss_pa"] is None, "must stay pending")
    return {"category": "duct_full_path_loss", "worst_pa": r["worst_complete_loss_pa"]}


def test_04_esp_check() -> dict:
    pos = calc_esp_check(
        {
            "basis_id": "G09-ESP-POS",
            "operating_m3h": 2400.0,
            "pressure_basis": "external_total_loss_equivalent",
            "available_esp_pa": 120.0,
            "equipment_source_id": "FCU-CAT-H",
            "equipment_airflow_m3h": 2400.0,
            "paths": [
                {"path_id": "P1", "full_path_pa": 82.5},
                {"path_id": "P2", "full_path_pa": 97.4},
            ],
        }
    )
    _assert_traceable(pos, "esp_check")
    require(pos["status"] == "ok" and abs(pos["result"]["margin_pa"] - 22.6) <= 1e-4, "ESP margin check")

    # Negative 1: incomplete path -> pending, margin_pa is None
    neg = calc_esp_check(
        {
            "basis_id": "G09-ESP-NEG",
            "operating_m3h": 2400.0,
            "pressure_basis": "external_total_loss_equivalent",
            "available_esp_pa": 120.0,
            "equipment_source_id": "FCU-CAT-H",
            "equipment_airflow_m3h": 2400.0,
            "paths": [
                {"path_id": "P1", "full_path_pa": 82.5},
                {"path_id": "P2", "known_partial_pa": 40.0},
            ],
        }
    )
    _assert_traceable(neg, "esp_check")
    require(neg["status"] == "pending_missing_data" and neg["result"]["margin_pa"] is None, "ESP must stay pending")

    # Negative 2: missing equipment_airflow_m3h -> pending (must NOT bypass same-airflow check!)
    neg_no_q = calc_esp_check(
        {
            "basis_id": "G09-ESP-NO-EQQ",
            "operating_m3h": 2400.0,
            "pressure_basis": "external_total_loss_equivalent",
            "available_esp_pa": 120.0,
            "equipment_source_id": "FCU-CAT-H",
            "paths": [{"path_id": "P1", "full_path_pa": 90.0}],
        }
    )
    _assert_traceable(neg_no_q, "esp_check")
    require(
        neg_no_q["status"] == "pending_missing_data" and neg_no_q["result"]["margin_pa"] is None,
        "omitted equipment_airflow_m3h must stay pending",
    )

    # Negative 3: mismatched equipment_airflow_m3h -> rejected
    _expect_reject(
        calc_esp_check,
        {
            "basis_id": "G09-ESP-MISMATCH",
            "operating_m3h": 2400.0,
            "pressure_basis": "external_total_loss_equivalent",
            "available_esp_pa": 120.0,
            "equipment_source_id": "FCU-CAT-H",
            "equipment_airflow_m3h": 3000.0,
            "paths": [{"path_id": "P1", "full_path_pa": 90.0}],
        },
        "mismatched ESP equipment airflow",
    )
    return {"category": "esp_check", "margin_pa": pos["result"]["margin_pa"]}


def test_05_noise_check() -> dict:
    # Two equal 40 dB(A) sources after 5 dB attenuation -> 35 + 3.010 = 38.01 dB(A) <= 45 dB(A)
    pos = calc_noise_check(
        {
            "basis_id": "G09-NOISE-POS",
            "room_id": "5F-10",
            "max_noise_dba": 45.0,
            "attenuations_db": [{"name": "silencer", "source_id": "SIL-CAT", "db": 5.0}],
            "sources": [
                {"source_name": "FCU-C2", "sound_dba": 40.0, "source_id": "CAT-FP204"},
                {"source_name": "FAU-5F", "sound_dba": 40.0, "source_id": "CAT-FAU"},
            ],
        }
    )
    _assert_traceable(pos, "noise_check")
    expected_db = 10.0 * math.log10(2 * 10**3.5)
    require(pos["status"] == "ok" and abs(pos["result"]["combined_noise_dba"] - expected_db) <= 0.01, "log sum check")

    # Negative: missing manufacturer sound_dba -> pending
    neg = calc_noise_check(
        {
            "basis_id": "G09-NOISE-NEG",
            "room_id": "5F-10",
            "max_noise_dba": 45.0,
            "sources": [{"source_name": "FCU-C2"}],
        }
    )
    _assert_traceable(neg, "noise_check")
    require(neg["status"] == "pending_missing_data" and neg["result"]["combined_noise_dba"] is None, "must stay pending")
    return {"category": "noise_check", "combined_dba": pos["result"]["combined_noise_dba"]}


def test_06_equipment_screening() -> dict:
    duty = {
        "condition": "GZ-SUM-7-12",
        "air_m3h": 2400.0,
        "static_pa": 97.4,
        "total_kw": 12.0,
        "sensible_kw": 9.0,
        "max_noise_db": 48.0,
        "max_water_m3h": 2.2,
        "max_water_pa": 35000.0,
        "space_mm": [1600.0, 1200.0, 400.0],
    }
    pos = screen_equipment(
        {
            "basis_id": "G09-EQ-POS",
            "zone": "E2",
            "duty": duty,
            "candidates": [
                {
                    "model": "M-2400H",
                    "speed": "H",
                    "condition": "GZ-SUM-7-12",
                    "source_id": "MFR-CAT-2026",
                    "curve_verified": True,
                    "air_m3h": 2400.0,
                    "static_pa": 110.0,
                    "total_kw": 13.5,
                    "sensible_kw": 9.8,
                    "noise_db": 45.0,
                    "water_m3h": 2.1,
                    "water_pa": 28000.0,
                    "envelope_mm": [1500.0, 1100.0, 350.0],
                    "power_w": 240.0,
                },
                {
                    "model": "M-2400L",
                    "speed": "L",
                    "condition": "GZ-SUM-7-12",
                    "source_id": "MFR-CAT-2026",
                    "curve_verified": True,
                    "air_m3h": 2400.0,
                    "static_pa": 70.0,
                    "total_kw": 13.5,
                    "sensible_kw": 9.8,
                    "noise_db": 42.0,
                    "water_m3h": 2.1,
                    "water_pa": 28000.0,
                    "envelope_mm": [1500.0, 1100.0, 350.0],
                },
            ],
        }
    )
    _assert_traceable(pos, "equipment_screening")
    require(pos["status"] == "ok" and len(pos["result"]["eligible"]) == 1, "expected 1 eligible candidate")
    require(pos["result"]["selected"] is None, "selected must always remain None")

    # Negative 1: missing manufacturer curves -> pending_manufacturer_curves
    neg = screen_equipment(
        {
            "basis_id": "G09-EQ-NEG",
            "zone": "E2",
            "duty": duty,
            "candidates": [
                {"model": "FP-204", "speed": "H", "condition": "GZ-SUM-7-12", "source_id": "H10-PLACEHOLDER", "curve_verified": False}
            ],
        }
    )
    _assert_traceable(neg, "equipment_screening")
    require(neg["status"] == "pending_manufacturer_curves" and neg["result"]["eligible"] == [], "must stay pending")

    # Negative 2: omitted curve_verified flag (even with numeric fields present) -> pending_manufacturer_curves
    neg_omitted = screen_equipment(
        {
            "basis_id": "G09-EQ-OMIT",
            "zone": "E2",
            "duty": duty,
            "candidates": [
                {
                    "model": "M-2400H",
                    "speed": "H",
                    "condition": "GZ-SUM-7-12",
                    "source_id": "UNVERIFIED-SHEET",
                    "air_m3h": 2400.0,
                    "static_pa": 110.0,
                    "total_kw": 13.5,
                    "sensible_kw": 9.8,
                    "noise_db": 45.0,
                    "water_m3h": 2.1,
                    "water_pa": 28000.0,
                    "envelope_mm": [1500.0, 1100.0, 350.0],
                }
            ],
        }
    )
    _assert_traceable(neg_omitted, "equipment_screening")
    require(
        neg_omitted["status"] == "pending_manufacturer_curves" and neg_omitted["result"]["eligible"] == [],
        "omitted curve_verified must stay pending_manufacturer_curves",
    )

    # Negative 3: physically impossible candidate curve (sensible_kw > total_kw) -> rejected
    _expect_reject(
        screen_equipment,
        {
            "basis_id": "G09-EQ-IMPOSSIBLE",
            "zone": "E2",
            "duty": duty,
            "candidates": [
                {
                    "model": "BAD-2400",
                    "speed": "H",
                    "condition": "GZ-SUM-7-12",
                    "source_id": "BAD-CAT",
                    "curve_verified": True,
                    "air_m3h": 2400.0,
                    "static_pa": 110.0,
                    "total_kw": 10.0,
                    "sensible_kw": 15.0,
                    "noise_db": 45.0,
                    "water_m3h": 2.1,
                    "water_pa": 28000.0,
                    "envelope_mm": [1500.0, 1100.0, 350.0],
                }
            ],
        },
        "candidate sensible_kw > total_kw",
    )
    return {"category": "equipment_screening", "eligible_count": len(pos["result"]["eligible"])}


def test_07_hydronic_flow_balance() -> dict:
    # Positive: 11.628 kW at 5 K, rho=1000, cp=4.186 -> V = 3600*11.628/(1000*4.186*5) = 2.0 m3/h
    pos = calc_hydronic_flow_balance(
        {
            "basis_id": "G09-HYD-POS",
            "loop_type": "CHW",
            "water": {"temperature_c": 9.5, "pressure_pa": 200000.0, "roughness_mm": 0.046, "limit_ms": 1.5, "limit_pa_m": 400.0},
            "coolant": {"density_kg_m3": 1000.0, "specific_heat_kj_kgk": 4.186, "delta_k": 5.0},
            "segments": {
                "P-A": {"loop_type": "CHW", "dn_label": "DN32", "inner_mm": 35.9, "length_m": 20.0, "cooling_kw": 11.628},
                "P-B": {"loop_type": "CHW", "dn_label": "DN32", "inner_mm": 35.9, "length_m": 24.0, "cooling_kw": 11.628},
            },
            "circuits": [
                {"circuit_id": "C-A", "segments": ["P-A"], "fittings_pa": 1200.0, "coil_pa": 18000.0, "valves_pa": 5000.0, "cooling_kw": 11.628},
                {"circuit_id": "C-B", "segments": ["P-B"], "fittings_pa": 1500.0, "coil_pa": 18000.0, "valves_pa": 5000.0, "cooling_kw": 11.628},
            ],
            "available_head_pa": 40000.0,
        }
    )
    _assert_traceable(pos, "hydronic_flow_balance")
    require(pos["status"] == "ok", f"expected ok, got {pos['status']} ({pos['issues']})")
    ind_flow = 3600.0 * 11.628 / (1000.0 * 4.186 * 5.0)
    require(abs(pos["result"]["segments"]["P-A"]["flow_m3h"] - ind_flow) <= 1e-4, "flow conversion check")
    require(pos["result"]["balance_within_limit"] is True, "imbalance within 15%")

    # Negative 1: missing actual bore inner_mm (only DN given) -> pending
    neg = calc_hydronic_flow_balance(
        {
            "basis_id": "G09-HYD-NEG",
            "loop_type": "CHW",
            "water": {"temperature_c": 9.5, "pressure_pa": 200000.0, "roughness_mm": 0.046},
            "coolant": {"density_kg_m3": 1000.0, "specific_heat_kj_kgk": 4.186, "delta_k": 5.0},
            "segments": {"P-A": {"loop_type": "CHW", "dn_label": "DN25", "length_m": 20.0, "flow_m3h": 2.0}},
            "circuits": [{"circuit_id": "C-A", "segments": ["P-A"], "fittings_pa": 1000.0, "coil_pa": 18000.0, "valves_pa": 5000.0}],
        }
    )
    _assert_traceable(neg, "hydronic_flow_balance")
    require(neg["status"] == "pending_missing_data" and neg["result"]["worst_circuit_pa"] is None, "missing bore must stay pending")

    # Negative 2: mixing CW segment into CHW circuit -> ValueError
    _expect_reject(
        calc_hydronic_flow_balance,
        {
            "basis_id": "G09-HYD-MIX",
            "loop_type": "CHW",
            "water": {"temperature_c": 9.5, "pressure_pa": 200000.0, "roughness_mm": 0.046},
            "segments": {"P-A": {"loop_type": "CW", "dn_label": "DN150", "inner_mm": 159.0, "length_m": 20.0, "flow_m3h": 100.0}},
            "circuits": [{"circuit_id": "C-A", "segments": ["P-A"]}],
        },
        "mixing CW into CHW loop",
    )

    # Negative 3: CHW with condenser-water temperature (35°C) -> ValueError
    _expect_reject(
        calc_hydronic_flow_balance,
        {
            "basis_id": "G09-HYD-TEMP",
            "loop_type": "CHW",
            "water": {"temperature_c": 35.0, "pressure_pa": 200000.0, "roughness_mm": 0.046},
            "coolant": {"density_kg_m3": 1000.0, "specific_heat_kj_kgk": 4.186, "delta_k": 5.0},
            "segments": {"P-A": {"loop_type": "CHW", "dn_label": "DN32", "inner_mm": 35.9, "length_m": 20.0, "flow_m3h": 2.0}},
            "circuits": [{"circuit_id": "C-A", "segments": ["P-A"], "fittings_pa": 1200.0, "coil_pa": 18000.0, "valves_pa": 5000.0}],
        },
        "CHW at 35C",
    )

    # Negative 4: circuit cooling_kw flow contradicts branch segment flow -> ValueError
    _expect_reject(
        calc_hydronic_flow_balance,
        {
            "basis_id": "G09-HYD-QCONTRA",
            "loop_type": "CHW",
            "water": {"temperature_c": 9.5, "pressure_pa": 200000.0, "roughness_mm": 0.046},
            "coolant": {"density_kg_m3": 1000.0, "specific_heat_kj_kgk": 4.186, "delta_k": 5.0},
            "segments": {"P-A": {"loop_type": "CHW", "dn_label": "DN32", "inner_mm": 35.9, "length_m": 20.0, "flow_m3h": 5.0}},
            "circuits": [{"circuit_id": "C-A", "segments": ["P-A"], "fittings_pa": 1200.0, "coil_pa": 18000.0, "valves_pa": 5000.0, "cooling_kw": 11.628}],
        },
        "circuit flow contradicts segment flow",
    )
    return {"category": "hydronic_flow_balance", "imbalance_pct": pos["result"]["imbalance_pct"]}


def test_08_return_exhaust_path() -> dict:
    pos = calc_return_exhaust_path(
        {
            "basis_id": "G09-BAL-POS",
            "zones": {"C2": 1350.0},
            "spaces": {
                "5F-10": {
                    "supply_m3h": 1350.0,
                    "fresh_m3h": 600.0,
                    "makeup_m3h": 0.0,
                    "exhaust_m3h": 0.0,
                    "relief_m3h": 0.0,
                    "return_m3h": 1350.0,
                    "return_zone": "C2",
                    "route_id": "RET-5F10",
                    "net_area_m2": 0.30,
                    "max_ms": 2.0,
                    "fire_separation_checked": True,
                },
                "5F-WC": {
                    "supply_m3h": 0.0,
                    "fresh_m3h": 0.0,
                    "makeup_m3h": 0.0,
                    "exhaust_m3h": 600.0,
                    "relief_m3h": 0.0,
                    "return_m3h": 0.0,
                },
            },
            "transfers": [
                {
                    "from": "5F-10",
                    "to": "5F-WC",
                    "flow_m3h": 600.0,
                    "route_id": "TR-10-WC",
                    "net_area_m2": 0.15,
                    "max_ms": 2.0,
                    "fire_separation_checked": True,
                }
            ],
        }
    )
    _assert_traceable(pos, "return_exhaust_path")
    require(pos["status"] == "ok" and pos["result"]["floor_residual_m3h"] == 0.0, "air balance residual 0")
    require(abs(pos["result"]["openings"][0]["velocity_ms"] - (600.0 / 3600.0 / 0.15)) <= 1e-4, "transfer velocity check")

    # Negative: missing paths -> pending; assumed plenum/door undercut rejected
    neg = calc_return_exhaust_path({"basis_id": "G09-BAL-NEG", "zones": {"C2": 1350.0}})
    _assert_traceable(neg, "return_exhaust_path")
    require(neg["status"] == "pending_missing_data", "missing paths must stay pending")
    return {"category": "return_exhaust_path", "floor_residual_m3h": pos["result"]["floor_residual_m3h"]}


def test_09_condensate_sizing() -> dict:
    # AHU with -450 Pa chamber -> trap seal >= 450/9.80665 + 50 = 95.89 mm
    pos = calc_condensate_sizing(
        {
            "basis_id": "G09-COND-POS",
            "unit_id": "AHU-2F-01",
            "cooling_kw": 189.12,
            "pipe_dn": "DN50",
            "slope_pct": 1.0,
            "fan_chamber_polarity": "negative",
            "fan_static_pa": -450.0,
            "trap_seal_mm": 120.0,
            "insulation_mm": 20.0,
            "drain_destination": "2F设备间地漏间接排水",
        }
    )
    _assert_traceable(pos, "condensate_sizing")
    ind_trap = 450.0 / 9.80665 + 50.0
    require(pos["status"] == "ok" and abs(pos["result"]["required_trap_mm"] - ind_trap) <= 0.05, "trap calc check")

    # Negative 1: missing slope_pct, insulation_mm & trap_seal_mm -> pending
    neg = calc_condensate_sizing({"basis_id": "G09-COND-NEG", "unit_id": "FCU-W1", "cooling_kw": 12.0})
    _assert_traceable(neg, "condensate_sizing")
    require(neg["status"] == "pending_missing_data" and neg["result"]["recommended_min_dn"] is None, "must stay pending")

    # Negative 2: condensate_rate_l_h=500 without cooling_kw and undersized DN15 -> failed_check (NOT ok!)
    neg_rate = calc_condensate_sizing(
        {
            "basis_id": "G09-COND-RATE",
            "unit_id": "AHU-LARGE",
            "condensate_rate_l_h": 500.0,
            "pipe_dn": "DN15",
            "slope_pct": 1.0,
            "fan_chamber_polarity": "neutral",
            "insulation_mm": 20.0,
            "drain_destination": "地漏间接排水",
        }
    )
    _assert_traceable(neg_rate, "condensate_sizing")
    require(
        neg_rate["status"] == "failed_check" and neg_rate["result"]["recommended_min_dn"] == "DN65",
        f"500 L/h on DN15 must fail sizing check: {neg_rate}",
    )

    # Negative 3: missing insulation_mm -> pending_missing_data
    neg_ins = calc_condensate_sizing(
        {
            "basis_id": "G09-COND-NOINS",
            "unit_id": "FCU-W1",
            "cooling_kw": 12.0,
            "pipe_dn": "DN25",
            "slope_pct": 1.0,
            "fan_chamber_polarity": "neutral",
            "drain_destination": "地漏间接排水",
        }
    )
    _assert_traceable(neg_ins, "condensate_sizing")
    require(neg_ins["status"] == "pending_missing_data", "missing insulation_mm must be pending_missing_data")
    return {"category": "condensate_sizing", "required_trap_mm": pos["result"]["required_trap_mm"]}


def test_10_valve_selection() -> dict:
    # Q = 2.0 m3/h, Kv = 4.0 -> dP = 100000 * 1.0 * (2/4)^2 = 25000 Pa; branch = 30000 Pa -> authority = 25/55 = 0.4545
    pos = calc_valve_selection(
        {
            "basis_id": "G09-VALVE-POS",
            "valves": [
                {
                    "valve_id": "CV-W1",
                    "kind": "control_valve",
                    "source_id": "BELIMO-PICV",
                    "flow_m3h": 2.0,
                    "kv": 4.0,
                    "controlled_branch_dp_pa": 30000.0,
                },
                {
                    "valve_id": "FD-5F-01",
                    "kind": "fire_damper",
                    "source_id": "GB51251",
                    "rating_c": 70,
                    "linkage": "熔断关闭并联动停风机",
                },
            ],
        }
    )
    _assert_traceable(pos, "valve_selection")
    v0 = pos["result"]["valves"][0]
    require(pos["status"] == "ok" and abs(v0["dp_pa"] - 25000.0) <= 0.1 and abs(v0["authority"] - 25000.0 / 55000.0) <= 1e-3, "Kv & authority check")

    # Negative: missing Kv/dp_pa -> pending
    neg = calc_valve_selection({"basis_id": "G09-VALVE-NEG", "valves": [{"valve_id": "CV-W1", "kind": "control_valve"}]})
    _assert_traceable(neg, "valve_selection")
    require(neg["status"] == "pending_missing_data", "must stay pending")
    return {"category": "valve_selection", "authority": v0["authority"]}


def test_11_ceiling_clearance() -> dict:
    # 4200 - 650 - 2800 = 750 mm available; (250 + 50) + (42 + 40 + 50) + 100 + 50 = 582 mm -> margin 168 mm
    pos = calc_ceiling_clearance(
        {
            "basis_id": "G09-CLR-POS",
            "sections": [
                {
                    "section_id": "5F-CORR-A",
                    "floor_height_mm": 4200.0,
                    "beam_depth_mm": 650.0,
                    "ceiling_clear_height_mm": 2800.0,
                    "duct_height_mm": 250.0,
                    "duct_insulation_mm": 25.0,
                    "crossing_pipe_od_mm": 42.0,
                    "pipe_insulation_mm": 20.0,
                    "hanger_allowance_mm": 100.0,
                    "min_gap_mm": 50.0,
                }
            ],
        }
    )
    _assert_traceable(pos, "ceiling_clearance")
    sec = pos["result"]["sections"][0]
    require(pos["status"] == "ok" and abs(sec["available_plenum_mm"] - 750.0) <= 1e-4 and abs(sec["margin_mm"] - 168.0) <= 1e-4, "clearance calc check")

    # Negative: missing beam/insulation -> pending
    neg = calc_ceiling_clearance(
        {"basis_id": "G09-CLR-NEG", "sections": [{"section_id": "5F-CORR-A", "duct_height_mm": 250.0}]}
    )
    _assert_traceable(neg, "ceiling_clearance")
    require(neg["status"] == "pending_missing_data" and neg["result"]["sections"][0]["margin_mm"] is None, "must stay pending")
    return {"category": "ceiling_clearance", "margin_mm": sec["margin_mm"]}


def test_12_maintenance_access() -> dict:
    pos = calc_maintenance_access(
        {
            "basis_id": "G09-MNT-POS",
            "units": [
                {
                    "unit_id": "FCU-5F-C2",
                    "unit_dims_mm": [1400.0, 900.0, 350.0],
                    "required_pull_clearance_mm": [600.0, 500.0, 100.0],
                    "available_bay_mm": [2200.0, 1600.0, 500.0],
                    "access_door_mm": [600.0, 600.0],
                    "min_access_door_mm": [500.0, 500.0],
                    "floor_drain_confirmed": True,
                    "acoustic_isolation_confirmed": True,
                }
            ],
        }
    )
    _assert_traceable(pos, "maintenance_access")
    require(pos["status"] == "ok" and pos["result"]["units"][0]["axis_margins_mm"] == [200.0, 200.0, 50.0], "access margins check")

    # Negative: unconfirmed floor drain & access door -> pending
    neg = calc_maintenance_access(
        {
            "basis_id": "G09-MNT-NEG",
            "units": [{"unit_id": "FCU-5F-W1", "unit_dims_mm": [1400.0, 900.0, 350.0]}],
        }
    )
    _assert_traceable(neg, "maintenance_access")
    require(neg["status"] == "pending_missing_data", "must stay pending")
    return {"category": "maintenance_access", "margins": pos["result"]["units"][0]["axis_margins_mm"]}


def test_h10_audit() -> dict:
    res = audit_h10_boundaries({"source": H10_SOURCE, "expected_sha256": H10_SHA256})
    _assert_traceable(res, "h10_audit")
    r = res["result"]
    # 1. W1 shared control boundary
    w1 = r["w1_shared_control"]
    require(w1["zone"] == "W1" and sorted(w1["rooms"]) == ["5F-01", "5F-02", "5F-03"], "W1 rooms mismatch")
    require(w1["any_fixed_split_excluded"] is True and len(w1["share_conflict_hours"]) > 0, "W1 must detect shared control conflict")
    # 2. W1/W2/E1 short-circuit / throat velocity risk
    sc = {x["zone"]: x for x in r["w1_w2_e1_short_circuit_risk"]}
    require(set(sc) == {"W1", "W2", "E1"}, "expected W1, W2, E1")
    for z in ("W1", "W2", "E1"):
        require(sc[z]["exceeds_comparison_limit"] is True and sc[z]["throat_velocity_ms"] > 5.0, f"{z} throat velocity check")
    # 3. 6 disputed water-pipe flow directions
    expected_handles = ["3BFE0", "3BFE4", "3BFEE", "3BFF1", "3C006", "3C009"]
    require(r["disputed_handles"] == expected_handles, f"6 disputed handles mismatch: {r['disputed_handles']}")
    require(r["reverse_by_endpoint_order_forbidden"] is True, "endpoint reversal flag")
    # 4. Negative: reversing flow direction by endpoint order strictly rejected
    _expect_reject(
        audit_h10_boundaries,
        {"source": H10_SOURCE, "expected_sha256": H10_SHA256, "proposed_flowdir_policy": "reverse_by_endpoint_order"},
        "reverse_by_endpoint_order policy",
    )
    return {
        "w1_conflict_hours": len(w1["share_conflict_hours"]),
        "throat_velocities_ms": {z: sc[z]["throat_velocity_ms"] for z in ("W1", "W2", "E1")},
        "disputed_handles": r["disputed_handles"],
    }


def main() -> None:
    runners = [
        test_01_hourly_cooling_load,
        test_02_airflow_psychrometrics,
        test_03_duct_full_path_loss,
        test_04_esp_check,
        test_05_noise_check,
        test_06_equipment_screening,
        test_07_hydronic_flow_balance,
        test_08_return_exhaust_path,
        test_09_condensate_sizing,
        test_10_valve_selection,
        test_11_ceiling_clearance,
        test_12_maintenance_access,
    ]
    results = [fn() for fn in runners]
    covered = [r["category"] for r in results]
    require(tuple(covered) == G09_CATEGORIES, f"category coverage mismatch: {covered}")
    h10 = test_h10_audit()
    print(
        json.dumps(
            {
                "passed": True,
                "categories_covered": len(covered),
                "category_results": results,
                "h10_audit": h10,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
