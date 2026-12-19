"""Category 10: Valve and damper sizing, Kv / pressure drop, control authority, and fire-smoke linkage."""

import math
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def calc_valve_selection(data: dict[str, Any]) -> dict[str, Any]:
    """Check hydronic control/balancing/isolation valves and air fire/smoke dampers.

    For water control valves: ΔP_valve_pa = 100000 * SG * (Q_m3h / Kv)^2; authority a = ΔP_v / (ΔP_v + ΔP_branch).
    Refuses or marks pending when Kv/ΔP or controlled branch ΔP is missing.
    """
    closed_keys(data, ["basis_id", "valves"])
    basis_id = short_id(data["basis_id"], "阀件校核依据")
    valves = data["valves"]
    require(isinstance(valves, list) and len(valves) >= 1, "至少需要一个阀件条目")

    missing: list[str] = []
    issues: list[str] = []
    rows: list[dict[str, Any]] = []

    for v in valves:
        closed_keys(
            v,
            ["valve_id", "kind"],
            [
                "source_id",
                "flow_m3h",
                "kv",
                "dp_pa",
                "specific_gravity",
                "controlled_branch_dp_pa",
                "authority_min",
                "authority_max",
                "rating_c",
                "linkage",
            ],
        )
        vid = short_id(v["valve_id"], "阀件编号")
        kind = v["kind"]
        require(
            kind in ("control_valve", "balancing_valve", "isolation_valve", "check_valve", "fire_damper", "smoke_damper"),
            f"未知阀件类型：{kind}",
        )

        if kind == "control_valve":
            if v.get("source_id") is None or v.get("flow_m3h") is None or (v.get("kv") is None and v.get("dp_pa") is None):
                missing.append(f"{vid}: 控制阀缺少 source_id、flow_m3h 或 kv/dp_pa")
                rows.append({"valve_id": vid, "kind": kind, "status": "pending"})
                continue
            short_id(v["source_id"], f"{vid} 阀门样本")
            q = num(v["flow_m3h"], f"{vid} 设计流量 m³/h")
            sg = num(v.get("specific_gravity", 1.0), f"{vid} 相对密度", 0.5, 1.5)
            if v.get("kv") is not None:
                kv = num(v["kv"], f"{vid} Kv")
                dp_pa = round(100000.0 * sg * (q / kv) ** 2, 3)
            else:
                dp_pa = num(v["dp_pa"], f"{vid} 全开压降 Pa")
                kv = round(q * math.sqrt(sg * 100000.0 / dp_pa), 4)

            branch_dp = v.get("controlled_branch_dp_pa")
            if branch_dp is None:
                missing.append(f"{vid}: 缺少被控支路不含调节阀阻力 controlled_branch_dp_pa，无法核阀权度")
                rows.append({"valve_id": vid, "kind": kind, "kv": kv, "dp_pa": dp_pa, "authority": None})
                continue
            b_dp = num(branch_dp, f"{vid} 被控支路压降 Pa", 0.0, 1e7)
            authority = round(dp_pa / (dp_pa + b_dp), 4)
            a_min = num(v.get("authority_min", 0.3), "最小阀权度", 0.05, 0.99)
            a_max = num(v.get("authority_max", 0.7), "最大阀权度", 0.1, 1.0)
            ok = a_min <= authority <= a_max
            if not ok:
                issues.append(f"{vid}: 阀权度 {authority} 超出目标范围 [{a_min}, {a_max}]")
            rows.append(
                {
                    "valve_id": vid,
                    "kind": kind,
                    "flow_m3h": q,
                    "kv": kv,
                    "dp_pa": dp_pa,
                    "controlled_branch_dp_pa": b_dp,
                    "authority": authority,
                    "ok": ok,
                }
            )
        elif kind in ("balancing_valve", "isolation_valve", "check_valve"):
            if v.get("source_id") is None or v.get("dp_pa") is None:
                missing.append(f"{vid}: {kind} 缺少 source_id 或压降 dp_pa")
                rows.append({"valve_id": vid, "kind": kind, "status": "pending"})
                continue
            short_id(v["source_id"], f"{vid} 样本")
            dp_pa = num(v["dp_pa"], f"{vid} 压降 Pa", 0.0, 1e6, allow_zero=True)
            rows.append({"valve_id": vid, "kind": kind, "dp_pa": dp_pa, "ok": True})
        else:
            # fire_damper (70°C) or smoke_damper (280°C)
            if v.get("rating_c") is None or v.get("linkage") is None or v.get("source_id") is None:
                missing.append(f"{vid}: 防火/排烟阀缺少熔断温度 rating_c、连锁要求 linkage 或 source_id")
                rows.append({"valve_id": vid, "kind": kind, "status": "pending"})
                continue
            short_id(v["source_id"], f"{vid} 消防依据")
            rating = int(num(v["rating_c"], f"{vid} 动作温度 °C", 50.0, 400.0))
            expected = 70 if kind == "fire_damper" else 280
            ok = rating == expected
            if not ok:
                issues.append(f"{vid}: {kind} 动作温度 {rating}°C 与规范预期 {expected}°C 不符")
            rows.append({"valve_id": vid, "kind": kind, "rating_c": rating, "linkage": v["linkage"], "ok": ok})

    status = "pending_missing_data" if missing else ("ok" if not issues else "failed_check")
    return envelope(
        category="valve_selection",
        status=status,
        formula="ΔP_valve = 100000 * SG * (Q / Kv)^2; Authority a = ΔP_valve / (ΔP_valve + ΔP_branch)",
        input_source={"basis_id": basis_id},
        units={"flow": "m³/h", "pressure": "Pa", "kv": "m³/h @ 1 bar", "temp": "°C"},
        tolerance="阀权度 0.30 <= a <= 0.70 (或指定限值); 防火阀 70°C / 排烟防火阀 280°C",
        missing=missing,
        issues=issues,
        result={"valves": rows},
        scope="核对水阀 Kv/压降/阀权度及防火排烟阀动作温度；缺样本资料不填零。",
    )
