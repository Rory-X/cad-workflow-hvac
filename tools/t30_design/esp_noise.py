"""Categories 4 & 5: External Static Pressure (ESP) margin check and Acoustic Noise check."""

import math
from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def calc_esp_check(data: dict[str, Any]) -> dict[str, Any]:
    """Verify equipment available ESP against worst-case complete full-path loss at the SAME operating point."""
    closed_keys(
        data,
        ["basis_id", "operating_m3h", "pressure_basis", "paths"],
        ["available_esp_pa", "equipment_source_id", "equipment_airflow_m3h"],
    )
    basis_id = short_id(data["basis_id"], "余压校核依据")
    require(
        data["pressure_basis"] == "external_total_loss_equivalent",
        "pressure_basis 必须为 external_total_loss_equivalent，不可混用全压/静压/电机功率",
    )
    op_q = num(data["operating_m3h"], "系统运行风量")
    paths = data["paths"]
    require(isinstance(paths, list) and len(paths) >= 1, "至少需要一条路径")

    missing: list[str] = []
    issues: list[str] = []
    complete_losses: list[float] = []
    known_partials: list[float] = []

    for p in paths:
        closed_keys(p, ["path_id"], ["full_path_pa", "known_partial_pa"])
        pid = short_id(p["path_id"], "路径编号")
        kp = p.get("known_partial_pa")
        if kp is not None:
            known_partials.append(num(kp, f"{pid} 已知损失", 0.0, 1e5, allow_zero=True))
        fp = p.get("full_path_pa")
        if fp is None:
            missing.append(f"路径 {pid}: 完整路径总阻力缺失")
        else:
            complete_losses.append(num(fp, f"{pid} 完整路径总阻力", 0.0, 1e5, allow_zero=True))

    avail = data.get("available_esp_pa")
    eq_src = data.get("equipment_source_id")
    eq_q = data.get("equipment_airflow_m3h")

    if avail is None or eq_src is None or eq_q is None:
        if avail is None or eq_src is None:
            missing.append("缺少同工况同风量下的机组可用机外静压 available_esp_pa 或 equipment_source_id")
        if eq_q is None:
            missing.append("缺少设备静压对应的样本风量 equipment_airflow_m3h，禁止跨风量套用机外静压")
        avail_pa = None
    else:
        short_id(eq_src, "设备静压曲线来源")
        avail_pa = num(avail, "可用机外静压", 0.0, 1e5)
        eq_q_val = num(eq_q, "样本风量")
        require(
            abs(eq_q_val - op_q) <= 1e-4,
            f"样本风量 ({eq_q_val} m³/h) 与运行风量 ({op_q} m³/h) 不一致，禁止跨工况套用静压",
        )

    required_pa = max(complete_losses) if len(complete_losses) == len(paths) else None
    margin_pa = None
    esp_ok = None

    if avail_pa is not None and known_partials:
        max_known = max(known_partials)
        if max_known > avail_pa:
            issues.append(f"已知部分阻力 ({max_known} Pa) 已超过可用机外静压 ({avail_pa} Pa)")

    if avail_pa is not None and required_pa is not None:
        margin_pa = round(avail_pa - required_pa, 4)
        esp_ok = margin_pa >= 0
        if not esp_ok:
            issues.append(f"余压不足：可用 {avail_pa} Pa < 最不利路径要求 {required_pa} Pa (差 {margin_pa} Pa)")

    status = "pending_missing_data" if missing else ("ok" if esp_ok else "failed_check")
    return envelope(
        category="esp_check",
        status=status,
        formula="Margin_Pa = Available_ESP_Pa(same Q, same basis) - max(Complete_Path_Loss_Pa)",
        input_source={"basis_id": basis_id, "equipment_source_id": eq_src},
        units={"pressure": "Pa", "airflow": "m³/h"},
        tolerance="余压裕量 >= 0 Pa (无负裕量)",
        missing=missing,
        issues=issues,
        result={
            "operating_m3h": op_q,
            "available_esp_pa": avail_pa,
            "required_worst_pa": required_pa,
            "margin_pa": margin_pa,
            "esp_sufficient": esp_ok,
        },
        scope="仅在所有路径完整且设备同风量可用静压有据时给出裕量；缺项不补零。",
    )


