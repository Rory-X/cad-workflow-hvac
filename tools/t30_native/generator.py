"""G04 Structured JSON -> T30 native network compiler, COM/command builder, and disk-reopen verifier."""

from __future__ import annotations

import contextvars
from copy import deepcopy
from decimal import Decimal, ROUND_CEILING
import math
from pathlib import Path
import re
import secrets
from typing import Any

from .model import (
    AIR_KINDS,
    SimHost,
    SimObject,
    T30_CLASSES,
    TOL,
    WATER_KINDS,
    endpoint_for,
    fingerprint,
    handle,
    load_sim_dwg,
    point_dist,
    require,
    save_sim_dwg,
    section_for,
)

DEFAULT_WIDTHS = [160, 200, 250, 320, 400, 500, 630, 800, 1000, 1250]


def _num(val: Any, name: str, lo: float = 0.0, hi: float = 1e6, allow_zero: bool = False) -> float:
    require(
        type(val) in (int, float)
        and math.isfinite(val)
        and (val >= lo if allow_zero else val > lo)
        and val <= hi,
        f"参数 {name} 数值缺失或超界: {val!r}",
    )
    return float(val)


def _xyz(pt: Any, default_z: float) -> list[float]:
    require(isinstance(pt, (list, tuple)) and len(pt) in (2, 3), f"无效坐标: {pt!r}")
    coords = [float(pt[0]), float(pt[1]), float(pt[2]) if len(pt) == 3 else float(default_z)]
    require(all(math.isfinite(c) and abs(c) < 1e10 for c in coords), f"坐标非有限数: {coords}")
    return [round(c, 4) for c in coords]


def _select_width(flow_m3h: float, limit_ms: float, height_mm: float, widths: list[int]) -> tuple[int, int, float]:
    area = Decimal(str(flow_m3h)) * Decimal("1000000") / (
        Decimal("3600") * Decimal(str(limit_ms)) * Decimal(str(height_mm))
    )
    min_w = int(area.to_integral_value(rounding=ROUND_CEILING))
    chosen = next((w for w in widths if w >= min_w), None)
    require(chosen is not None, f"风量 {flow_m3h} m³/h 在高 {height_mm} mm / 限速 {limit_ms} m/s 下所需宽度 {min_w} mm 超出候选档位")
    vel = round(1e6 * flow_m3h / (3600.0 * chosen * height_mm), 4)
    return chosen, min_w, vel


def _add(p: list[float], d: list[float], scale: float = 1.0) -> list[float]:
    return [round(p[i] + d[i] * scale, 4) for i in range(3)]


def _boxes_conflict(a_lo: list[float], a_hi: list[float], b_lo: list[float], b_hi: list[float], clearance: float) -> float | None:
    gaps = [max(0.0, a_lo[i] - b_hi[i], b_lo[i] - a_hi[i]) for i in range(3)]
    dist = math.hypot(*gaps)
    if dist < clearance - 1e-6:
        return round(dist, 4)
    return None


class _HandleAllocator:
    def __init__(self, start: int = 0x1000) -> None:
        self._cur = start

    def next(self) -> str:
        val = f"{self._cur:X}"
        self._cur += 1
        return val


def _validate_obstacles(obstacles: Any) -> list[dict[str, Any]]:
    if obstacles is None:
        return []
    require(isinstance(obstacles, list) and len(obstacles) <= 200, "障碍物列表格式异常")
    out = []
    for item in obstacles:
        require(isinstance(item, dict) and {"id", "min_mm", "max_mm"} <= set(item), "障碍物缺少 id/min_mm/max_mm")
        lo = _xyz(item["min_mm"], 0.0)
        hi = _xyz(item["max_mm"], 0.0)
        require(all(lo[i] < hi[i] for i in range(3)), f"障碍物 {item['id']} 盒尺寸非法")
        out.append({"id": str(item["id"]), "min_mm": lo, "max_mm": hi})
    return out


def _bbox_for_object(obj: dict[str, Any]) -> tuple[list[float], list[float]]:
    kind = obj["kind"]
    geom = obj["geometry"]
    if kind in ("duct", "flange", "reducer", "tee", "elbow", "flex"):
        pts = [v for v in geom.values() if isinstance(v, list) and len(v) == 3]
        if kind == "duct":
            w, h = section_for(obj, "1")
        elif kind in ("flange", "flex"):
            w, h = section_for(obj, "1")
        else:
            secs = [section_for(obj, s) for s in obj["ports"] if s in ("1", "2", "3")]
            w = max((s[0] for s in secs), default=400.0)
            h = max((s[1] for s in secs), default=200.0)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        zs = [p[2] for p in pts]
        pad = max(w, 100.0) / 2.0
        return [min(xs) - pad, min(ys) - pad, min(zs) - h / 2.0], [max(xs) + pad, max(ys) + pad, max(zs) + h / 2.0]
    if kind == "pipe":
        dn = float(obj["fields"].get("DNDiameter", 32.0))
        lo, hi = geom["lo"], geom["hi"]
        r = dn / 2.0
        return [lo[0] - r, lo[1] - r, lo[2] - r], [hi[0] + r, hi[1] + r, hi[2] + r]
    if kind == "fcu":
        p = geom["PT0"]
        return [p[0] - 650.0, p[1] - 250.0, p[2] - 120.0], [p[0] + 650.0, p[1] + 250.0, p[2] + 120.0]
    pts = [v for v in geom.values() if isinstance(v, list) and len(v) == 3]
    xs = [p[0] for p in pts] or [0.0]
    ys = [p[1] for p in pts] or [0.0]
    zs = [p[2] for p in pts] or [0.0]
    return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]


