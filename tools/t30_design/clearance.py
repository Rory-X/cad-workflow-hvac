"""Categories 11 & 12: Ceiling clearance stackup check and Maintenance access verification."""

from typing import Any

from eng import require
from .common import closed_keys, envelope, num, short_id


def calc_ceiling_clearance(data: dict[str, Any]) -> dict[str, Any]:
    """Verify vertical ceiling plenum clearance and horizontal MEP separation including insulation & hangers."""
    closed_keys(data, ["basis_id", "sections"])
    basis_id = short_id(data["basis_id"], "净空核对依据")
    sections = data["sections"]
    require(isinstance(sections, list) and len(sections) >= 1, "至少需要一个剖面净空核对点")

    missing: list[str] = []
    issues: list[str] = []
    rows: list[dict[str, Any]] = []

    for sec in sections:
        closed_keys(
            sec,
            ["section_id"],
            [
                "floor_height_mm",
                "slab_thickness_mm",
                "beam_depth_mm",
                "ceiling_clear_height_mm",
                "duct_height_mm",
                "duct_insulation_mm",
                "crossing_pipe_od_mm",
                "pipe_insulation_mm",
                "hanger_allowance_mm",
                "min_gap_mm",
                "source_id",
            ],
        )
        sid = short_id(sec["section_id"], "剖面编号")
        req_fields = (
            "floor_height_mm",
            "beam_depth_mm",
            "ceiling_clear_height_mm",
            "duct_height_mm",
            "duct_insulation_mm",
            "hanger_allowance_mm",
            "min_gap_mm",
        )
        absent = [k for k in req_fields if sec.get(k) is None]
        if absent:
            missing.append(f"{sid}: 缺少结构/吊顶/保温净空参数 {absent}，严禁以裸风管代替实际净空")
            rows.append({"section_id": sid, "available_plenum_mm": None, "required_stack_mm": None, "margin_mm": None})
            continue

        fh = num(sec["floor_height_mm"], f"{sid} 层高", 2000.0, 20000.0)
        beam = num(sec["beam_depth_mm"], f"{sid} 主梁高(含板)", 100.0, 3000.0)
        ceil_h = num(sec["ceiling_clear_height_mm"], f"{sid} 吊顶净高", 1800.0, 18000.0)
        avail_plenum = fh - beam - ceil_h

        dh = num(sec["duct_height_mm"], f"{sid} 风管净高", 50.0, 5000.0)
        di = num(sec["duct_insulation_mm"], f"{sid} 风管保温厚", 0.0, 300.0, allow_zero=True)
        hanger = num(sec["hanger_allowance_mm"], f"{sid} 支吊架及坡度余量", 0.0, 500.0, allow_zero=True)
        gap = num(sec["min_gap_mm"], f"{sid} 最小净距", 0.0, 500.0, allow_zero=True)

        pipe_od = num(sec["crossing_pipe_od_mm"], f"{sid} 交叉水管外径", 0.0, 1000.0, allow_zero=True) if sec.get("crossing_pipe_od_mm") is not None else 0.0
        pi = num(sec["pipe_insulation_mm"], f"{sid} 水管保温", 0.0, 200.0, allow_zero=True) if sec.get("pipe_insulation_mm") is not None else 0.0
        if pipe_od > 0 and sec.get("pipe_insulation_mm") is None:
            missing.append(f"{sid}: 存在交叉水管但缺少水管保温厚度 pipe_insulation_mm")
            rows.append({"section_id": sid, "available_plenum_mm": avail_plenum, "required_stack_mm": None, "margin_mm": None})
            continue

        pipe_total = (pipe_od + 2.0 * pi + gap) if pipe_od > 0 else 0.0
        req_stack = (dh + 2.0 * di) + pipe_total + hanger + gap
        margin = round(avail_plenum - req_stack, 2)
        ok = margin >= 0.0
        if not ok:
            issues.append(f"{sid}: 梁底至吊顶净空 {avail_plenum} mm < 管线及保温支吊架叠高 {req_stack} mm (差 {margin} mm)")

        rows.append(
            {
                "section_id": sid,
                "available_plenum_mm": round(avail_plenum, 2),
                "required_stack_mm": round(req_stack, 2),
                "margin_mm": margin,
                "clearance_ok": ok,
            }
        )

    status = "pending_missing_data" if missing else ("ok" if not issues else "failed_check")
    return envelope(
        category="ceiling_clearance",
        status=status,
        formula="Available = Floor_H - Beam_depth - Ceiling_H; Required = (Duct_H + 2*D_ins) + (Pipe_OD + 2*P_ins + gap) + Hanger + gap",
        input_source={"basis_id": basis_id},
        units={"length": "mm"},
        tolerance="净空裕量 >= 0 mm",
        missing=missing,
        issues=issues,
        result={"sections": rows},
        scope="基于楼层净高、梁底、风/水管含保温外包络及支吊架叠加校核；缺建筑梁高或保温参数时不假定净空通过。",
    )


