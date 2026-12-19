"""Cross-floor riser reconciliation, deduplicated master equipment schedule, calc summary & sheet index."""

import math
from collections import defaultdict
from typing import Any

from eng import require


def reconcile_risers(floor_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify cross-floor riser continuity, service isolation (CHW vs CW), and flow balance."""
    by_riser: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fr in floor_results:
        for port in fr.get("riser_ports", []):
            by_riser[port["riser_id"]].append(port)

    risers: dict[str, dict[str, Any]] = {}
    issues: list[str] = []

    for rid, ports in sorted(by_riser.items()):
        services = {p["service"] for p in ports}
        if len(services) != 1:
            issues.append(f"立管 {rid} 混接多种介质：{sorted(services)}")
        service = next(iter(services))

        sources = [p for p in ports if p["direction"] == "main_source"]
        sinks = [p for p in ports if p["direction"] == "main_sink"]
        taps = [p for p in ports if p["direction"] == "tap_off"]

        tap_sum = round(math.fsum(p["flow_m3h"] for p in taps), 4)
        anchor_flow = None
        if sources and sinks:
            src_flow = math.fsum(p["flow_m3h"] for p in sources)
            snk_flow = math.fsum(p["flow_m3h"] for p in sinks)
            if abs(src_flow - snk_flow) > 1e-3:
                issues.append(f"立管 {rid} 源端 ({src_flow}) 与终端 ({snk_flow}) 流量不一致")
            anchor_flow = src_flow
        elif sources:
            anchor_flow = math.fsum(p["flow_m3h"] for p in sources)
        elif sinks:
            anchor_flow = math.fsum(p["flow_m3h"] for p in sinks)
        else:
            issues.append(f"立管 {rid} 缺少主源或主汇接口 (仅存在支路接入)")

        balanced = None
        if anchor_flow is not None and taps:
            diff = round(anchor_flow - tap_sum, 4)
            balanced = abs(diff) <= 1e-2
            if not balanced:
                issues.append(f"立管 {rid} 干管流量 ({anchor_flow}) != 各层支路之和 ({tap_sum} m³/h)")

        risers[rid] = {
            "service": service,
            "floors": sorted({p["floor"] for p in ports}),
            "anchor_flow_m3h": round(anchor_flow, 4) if anchor_flow is not None else None,
            "tap_sum_m3h": tap_sum,
            "balanced": balanced,
            "port_count": len(ports),
        }

    return {
        "riser_count": len(risers),
        "risers": risers,
        "issues": issues,
        "all_reconciled": len(issues) == 0 and len(risers) > 0,
    }


def deduplicate_equipment_schedule(floor_results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate equipment across all floors/sheets, deduplicating shared tags (counted once)."""
    by_tag: dict[str, dict[str, Any]] = {}
    duplicate_occurrences = 0
    conflicts: list[str] = []

    for fr in floor_results:
        for eq in fr.get("equipment", []):
            tag = eq["tag"]
            if tag not in by_tag:
                by_tag[tag] = {
                    "tag": tag,
                    "kind": eq["kind"],
                    "floor": eq["floor"],
                    "model": eq.get("model"),
                    "airflow_m3h": eq.get("airflow_m3h"),
                    "cooling_kw": eq.get("cooling_kw"),
                    "water_m3h": eq.get("water_m3h"),
                    "esp_pa": eq.get("esp_pa"),
                    "power_kw": eq.get("power_kw"),
                    "curve_verified": eq["curve_verified"],
                    "sheet_refs": [eq["sheet_ref"]],
                    "quantity": 1,
                }
            else:
                duplicate_occurrences += 1
                existing = by_tag[tag]
                if eq["sheet_ref"] not in existing["sheet_refs"]:
                    existing["sheet_refs"].append(eq["sheet_ref"])
                # Verify consistent specs across repeated appearances (e.g. air sheet vs water sheet)
                for field in ("kind", "floor", "model", "airflow_m3h", "cooling_kw", "water_m3h", "esp_pa"):
                    if existing.get(field) != eq.get(field):
                        conflicts.append(
                            f"设备 {tag} 在不同图纸出现不一致参数 {field}: {existing.get(field)} vs {eq.get(field)}"
                        )

    require(not conflicts, "设备表跨图冲突：" + "; ".join(conflicts[:3]))
    items = [by_tag[k] for k in sorted(by_tag)]
    unverified_curves = [item["tag"] for item in items if not item["curve_verified"]]

    return {
        "unique_equipment_count": len(items),
        "deduplicated_cross_sheet_refs": duplicate_occurrences,
        "unverified_curve_tags": unverified_curves,
        "items": items,
    }


def build_sheet_index_and_diagrams(
    floor_results: list[dict[str, Any]],
    riser_summary: dict[str, Any],
) -> dict[str, Any]:
    """Generate same-version sheet index (strictly separate air & water per floor) and system diagrams."""
    sheets: list[dict[str, Any]] = []
    seen_numbers: set[str] = set()
    issues: list[str] = []

    for fr in floor_results:
        for sh in fr.get("sheets", []):
            num_id = sh["sheet_no"]
            require(num_id not in seen_numbers, f"图号重复：{num_id}")
            seen_numbers.add(num_id)
            discipline = sh["discipline"]
            require(
                discipline in ("supply_air", "chilled_water", "condenser_water", "plant_smoke", "schematic", "legend"),
                f"未知图面专业：{discipline}",
            )
            if sh.get("combined_air_and_water_plan") is True:
                issues.append(f"{num_id}: 严禁在正式平面目录中交付风、水合一综合平面图")
            sheets.append(
                {
                    "sheet_no": num_id,
                    "title": sh["title"],
                    "floor_id": fr["floor_id"],
                    "discipline": discipline,
                    "paper": sh.get("paper", "A1 landscape"),
                    "scale": sh.get("scale", "1:150"),
                    "native_dwg_status": sh.get("native_dwg_status", "planned_not_created"),
                }
            )

    diagrams = {
        "chilled_water_schematic": {
            "loop": "CHW",
            "risers": [k for k, v in riser_summary["risers"].items() if v["service"] == "CHW"],
            "isolated_from_cw": True,
        },
        "condenser_water_schematic": {
            "loop": "CW",
            "risers": [k for k, v in riser_summary["risers"].items() if v["service"] == "CW"],
            "isolated_from_chw": True,
        },
        "air_and_smoke_systems": {
            "floors_covered": [fr["floor_id"] for fr in floor_results],
            "smoke_floors": [fr["floor_id"] for fr in floor_results if fr["kind"] == "b1_smoke_control"],
        },
    }
    return {"sheet_count": len(sheets), "sheets": sheets, "system_diagrams": diagrams, "issues": issues}