def compile_network(spec: dict[str, Any]) -> dict[str, Any]:
    """Compile structured HVAC JSON into an editable T30 native object network (zero plain-line spoofing)."""
    require(isinstance(spec, dict), "输入必须为 JSON 对象")
    zones = spec.get("zones")
    require(isinstance(zones, list) and len(zones) >= 1, "至少需要 1 个空调分区 (zones)")

    elev_z = _num(spec.get("elevation_mm", 3000.0), "elevation_mm", 500.0, 20000.0)
    fcu_z = _num(spec.get("fcu_z_mm", elev_z - 103.0), "fcu_z_mm", 500.0, 20000.0)
    term_z = _num(spec.get("terminal_z_mm", elev_z - 200.0), "terminal_z_mm", 500.0, 20000.0)
    main_ms = _num(spec.get("main_ms", 5.0), "main_ms", 0.5, 25.0)
    branch_ms = _num(spec.get("branch_ms", 3.0), "branch_ms", 0.5, 25.0)
    height_mm = int(_num(spec.get("height_mm", 200), "height_mm", 80, 2000))
    widths_raw = spec.get("widths_mm", DEFAULT_WIDTHS)
    require(
        isinstance(widths_raw, list)
        and len(widths_raw) >= 1
        and all(type(w) is int and 80 <= w <= 4000 for w in widths_raw)
        and widths_raw == sorted(set(widths_raw)),
        "widths_mm 须为严格递增整数毫米列表",
    )
    min_straight_mm = _num(spec.get("min_straight_mm", 100.0), "min_straight_mm", 20.0, 5000.0)
    clearance_mm = _num(spec.get("clearance_mm", 50.0), "clearance_mm", 0.0, 2000.0, allow_zero=True)
    obstacles = _validate_obstacles(spec.get("obstacles"))
    seed_start = int(spec.get("handle_seed", 0x2000))
    alloc = _HandleAllocator(seed_start)

    objects: dict[str, dict[str, Any]] = {}
    zone_reports: list[dict[str, Any]] = []
    seen_zones: set[str] = set()
    seen_rooms: set[str] = set()
    seen_terminals: set[str] = set()
    schedule_rows: list[dict[str, Any]] = []

    def put_obj(obj: SimObject) -> str:
        d = obj.to_dict()
        require(d["dxf_class"] in T30_CLASSES, f"禁止生成非标准原生类: {d['dxf_class']}")
        require(d["dxf_class"] != "Line", "严禁以普通 Line 冒充专业对象")
        objects[obj.handle] = d
        return obj.handle

    def link(h1: str, slot1: str, h2: str, slot2: str) -> None:
        objects[h1]["ports"][slot1] = h2
        objects[h2]["ports"][slot2] = h1

    for z_idx, zone in enumerate(zones):
        require(isinstance(zone, dict), "分区项必须为对象")
        zid = str(zone.get("id", "")).strip()
        require(bool(zid) and zid not in seen_zones, f"分区编号缺失或重复: {zid!r}")
        seen_zones.add(zid)

        fcu_tag = str(zone.get("fcu_tag", f"FCU-{zid}")).strip()
        require(bool(fcu_tag), f"分区 {zid} 缺少设备代号 fcu_tag")
        require("fcu_point_mm" in zone, f"分区 {zid} 缺少盘管坐标 fcu_point_mm")
        fcu_pt = _xyz(zone["fcu_point_mm"], fcu_z)
        axis_raw = zone.get("direction", [1, 0])
        require(
            isinstance(axis_raw, (list, tuple))
            and len(axis_raw) == 2
            and abs(math.hypot(axis_raw[0], axis_raw[1]) - 1.0) < 1e-6
            and (abs(axis_raw[0]) < 1e-6 or abs(axis_raw[1]) < 1e-6),
            f"分区 {zid} 主方向必须为正交单位向量",
        )
        u = [float(axis_raw[0]), float(axis_raw[1]), 0.0]
        # Orthogonal right-hand lateral vector in XY plane
        v_lat = [-u[1], u[0], 0.0]

        rooms = zone.get("rooms")
        require(isinstance(rooms, list) and len(rooms) >= 1, f"分区 {zid} 至少需要 1 个房间")

        # Collect terminals in explicit or coordinate order along main axis
        flat_terminals: list[dict[str, Any]] = []
        for r in rooms:
            require(isinstance(r, dict), "房间项必须为对象")
            rid = str(r.get("id", "")).strip()
            require(bool(rid) and rid not in seen_rooms, f"房号缺失或重复: {rid!r}")
            seen_rooms.add(rid)
            r_terms = r.get("terminals")
            require(isinstance(r_terms, list) and len(r_terms) >= 1, f"房间 {rid} 缺少末端风口 terminals")
            for t_idx, t in enumerate(r_terms):
                require(isinstance(t, dict), "末端项必须为对象")
                tid = str(t.get("id", f"{rid}-T{t_idx + 1}")).strip()
                require(tid not in seen_terminals, f"末端编号重复: {tid}")
                seen_terminals.add(tid)
                t_pt = _xyz(t.get("point_mm"), term_z)
                q = _num(t.get("flow_m3h"), f"{tid}.flow_m3h", 0.0, 50000.0)
                proj = (t_pt[0] - fcu_pt[0]) * u[0] + (t_pt[1] - fcu_pt[1]) * u[1]
                lat = (t_pt[0] - fcu_pt[0]) * v_lat[0] + (t_pt[1] - fcu_pt[1]) * v_lat[1]
                require(proj > 800.0, f"末端 {tid} 位于盘管后方或距盘管过近 (proj={proj} mm)")
                flat_terminals.append(
                    {
                        "id": tid,
                        "room": rid,
                        "point_mm": t_pt,
                        "flow_m3h": q,
                        "proj": round(proj, 4),
                        "lat": round(lat, 4),
                    }
                )

        # Sort terminals deterministically along trunk axis (and lateral tie-break) so input order variation yields valid identical topology!
        ordered_terms = sorted(flat_terminals, key=lambda x: (x["proj"], abs(x["lat"]), x["id"]))
        total_flow = round(math.fsum(t["flow_m3h"] for t in ordered_terms), 4)

        # Ensure adjacent sequential 3-port tee takeoffs have sufficient axial spacing along the trunk
        for a, b in zip(ordered_terms, ordered_terms[1:]):
            require(
                abs(b["proj"] - a["proj"]) >= 400.0,
                f"末端 {a['id']} 与 {b['id']} 沿干管轴向间距不足 ({abs(b['proj'] - a['proj']):.1f} mm < 400.0 mm)，无法连续布置三通",
            )

        # Create FCU + flange + flex + flange + S0 collar
        fcu_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHEQUIPMENT",
                object_name=T30_CLASSES["TCH_DBHEQUIPMENT"],
                layer="DUCT-送风设备",
                kind="fcu",
                fields={"RUNTIME": 8, "R2": 1300.0, "R3": 120.0, "S3": "送风", "S4": "风机盘管", "S5": fcu_tag},
                geometry={"PT0": fcu_pt, "PT1": _add(fcu_pt, u, 350.0)},
                extra={"zone": zid},
            )
        )
        fl0_pt = _add([fcu_pt[0], fcu_pt[1], elev_z], u, 350.0)
        fl0_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHFITTING",
                object_name=T30_CLASSES["TCH_DBHFITTING"],
                layer="DUCT-送风法兰",
                kind="flange",
                fields={"RUNTIME": 9, "R2": 1300.0, "R3": 120.0, "S3": "送风"},
                geometry={"PT0": fl0_pt, "PT2": _add(fl0_pt, u, 0.2)},
                extra={"zone": zid},
            )
        )
        flex_start = _add(fl0_pt, u, 0.2)
        flex_end = _add(flex_start, u, 200.0)
        flex_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHEQUIPMENT",
                object_name=T30_CLASSES["TCH_DBHEQUIPMENT"],
                layer="DUCT-送风设备",
                kind="flex",
                fields={"RUNTIME": 6, "R2": 1300.0, "R3": 120.0, "S3": "送风", "S4": "柔性风管", "S5": "柔性风管"},
                geometry={"PT0": flex_start, "PT2": flex_end},
                extra={"zone": zid},
            )
        )
        fl1_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHFITTING",
                object_name=T30_CLASSES["TCH_DBHFITTING"],
                layer="DUCT-送风法兰",
                kind="flange",
                fields={"RUNTIME": 9, "R2": 1300.0, "R3": 120.0, "S3": "送风"},
                geometry={"PT0": flex_end, "PT2": _add(flex_end, u, 0.2)},
                extra={"zone": zid},
            )
        )
        s0_start = _add(flex_end, u, 0.2)
        s0_end = _add(s0_start, u, 200.0)
        s0_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHVACDUCT",
                object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                layer="DUCT-送风管",
                kind="duct",
                fields={"RUNTIME": 1, "R2": 1300.0, "R3": 120.0, "R27": total_flow, "S3": "送风", "S18": "SF"},
                geometry={"START": s0_start, "END": s0_end},
                extra={"zone": zid, "tag": f"{zid}-S0", "locked_collar": True},
            )
        )
        link(fcu_h, "4", fl0_h, "1")
        link(fl0_h, "2", flex_h, "1")
        link(flex_h, "2", fl1_h, "1")
        link(fl1_h, "2", s0_h, "1")

        # Main trunk starts after collar + reducer
        first_w, _, _ = _select_width(
            total_flow, main_ms if len(ordered_terms) > 1 else branch_ms, height_mm, widths_raw
        )
        fl2_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHFITTING",
                object_name=T30_CLASSES["TCH_DBHFITTING"],
                layer="DUCT-送风法兰",
                kind="flange",
                fields={"RUNTIME": 9, "R2": 1300.0, "R3": 120.0, "S3": "送风"},
                geometry={"PT0": s0_end, "PT2": _add(s0_end, u, 0.2)},
                extra={"zone": zid},
            )
        )
        red0_start = _add(s0_end, u, 0.2)
        red0_len = round(max(200.0, abs(1300.0 - first_w) * math.sqrt(3) / 2.0), 4)
        red0_end = _add(red0_start, u, red0_len)
        red0_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHFITTING",
                object_name=T30_CLASSES["TCH_DBHFITTING"],
                layer="DUCT-送风管件",
                kind="reducer",
                fields={
                    "RUNTIME": 4,
                    "R5": 1300.0,
                    "R6": 120.0,
                    "R7": float(first_w),
                    "R8": float(height_mm),
                    "R28": red0_len,
                    "S3": "送风",
                },
                geometry={"PT0": red0_start, "PT2": red0_end},
                extra={"zone": zid},
            )
        )
        fl3_h = put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_DBHFITTING",
                object_name=T30_CLASSES["TCH_DBHFITTING"],
                layer="DUCT-送风法兰",
                kind="flange",
                fields={"RUNTIME": 9, "R2": float(first_w), "R3": float(height_mm), "S3": "送风"},
                geometry={"PT0": red0_end, "PT2": _add(red0_end, u, 0.2)},
                extra={"zone": zid},
            )
        )
        link(s0_h, "2", fl2_h, "1")
        link(fl2_h, "2", red0_h, "1")
        link(red0_h, "2", fl3_h, "1")

        cur_upstream_h = fl3_h
        cur_upstream_slot = "2"
        cur_pt = _add(red0_end, u, 0.2)
        cur_proj = (cur_pt[0] - fcu_pt[0]) * u[0] + (cur_pt[1] - fcu_pt[1]) * u[1]
        cur_w = first_w

        zone_ducts: list[str] = [s0_h]
        zone_terminals: list[str] = []

        for idx, term in enumerate(ordered_terms):
            rem_flow = round(math.fsum(t["flow_m3h"] for t in ordered_terms[idx:]), 4)
            is_last = idx == len(ordered_terms) - 1
            if not is_last:
                seg_w, _, _ = _select_width(rem_flow, main_ms, height_mm, widths_raw)
                br_w, _, _ = _select_width(term["flow_m3h"], branch_ms, height_mm, widths_raw)
                # Ensure branch takeoff fits in tee (branch <= main width or adjust main)
                if br_w > seg_w:
                    seg_w = next((w for w in widths_raw if w >= br_w), seg_w)
                # Insert reducer if width changes from cur_w
                if seg_w != cur_w:
                    fl_a = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHFITTING",
                            object_name=T30_CLASSES["TCH_DBHFITTING"],
                            layer="DUCT-送风法兰",
                            kind="flange",
                            fields={"RUNTIME": 9, "R2": float(cur_w), "R3": float(height_mm), "S3": "送风"},
                            geometry={"PT0": cur_pt, "PT2": _add(cur_pt, u, 0.2)},
                            extra={"zone": zid},
                        )
                    )
                    # Wait: connect cur_upstream_h directly to reducer if cur_upstream_h is flange, else via flange!
                    # Actually cur_upstream_h is already a flange or duct end; if it's a flange we place a short duct or connect if duct
                    if objects[cur_upstream_h]["kind"] == "flange":
                        # Need a straight duct before reducer; check space
                        seg_len = round((term["proj"] - br_w) - cur_proj, 4)
                        r_len = round(max(200.0, abs(cur_w - seg_w) * math.sqrt(3) / 2.0), 4)
                        # Place duct first for half the gap if enough, else reject
                        pre_len = round(max(min_straight_mm, (seg_len - r_len) * 0.4), 4)
                        require(seg_len - pre_len - r_len >= min_straight_mm, f"分区 {zid} 末端 {term['id']} 前直段不足 {min_straight_mm} mm")
                        d_pre_end = _add(cur_pt, u, pre_len)
                        d_pre_h = put_obj(
                            SimObject(
                                handle=alloc.next(),
                                dxf_class="TCH_DBHVACDUCT",
                                object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                                layer="DUCT-送风管",
                                kind="duct",
                                fields={"RUNTIME": 1, "R2": float(cur_w), "R3": float(height_mm), "R27": rem_flow, "S3": "送风", "S18": "SF"},
                                geometry={"START": cur_pt, "END": d_pre_end},
                                extra={"zone": zid, "tag": f"{zid}-S{idx + 1}a"},
                            )
                        )
                        zone_ducts.append(d_pre_h)
                        link(cur_upstream_h, cur_upstream_slot, d_pre_h, "1")
                        fl_a_pt = _add(d_pre_end, u, 0.2)
                        objects[fl_a]["geometry"] = {"PT0": d_pre_end, "PT2": fl_a_pt}
                        link(d_pre_h, "2", fl_a, "1")
                        red_start = fl_a_pt
                    else:
                        red_start = _add(cur_pt, u, 0.2)
                        objects[fl_a]["geometry"] = {"PT0": cur_pt, "PT2": red_start}
                        link(cur_upstream_h, cur_upstream_slot, fl_a, "1")
                        r_len = round(max(200.0, abs(cur_w - seg_w) * math.sqrt(3) / 2.0), 4)

                    red_end = _add(red_start, u, r_len)
                    red_h = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHFITTING",
                            object_name=T30_CLASSES["TCH_DBHFITTING"],
                            layer="DUCT-送风管件",
                            kind="reducer",
                            fields={
                                "RUNTIME": 4,
                                "R5": float(cur_w),
                                "R6": float(height_mm),
                                "R7": float(seg_w),
                                "R8": float(height_mm),
                                "R28": r_len,
                                "S3": "送风",
                            },
                            geometry={"PT0": red_start, "PT2": red_end},
                            extra={"zone": zid},
                        )
                    )
                    fl_b_end = _add(red_end, u, 0.2)
                    fl_b = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHFITTING",
                            object_name=T30_CLASSES["TCH_DBHFITTING"],
                            layer="DUCT-送风法兰",
                            kind="flange",
                            fields={"RUNTIME": 9, "R2": float(seg_w), "R3": float(height_mm), "S3": "送风"},
                            geometry={"PT0": red_end, "PT2": fl_b_end},
                            extra={"zone": zid},
                        )
                    )
                    link(fl_a, "2", red_h, "1")
                    link(red_h, "2", fl_b, "1")
                    cur_upstream_h = fl_b
                    cur_upstream_slot = "2"
                    cur_pt = fl_b_end
                    cur_proj = (cur_pt[0] - fcu_pt[0]) * u[0] + (cur_pt[1] - fcu_pt[1]) * u[1]
                    cur_w = seg_w

                # Main straight duct to tee at term["proj"]
                tee_center_proj = term["proj"]
                tee_pt0_proj = tee_center_proj - br_w
                duct_len = round(tee_pt0_proj - cur_proj - 0.2, 4)
                require(duct_len >= min_straight_mm, f"分区 {zid} 主干段 S{idx + 1} 长度 {duct_len} mm 小于最小直段 {min_straight_mm} mm")
                duct_end = _add(cur_pt, u, duct_len)
                main_duct_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHVACDUCT",
                        object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                        layer="DUCT-送风管",
                        kind="duct",
                        fields={"RUNTIME": 1, "R2": float(seg_w), "R3": float(height_mm), "R27": rem_flow, "S3": "送风", "S18": "SF"},
                        geometry={"START": cur_pt, "END": duct_end},
                        extra={"zone": zid, "tag": f"{zid}-S{idx + 1}"},
                    )
                )
                zone_ducts.append(main_duct_h)
                link(cur_upstream_h, cur_upstream_slot, main_duct_h, "1")

                fl_t1_end = _add(duct_end, u, 0.2)
                fl_t1 = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风法兰",
                        kind="flange",
                        fields={"RUNTIME": 9, "R2": float(seg_w), "R3": float(height_mm), "S3": "送风"},
                        geometry={"PT0": duct_end, "PT2": fl_t1_end},
                        extra={"zone": zid},
                    )
                )
                link(main_duct_h, "2", fl_t1, "1")

                # Tee center & ports
                tee_center = _add(fl_t1_end, u, float(br_w))
                tee_pt2 = _add(tee_center, u, float(br_w))
                lat_sign = 1.0 if term["lat"] >= 0 else -1.0
                branch_dir = [v_lat[0] * lat_sign, v_lat[1] * lat_sign, 0.0]
                tee_branch_len = max(float(br_w), seg_w / 2.0 + 100.0)
                tee_pt3 = _add(tee_center, branch_dir, tee_branch_len)
                tee_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风管件",
                        kind="tee",
                        fields={
                            "RUNTIME": 5,
                            "R3": float(height_mm),
                            "R5": float(seg_w),
                            "R7": float(seg_w),
                            "R9": float(br_w),
                            "R10": float(height_mm),
                            "S3": "送风",
                        },
                        geometry={"PT0": fl_t1_end, "PT1": tee_center, "PT2": tee_pt2, "PT3": tee_pt3},
                        extra={"zone": zid},
                    )
                )
                link(fl_t1, "2", tee_h, "1")

                fl_t2_end = _add(tee_pt2, u, 0.2)
                fl_t2 = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风法兰",
                        kind="flange",
                        fields={"RUNTIME": 9, "R2": float(seg_w), "R3": float(height_mm), "S3": "送风"},
                        geometry={"PT0": tee_pt2, "PT2": fl_t2_end},
                        extra={"zone": zid},
                    )
                )
                link(tee_h, "2", fl_t2, "1")

                fl_t3_end = _add(tee_pt3, branch_dir, 0.2)
                fl_t3 = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风法兰",
                        kind="flange",
                        fields={"RUNTIME": 9, "R2": float(br_w), "R3": float(height_mm), "S3": "送风"},
                        geometry={"PT0": tee_pt3, "PT2": fl_t3_end},
                        extra={"zone": zid},
                    )
                )
                link(tee_h, "3", fl_t3, "1")

                # Branch duct from fl_t3_end to terminal lateral coordinate (plus 200mm overhang past terminal)
                br_dist = abs(term["lat"]) - tee_branch_len - 0.2 + 200.0
                require(br_dist >= min_straight_mm, f"分区 {zid} 支管 {term['id']} 长度 {br_dist:.1f} mm 小于最小直段 {min_straight_mm} mm")
                br_end = _add(fl_t3_end, branch_dir, br_dist)
                br_duct_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHVACDUCT",
                        object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                        layer="DUCT-送风管",
                        kind="duct",
                        fields={"RUNTIME": 1, "R2": float(br_w), "R3": float(height_mm), "R27": term["flow_m3h"], "S3": "送风", "S18": "SF"},
                        geometry={"START": fl_t3_end, "END": br_end},
                        extra={"zone": zid, "tag": f"{zid}-B{idx + 1}"},
                    )
                )
                zone_ducts.append(br_duct_h)
                link(fl_t3, "2", br_duct_h, "1")

                term_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHEQUIPMENT",
                        object_name=T30_CLASSES["TCH_DBHEQUIPMENT"],
                        layer="DUCT-风口",
                        kind="terminal",
                        fields={"RUNTIME": 11, "R2": 200.0, "R3": 100.0, "R27": term["flow_m3h"], "R28": 200.0, "S3": "送风", "S4": "散流器", "S5": "方形散流器"},
                        geometry={"PT0": term["point_mm"]},
                        extra={"zone": zid, "room": term["room"], "terminal_id": term["id"], "duct_handle": br_duct_h},
                    )
                )
                zone_terminals.append(term_h)

                cur_upstream_h = fl_t2
                cur_upstream_slot = "2"
                cur_pt = fl_t2_end
                cur_proj = (cur_pt[0] - fcu_pt[0]) * u[0] + (cur_pt[1] - fcu_pt[1]) * u[1]
            else:
                # Last branch: straight trunk -> reducer (if needed) -> elbow -> terminal branch
                seg_w, _, _ = _select_width(rem_flow, branch_ms, height_mm, widths_raw)
                elbow_offset = seg_w + 50.2
                # Run trunk straight up to term["proj"] - elbow_offset
                if seg_w != cur_w:
                    r_len = round(max(200.0, abs(cur_w - seg_w) * math.sqrt(3) / 2.0), 4)
                    # Insert short main duct before reducer
                    avail = (term["proj"] - elbow_offset) - cur_proj
                    pre_len = round(max(min_straight_mm, (avail - r_len) * 0.45), 4)
                    require(avail - pre_len - r_len >= min_straight_mm, f"分区 {zid} 末支前直段不足 {min_straight_mm} mm")
                    d_pre_end = _add(cur_pt, u, pre_len)
                    d_pre_h = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHVACDUCT",
                            object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                            layer="DUCT-送风管",
                            kind="duct",
                            fields={"RUNTIME": 1, "R2": float(cur_w), "R3": float(height_mm), "R27": rem_flow, "S3": "送风", "S18": "SF"},
                            geometry={"START": cur_pt, "END": d_pre_end},
                            extra={"zone": zid, "tag": f"{zid}-S{idx + 1}a"},
                        )
                    )
                    zone_ducts.append(d_pre_h)
                    link(cur_upstream_h, cur_upstream_slot, d_pre_h, "1")
                    fl_a_end = _add(d_pre_end, u, 0.2)
                    fl_a = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHFITTING",
                            object_name=T30_CLASSES["TCH_DBHFITTING"],
                            layer="DUCT-送风法兰",
                            kind="flange",
                            fields={"RUNTIME": 9, "R2": float(cur_w), "R3": float(height_mm), "S3": "送风"},
                            geometry={"PT0": d_pre_end, "PT2": fl_a_end},
                            extra={"zone": zid},
                        )
                    )
                    link(d_pre_h, "2", fl_a, "1")
                    red_end = _add(fl_a_end, u, r_len)
                    red_h = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHFITTING",
                            object_name=T30_CLASSES["TCH_DBHFITTING"],
                            layer="DUCT-送风管件",
                            kind="reducer",
                            fields={
                                "RUNTIME": 4,
                                "R5": float(cur_w),
                                "R6": float(height_mm),
                                "R7": float(seg_w),
                                "R8": float(height_mm),
                                "R28": r_len,
                                "S3": "送风",
                            },
                            geometry={"PT0": fl_a_end, "PT2": red_end},
                            extra={"zone": zid},
                        )
                    )
                    fl_b_end = _add(red_end, u, 0.2)
                    fl_b = put_obj(
                        SimObject(
                            handle=alloc.next(),
                            dxf_class="TCH_DBHFITTING",
                            object_name=T30_CLASSES["TCH_DBHFITTING"],
                            layer="DUCT-送风法兰",
                            kind="flange",
                            fields={"RUNTIME": 9, "R2": float(seg_w), "R3": float(height_mm), "S3": "送风"},
                            geometry={"PT0": red_end, "PT2": fl_b_end},
                            extra={"zone": zid},
                        )
                    )
                    link(fl_a, "2", red_h, "1")
                    link(red_h, "2", fl_b, "1")
                    cur_upstream_h = fl_b
                    cur_upstream_slot = "2"
                    cur_pt = fl_b_end
                    cur_proj = (cur_pt[0] - fcu_pt[0]) * u[0] + (cur_pt[1] - fcu_pt[1]) * u[1]
                    cur_w = seg_w

                duct_len = round((term["proj"] - elbow_offset) - cur_proj - 0.2, 4)
                require(duct_len >= min_straight_mm, f"分区 {zid} 末段直管长度 {duct_len} mm 小于最小直段 {min_straight_mm} mm")
                duct_end = _add(cur_pt, u, duct_len)
                last_main_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHVACDUCT",
                        object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                        layer="DUCT-送风管",
                        kind="duct",
                        fields={"RUNTIME": 1, "R2": float(seg_w), "R3": float(height_mm), "R27": rem_flow, "S3": "送风", "S18": "SF"},
                        geometry={"START": cur_pt, "END": duct_end},
                        extra={"zone": zid, "tag": f"{zid}-S{idx + 1}"},
                    )
                )
                zone_ducts.append(last_main_h)
                link(cur_upstream_h, cur_upstream_slot, last_main_h, "1")

                fl_e1_end = _add(duct_end, u, 0.2)
                fl_e1 = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风法兰",
                        kind="flange",
                        fields={"RUNTIME": 9, "R2": float(seg_w), "R3": float(height_mm), "S3": "送风"},
                        geometry={"PT0": duct_end, "PT2": fl_e1_end},
                        extra={"zone": zid},
                    )
                )
                link(last_main_h, "2", fl_e1, "1")

                lat_sign = 1.0 if term["lat"] >= 0 else -1.0
                branch_dir = [v_lat[0] * lat_sign, v_lat[1] * lat_sign, 0.0]
                el_center = _add(fl_e1_end, u, elbow_offset)
                el_pt2 = _add(el_center, branch_dir, elbow_offset)
                el_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风管件",
                        kind="elbow",
                        fields={"RUNTIME": 2, "R3": float(height_mm), "R5": float(seg_w), "R7": float(seg_w), "R8": float(height_mm), "S3": "送风"},
                        geometry={"PT0": fl_e1_end, "PT1": el_center, "PT2": el_pt2},
                        extra={"zone": zid},
                    )
                )
                link(fl_e1, "2", el_h, "1")

                fl_e2_end = _add(el_pt2, branch_dir, 0.2)
                fl_e2 = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHFITTING",
                        object_name=T30_CLASSES["TCH_DBHFITTING"],
                        layer="DUCT-送风法兰",
                        kind="flange",
                        fields={"RUNTIME": 9, "R2": float(seg_w), "R3": float(height_mm), "S3": "送风"},
                        geometry={"PT0": el_pt2, "PT2": fl_e2_end},
                        extra={"zone": zid},
                    )
                )
                link(el_h, "2", fl_e2, "1")

                br_dist = abs(term["lat"]) - elbow_offset - 0.2 + 200.0
                require(br_dist >= min_straight_mm, f"分区 {zid} 末支长度 {br_dist:.1f} mm 小于最小直段 {min_straight_mm} mm")
                br_end = _add(fl_e2_end, branch_dir, br_dist)
                br_duct_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHVACDUCT",
                        object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                        layer="DUCT-送风管",
                        kind="duct",
                        fields={"RUNTIME": 1, "R2": float(seg_w), "R3": float(height_mm), "R27": rem_flow, "S3": "送风", "S18": "SF"},
                        geometry={"START": fl_e2_end, "END": br_end},
                        extra={"zone": zid, "tag": f"{zid}-B{idx + 1}"},
                    )
                )
                zone_ducts.append(br_duct_h)
                link(fl_e2, "2", br_duct_h, "1")

                term_h = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_DBHEQUIPMENT",
                        object_name=T30_CLASSES["TCH_DBHEQUIPMENT"],
                        layer="DUCT-风口",
                        kind="terminal",
                        fields={"RUNTIME": 11, "R2": 200.0, "R3": 100.0, "R27": term["flow_m3h"], "R28": 200.0, "S3": "送风", "S4": "散流器", "S5": "方形散流器"},
                        geometry={"PT0": term["point_mm"]},
                        extra={"zone": zid, "room": term["room"], "terminal_id": term["id"], "duct_handle": br_duct_h},
                    )
                )
                zone_terminals.append(term_h)

        # Build chilled water supply & return 3-leg orthogonal connections from FCU ports 2 & 3
        dn = int(zone.get("water_dn", 25))
        sup_z = _num(zone.get("water_supply_z_mm", elev_z + 320.0), "water_supply_z_mm", 500.0, 20000.0)
        ret_z = _num(zone.get("water_return_z_mm", elev_z + 500.0), "water_return_z_mm", 500.0, 20000.0)
        hdr_off = _num(zone.get("water_header_offset_mm", 1500.0), "water_header_offset_mm", 300.0, 10000.0)

        for slot, systype, z_hdr, y_shift, flowdir in [
            ("2", "空冷供水", sup_z, 200.0, "终点->起点"),
            ("3", "空冷回水", ret_z, -200.0, "起点->终点"),
        ]:
            layer_pipe = f"PIPE-{systype}"
            layer_vpipe = f"VPIPE-{systype}"
            p0 = _add([fcu_pt[0], fcu_pt[1], fcu_z + (57.68 if slot == "2" else 148.32)], v_lat, y_shift)
            p1 = _add(p0, [-u[0], -u[1], 0.0], 300.0)
            p2 = [p1[0], p1[1], z_hdr]
            p3 = _add(p2, v_lat, hdr_off if slot == "2" else -hdr_off)

            cap_h = put_obj(
                SimObject(
                    handle=alloc.next(),
                    dxf_class="TCH_PIPEFITTING",
                    object_name=T30_CLASSES["TCH_PIPEFITTING"],
                    layer=layer_pipe,
                    kind="pipe_fitting",
                    fields={"FITTINGTYPE": "堵头", "INUMBER": 1, "SYSTYPE": systype},
                    geometry={"lo": p0, "hi": p0},
                    extra={"zone": zid},
                )
            )
            e1_h = put_obj(
                SimObject(
                    handle=alloc.next(),
                    dxf_class="TCH_PIPEFITTING",
                    object_name=T30_CLASSES["TCH_PIPEFITTING"],
                    layer=layer_vpipe,
                    kind="pipe_fitting",
                    fields={"FITTINGTYPE": "弯头", "INUMBER": 2, "SYSTYPE": systype},
                    geometry={"lo": p1, "hi": p1},
                    extra={"zone": zid},
                )
            )
            e2_h = put_obj(
                SimObject(
                    handle=alloc.next(),
                    dxf_class="TCH_PIPEFITTING",
                    object_name=T30_CLASSES["TCH_PIPEFITTING"],
                    layer=layer_vpipe,
                    kind="pipe_fitting",
                    fields={"FITTINGTYPE": "弯头", "INUMBER": 2, "SYSTYPE": systype},
                    geometry={"lo": p2, "hi": p2},
                    extra={"zone": zid},
                )
            )
            hdr_h = put_obj(
                SimObject(
                    handle=alloc.next(),
                    dxf_class="TCH_PIPEFITTING",
                    object_name=T30_CLASSES["TCH_PIPEFITTING"],
                    layer=layer_pipe,
                    kind="pipe_fitting",
                    fields={"FITTINGTYPE": "堵头", "INUMBER": 1, "SYSTYPE": systype},
                    geometry={"lo": p3, "hi": p3},
                    extra={"zone": zid},
                )
            )

            leg_handles = []
            for a_h, b_h, a_pt, b_pt, lyr in [
                (cap_h, e1_h, p0, p1, layer_pipe),
                (e1_h, e2_h, p1, p2, layer_vpipe),
                (e2_h, hdr_h, p2, p3, layer_pipe),
            ]:
                lo = [min(a_pt[i], b_pt[i]) for i in range(3)]
                hi = [max(a_pt[i], b_pt[i]) for i in range(3)]
                length = round(math.dist(a_pt, b_pt), 4)
                require(length >= min_straight_mm, f"分区 {zid} 水管段长度 {length} mm 过短")
                ph = put_obj(
                    SimObject(
                        handle=alloc.next(),
                        dxf_class="TCH_PIPE",
                        object_name=T30_CLASSES["TCH_PIPE"],
                        layer=lyr,
                        kind="pipe",
                        fields={
                            "SYSTYPE": systype,
                            "DNDiameter": float(dn),
                            "DNDIAMETER": float(dn),
                            "Length": length,
                            "LENGTH": length,
                            "SElevation": a_pt[2],
                            "SELEVATION": a_pt[2],
                            "EElevation": b_pt[2],
                            "EELEVATION": b_pt[2],
                            "FlowDir": flowdir,
                            "FLOWDIR": flowdir,
                        },
                        geometry={"lo": lo, "hi": hi, "start": a_pt, "end": b_pt},
                        extra={"zone": zid},
                    )
                )
                link(a_h, "1" if a_h == cap_h else "2", ph, "1")
                link(ph, "2", b_h, "1")
                leg_handles.append(ph)

            # FCU slot 2/3 references the first pipe leg (and cap_h recorded as water_port_mm)
            objects[fcu_h]["ports"][slot] = leg_handles[0]
            objects[fcu_h]["extra"].setdefault("water_port_mm", {})[slot] = p0

        # Professional air & water annotations (explicitly bound to native handles!)
        for dh in zone_ducts:
            d_obj = objects[dh]
            mid = [
                round((d_obj["geometry"]["START"][i] + d_obj["geometry"]["END"][i]) / 2.0, 4)
                for i in range(3)
            ]
            w_val = int(d_obj["fields"]["R2"])
            h_val = int(d_obj["fields"]["R3"])
            q_val = int(round(d_obj["fields"]["R27"]))
            put_obj(
                SimObject(
                    handle=alloc.next(),
                    dxf_class="TCH_HVACDIMENSION",
                    object_name=T30_CLASSES["TCH_HVACDIMENSION"],
                    layer="HVAC-标注",
                    kind="air_dim",
                    text=f"{w_val}×{h_val} / {q_val} m³/h",
                    geometry={"PT0": mid},
                    extra={
                        "zone": zid,
                        "binding_verified": True,
                        "target_handle": dh,
                        "template": "{R2:g}×{R3:g} / {R27:g} m³/h",
                    },
                )
            )

        put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_HVACDIMENSION",
                object_name=T30_CLASSES["TCH_HVACDIMENSION"],
                layer="HVAC-标注",
                kind="air_dim",
                text=f"{fcu_tag} / {int(round(total_flow))} m³/h",
                geometry={"PT0": _add(fcu_pt, v_lat, 500.0)},
                extra={
                    "zone": zid,
                    "binding_verified": True,
                    "target_handle": fcu_h,
                    "template": "{S5} / {total_flow:g} m³/h",
                },
            )
        )

        # Bound water annotation
        sup_leg = objects[fcu_h]["ports"]["2"]
        put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_PIPEMULTDIM",
                object_name=T30_CLASSES["TCH_PIPEMULTDIM"],
                layer="HVAC-标注",
                kind="water_dim",
                text=f"CHWS/R DN{dn}",
                geometry={"PT0": _add(objects[sup_leg]["geometry"]["lo"], v_lat, 300.0)},
                extra={
                    "zone": zid,
                    "binding_verified": True,
                    "target_handle": sup_leg,
                    "template": "CHWS/R DN{DNDiameter:g}",
                },
            )
        )

        schedule_rows.append(
            {
                "zone": zid,
                "fcu_handle": fcu_h,
                "fcu_tag": fcu_tag,
                "total_flow_m3h": total_flow,
                "water_dn": dn,
                "rooms": [r["id"] for r in rooms],
                "terminal_handles": zone_terminals,
            }
        )
        zone_reports.append(
            {
                "zone": zid,
                "fcu_handle": fcu_h,
                "fcu_tag": fcu_tag,
                "total_flow_m3h": total_flow,
                "ducts": len(zone_ducts),
                "terminals": len(zone_terminals),
            }
        )

    # Equipment schedule native table (TCH_SHEET)
    if schedule_rows:
        put_obj(
            SimObject(
                handle=alloc.next(),
                dxf_class="TCH_SHEET",
                object_name=T30_CLASSES["TCH_SHEET"],
                layer="HVAC-设备表",
                kind="schedule_table",
                geometry={"PT0": [0.0, -2000.0, 0.0]},
                extra={"binding_verified": True, "rows": schedule_rows},
            )
        )

    # Check obstacle clearance for every generated native component!
    if obstacles:
        for h, obj in sorted(objects.items()):
            if obj["kind"] not in AIR_KINDS | WATER_KINDS:
                continue
            lo, hi = _bbox_for_object(obj)
            for obs in obstacles:
                hit = _boxes_conflict(lo, hi, obs["min_mm"], obs["max_mm"], clearance_mm)
                require(
                    hit is None,
                    f"构件 {h} ({obj['kind']}) 与障碍物 {obs['id']} 净距不足 ({hit} mm < {clearance_mm} mm)",
                )

    compiled = {
        "format": "T30_NATIVE_SIM_DWG_V1",
        "version": "AC1032",
        "units": "Millimeters",
        "tilemode": 1,
        "ucsorg": [0, 0, 0],
        "ucsxdir": [1, 0, 0],
        "ucsydir": [0, 1, 0],
        "proxy_count": 0,
        "metadata": {
            "project": spec.get("project", "native-generated"),
            "floor": spec.get("floor", "5F"),
            "zones": zone_reports,
        },
        "objects": objects,
    }
    compiled["compiled_sha256"] = fingerprint(compiled)
    return compiled