def calc_maintenance_access(data: dict[str, Any]) -> dict[str, Any]:
    """Verify equipment/plant-room maintenance access, coil-pull clearance, drainage, and access doors."""
    closed_keys(data, ["basis_id", "units"])
    basis_id = short_id(data["basis_id"], "检修核对依据")
    units = data["units"]
    require(isinstance(units, list) and len(units) >= 1, "至少需要一个设备检修校核单元")

    missing: list[str] = []
    issues: list[str] = []
    rows: list[dict[str, Any]] = []

    for u in units:
        closed_keys(
            u,
            ["unit_id"],
            [
                "unit_dims_mm",
                "required_pull_clearance_mm",
                "available_bay_mm",
                "access_door_mm",
                "min_access_door_mm",
                "floor_drain_confirmed",
                "acoustic_isolation_confirmed",
                "source_id",
            ],
        )
        uid = short_id(u["unit_id"], "设备编号")
        req_fields = ("unit_dims_mm", "required_pull_clearance_mm", "available_bay_mm")
        absent = [k for k in req_fields if u.get(k) is None]
        if absent:
            missing.append(f"{uid}: 缺少设备外形或检修净距数据 {absent}")
            rows.append({"unit_id": uid, "access_ok": None})
            continue

        ud = u["unit_dims_mm"]
        rc = u["required_pull_clearance_mm"]
        ab = u["available_bay_mm"]
        require(
            all(isinstance(vec, list) and len(vec) == 3 for vec in (ud, rc, ab)),
            f"{uid}: 外形、检修预留及可用空间须为 [L, W, H] mm",
        )
        ud_v = [num(x, f"{uid} 机身尺寸") for x in ud]
        rc_v = [num(x, f"{uid} 抽管/检修增量", 0.0, 20000.0, allow_zero=True) for x in rc]
        ab_v = [num(x, f"{uid} 可用空间尺寸") for x in ab]

        needed_v = [round(a + b, 2) for a, b in zip(ud_v, rc_v, strict=True)]
        margins = [round(avail - need, 2) for avail, need in zip(ab_v, needed_v, strict=True)]
        bay_ok = all(m >= 0.0 for m in margins)
        if not bay_ok:
            issues.append(f"{uid}: 含检修面所需包络 {needed_v} mm 超出可用空间 {ab_v} mm")

        door_ok = True
        if u.get("access_door_mm") is None or u.get("min_access_door_mm") is None:
            missing.append(f"{uid}: 缺少吊顶检修口尺寸 access_door_mm 或最小要求 min_access_door_mm")
            door_ok = None
        else:
            ad = [num(x, f"{uid} 检修口尺寸") for x in u["access_door_mm"]]
            md = [num(x, f"{uid} 最小检修口") for x in u["min_access_door_mm"]]
            require(len(ad) == 2 and len(md) == 2, f"{uid} 检修口尺寸须为 [W, L] mm")
            door_ok = ad[0] >= md[0] and ad[1] >= md[1]
            if not door_ok:
                issues.append(f"{uid}: 检修口 {ad} mm 小于最小要求 {md} mm")

        if u.get("floor_drain_confirmed") is not True:
            missing.append(f"{uid}: 设备间/接水盘排水条件 (floor_drain_confirmed) 未确认")
        if u.get("acoustic_isolation_confirmed") is not True:
            missing.append(f"{uid}: 隔声/减振条件 (acoustic_isolation_confirmed) 未确认")

        rows.append(
            {
                "unit_id": uid,
                "required_envelope_mm": needed_v,
                "available_bay_mm": ab_v,
                "axis_margins_mm": margins,
                "bay_ok": bay_ok,
                "door_ok": door_ok,
            }
        )

    status = "pending_missing_data" if missing else ("ok" if not issues else "failed_check")
    return envelope(
        category="maintenance_access",
        status=status,
        formula="Required_Envelope = Unit_Dims + Pull_Service_Clearance <= Available_Bay; Access_Door >= Min_Door",
        input_source={"basis_id": basis_id},
        units={"length": "mm"},
        tolerance="各向检修裕量 >= 0 mm; 排水与隔声显式确认",
        missing=missing,
        issues=issues,
        result={"units": rows},
        scope="核对设备抽管/拆滤网检修包络、检修口尺寸、排水与隔声确认；缺建筑确认项标待核。",
    )