def calc_noise_check(data: dict[str, Any]) -> dict[str, Any]:
    """Evaluate combined room noise level via logarithmic summation against room limit."""
    closed_keys(data, ["basis_id", "room_id", "max_noise_dba", "sources"], ["attenuations_db"])
    basis_id = short_id(data["basis_id"], "噪声校核依据")
    room_id = short_id(data["room_id"], "房号")
    limit_dba = num(data["max_noise_dba"], "室内噪声限值 dB(A)", 15.0, 100.0)
    sources = data["sources"]
    require(isinstance(sources, list) and len(sources) >= 1, "至少需要一个噪声源")

    attens = data.get("attenuations_db") or []
    total_atten = 0.0
    missing: list[str] = []
    issues: list[str] = []

    for att in attens:
        closed_keys(att, ["name", "source_id"], ["db"])
        short_id(att["source_id"], "消声/衰减依据")
        if att.get("db") is None:
            missing.append(f"衰减项 {att['name']}: 缺少消声量 dB")
        else:
            total_atten += num(att["db"], f"{att['name']} 衰减量", 0.0, 60.0, allow_zero=True)

    source_levels: list[float] = []
    source_rows: list[dict[str, Any]] = []
    for src in sources:
        closed_keys(src, ["source_name"], ["sound_dba", "source_id", "apply_attenuation"])
        sname = short_id(src["source_name"], "噪声源名称")
        if src.get("sound_dba") is None or src.get("source_id") is None:
            missing.append(f"噪声源 {sname}: 缺少厂家实测声压级 sound_dba 或 source_id")
            source_rows.append({"source_name": sname, "raw_dba": None, "net_dba": None})
            continue
        short_id(src["source_id"], f"{sname} 厂家数据来源")
        raw_db = num(src["sound_dba"], f"{sname} 噪声", 0.0, 130.0)
        apply_att = bool(src.get("apply_attenuation", True))
        net_db = round(max(0.0, raw_db - (total_atten if apply_att else 0.0)), 3)
        source_levels.append(net_db)
        source_rows.append({"source_name": sname, "raw_dba": raw_db, "net_dba": net_db})

    if missing or not source_levels:
        return envelope(
            category="noise_check",
            status="pending_missing_data",
            formula="L_total = 10 * log10(sum(10^(L_i_net / 10))); L_i_net = L_i_raw - sum(Atten_db)",
            input_source={"basis_id": basis_id, "room_id": room_id},
            units={"noise": "dB(A)"},
            tolerance="合并声压级 <= 房间限值 dB(A) (容差 0 dB)",
            missing=missing,
            issues=issues,
            result={
                "room_id": room_id,
                "max_noise_dba": limit_dba,
                "combined_noise_dba": None,
                "margin_dba": None,
                "noise_ok": None,
                "sources": source_rows,
            },
            scope="缺厂家噪声实测数据或消声依据时标记待补，绝不填零或默认通过。",
        )

    combined = round(10.0 * math.log10(math.fsum(10.0 ** (lvl / 10.0) for lvl in source_levels)), 3)
    margin = round(limit_dba - combined, 3)
    ok = combined <= limit_dba + 1e-6
    if not ok:
        issues.append(f"{room_id} 合成噪声 {combined} dB(A) 超过限值 {limit_dba} dB(A)")

    return envelope(
        category="noise_check",
        status="ok" if ok else "failed_check",
        formula="L_total = 10 * log10(sum(10^(L_i_net / 10))); L_i_net = L_i_raw - sum(Atten_db)",
        input_source={"basis_id": basis_id, "room_id": room_id},
        units={"noise": "dB(A)"},
        tolerance="合并声压级 <= 房间限值 dB(A)",
        missing=missing,
        issues=issues,
        result={
            "room_id": room_id,
            "max_noise_dba": limit_dba,
            "total_attenuation_db": round(total_atten, 3),
            "combined_noise_dba": combined,
            "margin_dba": margin,
            "noise_ok": ok,
            "sources": source_rows,
        },
        scope="对数叠加室内各设备/末端噪声源；不含建筑隔声实测认证。",
    )