def build_desktop_commands(compiled: dict[str, Any]) -> dict[str, Any]:
    """Build deterministic gated T30 COM/LISP steps using ONLY verified repo commands (FGHZ, SGGX, SBLG, RCOV, XTXZ, vla-copy)."""
    objs = compiled["objects"]
    steps: list[dict[str, Any]] = []
    for h in sorted(objs):
        o = objs[h]
        if o["kind"] == "duct":
            steps.append(
                {
                    "op": "create_duct",
                    "cmd": "FGHZ",
                    "handle_ref": h,
                    "start": o["geometry"]["START"],
                    "end": o["geometry"]["END"],
                    "width_mm": o["fields"]["R2"],
                    "height_mm": o["fields"]["R3"],
                    "flow_m3h": o["fields"]["R27"],
                }
            )
        elif o["kind"] == "pipe":
            p_start = o["geometry"].get("start", o["geometry"]["lo"])
            p_end = o["geometry"].get("end", o["geometry"]["hi"])
            is_riser = abs(p_end[2] - p_start[2]) > 1e-3 and math.hypot(p_end[0] - p_start[0], p_end[1] - p_start[1]) <= 1e-3
            steps.append(
                {
                    "op": "create_pipe",
                    "cmd": "SGGX",
                    "handle_ref": h,
                    "systype": o["fields"]["SYSTYPE"],
                    "dn": o["fields"]["DNDiameter"],
                    "lo": p_start,
                    "hi": p_end,
                    "is_riser": is_riser,
                }
            )
        elif o["kind"] == "fcu":
            steps.append(
                {
                    "op": "place_fcu_from_seed",
                    "cmd": "vla-copy",
                    "handle_ref": h,
                    "tag": o["fields"]["S5"],
                    "point_mm": o["geometry"]["PT0"],
                    "water_connect_cmd": "SBLG",
                }
            )
        elif o["kind"] == "terminal":
            steps.append(
                {
                    "op": "place_terminal_from_seed",
                    "cmd": "vla-copy",
                    "handle_ref": h,
                    "point_mm": o["geometry"]["PT0"],
                    "flow_m3h": o["fields"]["R27"],
                }
            )
        elif o["kind"] in ("air_dim", "water_dim"):
            steps.append(
                {
                    "op": "place_annotation_from_seed",
                    "cmd": "vla-copy",
                    "handle_ref": h,
                    "kind": o["kind"],
                    "text": o.get("text", ""),
                    "point_mm": o["geometry"]["PT0"],
                    "target_handle": o.get("extra", {}).get("target_handle"),
                }
            )
        elif o["kind"] == "schedule_table":
            steps.append(
                {
                    "op": "place_schedule_from_seed",
                    "cmd": "vla-copy",
                    "handle_ref": h,
                    "point_mm": o["geometry"]["PT0"],
                    "rows": o.get("extra", {}).get("rows", []),
                }
            )
    steps.append({"op": "connect_fcu_water", "cmd": "SBLG"})
    steps.append({"op": "recover_links", "cmd": "RCOV"})
    steps.append({"op": "verify_selection", "cmd": "XTXZ"})
    return {
        "can_execute_without_auth": False,
        "requires_phase2_authorization": True,
        "verified_commands_only": True,
        "allowed_commands": ["FGHZ", "SGGX", "SBLG", "RCOV", "XTXZ", "vla-copy"],
        "step_count": len(steps),
        "steps": steps,
    }


def _validate_lisp_safe_str(value: Any, label: str = "字符串", *, max_len: int = 128) -> str:
    """Strictly reject quotes, backslashes, parentheses, semicolons, and control chars to prevent LISP injection."""
    require(isinstance(value, str) and 0 < len(value) <= max_len, f"非法{label}: 必须为非空且不超过 {max_len} 字符的字符串")
    forbidden = set('"\\\r\n\t\x00();')
    require(
        not any(ch in forbidden or ord(ch) < 32 for ch in value),
        f"非法{label}（含禁止的 LISP 引号/括号/控制字符）: {value!r}",
    )
    return value


def _fghz_lisp_for_duct(
    start: list[float],
    end: list[float],
    width: float,
    height: float,
    elev_m: float,
    flow_m3h: float | None = None,
) -> str:
    elev_s = f"{float(elev_m):.3f}".rstrip("0").rstrip(".") or "0"
    w0 = int(round(width))
    h0 = int(round(height))
    base_cmd = (
        "(setq p (entlast)) "
        '(command "FGHZ") '
        f'(foreach k (list "E" "{elev_s}" "W" "{w0}" "H" "{h0}" '
        f'"_non" \'({start[0]:.4f} {start[1]:.4f}) "E" "{elev_s}" "W" "{w0}" "H" "{h0}" '
        f'"_non" \'({end[0]:.4f} {end[1]:.4f}) "" "") '
        '(if (= (strcase (getvar "CMDNAMES")) "FGHZ") (command k))) '
        '(if (= (strcase (getvar "CMDNAMES")) "FGHZ") (command)) '
        '(setq e nil d nil q (if p (entnext p) (entlast))) '
        "(while q "
        '(if (= (cdr (assoc 0 (entget q))) "TCH_DBHVACDUCT") (progn (setq e q d (cons (cdr (assoc 5 (entget q))) d)))) '
        "(setq q (entnext q))) "
        "(if (not e) (setq e (entlast)))"
    )
    if flow_m3h is not None:
        q = float(flow_m3h)
        require(math.isfinite(q) and 0 <= q <= 500000, f"风管风量数值异常: {flow_m3h}")
        return (
            base_cmd
            + f' (foreach h d (setq ob (vlax-ename->vla-object (handent h))) (if (vlax-property-available-p ob \'Hvac_R27 T) (vlax-put-property ob \'Hvac_R27 {q:.4f})) (vla-update ob)) '
            + '(print (list "CREATED" (cdr (assoc 5 (entget e)))) f) '
            + '(print (list "CREATED_DUCTS" (reverse d)) f)'
        )
    return (
        base_cmd
        + ' (print (list "CREATED" (cdr (assoc 5 (entget e)))) f) '
        + '(print (list "CREATED_DUCTS" (reverse d)) f)'
    )


def _fghz_lisp_for_polyline(
    items: list[Any],
    initial_width_mm: float,
    height_mm: float,
    elev_m: float,
    *,
    flow_m3h: float | None = None,
    repeat_first_section: bool = False,
) -> str:
    """Build proven THvac30V1 FGHZ multi-vertex polyline LISP (always locks elevation after pt0; optionally repeats W/H)."""
    require(isinstance(items, list) and len(items) >= 2, "FGHZ 多段线至少需要 2 个顶点")
    elev_s = f"{float(elev_m):.3f}".rstrip("0").rstrip(".") or "0"
    w0 = int(round(float(initial_width_mm)))
    h0 = int(round(float(height_mm)))
    args = ['"E"', f'"{elev_s}"', '"W"', f'"{w0}"', '"H"', f'"{h0}"']
    pt_seen = False
    for it in items:
        if isinstance(it, int) and not isinstance(it, bool):
            require(80 <= it <= 4000, f"FGHZ 内联变径宽度超界: {it}")
            args.extend(['"W"', f'"{it}"'])
        else:
            require(isinstance(it, (list, tuple)) and len(it) >= 2, f"非法 FGHZ 顶点: {it!r}")
            args.extend(['"_non"', f"'({float(it[0]):.4f} {float(it[1]):.4f})"])
            if not pt_seen:
                pt_seen = True
                if repeat_first_section:
                    args.extend(['"E"', f'"{elev_s}"', '"W"', f'"{w0}"', '"H"', f'"{h0}"'])
                else:
                    args.extend(['"E"', f'"{elev_s}"'])
    draw_cmd = (
        "(setq p (entlast)) "
        '(command "FGHZ") '
        f'(foreach k (list {" ".join(args)} "" "") '
        '(if (= (strcase (getvar "CMDNAMES")) "FGHZ") (command k))) '
        '(if (= (strcase (getvar "CMDNAMES")) "FGHZ") (command)) '
        '(setq e nil d nil q (if p (entnext p) (entlast))) '
        "(while q "
        '(if (= (cdr (assoc 0 (entget q))) "TCH_DBHVACDUCT") (progn (setq e q d (cons (cdr (assoc 5 (entget q))) d)))) '
        "(setq q (entnext q))) "
        "(if (not e) (setq e (entlast)))"
    )
    if flow_m3h is not None:
        q = float(flow_m3h)
        require(math.isfinite(q) and 0 <= q <= 500000, f"风管风量数值异常: {flow_m3h}")
        return (
            draw_cmd
            + f' (foreach h d (setq ob (vlax-ename->vla-object (handent h))) (if (vlax-property-available-p ob \'Hvac_R27 T) (vlax-put-property ob \'Hvac_R27 {q:.4f})) (vla-update ob)) '
            + '(print (list "CREATED" (cdr (assoc 5 (entget e)))) f) '
            + '(print (list "CREATED_DUCTS" (reverse d)) f)'
        )
    return (
        draw_cmd
        + ' (print (list "CREATED" (cdr (assoc 5 (entget e)))) f) '
        + '(print (list "CREATED_DUCTS" (reverse d)) f)'
    )


def _sggx_lisp_for_pipe(lo: list[float], hi: list[float], dn: float, systype: str) -> str:
    """Build SGGX LISP using verified 2-point entry (no S/E/D CLI keywords) + walk to created TCH_PIPE + COM property assignment."""
    safe_sys = _validate_lisp_safe_str(systype, "水管系统类型", max_len=32)
    z_lo = float(lo[2])
    z_hi = float(hi[2])
    xy_dist = math.hypot(float(hi[0]) - float(lo[0]), float(hi[1]) - float(lo[1]))
    dz = abs(z_hi - z_lo)
    require(xy_dist > 1e-3 or dz > 1e-3, "水管起终点重合（零长管段），拒绝生成")

    if dz > 1e-3:
        p1 = f"'({float(lo[0]):.4f} {float(lo[1]):.4f} {z_lo:.4f})"
        p2 = f"'({float(hi[0]):.4f} {float(hi[1]):.4f} {z_hi:.4f})"
    else:
        p1 = f"'({float(lo[0]):.4f} {float(lo[1]):.4f})"
        p2 = f"'({float(hi[0]):.4f} {float(hi[1]):.4f})"

    draw_cmd = (
        "(setq p (entlast)) "
        '(command "SGGX") '
        f'(foreach k (list "_non" {p1} "_non" {p2} "" "") '
        '(if (= (strcase (getvar "CMDNAMES")) "SGGX") (command k))) '
        '(if (= (strcase (getvar "CMDNAMES")) "SGGX") (command)) '
        '(setq e nil q (if p (entnext p) (entlast))) '
        "(while q "
        '(if (= (cdr (assoc 0 (entget q))) "TCH_PIPE") (setq e q)) '
        "(setq q (entnext q))) "
        "(if (not e) (setq e (entlast)))"
    )
    return (
        draw_cmd
        + " (setq ob (vlax-ename->vla-object e)) "
        + f"(if (vlax-property-available-p ob 'DNDiameter T) (vlax-put-property ob 'DNDiameter {float(dn):.4f})) "
        + f'(if (vlax-property-available-p ob \'SysType T) (vlax-put-property ob \'SysType "{safe_sys}")) '
        + f"(if (vlax-property-available-p ob 'SElevation T) (vlax-put-property ob 'SElevation {z_lo:.4f})) "
        + f"(if (vlax-property-available-p ob 'EElevation T) (vlax-put-property ob 'EElevation {z_hi:.4f})) "
        + "(vla-update ob) "
        + '(print (list "CREATED" (cdr (assoc 5 (entget e)))) f)'
    )


def _parse_created_handle(raw: str) -> str | None:
    m = re.search(r'\("CREATED"\s+"([A-Fa-f0-9]{1,16})"\)', raw or "")
    return m.group(1).upper() if m else None


def _sblg_lisp(fcu_h: str, supply_h: str, return_h: str) -> str:
    fh, sh, rh = handle(fcu_h), handle(supply_h), handle(return_h)
    return (
        f'(setq s (ssadd (handent "{fh}") (ssadd (handent "{sh}") (ssadd (handent "{rh}"))))) '
        '(if (= (sslength s) 3) (progn (command "SBLG") '
        '(foreach k (list s "" "") (if (= (strcase (getvar "CMDNAMES")) "SBLG") (command k))) '
        '(if (= (strcase (getvar "CMDNAMES")) "SBLG") (command)) (print (list "SBLG" (getvar "CMDNAMES")) f)))'
    )


_GEN_AUTH_SECRET = secrets.token_hex(32)
_AUTHORIZED_GEN_TOKEN: contextvars.ContextVar[str | None] = contextvars.ContextVar("_t30_authorized_gen_token", default=None)


def execute_live_generation(
    compiled: dict[str, Any],
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    stable: Any = None,
    seed_fcu_handle: str | None = None,
    seed_terminal_handle: str | None = None,
    seed_annotation_handle: str | None = None,
    seed_schedule_handle: str | None = None,
    sblg_triples: list[tuple[str, str, str]] | None = None,
    defer_xtxz_to_reopen: bool = True,
    allow_partial: bool = False,
) -> list[dict[str, Any]]:
    """Execute ALL compiled T30 native steps ONLY inside an active authorized execute_staged_generation session."""
    if _AUTHORIZED_GEN_TOKEN.get() != _GEN_AUTH_SECRET:
        raise PermissionError(
            "禁止未经授权直接调用 execute_live_generation；请分阶段调用 "
            "stage_live_generation -> authorize_zero_doc_session -> execute_staged_generation"
        )
    from . import live_bridge

    plan = build_desktop_commands(compiled)
    records: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    created_handles: dict[str, str] = {}
    duct_idx = 0
    pipe_idx = 0
    fcu_idx = 0
    ann_idx = 0
    sched_idx = 0

    def _capture_created(handle_ref: str | None, raw_out: str, rec: dict[str, Any]) -> dict[str, Any]:
        rt_h = _parse_created_handle(raw_out)
        if rt_h and handle_ref:
            created_handles[handle(handle_ref)] = rt_h
            rec["runtime_handle"] = rt_h
        return rec

    for step in plan["steps"]:
        cmd = step["cmd"]
        op = step["op"]
        if cmd == "FGHZ":
            duct_idx += 1
            elev_m = round(float(step["start"][2]) / 1000.0, 3)
            flow_q = float(step["flow_m3h"])
            body = _fghz_lisp_for_duct(step["start"], step["end"], step["width_mm"], step["height_mm"], elev_m, flow_m3h=flow_q)
            raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-fghz-{duct_idx}", body, read_only=False, stable=stable)
            records.append(_capture_created(step.get("handle_ref"), raw, {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "flow_m3h": flow_q, "status": "executed"}))
        elif cmd == "SGGX":
            pipe_idx += 1
            body = _sggx_lisp_for_pipe(step["lo"], step["hi"], step["dn"], step["systype"])
            raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-sggx-{pipe_idx}", body, read_only=False, stable=stable)
            records.append(
                _capture_created(
                    step.get("handle_ref"),
                    raw,
                    {
                        "op": op,
                        "cmd": cmd,
                        "handle_ref": step["handle_ref"],
                        "systype": step["systype"],
                        "is_riser": bool(step.get("is_riser", False)),
                        "status": "executed",
                    },
                )
            )
        elif op == "place_fcu_from_seed":
            tag = _validate_lisp_safe_str(step["tag"], "设备代号", max_len=64)
            if not seed_fcu_handle:
                entry = {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "status": "skipped", "reason": "missing seed_fcu_handle"}
                skipped.append(entry)
                records.append(entry)
                continue
            sfh = handle(seed_fcu_handle)
            fcu_idx += 1
            pt = step["point_mm"]
            body = (
                f'(setq ob (vla-copy (vlax-ename->vla-object (handent "{sfh}"))) '
                "u (vlax-get ob 'Hvac_Pt0)) "
                f"(vla-move ob (vlax-3D-point u) (vlax-3D-point {pt[0]:.4f} {pt[1]:.4f} {pt[2]:.4f})) "
                f'(vlax-put-property ob \'Hvac_S5 "{tag}") (vla-update ob) '
                '(print (list "CREATED" (vla-get-Handle ob)) f)'
            )
            raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-fcu-{fcu_idx}", body, read_only=False, stable=stable)
            records.append(_capture_created(step.get("handle_ref"), raw, {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "tag": tag, "status": "executed"}))
        elif op == "place_terminal_from_seed":
            if not seed_terminal_handle:
                entry = {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "status": "skipped", "reason": "missing seed_terminal_handle"}
                skipped.append(entry)
                records.append(entry)
                continue
            sth = handle(seed_terminal_handle)
            pt = step["point_mm"]
            q = float(step["flow_m3h"])
            body = (
                f'(setq ob (vla-copy (vlax-ename->vla-object (handent "{sth}"))) '
                "u (vlax-get ob 'Hvac_Pt0)) "
                f"(vla-move ob (vlax-3D-point u) (vlax-3D-point {pt[0]:.4f} {pt[1]:.4f} {pt[2]:.4f})) "
                f"(vlax-put-property ob 'Hvac_R27 {q:.4f}) (vla-update ob) "
                '(print (list "CREATED" (vla-get-Handle ob)) f)'
            )
            raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-term-{step['handle_ref']}", body, read_only=False, stable=stable)
            records.append(_capture_created(step.get("handle_ref"), raw, {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "status": "executed"}))
        elif op == "place_annotation_from_seed":
            safe_txt = _validate_lisp_safe_str(step["text"], "标注文字", max_len=128)
            if not seed_annotation_handle:
                entry = {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "status": "skipped", "reason": "missing seed_annotation_handle"}
                skipped.append(entry)
                records.append(entry)
                continue
            sah = handle(seed_annotation_handle)
            ann_idx += 1
            pt = step["point_mm"]
            body = (
                f'(setq ob (vla-copy (vlax-ename->vla-object (handent "{sah}"))) '
                "u (vlax-get ob 'InsertionPoint)) "
                f"(vla-move ob (vlax-3D-point u) (vlax-3D-point {pt[0]:.4f} {pt[1]:.4f} {pt[2]:.4f})) "
                f'(if (vlax-property-available-p ob \'TextString T) (vlax-put-property ob \'TextString "{safe_txt}")) '
                '(vla-update ob) (print (list "CREATED" (vla-get-Handle ob)) f)'
            )
            raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-ann-{ann_idx}", body, read_only=False, stable=stable)
            records.append(_capture_created(step.get("handle_ref"), raw, {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "text": safe_txt, "status": "executed"}))
        elif op == "place_schedule_from_seed":
            rows = step.get("rows", [])
            validated_rows = [
                (
                    _validate_lisp_safe_str(str(r["fcu_tag"]), "设备表位号", max_len=64),
                    _validate_lisp_safe_str(str(r["zone"]), "设备表分区", max_len=32),
                    f"{int(round(float(r['total_flow_m3h'])))} m3/h",
                    f"DN{int(r['water_dn'])}",
                )
                for r in rows
            ]
            if not seed_schedule_handle:
                entry = {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "status": "skipped", "reason": "missing seed_schedule_handle"}
                skipped.append(entry)
                records.append(entry)
                continue
            ssh = handle(seed_schedule_handle)
            sched_idx += 1
            pt = step["point_mm"]
            place_body = (
                f'(setq ob (vla-copy (vlax-ename->vla-object (handent "{ssh}"))) '
                "u (vlax-get ob 'InsertionPoint)) "
                f"(vla-move ob (vlax-3D-point u) (vlax-3D-point {pt[0]:.4f} {pt[1]:.4f} {pt[2]:.4f})) "
                '(vla-update ob) (print (list "CREATED" (vla-get-Handle ob)) f)'
            )
            raw_sched = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-sched-{sched_idx}-p", place_body, read_only=False, stable=stable)
            # Write rows in bounded chunks of 3 so guarded LISP always stays well below 1950 chars
            for c_idx in range(0, len(validated_rows), 3):
                chunk = validated_rows[c_idx : c_idx + 3]
                cell_ops = " ".join(
                    f'(vl-catch-all-apply \'vla-SetText (list ob {r_i} 0 "{t}")) '
                    f'(vl-catch-all-apply \'vla-SetText (list ob {r_i} 1 "{z}")) '
                    f'(vl-catch-all-apply \'vla-SetText (list ob {r_i} 2 "{q}")) '
                    f'(vl-catch-all-apply \'vla-SetText (list ob {r_i} 3 "{dn}"))'
                    for r_i, (t, z, q, dn) in enumerate(chunk, c_idx + 1)
                )
                row_body = f"(setq ob (vlax-ename->vla-object (entlast))) {cell_ops} (vla-update ob)"
                live_bridge.post_guarded_lisp(
                    app, doc, work_path, f"gen-sched-{sched_idx}-r{c_idx}", row_body, read_only=False, stable=stable
                )
            records.append(_capture_created(step.get("handle_ref"), raw_sched, {"op": op, "cmd": cmd, "handle_ref": step["handle_ref"], "rows_written": len(validated_rows), "status": "executed"}))
        elif cmd == "SBLG":
            if not sblg_triples:
                entry = {"op": op, "cmd": cmd, "status": "skipped", "reason": "missing sblg_triples (fcu, supply_pipe, return_pipe)"}
                skipped.append(entry)
                records.append(entry)
                continue
            resolved_triples = [
                (
                    created_handles.get(handle(fh), handle(fh)),
                    created_handles.get(handle(sh), handle(sh)),
                    created_handles.get(handle(rh), handle(rh)),
                )
                for fh, sh, rh in sblg_triples
            ]
            for idx, (fh, sh, rh) in enumerate(resolved_triples, 1):
                body = _sblg_lisp(fh, sh, rh)
                live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-sblg-{idx}", body, read_only=False, stable=stable)
            records.append(
                {
                    "op": op,
                    "cmd": cmd,
                    "triples": len(sblg_triples),
                    "resolved_triples": [list(t) for t in resolved_triples],
                    "status": "executed",
                }
            )
        elif cmd == "RCOV":
            rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="gen-rcov", stable=stable)
            records.append({"op": op, "cmd": cmd, "status": "executed", **rcov_res})
        elif cmd == "XTXZ":
            if defer_xtxz_to_reopen:
                records.append({"op": op, "cmd": cmd, "status": "deferred_to_reopen_selection"})
            else:
                entry = {"op": op, "cmd": cmd, "status": "skipped", "reason": "XTXZ requires read-only reopen stage"}
                skipped.append(entry)
                records.append(entry)
        else:
            raise ValueError(f"未实现的真机生成命令: {cmd} ({op})")

    if skipped and not allow_partial:
        raise ValueError(
            f"实机生成计划存在 {len(skipped)} 项未执行步骤，拒绝静默跳过: "
            + ", ".join(f"{s['op']}({s['reason']})" for s in skipped[:6])
        )
    require(len(records) == len(plan["steps"]), "生成步骤记录数与计划步数不一致")
    return records


def _execute_continuous_fghz_seed_sblg(
    compiled: dict[str, Any],
    live_config: dict[str, Any],
    app: Any,
    doc: Any,
    work_path: Path,
    *,
    stable: Any = None,
    idle: Any = None,
) -> list[dict[str, Any]]:
    """Execute continuous real-T30 native generation per zone from structured compiled network + Unjoined seed."""
    from . import live_bridge

    seed_fcu_pt = [float(x) for x in live_config["seed_fcu_pt"]]
    fcu_asm = [handle(h) for h in live_config["fcu_assembly"]]
    water_hdrs = [handle(h) for h in live_config["water_headers"]]
    seed_term_h = handle(live_config["seed_terminal"])
    seed_ann_h = handle(live_config["seed_annotation"])
    seed_clone_handles = fcu_asm + water_hdrs
    erase_seed_handles = sorted({handle(h) for h in live_config.get("erase_seed_handles", [])})
    erase_text_handles = sorted({handle(h) for h in live_config.get("erase_text_handles", [])})

    objs = compiled["objects"]
    zones_meta = (compiled.get("metadata") or {}).get("zones") or []
    require(len(zones_meta) >= 1, "compiled.metadata.zones 不能为空")

    records: list[dict[str, Any]] = []
    zone_fcu_runtime: dict[str, str] = {}
    zone_terms_by_id: dict[str, list[dict[str, Any]]] = {}
    sched_rows: list[tuple[str, str, int, int]] = []

    def _call_idle() -> None:
        if callable(idle):
            idle()
        else:
            live_bridge.wait_idle(app)

    fcu_ls = " ".join(f'"{sh}"' for sh in fcu_asm)
    w_ls = " ".join(f'"{sh}"' for sh in water_hdrs)
    zone_plans: list[dict[str, Any]] = []

    # Stage 1: Clone all zone air assemblies, park water headers at Y + 30000 mm, place terminals & annotations, place schedule
    for z_idx, zmeta in enumerate(zones_meta, 1):
        zid = str(zmeta["zone"])
        z_objs = {h: o for h, o in objs.items() if (o.get("extra") or {}).get("zone") == zid}
        fcu_obj = next(o for o in z_objs.values() if o["kind"] == "fcu")
        fcu_tag = _validate_lisp_safe_str(str(fcu_obj["fields"]["S5"]), "设备代号", max_len=64)
        fcu_pt = [float(x) for x in fcu_obj["geometry"]["PT0"]]
        fcu_pt1 = [float(x) for x in fcu_obj["geometry"]["PT1"]]
        ux, uy = fcu_pt1[0] - fcu_pt[0], fcu_pt1[1] - fcu_pt[1]
        u_len = math.hypot(ux, uy)
        require(u_len > 1e-3, f"分区 {zid} 盘管方向向量退化")
        u = [ux / u_len, uy / u_len, 0.0]
        v_lat = [-u[1], u[0], 0.0]
        rot_deg = round(math.degrees(math.atan2(u[1], u[0])), 4)

        pipes_z = [o for o in z_objs.values() if o["kind"] == "pipe"]
        water_dn = int(round(float(pipes_z[0]["fields"]["DNDiameter"]))) if pipes_z else 25
        ducts_z = [o for o in z_objs.values() if o["kind"] == "duct"]
        non_s0_ducts = [d for d in ducts_z if not (d.get("extra") or {}).get("locked_collar")]
        height_mm = int(round(float(non_s0_ducts[0]["fields"]["R3"]))) if non_s0_ducts else 200
        elev_z = float(non_s0_ducts[0]["geometry"]["START"][2]) if non_s0_ducts else 3000.0
        elev_m = round(elev_z / 1000.0, 3)

        raw_terms = [o for o in z_objs.values() if o["kind"] == "terminal"]
        ordered_terms: list[dict[str, Any]] = []
        for to in raw_terms:
            tp = [float(x) for x in to["geometry"]["PT0"]]
            proj = (tp[0] - fcu_pt[0]) * u[0] + (tp[1] - fcu_pt[1]) * u[1]
            lat = (tp[0] - fcu_pt[0]) * v_lat[0] + (tp[1] - fcu_pt[1]) * v_lat[1]
            ordered_terms.append(
                {
                    "room": str((to.get("extra") or {}).get("room", "")),
                    "terminal_id": str((to.get("extra") or {}).get("terminal_id", to["handle"])),
                    "point_mm": tp,
                    "flow_m3h": float(to["fields"]["R27"]),
                    "proj": proj,
                    "lat": lat,
                    "duct_handle": str((to.get("extra") or {}).get("duct_handle", "")),
                }
            )
        ordered_terms.sort(key=lambda r: (r["proj"], abs(r["lat"]), r["terminal_id"]))
        total_flow = round(math.fsum(t["flow_m3h"] for t in ordered_terms), 4)
        zone_terms_by_id[zid] = ordered_terms

        # 1a. Clone 5-entity FCU air assembly & orient
        rot_lisp = (
            f'(if (/= (abs {rot_deg:.4f}) 0.0) (command "_.ROTATE" k "" "_non" \'({fcu_pt[0]:.4f} {fcu_pt[1]:.4f} 0.0) "{rot_deg:.4f}")) '
            if abs(rot_deg) > 1e-3
            else ""
        )
        air_clone_body = (
            f"(setq p (entlast) s (ssadd)) (foreach h '({fcu_ls}) (setq s (ssadd (handent h) s))) "
            f'(command "_.COPY" s "" "_non" \'({seed_fcu_pt[0]:.4f} {seed_fcu_pt[1]:.4f} 0.0) "_non" \'({fcu_pt[0]:.4f} {fcu_pt[1]:.4f} 0.0)) '
            "(setq k (ssadd) q (if p (entnext p) (entlast)) a nil) "
            "(while q (setq k (ssadd q k) a (cons (cdr (assoc 5 (entget q))) a) q (entnext q))) "
            f"{rot_lisp}"
            '(print (list "AIR_CLONED" (reverse a)) f)'
        )
        raw_air_clone = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-air-seed", air_clone_body, read_only=False, stable=stable)
        m_acl = re.search(r'\("AIR_CLONED"\s+\(([^)]+)\)\)', raw_air_clone)
        require(m_acl is not None, f"分区 {zid} 复制风侧盘管组件回执异常: {raw_air_clone[:160]}")
        air_cloned_hs = re.findall(r'"([A-Fa-f0-9]+)"', m_acl.group(1))
        require(len(air_cloned_hs) >= 2, f"分区 {zid} 风侧盘管克隆数不足: {air_cloned_hs}")
        air_cloned_str = " ".join(f'"{h}"' for h in air_cloned_hs)
        air_cfg_body = (
            "(setq hi nil c nil) "
            f"(foreach h '({air_cloned_str}) "
            "(if (setq e (handent h)) (progn (setq d (entget e) ob (vlax-ename->vla-object e)) "
            f'(if (and (= (cdr (assoc 0 d)) "TCH_DBHEQUIPMENT") (= (fix (+ 0.1 (vlax-get ob \'Hvac_Runtime))) 8)) (progn (setq hi h) (vlax-put-property ob \'Hvac_S5 "{fcu_tag}") (vla-update ob))) '
            f'(if (= (cdr (assoc 0 d)) "TCH_DBHVACDUCT") (progn (setq c h) (vlax-put-property ob \'Hvac_R27 {total_flow:.4f}) (vla-update ob)))))) '
            "(setq ob (vlax-ename->vla-object (handent c))) "
            '(princ "\\n" f) (print (list "AIR_SEED" hi c (vlax-get ob \'Hvac_End)) f)'
        )
        raw_air_cfg = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-air-cfg", air_cfg_body, read_only=False, stable=stable)
        m_azs = re.search(r'\("AIR_SEED"\s+"([A-F0-9]+)"\s+"([A-F0-9]+)"\s+\(([^)]+)\)\)', raw_air_cfg)
        require(m_azs is not None, f"分区 {zid} 配置风侧盘管回执异常: {raw_air_cfg[:160]}")
        new_fcu_h, new_collar_h, c_end_str = m_azs.groups()
        collar_end = [float(x) for x in c_end_str.split()]
        zone_fcu_runtime[zid] = handle(new_fcu_h)

        # 1b. Clone water_headers to Y + 30000.0 mm staging offset so THvac30V1 never merges collinear copies with originals
        parked_y = fcu_pt[1] + 30000.0
        w_clone_body = (
            f"(setq p (entlast) s (ssadd)) (foreach h '({w_ls}) (setq s (ssadd (handent h) s))) "
            f'(command "_.COPY" s "" "_non" \'({seed_fcu_pt[0]:.4f} {seed_fcu_pt[1]:.4f} 0.0) "_non" \'({fcu_pt[0]:.4f} {parked_y:.4f} 0.0)) '
            "(setq q (if p (entnext p) (entlast)) a nil) "
            "(while q (setq a (cons (cdr (assoc 5 (entget q))) a) q (entnext q))) "
            '(print (list "W_CLONED" (reverse a)) f)'
        )
        raw_w_clone = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-w-seed", w_clone_body, read_only=False, stable=stable)
        m_wcl = re.search(r'\("W_CLONED"\s+\(([^)]+)\)\)', raw_w_clone)
        require(m_wcl is not None, f"分区 {zid} 复制水干管种子回执异常: {raw_w_clone[:160]}")
        w_cloned_hs = re.findall(r'"([A-Fa-f0-9]+)"', m_wcl.group(1))
        require(len(w_cloned_hs) >= 2, f"分区 {zid} 水干管克隆数量不足: {w_cloned_hs}")

        # 1c. Place zone terminals in batches of 4 via vla-copy + move + Hvac_R27
        for c_off in range(0, len(ordered_terms), 4):
            chunk = ordered_terms[c_off : c_off + 4]
            data = " ".join(
                f'({t["point_mm"][0]:.4f} {t["point_mm"][1]:.4f} {t["point_mm"][2]:.4f} {t["flow_m3h"]:.4f})'
                for t in chunk
            )
            term_body = (
                f'(setq s (vlax-ename->vla-object (handent "{seed_term_h}"))) '
                f"(foreach kv '({data}) "
                "(setq ob (vla-copy s) u (vlax-get ob 'Hvac_Pt0)) "
                "(vla-move ob (vlax-3D-point u) (vlax-3D-point (car kv) (cadr kv) (caddr kv))) "
                "(vlax-put-property ob 'Hvac_R27 (cadddr kv)) (vla-update ob) "
                '(print (list "TERM" (vla-get-Handle ob) (cadddr kv)) f))'
            )
            live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-term-{c_off}", term_body, read_only=False, stable=stable)
        records.append({"op": "place_terminals", "cmd": "vla-copy", "zone": zid, "count": len(ordered_terms), "status": "executed"})

        # 1d. Place bound annotations for zone FCU, CHWS/R, and rooms
        ann_entries: list[tuple[float, float, float, str]] = [
            (
                fcu_pt[0] + v_lat[0] * 1100.0,
                fcu_pt[1] + v_lat[1] * 1100.0,
                185.0,
                _validate_lisp_safe_str(f"{fcu_tag}  {int(round(total_flow))} m3/h  CHWS/R DN{water_dn}", "分区标注", max_len=96),
            )
        ]
        for term in ordered_terms:
            ann_entries.append(
                (
                    term["point_mm"][0] + v_lat[0] * (700.0 if term["lat"] < 0 else -700.0),
                    term["point_mm"][1] + v_lat[1] * (700.0 if term["lat"] < 0 else -700.0),
                    170.0,
                    _validate_lisp_safe_str(f"{term['room']}  {int(round(term['flow_m3h']))} m3/h", "房间风口标注", max_len=64),
                )
            )
        for c_off in range(0, len(ann_entries), 4):
            chunk = ann_entries[c_off : c_off + 4]
            data = " ".join(f'({ax:.2f} {ay:.2f} {ah:.1f} "{at}")' for ax, ay, ah, at in chunk)
            ann_body = (
                f'(setq s (vlax-ename->vla-object (handent "{seed_ann_h}"))) '
                f"(foreach kv '({data}) "
                "(setq ob (vla-copy s)) "
                "(vla-put-TextString ob (cadddr kv)) (vla-put-height ob (caddr kv)) "
                "(vla-put-TextAlignmentPoint ob (vlax-3d-point (car kv) (cadr kv) 0.0)) "
                '(vla-update ob) (print (list "ANN" (vla-get-Handle ob)) f))'
            )
            live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-ann-{c_off}", ann_body, read_only=False, stable=stable)

        sched_rows.append((fcu_tag, zid, int(round(total_flow)), water_dn))
        zone_plans.append(
            {
                "z_idx": z_idx,
                "zid": zid,
                "z_objs": z_objs,
                "fcu_tag": fcu_tag,
                "fcu_pt": fcu_pt,
                "u": u,
                "v_lat": v_lat,
                "rot_deg": rot_deg,
                "water_dn": water_dn,
                "height_mm": height_mm,
                "elev_z": elev_z,
                "elev_m": elev_m,
                "ordered_terms": ordered_terms,
                "new_fcu_h": new_fcu_h,
                "new_collar_h": new_collar_h,
                "collar_end": collar_end,
                "w_cloned_hs": w_cloned_hs,
            }
        )

    # 1e. Place equipment schedule rows via seed_ann_h (AcDbText) BEFORE erasing seed handles
    if sched_rows:
        sched_y0 = -1600.0
        sched_items = [(2600.0, sched_y0, 200.0, "Equipment Schedule / FCU Air-Water")]
        for idx_r, (ftag, zc, qtot, wdn) in enumerate(sched_rows, 1):
            sched_items.append((2600.0, sched_y0 - 360.0 * idx_r, 175.0, f"{ftag} | {zc} | {qtot} m3/h | CHWS/R DN{wdn}"))
        for c_off in range(0, len(sched_items), 4):
            chunk = sched_items[c_off : c_off + 4]
            data = " ".join(f'({ax:.2f} {ay:.2f} {ah:.1f} "{_validate_lisp_safe_str(at, "设备表行", max_len=96)}")' for ax, ay, ah, at in chunk)
            sb = (
                f'(setq s (vlax-ename->vla-object (handent "{seed_ann_h}"))) '
                f"(foreach kv '({data}) "
                "(setq ob (vla-copy s)) "
                "(vla-put-TextString ob (cadddr kv)) (vla-put-height ob (caddr kv)) "
                "(vla-put-TextAlignmentPoint ob (vlax-3d-point (car kv) (cadr kv) 0.0)) "
                '(vla-update ob) (print (list "SCHED" (vla-get-Handle ob)) f))'
            )
            live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-sched-{c_off}", sb, read_only=False, stable=stable)

    # Stage 2: Erase ALL original Unjoined seed handles + obsolete Air-A texts BEFORE drawing trunks or unparking water headers
    all_erase = erase_seed_handles + erase_text_handles
    for c_off in range(0, len(all_erase), 22):
        chunk = all_erase[c_off : c_off + 22]
        hs = " ".join(f'"{h}"' for h in chunk)
        eb = f'(setq n 0) (foreach h \'({hs}) (setq e (handent h)) (if e (progn (entdel e) (setq n (1+ n))))) (print (list "ERASED" n) f)'
        live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-erase-{c_off}", eb, read_only=False, stable=stable)
    records.append({"op": "erase_seed_template", "cmd": "entdel", "removed_handles": all_erase, "status": "executed"})

    # Stage 3: Unpark & orient cloned water headers, draw FGHZ trunks/branches, and run SBLG
    for zp in zone_plans:
        z_idx = zp["z_idx"]
        zid = zp["zid"]
        z_objs = zp["z_objs"]
        fcu_tag = zp["fcu_tag"]
        fcu_pt = zp["fcu_pt"]
        u = zp["u"]
        v_lat = zp["v_lat"]
        rot_deg = zp["rot_deg"]
        water_dn = zp["water_dn"]
        height_mm = zp["height_mm"]
        elev_z = zp["elev_z"]
        elev_m = zp["elev_m"]
        ordered_terms = zp["ordered_terms"]
        new_fcu_h = zp["new_fcu_h"]
        new_collar_h = zp["new_collar_h"]
        collar_end = zp["collar_end"]
        w_cloned_str = " ".join(f'"{h}"' for h in zp["w_cloned_hs"])

        rot_w_lisp = (
            f'(if (/= (abs {rot_deg:.4f}) 0.0) (command "_.ROTATE" s "" "_non" \'({fcu_pt[0]:.4f} {fcu_pt[1]:.4f} 0.0) "{rot_deg:.4f}")) '
            if abs(rot_deg) > 1e-3
            else ""
        )
        w_place_body = (
            f"(setq s (ssadd)) (foreach h '({w_cloned_str}) (if (setq e (handent h)) (setq s (ssadd e s)))) "
            '(command "_.MOVE" s "" "_non" \'(0.0 0.0 0.0) "_non" \'(0.0 -30000.0 0.0)) '
            f"{rot_w_lisp}"
            "(setq lo nil n nil) "
            f"(foreach h '({w_cloned_str}) "
            "(if (setq e (handent h)) (progn (setq d (entget e) ob (vlax-ename->vla-object e)) "
            f'(if (and (= (cdr (assoc 0 d)) "TCH_PIPE") (= (vlax-get ob \'SysType) "空冷供水")) (progn (setq lo h) (vlax-put-property ob \'DNDiameter {float(water_dn):.4f}) (vla-update ob))) '
            f'(if (and (= (cdr (assoc 0 d)) "TCH_PIPE") (= (vlax-get ob \'SysType) "空冷回水")) (progn (setq n h) (vlax-put-property ob \'DNDiameter {float(water_dn):.4f}) (vla-update ob)))))) '
            '(print (list "WATER_SEED" lo n) f)'
        )
        raw_w_place = live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-w-place", w_place_body, read_only=False, stable=stable)
        m_ws = re.search(r'\("WATER_SEED"\s+"([A-F0-9]+)"\s+"([A-F0-9]+)"\)', raw_w_place)
        require(m_ws is not None, f"分区 {zid} 定位/配置水干管回执异常: {raw_w_place[:160]}")
        new_sup_h, new_ret_h = m_ws.groups()
        records.append(
            {
                "op": "clone_zone_seed",
                "cmd": "COPY+MOVE+ROTATE",
                "zone": zid,
                "fcu_handle": new_fcu_h,
                "collar_handle": new_collar_h,
                "supply_pipe": new_sup_h,
                "return_pipe": new_ret_h,
                "fcu_tag": fcu_tag,
                "status": "executed",
            }
        )

        # Build continuous trunk -> last branch polyline via proven FGHZ syntax
        seg_widths: list[int] = []
        for t_idx, term in enumerate(ordered_terms):
            b_duct = z_objs.get(term["duct_handle"], {})
            b_w = int(round(float((b_duct.get("fields") or {}).get("R2", 320))))
            if t_idx < len(ordered_terms) - 1:
                rem_q = math.fsum(t["flow_m3h"] for t in ordered_terms[t_idx:])
                w_cand, _, _ = _select_width(rem_q, 5.0, float(height_mm), DEFAULT_WIDTHS)
                w_val = max(w_cand, b_w)
            else:
                w_val = b_w
            if seg_widths and w_val > seg_widths[-1]:
                w_val = seg_widths[-1]
            seg_widths.append(w_val)

        poly_items: list[Any] = [[collar_end[0], collar_end[1]]]
        cur_w = seg_widths[0]
        trunk_pts: list[list[float]] = []
        for t_idx, term in enumerate(ordered_terms):
            tp_on_trunk = _add(fcu_pt, u, term["proj"])
            trunk_pts.append([tp_on_trunk[0], tp_on_trunk[1], elev_z])
            if t_idx > 0 and seg_widths[t_idx] < cur_w:
                prev_tp = trunk_pts[t_idx - 1]
                mid_x = round(0.5 * (prev_tp[0] + tp_on_trunk[0]), 4)
                mid_y = round(0.5 * (prev_tp[1] + tp_on_trunk[1]), 4)
                poly_items.append([mid_x, mid_y])
                poly_items.append(int(seg_widths[t_idx]))
                cur_w = seg_widths[t_idx]
        last_term = ordered_terms[-1]
        last_tp = trunk_pts[-1]
        last_sign = 1.0 if last_term["lat"] >= 0 else -1.0
        last_bdir = [v_lat[0] * last_sign, v_lat[1] * last_sign, 0.0]
        last_b_end = _add([last_term["point_mm"][0], last_term["point_mm"][1], elev_z], last_bdir, 200.0)
        poly_items.append([last_tp[0], last_tp[1]])
        poly_items.append([last_b_end[0], last_b_end[1]])

        trunk_body = _fghz_lisp_for_polyline(
            poly_items,
            seg_widths[0],
            height_mm,
            elev_m,
            repeat_first_section=True,
        )
        live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-trunk", trunk_body, read_only=False, stable=stable)
        records.append({"op": "create_continuous_trunk", "cmd": "FGHZ", "zone": zid, "widths": seg_widths, "status": "executed"})

        # Draw non-last branch takeoffs onto trunk so THvac30V1 inserts native Tees + flanges
        for t_idx in range(len(ordered_terms) - 1):
            term = ordered_terms[t_idx]
            tp_on_trunk = trunk_pts[t_idx]
            t_sign = 1.0 if term["lat"] >= 0 else -1.0
            b_dir = [v_lat[0] * t_sign, v_lat[1] * t_sign, 0.0]
            b_end = _add([term["point_mm"][0], term["point_mm"][1], elev_z], b_dir, 200.0)
            b_duct = z_objs.get(term["duct_handle"], {})
            br_w = int(round(float((b_duct.get("fields") or {}).get("R2", 320))))
            br_body = _fghz_lisp_for_duct(b_end, tp_on_trunk, br_w, height_mm, elev_m, flow_m3h=term["flow_m3h"])
            live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-z{z_idx}-br-{t_idx + 1}", br_body, read_only=False, stable=stable)
            records.append({"op": "create_branch_takeoff", "cmd": "FGHZ", "zone": zid, "terminal_id": term["terminal_id"], "status": "executed"})

        # Connect 3-port FCU water pipes via SBLG
        live_bridge.post_guarded_lisp(
            app, doc, work_path, f"gen-z{z_idx}-sblg", _sblg_lisp(new_fcu_h, new_sup_h, new_ret_h), read_only=False, stable=stable
        )
        records.append({"op": "connect_fcu_water", "cmd": "SBLG", "zone": zid, "fcu": new_fcu_h, "status": "executed"})

    # Stage 4: Run RCOV, scan live native air graph, BFS conserved R27 on every straight duct, write back R27, final RCOV+Regen
    rc1 = live_bridge.run_rcov(app, doc, work_path, tag="gen-rcov-1", stable=stable)
    records.append({"op": "recover_links_pre_balance", "cmd": "RCOV", "status": "executed", **rc1})

    air_scan, broken = live_bridge.scan_native_air(app, doc, work_path, read_only=False, tag="gen-bfs-scan", stable=stable)
    require(not broken, f"生成网络 RCOV 后存在断裂连接: {broken[:6]}")

    duct_flows: dict[str, float] = {}
    for zid, fcu_h in zone_fcu_runtime.items():
        # Collect connected component for zone FCU via bidirectional links
        comp: set[str] = {fcu_h}
        parent: dict[str, str | None] = {fcu_h: None}
        q_bfs = [fcu_h]
        while q_bfs:
            cur = q_bfs.pop(0)
            rec = air_scan[cur]
            for slot, peer in (rec.get("links") or {}).items():
                if cur == fcu_h and slot in ("2", "3"):
                    continue
                if peer in air_scan and peer not in comp:
                    comp.add(peer)
                    parent[peer] = cur
                    q_bfs.append(peer)
        comp_ducts = [
            h
            for h in comp
            if air_scan[h].get("dxf_class") == "TCH_DBHVACDUCT"
            and isinstance(air_scan[h].get("START"), list)
            and isinstance(air_scan[h].get("END"), list)
        ]
        for term in zone_terms_by_id[zid]:
            tp = term["point_mm"][:2]
            best_dh = min(
                comp_ducts,
                key=lambda dh: point_dist(tp, air_scan[dh]["START"][:2], air_scan[dh]["END"][:2]),
            )
            best_dist = point_dist(tp, air_scan[best_dh]["START"][:2], air_scan[best_dh]["END"][:2])
            require(best_dist <= 5.0, f"分区 {zid} 末端 {term['terminal_id']} 未落到生成风管上 (dist={best_dist:.2f} mm)")
            cur_n: str | None = best_dh
            while cur_n is not None:
                if air_scan[cur_n].get("dxf_class") == "TCH_DBHVACDUCT":
                    duct_flows[cur_n] = round(duct_flows.get(cur_n, 0.0) + float(term["flow_m3h"]), 4)
                cur_n = parent.get(cur_n)

    duct_items = sorted(duct_flows.items())
    for c_off in range(0, len(duct_items), 12):
        chunk = duct_items[c_off : c_off + 12]
        pa = " ".join(f'("{dh}" . {qv:.4f})' for dh, qv in chunk)
        qb = (
            f"(foreach kv '({pa}) (setq ob (vlax-ename->vla-object (handent (car kv)))) "
            "(if (vlax-property-available-p ob 'Hvac_R27 T) (vlax-put-property ob 'Hvac_R27 (cdr kv))) "
            '(vla-update ob) (print (list "BALANCED" (car kv) (vlax-get ob \'Hvac_R27)) f))'
        )
        live_bridge.post_guarded_lisp(app, doc, work_path, f"gen-q-{c_off}", qb, read_only=False, stable=stable)
    records.append({"op": "assign_conserved_flows", "cmd": "Hvac_R27", "duct_count": len(duct_flows), "status": "executed"})

    rc2 = live_bridge.run_rcov(app, doc, work_path, tag="gen-rcov-2", stable=stable)
    doc.Regen(1)
    _call_idle()
    records.append({"op": "recover_links_final", "cmd": "RCOV", "status": "executed", **rc2})
    return records


def _verify_live_generation_reopen_conserved(compiled: dict[str, Any], reopened: dict[str, Any]) -> dict[str, Any]:
    """Independently verify live G04 reopen conservation on real THvac30V1 air + water entities."""
    air_map = {handle(k): v for k, v in (reopened.get("air") or {}).items() if k != "broken_air_links"}
    water_map = {handle(k): v for k, v in (reopened.get("water") or {}).items()}
    fcus = [h for h, rec in air_map.items() if rec.get("dxf_class") == "TCH_DBHEQUIPMENT" and int(round(float(rec.get("RUNTIME", -1)))) == 8]
    ducts = [h for h, rec in air_map.items() if rec.get("dxf_class") == "TCH_DBHVACDUCT"]
    fittings = [h for h, rec in air_map.items() if rec.get("dxf_class") == "TCH_DBHFITTING"]
    terms = [h for h, rec in air_map.items() if rec.get("dxf_class") == "TCH_DBHEQUIPMENT" and int(round(float(rec.get("RUNTIME", -1)))) == 11]
    require(bool(fcus) and bool(ducts) and bool(fittings) and bool(terms), "重开后缺少原生 FCU/风管/管件/风口")

    comp_terms = [o for o in compiled["objects"].values() if o["kind"] == "terminal"]
    require(len(terms) == len(comp_terms), f"重开后风口数不符: {len(terms)} != {len(comp_terms)}")
    exp_total_q = round(math.fsum(float(o["fields"]["R27"]) for o in comp_terms), 4)
    got_total_q = round(math.fsum(float(air_map[h].get("R27", 0.0)) for h in terms), 4)
    require(abs(got_total_q - exp_total_q) <= 0.5, f"重开后风口总风量不符: {got_total_q} != {exp_total_q}")

    # BFS conservation per zone FCU
    for fh in fcus:
        comp: set[str] = {fh}
        parent: dict[str, str | None] = {fh: None}
        q_bfs = [fh]
        while q_bfs:
            cur = q_bfs.pop(0)
            for slot, peer in (air_map[cur].get("links") or {}).items():
                if cur == fh and slot in ("2", "3"):
                    continue
                if peer in air_map and peer not in comp:
                    comp.add(peer)
                    parent[peer] = cur
                    q_bfs.append(peer)
        comp_ducts = [h for h in comp if air_map[h].get("dxf_class") == "TCH_DBHVACDUCT"]
        require(bool(comp_ducts), f"盘管 {fh} 风路无连通直风管")
        # Assign terminals belonging to this FCU component (within 5 mm of component duct)
        duct_sum: dict[str, float] = {h: 0.0 for h in comp_ducts}
        for th in terms:
            tp = air_map[th]["PT0"][:2]
            best_dh = min(comp_ducts, key=lambda dh: point_dist(tp, air_map[dh]["START"][:2], air_map[dh]["END"][:2]))
            if point_dist(tp, air_map[best_dh]["START"][:2], air_map[best_dh]["END"][:2]) <= 5.0:
                q_val = float(air_map[th]["R27"])
                cur_n: str | None = best_dh
                while cur_n is not None:
                    if cur_n in duct_sum:
                        duct_sum[cur_n] = round(duct_sum[cur_n] + q_val, 4)
                    cur_n = parent.get(cur_n)
        for dh, want_q in duct_sum.items():
            actual_q = float(air_map[dh].get("R27", -1.0))
            require(abs(actual_q - want_q) <= 0.5, f"重开后风管 {dh} 风量未守恒: 实测 {actual_q} != 下游累计 {want_q}")

    pipes = [rec for rec in water_map.values() if rec.get("dxf_class") == "TCH_PIPE"]
    systypes = {rec.get("SYSTYPE") for rec in pipes}
    if any(o["kind"] == "pipe" for o in compiled["objects"].values()):
        require({"空冷供水", "空冷回水"} <= systypes, f"重开后缺少空冷供/回水管道: {sorted(systypes)}")

    return {
        "op": "live_generation",
        "fcu_count": len(fcus),
        "duct_count": len(ducts),
        "fitting_count": len(fittings),
        "terminal_count": len(terms),
        "total_flow_m3h": got_total_q,
        "water_pipe_count": len(pipes),
    }


def stage_live_generation(
    source_dwg: Path,
    job_dir: Path,
    compiled: dict[str, Any],
    *,
    expected_selection: dict[str, Any],
    seed_fcu_handle: str | None = None,
    seed_terminal_handle: str | None = None,
    seed_annotation_handle: str | None = None,
    seed_schedule_handle: str | None = None,
    sblg_triples: list[tuple[str, str, str]] | None = None,
    allow_partial: bool = False,
    live_strategy: str = "legacy_stepwise",
    live_config: dict[str, Any] | None = None,
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze complete compiled steps, seed handles, SBLG triples & expected_selection into job_dir/plan.json (zero COM)."""
    from . import executor

    plan_cmd = build_desktop_commands(compiled)
    # Validate all string tokens up front before staging
    for step in plan_cmd["steps"]:
        if step["op"] == "place_fcu_from_seed":
            _validate_lisp_safe_str(step["tag"], "设备代号", max_len=64)
        elif step["op"] == "create_pipe":
            _validate_lisp_safe_str(step["systype"], "水管系统类型", max_len=32)
        elif step["op"] == "place_annotation_from_seed":
            _validate_lisp_safe_str(step["text"], "标注文字", max_len=128)
    require(
        isinstance(expected_selection, dict) and expected_selection.get("mode") in ("exact_handles", "dual_system", "semantic_mapping", "dual_semantic"),
        "必须冻结明确的预期选集契约 expected_selection",
    )
    require(live_strategy in ("legacy_stepwise", "continuous_fghz_seed_sblg"), f"不支持的实机生成策略: {live_strategy!r}")
    norm_triples = [[handle(a), handle(b), handle(c)] for a, b, c in (sblg_triples or [])]
    payload: dict[str, Any] = {
        "op": "live_generation",
        "compiled_sha256": compiled["compiled_sha256"],
        "compiled": deepcopy(compiled),
        "desktop_commands": plan_cmd,
        "seeds": {
            "fcu": handle(seed_fcu_handle) if seed_fcu_handle else None,
            "terminal": handle(seed_terminal_handle) if seed_terminal_handle else None,
            "annotation": handle(seed_annotation_handle) if seed_annotation_handle else None,
            "schedule": handle(seed_schedule_handle) if seed_schedule_handle else None,
        },
        "sblg_triples": norm_triples,
        "allow_partial": bool(allow_partial),
        "expected_selection": deepcopy(expected_selection),
    }
    if live_strategy != "legacy_stepwise":
        payload["live_strategy"] = live_strategy
    if live_config is not None:
        payload["live_config"] = deepcopy(live_config)
    return executor.prepare_execution(
        job_dir,
        source_dwg,
        payload,
        confirmation=confirmation,
        user_prepare_confirm=user_prepare_confirm,
        project_binding=project_binding,
    )


def execute_staged_generation(
    job_dir: Path,
    *,
    request_id: str,
    review_sha256: str,
    plan_sha256: str,
    user_authorized_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    user_explicit_confirm: bool,
    select_fn: Any,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    allow_cleared_pid: bool = False,
    superseding_authorization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Reload frozen plan.json from job_dir and execute strictly from frozen generation plan."""
    from . import executor
    from .guard import ExecutionGate

    require(select_fn is not None, "execute_staged_generation 必须提供非空 select_fn")
    plan, _review, _manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=plan_sha256
    )
    require(plan.get("op") == "live_generation", f"工作包类型不匹配: {plan.get('op')!r}")
    frozen_compiled = plan["compiled"]
    frozen_seeds = plan["seeds"]
    frozen_triples = [tuple(t) for t in plan["sblg_triples"]]
    frozen_allow_partial = bool(plan["allow_partial"])
    frozen_expected_selection = plan["expected_selection"]
    frozen_strategy = plan.get("live_strategy", "legacy_stepwise")
    frozen_live_config = plan.get("live_config")

    def _apply(app, doc, work_path, stable, idle, log):
        if frozen_strategy == "continuous_fghz_seed_sblg":
            require(isinstance(frozen_live_config, dict), "continuous_fghz_seed_sblg 缺少 live_config")
            return _execute_continuous_fghz_seed_sblg(
                frozen_compiled,
                frozen_live_config,
                app,
                doc,
                work_path,
                stable=stable,
                idle=idle,
            )
        tok = _AUTHORIZED_GEN_TOKEN.set(_GEN_AUTH_SECRET)
        try:
            return execute_live_generation(
                frozen_compiled,
                app,
                doc,
                work_path,
                stable=stable,
                seed_fcu_handle=frozen_seeds["fcu"],
                seed_terminal_handle=frozen_seeds["terminal"],
                seed_annotation_handle=frozen_seeds["annotation"],
                seed_schedule_handle=frozen_seeds["schedule"],
                sblg_triples=frozen_triples or None,
                defer_xtxz_to_reopen=True,
                allow_partial=frozen_allow_partial,
            )
        finally:
            _AUTHORIZED_GEN_TOKEN.reset(tok)

    def _verify_reopen(before, reopened):
        air_cnt = len(reopened.get("air", {}))
        water_cnt = len(reopened.get("water", {}))
        require(air_cnt > 0, "重开后未扫描到任何生成的风系统原生对象")
        if frozen_strategy == "continuous_fghz_seed_sblg":
            erased = {handle(h) for h in ((frozen_live_config or {}).get("erase_seed_handles") or [])}
            leaked = sorted(erased & (set(reopened.get("air") or {}) | set(reopened.get("water") or {})))
            require(not leaked, f"重开后仍残留应替换的种子对象: {leaked[:8]}")
            conserved = _verify_live_generation_reopen_conserved(frozen_compiled, reopened)
            return {
                **conserved,
                "compiled_sha256": plan["compiled_sha256"],
                "air_objects": air_cnt,
                "water_objects": water_cnt,
            }
        return {
            "op": "live_generation",
            "compiled_sha256": plan["compiled_sha256"],
            "air_objects": air_cnt,
            "water_objects": water_cnt,
        }

    return executor.execute_authorized(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        _apply,
        expected_plan_sha256=plan_sha256,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        select_fn=select_fn,
        expected_selection=frozen_expected_selection,
        verify_reopen_fn=_verify_reopen,
        check_untargeted_unchanged=False,
        allow_new_entities=True,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        allow_cleared_pid=allow_cleared_pid,
        superseding_authorization=superseding_authorization,
    )


def reopen_and_verify(dwg_path: Path) -> dict[str, Any]:
    """Independent disk-reopen verifier: reloads saved DWG and proves native validity without planner hints."""
    payload, digest = load_sim_dwg(dwg_path)
    require(payload.get("version") == "AC1032" and payload.get("units") == "Millimeters", "非 AC1032 毫米图纸")
    require(payload.get("proxy_count", 0) == 0, "发现 ACAD_PROXY_ENTITY")
    objs = payload.get("objects", {})
    require(bool(objs), "图纸无任何对象")

    # Ensure zero plain AcDbLine posing as native HVAC/pipe objects
    for h, obj in objs.items():
        require(obj.get("dxf_class") != "Line" and obj.get("object_name") != "AcDbLine", f"发现普通线段冒充构件: {h}")
        require(obj.get("dxf_class") in T30_CLASSES, f"未覆盖对象类型 {obj.get('dxf_class')} at {h}")

    # Verify reciprocal air ports, endpoint tolerance, flow conservation, and water chains
    from .model import SimDocument

    doc = SimDocument(dwg_path, payload, read_only=True)
    zones = sorted({o.extra.get("zone") for o in doc.objects.values() if o.extra.get("zone")})
    require(bool(zones), "未找到分区元数据")

    zone_results: dict[str, Any] = {}
    for z in zones:
        z_objs = {h: o.to_dict() for h, o in doc.objects.items() if o.extra.get("zone") == z}
        fcus = [h for h, o in z_objs.items() if o["kind"] == "fcu"]
        ducts = {h for h, o in z_objs.items() if o["kind"] == "duct"}
        terms = {h for h, o in z_objs.items() if o["kind"] == "terminal"}
        require(len(fcus) == 1 and ducts and terms, f"分区 {z} 缺少盘管、风管或风口")
        fcu_h = fcus[0]

        # Build air graph from bidirectional ports
        graph: dict[str, set[str]] = {h: set() for h, o in z_objs.items() if o["kind"] in AIR_KINDS - {"terminal"}}
        for h in list(graph):
            o = z_objs[h]
            for slot, peer in o["ports"].items():
                if o["kind"] == "fcu" and slot in ("2", "3"):
                    continue
                require(peer in graph, f"端口悬空或跨区: {h}.{slot} -> {peer}")
                peer_o = z_objs[peer]
                require(h in peer_o["ports"].values(), f"非双向互指端口: {h} <-> {peer}")
                graph[h].add(peer)
                if "fcu" not in (o["kind"], peer_o["kind"]) and "flex" not in (o["kind"], peer_o["kind"]):
                    p_slot = next(s for s, v in peer_o["ports"].items() if v == h)
                    pa = endpoint_for(o, slot)
                    pb = endpoint_for(peer_o, p_slot)
                    require(pa is not None and pb is not None and math.dist(pa, pb) <= TOL, f"端口裂隙 {h}<->{peer}")
                    require(section_for(o, slot) == section_for(peer_o, p_slot), f"端口截面不一致 {h}<->{peer}")

        # BFS tree from FCU
        parent: dict[str, str | None] = {fcu_h: None}
        order = [fcu_h]
        for cur in order:
            for nxt in sorted(graph[cur]):
                if nxt == parent[cur]:
                    continue
                require(nxt not in parent, f"分区 {z} 风路成环: {nxt}")
                parent[nxt] = cur
                order.append(nxt)
        require(set(order) == set(graph), f"分区 {z} 存在孤立风管/管件")

        # Verify every terminal maps to a leaf duct & flow conservation holds
        duct_flow_sum = {h: 0.0 for h in ducts}
        leaves = {h for h in order if h != fcu_h and len(graph[h]) == 1}
        for th in terms:
            to = z_objs[th]
            leaf = to["extra"].get("duct_handle")
            require(leaf in leaves and leaf in ducts, f"风口 {th} 未落在末支风管")
            pt = to["geometry"]["PT0"]
            g = z_objs[leaf]["geometry"]
            require(point_dist(pt[:2], g["START"][:2], g["END"][:2]) <= 0.5, f"风口 {th} 坐标未落在直段 {leaf}")
            q = float(to["fields"]["R27"])
            cur = leaf
            while cur is not None:
                if cur in duct_flow_sum:
                    duct_flow_sum[cur] = round(duct_flow_sum[cur] + q, 4)
                cur = parent[cur]

        for dh in ducts:
            actual_q = float(z_objs[dh]["fields"]["R27"])
            require(abs(actual_q - duct_flow_sum[dh]) < 1e-3, f"直管 {dh} 风量不守恒: {actual_q} vs {duct_flow_sum[dh]}")

        # Verify XTXZ air & water selection sets
        air_sel = doc.xtxz_select("air", fcu_h)
        water_sel = doc.xtxz_select("water", fcu_h)
        overlap = sorted(set(air_sel["selected"]) & set(water_sel["selected"]))
        require(overlap == [fcu_h], f"分区 {z} 风水选集交集应唯一为 {fcu_h}, 实际={overlap}")
        zone_results[z] = {
            "fcu_handle": fcu_h,
            "total_flow_m3h": duct_flow_sum[fcu_h] if fcu_h in duct_flow_sum else round(sum(float(z_objs[th]["fields"]["R27"]) for th in terms), 4),
            "air_selected": air_sel["count"],
            "water_selected": water_sel["count"],
            "overlap": overlap,
        }

    return {
        "verified": True,
        "disk_sha256": digest,
        "object_count": len(doc.objects),
        "zones": zone_results,
    }


def execute_in_sim_host(compiled: dict[str, Any], target_dir: Path, filename: str = "generated.dwg", host: SimHost | None = None) -> dict[str, Any]:
    """Write compiled native network in simulated T30 host, save to disk, close, and independently reopen-verify."""
    h_obj = host if host is not None else SimHost(pid=99200)
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / filename
    # Start from an empty saved template on disk, open, write native objects, save, close, reopen read-only
    empty_payload = {
        "format": "T30_NATIVE_SIM_DWG_V1",
        "version": "AC1032",
        "units": "Millimeters",
        "objects": {},
    }
    save_sim_dwg(out_path, empty_payload)

    doc = h_obj.open_document(out_path, read_only=False)
    try:
        doc.metadata = deepcopy(compiled["metadata"])
        for obj_dict in compiled["objects"].values():
            doc.add_object(SimObject.from_dict(obj_dict))
        saved_sha = doc.save()
    finally:
        h_obj.close_document(doc)

    reopen_report = reopen_and_verify(out_path)
    require(reopen_report["disk_sha256"] == saved_sha, "重开磁盘指纹不一致")
    return {
        "dwg_path": str(out_path),
        "saved_sha256": saved_sha,
        "reopen_verification": reopen_report,
        "desktop_commands": build_desktop_commands(compiled),
    }
