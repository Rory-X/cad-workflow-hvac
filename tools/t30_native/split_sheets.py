"""G08 SampleProject 5F native split-sheet generator (N-5F-A-01 / N-5F-W-01 + A1 1:150 CJK PDFs), full H10 topology, live COM workflow & cross-DWG auditor."""

from __future__ import annotations

from copy import deepcopy
import csv
import math
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any

import pymupdf

from .guard import ExecutionGate
from .model import (
    BASE,
    RUNTIME_KINDS,
    SimDocument,
    SimObject,
    T30_CLASSES,
    TOL,
    handle,
    load_sim_dwg,
    read_json,
    require,
    save_sim_dwg,
    sha256_file,
)

H10_DIR = BASE / "projects/SampleProject/stage-v1/H10"
H10_VERIFY_DIR = H10_DIR / "核验"
H10_MASTER = BASE / "projects/SampleProject/stage-v1/master.json"
PLANNING_JSON = BASE / "projects/SampleProject/出图规划.json"

AIR_DWG_NAME = "N-5F-A-01-五层风管平面图.dwg"
AIR_PDF_NAME = "N-5F-A-01-五层风管平面图.pdf"
WATER_DWG_NAME = "N-5F-W-01-五层冷冻水管平面图.dwg"
WATER_PDF_NAME = "N-5F-W-01-五层冷冻水管平面图.pdf"

RETIRED_R01_AIR_PDF_SHA = "5deb67b19e1bb9f22509045f1f139121a906462d85f35a03273c423235414e9d"
RETIRED_R01_WATER_PDF_SHA = "7a406aa3b825aff3093ff9edf7a5903858c6977c33f75671d95cc11bc087d44e"
H10_REGISTERED_SOURCE_SHA256 = "9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397"
FORBIDDEN_W2_TRIAL_RESULT_SHA256 = "2b3e6c85c1ed3056786ca68520db81d00172fdc6df02fd1b5a4cd6a5a2cfbdc8"

# 4 dispersed non-collinear architectural grid intersections aligned to real H10 WCS bounds
# (H10 air WCS spans X=[6056050, 6157900], Y=[-107200, -94800])
SHARED_GRID_INTERSECTIONS = [
    {"id": "G-A/1", "point_mm": [6056050.0, -94800.0, 0.0]},
    {"id": "G-A/8", "point_mm": [6157900.0, -94800.0, 0.0]},
    {"id": "G-D/8", "point_mm": [6157900.0, -107200.0, 0.0]},
    {"id": "G-D/1", "point_mm": [6056050.0, -107200.0, 0.0]},
]

# Verified 5F plot-window _AXISO axis bubble inserts (16 bottom + 4 left + 4 right = 24 inserts)
H10_5F_WINDOW_AXISO_BUBBLES = frozenset({
    "34504", "34508", "3450C", "34510", "34514", "34519", "3451E", "34522",
    "34526", "3452B", "34530", "34534", "34538", "3453C", "34540", "34544",
    "3454D", "34551", "34555", "34559", "3455D", "34561", "34565", "34569",
})

# A1 landscape in points (841 mm x 594 mm)
A1_W_PT = 841.0 * 72.0 / 25.4
A1_H_PT = 594.0 * 72.0 / 25.4
CJK_FONT_FILE = Path("WINDOWS_FONT_ROOT/simhei.ttf")

EXPECTED_H10_AIR_PER_ZONE = {"C1": 17, "C2": 33, "C3": 17, "E1": 44, "E2": 23, "W1": 32, "W2": 44}
H10_REQUIRED_FCU_HANDLES = frozenset({"3BDD0", "3BE0B", "3BE13", "3BE1B", "3BE23", "3BE2B", "3BE33"})
H10_REQUIRED_GRID_HANDLES = frozenset({
    "344BB", "344BC", "344BF", "344C0", "344C3", "344C4", "344C7", "344C8", "344CB", "344CC",
    "344CF", "344D0", "344D1", "344D4", "344D5", "344D6", "344D9", "344DA", "344DD", "344DE",
    "344E1", "344E2", "344E3", "344E6", "344E7", "344E8", "344EB", "344EC", "344EF", "344F0",
    "344F3", "344F4", "344F7", "344F8", "344FB", "344FC", "34503", "34507", "3450B", "3450F",
    "34513", "34517", "3451C", "34521", "34525", "34529", "3452E", "34533", "34537", "3453B",
    "3453F", "34543", "3455C", "34560", "34564", "34568", "34570", "34571", "34574", "34575",
    "5525", "5526", "5527", "5528", "5529", "552A", "552B", "552C", "552D", "552E",
    "552F", "5530", "5531", "5532", "5533", "5534", "5535", "5536", "5537", "5538",
    "5539", "553A", "553B", "553C", "553D", "553E", "553F", "5540", "5541", "5542",
    "5543", "5544", "5545", "5546", "5547", "5548", "5549", "554A", "554B", "554C",
    "554D", "554E", "554F", "5550", "5551", "5552", "5553", "5554", "5555", "5556",
    "5557", "5558", "5559", "555E", "555F", "5560", "5561", "640C", "640D", "6415", "6416",
})
H10_REQUIRED_PROTECTED_HANDLES = H10_REQUIRED_FCU_HANDLES | H10_REQUIRED_GRID_HANDLES
H10_V3_REQUIRED_PROTECTED_HANDLES = H10_REQUIRED_PROTECTED_HANDLES | H10_5F_WINDOW_AXISO_BUBBLES
H10_EXPECTED_WATER_TOTAL_OBJECTS = 117  # 7 FCUs + 54 TCH_PIPE + 56 TCH_PIPEFITTING

# Verified in Wave 6/7 across binary sample-floor.dwg (t30_disk) & live AutoCAD+T30 COM memory:
# historical st["water"] misattributed 12 FCU-branch horizontal elbows as VPIPE-* and 2 main-riser elbows as PIPE-*.
H10_WATER_FITTING_DISK_LIVE_LAYER_CORRECTIONS: dict[str, str] = {
    "3BFEB": "PIPE-空冷回水",
    "3BFED": "PIPE-空冷供水",
    "3BFF7": "PIPE-空冷回水",
    "3BFF9": "PIPE-空冷供水",
    "3C003": "PIPE-空冷回水",
    "3C005": "PIPE-空冷供水",
    "3C00C": "VPIPE-空冷供水",
    "3C00D": "VPIPE-空冷回水",
    "3C01B": "PIPE-空冷回水",
    "3C01D": "PIPE-空冷供水",
    "3C027": "PIPE-空冷回水",
    "3C029": "PIPE-空冷供水",
    "3C033": "PIPE-空冷回水",
    "3C035": "PIPE-空冷供水",
}


def _offset_pt(pt: list[float], origin: list[float]) -> list[float]:
    return [round(float(pt[i]) + float(origin[i]), 4) for i in range(3)]


def _load_SampleProject_5f_baseline() -> dict[str, Any]:
    master = read_json(H10_MASTER)
    origin = master["origin_mm"]
    air_map = read_json(H10_VERIFY_DIR / "风系统端口映射.json")
    reopen_map = read_json(H10_VERIFY_DIR / "天正重开回读.json")

    fcus: list[dict[str, Any]] = []
    with (H10_DIR / "七区设备与接口.csv").open("r", encoding="utf-8-sig") as fp:
        for row in csv.DictReader(fp):
            zid = row["分区"].strip()
            fcus.append(
                {
                    "zone": zid,
                    "tag": f"FCU-{zid}",
                    "model_note": row["设备代号（非订货型号）"].strip(),
                    "rooms": [x.strip() for x in row["试排房号"].split("/")],
                    "air_flow_m3h": float(row["循环送风m³/h"]),
                    "water_flow_m3h": float(row["盘管支路预留m³/h"]),
                    "water_dn": int(row["接管试径"].replace("DN", "")),
                    "point_mm": [float(row["基点X mm"]), float(row["基点Y mm"]), float(row["基点Z mm"])],
                    "orientation_deg": 0.0 if zid in ("W1", "E2") else 90.0,
                    "h10_fcu_handle": row["设备句柄"].strip().upper(),
                }
            )

    water_raw = deepcopy(reopen_map["st"]["water"])
    corrections_applied = 0
    for h_corr, real_layer in H10_WATER_FITTING_DISK_LIVE_LAYER_CORRECTIONS.items():
        if h_corr in water_raw and water_raw[h_corr].get("layer") != real_layer:
            water_raw[h_corr]["layer"] = real_layer
            corrections_applied += 1

    return {
        "origin_mm": origin,
        "fcus": fcus,
        "air_raw": air_map["raw"],
        "air_groups": air_map["groups"],
        "water_raw": water_raw,
        "water_layer_corrections_applied": corrections_applied,
        "water_fcu_ports": reopen_map["st"]["ports"],
    }


def _build_air_sheet_payload(base: dict[str, Any], revision: str = "R02") -> dict[str, Any]:
    """Build full 210-object connected H10 air network in independent handle namespace 0xA000+."""
    objects: dict[str, dict[str, Any]] = {}
    origin = base["origin_mm"]
    cur_h = 0xA000

    def next_h() -> str:
        nonlocal cur_h
        h = f"{cur_h:X}"
        cur_h += 1
        return h

    for g in SHARED_GRID_INTERSECTIONS:
        gh = next_h()
        objects[gh] = SimObject(
            handle=gh,
            dxf_class="TextEntity",
            object_name=T30_CLASSES["TextEntity"],
            layer="ARCH-底图",
            kind="grid_ref",
            text=g["id"],
            geometry={"PT0": g["point_mm"]},
            extra={"grid_id": g["id"]},
        ).to_dict()

    # Map every old H10 air handle -> fresh 0xAxxx handle (zero reuse of H10 handles or Water handles!)
    old_to_new: dict[str, str] = {}
    handle_zone: dict[str, str] = {}
    term_to_leaf: dict[str, tuple[str, str]] = {}
    fcu_meta = {f["zone"]: f for f in base["fcus"]}

    for zid, grp in sorted(base["air_groups"].items()):
        for old_h in sorted(grp["all"]):
            old_to_new[old_h] = next_h()
            handle_zone[old_h] = zid
        for seg in grp["segments"]:
            th = seg["terminal"]
            leaf_d = seg["ducts"][-1]
            term_to_leaf[th] = (leaf_d, f"5F-{int(seg['room']):02d}")

    for old_h, new_h in sorted(old_to_new.items()):
        raw = base["air_raw"][old_h]
        zid = handle_zone[old_h]
        rt = int(raw["RUNTIME"])
        kind = RUNTIME_KINDS[rt]
        cls = raw["class"]
        geom: dict[str, Any] = {}
        for gk in ("START", "END", "PT0", "PT1", "PT2", "PT3"):
            if gk in raw:
                geom[gk] = _offset_pt(raw[gk], origin)
        fields: dict[str, Any] = {"RUNTIME": rt}
        for fk in ("R2", "R3", "R5", "R6", "R7", "R8", "R9", "R10", "R27", "R28", "S3", "S4", "S5", "S18"):
            if fk in raw:
                fields[fk] = raw[fk]
        ports = {slot: old_to_new[peer] for slot, peer in raw.get("links", {}).items() if peer in old_to_new}
        extra: dict[str, Any] = {"zone": zid}
        if kind == "fcu":
            fm = fcu_meta[zid]
            fields["S5"] = fm["tag"]
            geom["PT0"] = fm["point_mm"]
            extra.update(
                {
                    "orientation_deg": fm["orientation_deg"],
                    "rooms": fm["rooms"],
                    "revision": revision,
                }
            )
        elif kind == "terminal" and old_h in term_to_leaf:
            leaf_old, room_id = term_to_leaf[old_h]
            extra["duct_handle"] = old_to_new[leaf_old]
            extra["room"] = room_id

        objects[new_h] = SimObject(
            handle=new_h,
            dxf_class=cls,
            object_name=T30_CLASSES[cls],
            layer=raw["layer"],
            kind=kind,
            fields=fields,
            geometry=geom,
            ports=ports,
            extra=extra,
        ).to_dict()

    # Air distribution table (分风表)
    tbl_h = next_h()
    objects[tbl_h] = SimObject(
        handle=tbl_h,
        dxf_class="TCH_SHEET",
        object_name=T30_CLASSES["TCH_SHEET"],
        layer="HVAC-设备表",
        kind="schedule_table",
        geometry={"PT0": [6160000.0, -107200.0, 0.0]},
        extra={
            "table_title": "五层分风表",
            "discipline": "supply_air",
            "rows": [
                {
                    "tag": f["tag"],
                    "zone": f["zone"],
                    "rooms": f["rooms"],
                    "air_flow_m3h": f["air_flow_m3h"],
                    "terminal_count": len(base["air_groups"][f["zone"]]["segments"]),
                }
                for f in base["fcus"]
            ],
        },
    ).to_dict()

    return {
        "format": "T30_NATIVE_SIM_DWG_V1",
        "version": "AC1032",
        "units": "Millimeters",
        "tilemode": 1,
        "ucsorg": [0, 0, 0],
        "ucsxdir": [1, 0, 0],
        "ucsydir": [0, 1, 0],
        "proxy_count": 0,
        "metadata": {
            "project": "SampleProject",
            "floor": "5F",
            "level": "+17.100 m",
            "sheet_number": "N-5F-A-01",
            "sheet_title": "五层风管平面图",
            "discipline": "supply_air",
            "paper": "A1 landscape",
            "scale": "1:150",
            "revision": revision,
        },
        "objects": objects,
    }


def _build_water_sheet_payload(base: dict[str, Any], revision: str = "R02") -> dict[str, Any]:
    """Build full 110-object connected H10 water network + 7 shared FCUs in independent handle namespace 0xB000+."""
    objects: dict[str, dict[str, Any]] = {}
    origin = base["origin_mm"]
    cur_h = 0xB000

    def next_h() -> str:
        nonlocal cur_h
        h = f"{cur_h:X}"
        cur_h += 1
        return h

    for g in SHARED_GRID_INTERSECTIONS:
        gh = next_h()
        objects[gh] = SimObject(
            handle=gh,
            dxf_class="TextEntity",
            object_name=T30_CLASSES["TextEntity"],
            layer="ARCH-底图",
            kind="grid_ref",
            text=g["id"],
            geometry={"PT0": g["point_mm"]},
            extra={"grid_id": g["id"]},
        ).to_dict()

    # 7 shared FCUs in independent 0xBxxx handle namespace
    fcu_by_zone: dict[str, str] = {}
    for fcu in base["fcus"]:
        fh = next_h()
        fcu_by_zone[fcu["zone"]] = fh
        objects[fh] = SimObject(
            handle=fh,
            dxf_class="TCH_DBHEQUIPMENT",
            object_name=T30_CLASSES["TCH_DBHEQUIPMENT"],
            layer="PIPE-设备",
            kind="fcu",
            fields={"RUNTIME": 8, "R2": 1300.0, "R3": 120.0, "S3": "冷冻水", "S4": "风机盘管", "S5": fcu["tag"]},
            geometry={"PT0": fcu["point_mm"]},
            extra={
                "zone": fcu["zone"],
                "orientation_deg": fcu["orientation_deg"],
                "rooms": fcu["rooms"],
                "revision": revision,
            },
        ).to_dict()

    # Map all 110 H10 water objects (54 TCH_PIPE + 56 TCH_PIPEFITTING) to fresh 0xBxxx handles
    old_to_new: dict[str, str] = {old_h: next_h() for old_h in sorted(base["water_raw"])}
    fit_pts: dict[str, list[float]] = {}
    pipe_ends: dict[str, tuple[list[float], list[float], str]] = {}

    for old_h, new_h in sorted(old_to_new.items()):
        raw = base["water_raw"][old_h]
        cls = raw["kind"]
        lo = _offset_pt(raw["lo"], origin)
        hi = _offset_pt(raw["hi"], origin)
        if cls == "TCH_PIPE":
            fields = {
                "SYSTYPE": raw["SYSTYPE"],
                "DNDiameter": float(raw["DNDIAMETER"]),
                "DNDIAMETER": float(raw["DNDIAMETER"]),
                "Length": float(raw["LENGTH"]),
                "LENGTH": float(raw["LENGTH"]),
                "SElevation": float(raw["SELEVATION"]),
                "EElevation": float(raw["EELEVATION"]),
                "FlowDir": raw["FLOWDIR"],
                "FLOWDIR": raw["FLOWDIR"],
            }
            geom = {"lo": lo, "hi": hi, "start": lo, "end": hi}
            pipe_ends[new_h] = (lo, hi, raw["SYSTYPE"])
            kind = "pipe"
        else:
            fields = {
                "FITTINGTYPE": raw["FITTINGTYPE"],
                "INUMBER": int(round(float(raw["INUMBER"]))),
            }
            geom = {"lo": lo, "hi": hi}
            fit_pts[new_h] = lo
            kind = "pipe_fitting"

        objects[new_h] = SimObject(
            handle=new_h,
            dxf_class=cls,
            object_name=T30_CLASSES[cls],
            layer=raw["layer"],
            kind=kind,
            fields=fields,
            geometry=geom,
        ).to_dict()

    # Wire exact reciprocal pipe <-> fitting ports using real 3D node coincidence (<= TOL)
    for ph, (p_lo, p_hi, systype) in sorted(pipe_ends.items()):
        for slot, end_pt in [("1", p_lo), ("2", p_hi)]:
            # Match fitting of same system (layer contains systype) within TOL
            hits = [
                fh
                for fh, fpt in fit_pts.items()
                if math.dist(end_pt, fpt) <= 0.5 and systype in objects[fh]["layer"]
            ]
            require(len(hits) == 1, f"水管 {ph} 端点 {slot} 对应管件不唯一: {hits}")
            fh = hits[0]
            objects[ph]["ports"][slot] = fh
            f_ports = objects[fh]["ports"]
            f_slot = str(len(f_ports) + 1)
            f_ports[f_slot] = ph

    # Wire each FCU's supply (slot 2) & return (slot 3) port to its H10 entry pipe
    for zid, pinfo in sorted(base["water_fcu_ports"].items()):
        fcu_h = fcu_by_zone[zid]
        objects[fcu_h]["ports"]["2"] = old_to_new[pinfo["s"]]
        objects[fcu_h]["ports"]["3"] = old_to_new[pinfo["r"]]

    # Water schedule table (接管表)
    tbl_h = next_h()
    objects[tbl_h] = SimObject(
        handle=tbl_h,
        dxf_class="TCH_SHEET",
        object_name=T30_CLASSES["TCH_SHEET"],
        layer="HVAC-设备表",
        kind="schedule_table",
        geometry={"PT0": [6160000.0, -107200.0, 0.0]},
        extra={
            "table_title": "五层冷冻水接管表",
            "discipline": "chilled_water",
            "rows": [
                {
                    "tag": f["tag"],
                    "zone": f["zone"],
                    "rooms": f["rooms"],
                    "water_dn": f["water_dn"],
                    "water_flow_m3h": f["water_flow_m3h"],
                }
                for f in base["fcus"]
            ],
        },
    ).to_dict()

    return {
        "format": "T30_NATIVE_SIM_DWG_V1",
        "version": "AC1032",
        "units": "Millimeters",
        "tilemode": 1,
        "ucsorg": [0, 0, 0],
        "ucsxdir": [1, 0, 0],
        "ucsydir": [0, 1, 0],
        "proxy_count": 0,
        "metadata": {
            "project": "SampleProject",
            "floor": "5F",
            "level": "+17.100 m",
            "sheet_number": "N-5F-W-01",
            "sheet_title": "五层冷冻水管平面图",
            "discipline": "chilled_water",
            "paper": "A1 landscape",
            "scale": "1:150",
            "revision": revision,
        },
        "objects": objects,
    }


def _insert_cjk(page: Any, pt: Any, text: str, fontsize: float) -> None:
    if CJK_FONT_FILE.is_file():
        page.insert_text(pt, text, fontname="cjk", fontfile=str(CJK_FONT_FILE), fontsize=fontsize)
    else:
        page.insert_text(pt, text, fontname="china-s", fontsize=fontsize)


def _render_a1_pdf(payload: dict[str, Any], out_pdf: Path) -> str:
    """Render single-page A1 landscape 1:150 PDF with real CJK font, duct/pipe annotations, room IDs & 7-FCU schedule rows."""
    meta = payload["metadata"]
    disc = meta["discipline"]
    doc = pymupdf.open()
    page = doc.new_page(width=A1_W_PT, height=A1_H_PT)

    scale_pt = (1.0 / 150.0) * (72.0 / 25.4)
    origin_x = 6050000.0
    origin_y = -112000.0

    def tx(x_mm: float, y_mm: float) -> pymupdf.Point:
        px = 80.0 + (x_mm - origin_x) * scale_pt
        py = 760.0 - (y_mm - origin_y) * scale_pt
        return pymupdf.Point(px, py)

    page.draw_rect(pymupdf.Rect(20, 20, A1_W_PT - 20, A1_H_PT - 20), color=(0, 0, 0), width=1.5)
    _insert_cjk(
        page,
        pymupdf.Point(40, 48),
        f"{meta['sheet_number']}  {meta['sheet_title']}  |  A1 横式 1:150  |  {meta['level']}  |  Rev {meta['revision']}",
        14,
    )

    # Architectural grid border & 4 dispersed non-collinear grid intersections
    g_pts = [tx(g["point_mm"][0], g["point_mm"][1]) for g in SHARED_GRID_INTERSECTIONS]
    for i in range(len(g_pts)):
        page.draw_line(g_pts[i], g_pts[(i + 1) % len(g_pts)], color=(0.75, 0.75, 0.75), width=0.6)
    for g, p in zip(SHARED_GRID_INTERSECTIONS, g_pts):
        page.draw_circle(p, 5, color=(0.45, 0.45, 0.45))
        _insert_cjk(page, pymupdf.Point(p.x + 6, p.y - 4), g["id"], 7)

    duct_label_idx = 0
    pipe_label_idx = 0
    schedule_obj = None

    for obj in sorted(payload["objects"].values(), key=lambda o: o["handle"]):
        kind = obj["kind"]
        if kind == "schedule_table":
            schedule_obj = obj
        elif kind == "fcu":
            p = tx(obj["geometry"]["PT0"][0], obj["geometry"]["PT0"][1])
            page.draw_rect(pymupdf.Rect(p.x - 10, p.y - 5, p.x + 10, p.y + 5), color=(0, 0.4, 0.8), width=1.0)
            _insert_cjk(page, pymupdf.Point(p.x - 14, p.y - 9), obj["fields"]["S5"], 7)
            if disc == "chilled_water":
                rms = [r if r.startswith("5F-") else f"5F-{r}" for r in obj.get("extra", {}).get("rooms", [])]
                rooms_lbl = "/".join(rms)
                if rooms_lbl:
                    _insert_cjk(page, pymupdf.Point(p.x - 14, p.y + 13), rooms_lbl, 6)
        elif disc == "supply_air" and kind == "duct":
            s_pt = obj["geometry"]["START"]
            e_pt = obj["geometry"]["END"]
            p1 = tx(s_pt[0], s_pt[1])
            p2 = tx(e_pt[0], e_pt[1])
            page.draw_line(p1, p2, color=(0, 0.5, 0), width=1.6)
            seg_len = math.dist(s_pt, e_pt)
            r2 = obj["fields"].get("R2")
            r3 = obj["fields"].get("R3")
            r27 = obj["fields"].get("R27")
            if seg_len >= 350.0 and r2 and r3:
                mid = pymupdf.Point((p1.x + p2.x) / 2.0, (p1.y + p2.y) / 2.0)
                dy_off = -6.0 if (duct_label_idx % 2 == 0) else 8.0
                if r27 and float(r27) > 0:
                    lbl = f"{int(round(float(r2)))}×{int(round(float(r3)))} {int(round(float(r27)))}m3/h"
                else:
                    lbl = f"{int(round(float(r2)))}×{int(round(float(r3)))}"
                _insert_cjk(page, pymupdf.Point(mid.x - 14, mid.y + dy_off), lbl, 5.5)
                duct_label_idx += 1
        elif disc == "supply_air" and kind == "terminal":
            p = tx(obj["geometry"]["PT0"][0], obj["geometry"]["PT0"][1])
            page.draw_rect(pymupdf.Rect(p.x - 3, p.y - 3, p.x + 3, p.y + 3), color=(0, 0.6, 0.2), width=1.0)
            rm = obj.get("extra", {}).get("room", "")
            q_val = obj["fields"].get("R27")
            lbl = f"{rm} {int(round(float(q_val)))}m3/h" if (rm and q_val) else rm
            if lbl:
                _insert_cjk(page, pymupdf.Point(p.x - 10, p.y + 9), lbl, 5.5)
        elif disc == "chilled_water" and kind == "pipe":
            s_pt = obj["geometry"]["start"]
            e_pt = obj["geometry"]["end"]
            p1 = tx(s_pt[0], s_pt[1])
            p2 = tx(e_pt[0], e_pt[1])
            systype = obj["fields"]["SYSTYPE"]
            col = (0.1, 0.3, 0.85) if systype == "空冷供水" else (0.8, 0.2, 0.2)
            page.draw_line(p1, p2, color=col, width=1.4)
            xy_len = math.hypot(e_pt[0] - s_pt[0], e_pt[1] - s_pt[1])
            dn = obj["fields"].get("DNDiameter") or obj["fields"].get("DNDIAMETER")
            if xy_len >= 250.0 and dn:
                mid = pymupdf.Point((p1.x + p2.x) / 2.0, (p1.y + p2.y) / 2.0)
                dy_off = -5.0 if (pipe_label_idx % 2 == 0) else 7.0
                prefix = "供" if systype == "空冷供水" else "回"
                _insert_cjk(page, pymupdf.Point(mid.x - 10, mid.y + dy_off), f"{prefix} DN{int(round(float(dn)))}", 5.5)
                pipe_label_idx += 1

    # Render complete bordered 7-FCU schedule table below floor plan
    y_tbl = 960.0
    x_left = 60.0
    row_h = 26.0
    rows = schedule_obj["extra"]["rows"] if schedule_obj else []
    tbl_w = 1120.0

    if disc == "supply_air":
        _insert_cjk(
            page,
            pymupdf.Point(x_left, y_tbl - 14),
            "图例：循环送风管与末端风口  |  明细表：五层分风表（共用 7 台盘管，按一套计）",
            10,
        )
        headers = ["设备位号", "分区", "服务房号", "循环送风量 (m3/h)", "末端风口数"]
        col_xs = [x_left, x_left + 150, x_left + 250, x_left + 640, x_left + 890]
    else:
        _insert_cjk(
            page,
            pymupdf.Point(x_left, y_tbl - 14),
            "图例：冷冻水供回水管（DN20-DN65）  |  明细表：五层冷冻水接管表（共用 7 台盘管，按一套计）",
            10,
        )
        headers = ["设备位号", "分区", "服务房号", "供回水接管管径", "盘管支路预留水量 (m3/h)"]
        col_xs = [x_left, x_left + 150, x_left + 250, x_left + 640, x_left + 860]

    total_rows = len(rows) + 2  # header + 7 FCU rows + total row
    page.draw_rect(pymupdf.Rect(x_left, y_tbl, x_left + tbl_w, y_tbl + total_rows * row_h), color=(0, 0, 0), width=1.0)
    for r_i in range(1, total_rows):
        y_line = y_tbl + r_i * row_h
        page.draw_line(pymupdf.Point(x_left, y_line), pymupdf.Point(x_left + tbl_w, y_line), color=(0.3, 0.3, 0.3), width=0.6)
    for cx in col_xs[1:]:
        page.draw_line(pymupdf.Point(cx, y_tbl), pymupdf.Point(cx, y_tbl + (len(rows) + 1) * row_h), color=(0.3, 0.3, 0.3), width=0.6)

    for cx, hdr in zip(col_xs, headers):
        _insert_cjk(page, pymupdf.Point(cx + 8, y_tbl + 18), hdr, 8.5)

    for idx, row in enumerate(rows, 1):
        ry = y_tbl + idx * row_h + 18
        rms = [r if r.startswith("5F-") else f"5F-{r}" for r in row.get("rooms", [])]
        rooms_str = "/".join(rms)
        if disc == "supply_air":
            vals = [
                row["tag"],
                row["zone"],
                rooms_str,
                f"{int(round(float(row['air_flow_m3h'])))} m3/h",
                f"{int(row.get('terminal_count', 0))} 个",
            ]
        else:
            vals = [
                row["tag"],
                row["zone"],
                rooms_str,
                f"DN{int(row['water_dn'])}",
                f"{float(row['water_flow_m3h']):.2f} m3/h",
            ]
        for cx, val in zip(col_xs, vals):
            _insert_cjk(page, pymupdf.Point(cx + 8, ry), val, 8.0)

    sum_y = y_tbl + (len(rows) + 1) * row_h + 18
    if disc == "supply_air":
        tot_air = sum(float(r["air_flow_m3h"]) for r in rows)
        _insert_cjk(
            page,
            pymupdf.Point(x_left + 8, sum_y),
            f"合计：7 台风机盘管（单套计入），总循环送风量 {int(round(tot_air))} m3/h，共 52 段风管 / 17 个风口",
            8.5,
        )
    else:
        tot_w = sum(float(r["water_flow_m3h"]) for r in rows)
        _insert_cjk(
            page,
            pymupdf.Point(x_left + 8, sum_y),
            f"合计：7 台风机盘管（单套计入），支路预留水量合计 {tot_w:.2f} m3/h，冷冻供回水管 27+27=54 段",
            8.5,
        )

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if CJK_FONT_FILE.is_file():
        doc.subset_fonts()
    doc.save(str(out_pdf), garbage=3, deflate=True)
    doc.close()
    return sha256_file(out_pdf)


def generate_split_sheets(out_dir: Path, revision: str = "R02") -> dict[str, Any]:
    """Generate SampleProject 5F split-sheet simulated native fixtures and A1 1:150 CJK single-page PDFs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    base = _load_SampleProject_5f_baseline()

    air_payload = _build_air_sheet_payload(base, revision=revision)
    water_payload = _build_water_sheet_payload(base, revision=revision)

    air_dwg = out_dir / AIR_DWG_NAME
    water_dwg = out_dir / WATER_DWG_NAME
    air_pdf = out_dir / AIR_PDF_NAME
    water_pdf = out_dir / WATER_PDF_NAME

    air_dwg_sha = save_sim_dwg(air_dwg, air_payload)
    water_dwg_sha = save_sim_dwg(water_dwg, water_payload)
    air_pdf_sha = _render_a1_pdf(air_payload, air_pdf)
    water_pdf_sha = _render_a1_pdf(water_payload, water_pdf)

    audit = audit_split_sheets(air_dwg, water_dwg, air_pdf=air_pdf, water_pdf=water_pdf)
    return {
        "dwg_format": "T30_NATIVE_SIM_DWG_V1 (simulated fixture, not binary AC1032 DWG)",
        "native_cad_dwg_verified": False,
        "air_dwg": str(air_dwg),
        "air_dwg_sha256": air_dwg_sha,
        "water_dwg": str(water_dwg),
        "water_dwg_sha256": water_dwg_sha,
        "air_pdf": str(air_pdf),
        "air_pdf_sha256": air_pdf_sha,
        "water_pdf": str(water_pdf),
        "water_pdf_sha256": water_pdf_sha,
        "audit": audit,
    }


def _check_non_collinear_grids(air_objs: dict[str, Any], water_objs: dict[str, Any]) -> list[dict[str, Any]]:
    def extract(objs: dict[str, Any]) -> dict[str, list[float]]:
        return {
            o["extra"]["grid_id"]: o["geometry"]["PT0"]
            for o in objs.values()
            if o.get("kind") == "grid_ref"
        }

    g_a = extract(air_objs)
    g_w = extract(water_objs)
    shared = sorted(g_a.keys() & g_w.keys())
    require(len(shared) >= 3, f"共用轴网交点不足 3 个: {shared}")
    matched = []
    for gid in shared:
        require(math.dist(g_a[gid], g_w[gid]) <= 0.15, f"轴网交点 {gid} 跨图坐标不一致")
        matched.append({"id": gid, "point_mm": g_a[gid]})
    non_collinear = False
    pts = [m["point_mm"] for m in matched]
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            for k in range(j + 1, len(pts)):
                area2 = abs(
                    (pts[j][0] - pts[i][0]) * (pts[k][1] - pts[i][1])
                    - (pts[j][1] - pts[i][1]) * (pts[k][0] - pts[i][0])
                )
                if area2 > 1e6:
                    non_collinear = True
                    break
    require(non_collinear, "共用轴网交点共线，未满足 >=3 个不共线交点要求")
    return matched


def _check_pdf(pdf_path: Path, discipline: str) -> dict[str, Any]:
    sha = sha256_file(pdf_path)
    require(sha not in (RETIRED_R01_AIR_PDF_SHA, RETIRED_R01_WATER_PDF_SHA), "R01 校样 PDF 不是本次原生交付凭证")
    doc = pymupdf.open(str(pdf_path))
    try:
        require(doc.page_count == 1, f"{pdf_path.name} 必须为单页 PDF, 实际={doc.page_count}")
        rect = doc[0].rect
        require(abs(rect.width - A1_W_PT) < 4.0 and abs(rect.height - A1_H_PT) < 4.0, f"{pdf_path.name} 非 A1 横式尺寸")
        text = doc[0].get_text("text")
        require("····" not in text and "\x00" not in text, f"{pdf_path.name} 字符渲染退化为占位点或空字形")
        require("1:150" in text, f"{pdf_path.name} 缺少 1:150 比例标识")

        # Verify all 4 architectural grids, all 7 FCU tags (both plan + schedule row), and room IDs
        grid_ids = [g["id"] for g in SHARED_GRID_INTERSECTIONS]
        for gid in grid_ids:
            require(gid in text, f"{pdf_path.name} 缺少轴网标注 {gid}")
        expected_fcu_tags = [f"FCU-{z}" for z in sorted(EXPECTED_H10_AIR_PER_ZONE)]
        for ftag in expected_fcu_tags:
            require(text.count(ftag) >= 2, f"{pdf_path.name} 缺少盘管 {ftag} 的平面标注或明细表行 (出现次数={text.count(ftag)})")
        room_ids = sorted(set(re.findall(r"5F-\d{2}", text)))
        require(len(room_ids) >= 12, f"{pdf_path.name} 缺少完整 5F 房号标注 (仅检出 {len(room_ids)} 项)")

        if discipline == "supply_air":
            require("五层风管平面图" in text and "五层分风表" in text, f"风图 PDF 缺少预期中文图名或分风表: {pdf_path.name}")
            require("DN" not in text and "接管表" not in text and "冷冻水" not in text, f"风图 PDF 混入水专业文字: {pdf_path.name}")
            duct_dims = re.findall(r"\d{3,4}×\d{3,4}", text)
            air_flows = re.findall(r"\d+\s*m3/h", text)
            require(len(duct_dims) >= 10, f"风图 PDF 缺少风管断面标注 (检出 {len(duct_dims)} 项)")
            require(len(air_flows) >= 10, f"风图 PDF 缺少风量标注或分风表风量行 (检出 {len(air_flows)} 项)")
            require("15200 m3/h" in text, "风图 PDF 分风表缺少总循环送风量 15200 m3/h")
            annotation_stats = {"duct_size_annotations": len(duct_dims), "airflow_annotations": len(air_flows)}
        else:
            require("五层冷冻水管平面图" in text and "五层冷冻水接管表" in text, f"水图 PDF 缺少预期中文图名或接管表: {pdf_path.name}")
            require("风口" not in text and "分风表" not in text and "风管" not in text and "循环送风" not in text, f"水图 PDF 混入风专业文字: {pdf_path.name}")
            dn_labels = re.findall(r"DN\d{2}", text)
            require(len(dn_labels) >= 10 and "DN20" in dn_labels and "DN25" in dn_labels, f"水图 PDF 缺少水管 DN 标注或接管表管径行 (检出 {len(dn_labels)} 项)")
            annotation_stats = {"pipe_dn_annotations": len(dn_labels)}

        return {
            "sha256": sha,
            "pages": doc.page_count,
            "width_pt": round(rect.width, 2),
            "height_pt": round(rect.height, 2),
            "cjk_text_verified": True,
            "grid_labels_verified": len(grid_ids),
            "fcu_schedule_rows_verified": len(expected_fcu_tags),
            "room_ids_verified": len(room_ids),
            **annotation_stats,
        }
    finally:
        doc.close()


def audit_split_sheets(
    air_dwg: Path,
    water_dwg: Path,
    *,
    air_pdf: Path | None = None,
    water_pdf: Path | None = None,
) -> dict[str, Any]:
    """Independent cross-DWG & PDF auditor enforcing isolation, full H10 connectivity, 7 FCU parity, and stale-sheet detection."""
    air_payload, air_sha = load_sim_dwg(air_dwg)
    water_payload, water_sha = load_sim_dwg(water_dwg)
    require(air_sha != water_sha, "风、水两图不得为同一文件")
    require(air_payload.get("proxy_count", 0) == 0 and water_payload.get("proxy_count", 0) == 0, "存在代理对象")

    air_objs = air_payload["objects"]
    water_objs = water_payload["objects"]

    reused_handles = sorted(set(air_objs) & set(water_objs))
    require(not reused_handles, f"跨独立文件复用对象句柄: {reused_handles}")

    for h, o in air_objs.items():
        require(o["kind"] not in ("pipe", "pipe_fitting", "pipe_valve", "water_dim"), f"风图含水系统原生对象: {h}")
        if o["kind"] == "schedule_table":
            require(o["extra"].get("discipline") == "supply_air" and "接管表" not in o["extra"].get("table_title", ""), "风图含水专业表")
            for row in o["extra"].get("rows", []):
                require("water_dn" not in row and "water_flow_m3h" not in row, "风图分风表混入水量/DN")
        if o.get("text"):
            require(not re.search(r"\bDN\d+\b", o["text"]), f"风图文字混入 DN: {h}")

    for h, o in water_objs.items():
        require(o["kind"] not in ("duct", "terminal", "flex", "tee", "reducer", "elbow", "flange", "air_dim"), f"水图含风系统原生对象: {h}")
        if o["kind"] == "schedule_table":
            require(o["extra"].get("discipline") == "chilled_water" and "分风表" not in o["extra"].get("table_title", ""), "水图含风专业表")
            for row in o["extra"].get("rows", []):
                require("air_flow_m3h" not in row, "水图接管表混入风量")

    grids = _check_non_collinear_grids(air_objs, water_objs)

    def fcu_map(objs: dict[str, Any]) -> dict[str, dict[str, Any]]:
        out = {}
        for h, o in objs.items():
            if o["kind"] == "fcu":
                z = o["extra"]["zone"]
                out[z] = {
                    "handle": h,
                    "tag": o["fields"]["S5"],
                    "point_mm": o["geometry"]["PT0"],
                    "z_mm": o["geometry"]["PT0"][2],
                    "orientation_deg": o["extra"].get("orientation_deg"),
                    "rooms": o["extra"].get("rooms", []),
                    "revision": o["extra"].get("revision"),
                }
        return out

    a_fcus = fcu_map(air_objs)
    w_fcus = fcu_map(water_objs)
    stale_diffs: list[dict[str, Any]] = []
    if set(a_fcus) != set(w_fcus) or len(a_fcus) != 7:
        stale_diffs.append({"issue": "fcu_zone_set_mismatch", "air": sorted(a_fcus), "water": sorted(w_fcus)})
    for z in sorted(set(a_fcus) & set(w_fcus)):
        fa, fw = a_fcus[z], w_fcus[z]
        for field in ("tag", "point_mm", "z_mm", "orientation_deg", "rooms", "revision"):
            if fa[field] != fw[field]:
                stale_diffs.append({"zone": z, "field": field, "air": fa[field], "water": fw[field]})

    if stale_diffs:
        return {
            "consistent": False,
            "stale_sheet_detected": True,
            "stale_diffs": stale_diffs,
            "grid_intersections": len(grids),
        }

    air_doc = SimDocument(air_dwg, air_payload, read_only=True)
    water_doc = SimDocument(water_dwg, water_payload, read_only=True)
    air_ducts = sum(1 for o in air_objs.values() if o["kind"] == "duct")
    air_terms = sum(1 for o in air_objs.values() if o["kind"] == "terminal")
    water_sup = sum(1 for o in water_objs.values() if o["kind"] == "pipe" and o["fields"]["SYSTYPE"] == "空冷供水")
    water_ret = sum(1 for o in water_objs.values() if o["kind"] == "pipe" and o["fields"]["SYSTYPE"] == "空冷回水")
    require(air_ducts == 52 and air_terms == 17, f"风图基线数量不符: ducts={air_ducts}, terminals={air_terms}")
    require(water_sup == 27 and water_ret == 27, f"水图基线数量不符: sup={water_sup}, ret={water_ret}")

    # Full per-zone air selection must cover ALL 210 native air objects (zero disconnected ducts/terminals!)
    air_sel_counts = {}
    air_selected_union: set[str] = set()
    for z in sorted(a_fcus):
        sel = air_doc.xtxz_select("air", a_fcus[z]["handle"])
        air_sel_counts[z] = sel["count"]
        air_selected_union.update(sel["selected"])
    all_air_native = {h for h, o in air_objs.items() if o["kind"] in ("fcu", "flex", "duct", "tee", "reducer", "elbow", "flange", "terminal")}
    require(air_selected_union == all_air_native and len(all_air_native) == 210, f"风图存在断开对象: 选集 {len(air_selected_union)} != 原生 {len(all_air_native)}")
    require(air_sel_counts == EXPECTED_H10_AIR_PER_ZONE, f"风图各区选集数量与 H10 不符: {air_sel_counts}")

    # Full water selection across the 7 FCUs must cover ALL 54 pipes + 56 fittings + 7 FCUs (zero disconnected pipes!)
    water_sel = water_doc.xtxz_select("water", w_fcus["W1"]["handle"])
    water_selected_set = set(water_sel["selected"])
    all_water_native = {h for h, o in water_objs.items() if o["kind"] in ("fcu", "pipe", "pipe_fitting")}
    require(water_selected_set == all_water_native and len(all_water_native) == 117, f"水图存在断开对象: 选集 {len(water_selected_set)} != 原生 {len(all_water_native)}")
    water_pipes_and_fcus_selected = sum(1 for h in water_selected_set if water_objs[h]["kind"] in ("pipe", "fcu"))
    require(water_pipes_and_fcus_selected == 61, f"水图管段+盘管选集应为 61，实际={water_pipes_and_fcus_selected}")

    pdf_checks = {}
    if air_pdf is not None:
        pdf_checks["air_pdf"] = _check_pdf(air_pdf, "supply_air")
    if water_pdf is not None:
        pdf_checks["water_pdf"] = _check_pdf(water_pdf, "chilled_water")

    return {
        "consistent": True,
        "stale_sheet_detected": False,
        "dwg_format": "T30_NATIVE_SIM_DWG_V1 (simulated fixture, not binary AC1032 DWG)",
        "native_cad_dwg_verified": False,
        "air_dwg_sha256": air_sha,
        "water_dwg_sha256": water_sha,
        "grid_intersections_checked": len(grids),
        "unique_fcu_count": len(a_fcus),
        "count_equipment_once": True,
        "air_ducts": air_ducts,
        "air_terminals": air_terms,
        "air_native_total_connected": len(air_selected_union),
        "water_supply_pipes": water_sup,
        "water_return_pipes": water_ret,
        "water_pipes_and_fcus_connected": water_pipes_and_fcus_selected,
        "water_native_total_connected": len(water_selected_set),
        "air_selection_per_zone": air_sel_counts,
        "pdfs": pdf_checks,
    }


def build_purge_discipline_lisp(handles_to_delete: list[str]) -> str:
    """Build guarded LISP deleting ONLY explicitly verified opposite-discipline handles."""
    require(bool(handles_to_delete), "待清理跨专业句柄列表为空")
    hs = " ".join(f'"{h.upper()}"' for h in handles_to_delete)
    return (
        f'(setq n 0) (foreach h \'({hs}) (setq e (handent h)) '
        '(if e (progn (entdel e) (setq n (1+ n))))) (print (list "PURGED" n) f)'
    )


def parse_purge_receipt(raw: str, expected_count: int, *, allow_legacy_mock_ok: bool = False) -> int:
    """Verify per-batch purged entity count from guarded LISP receipt."""
    m = re.search(r'\("PURGED"\s+(\d+)\)', raw)
    if m is None:
        if allow_legacy_mock_ok and raw.strip().startswith("OK"):
            return int(expected_count)
        raise ValueError(f"清理回执缺少 PURGED 计数: {raw[:120]}")
    purged = int(m.group(1))
    require(purged == int(expected_count), f"本批实清对象数 {purged} != 清单预期 {expected_count}（禁止静默漏删）")
    return purged


AIR_REQUIRED_VISIBLE_LAYERS: tuple[str, ...] = ("H10-02-送风", "H10-风管管径", "DOTE")
WATER_REQUIRED_VISIBLE_LAYERS: tuple[str, ...] = ("H10-03-水路", "H10-水管管径", "DOTE")
WATER_HIDDEN_ARCH_LAYERS: tuple[str, ...] = ("SPACE", "WINDOW_TEXT", "DIM_IDEN", "DIM_LEAD", "DIM_SYMB")
H10_LAYER0_TRUECOLOR: int = (208 << 16) | (214 << 8) | 218
DEFAULT_CHINESE_TEXT_STYLE = "黑体"


def _angular_diff_deg(a: float, b: float) -> float:
    d = abs(float(a) - float(b)) % 360.0
    return min(d, 360.0 - d)


def _ensure_layers_visible_and_unfrozen(
    doc: Any,
    layer_names: tuple[str, ...] | list[str],
    *,
    is_mock: bool = False,
    is_v3: bool = False,
    stable: Callable[[], None] | None = None,
    idle: Callable[[], None] | None = None,
) -> dict[str, dict[str, bool]]:
    """Ensure target plot layers are LayerOn=True and Freeze=False via COM and verify readback."""
    from . import live_bridge

    if is_mock and not hasattr(doc, "Layers"):
        if not is_v3:
            return {}
        raise RuntimeError("文档 COM 对象缺少 Layers 集合，无法开启必需图层")
    layers_coll = live_bridge.wait_read(lambda: doc.Layers, 15.0)
    if layers_coll is None:
        raise RuntimeError("文档 COM 对象缺少 Layers 集合，无法开启必需图层")
    out: dict[str, dict[str, bool]] = {}
    for lname in layer_names:
        if stable is not None:
            stable()
        try:
            ly = live_bridge.wait_read(lambda ln=lname: layers_coll.Item(ln), 10.0)
        except Exception as exc:
            raise RuntimeError(f"图纸缺少必需出图图层 {lname}: {exc}") from exc
        if bool(live_bridge.wait_read(lambda lobj=ly: lobj.Freeze, 10.0)):
            _call_com_side_effect_once(lambda lobj=ly: setattr(lobj, "Freeze", False), f"Layer({lname}).Freeze=False")
        if not bool(live_bridge.wait_read(lambda lobj=ly: lobj.LayerOn, 10.0)):
            _call_com_side_effect_once(lambda lobj=ly: setattr(lobj, "LayerOn", True), f"Layer({lname}).LayerOn=True")
        if idle is not None:
            idle()
        on_rb = bool(live_bridge.wait_read(lambda lobj=ly: lobj.LayerOn, 10.0))
        frz_rb = bool(live_bridge.wait_read(lambda lobj=ly: lobj.Freeze, 10.0))
        require(on_rb and not frz_rb, f"图层 {lname} 回读状态仍不可见或冻结 (LayerOn={on_rb}, Freeze={frz_rb})")
        out[lname] = {"layer_on": on_rb, "freeze": frz_rb}
    return out


def _ensure_layers_hidden(
    doc: Any,
    layer_names: tuple[str, ...] | list[str],
    *,
    is_mock: bool = False,
    idle: Callable[[], None] | None = None,
) -> dict[str, bool]:
    """Ensure previously-hidden architectural annotation layers remain LayerOn=False if present."""
    from . import live_bridge

    if is_mock and not hasattr(doc, "Layers"):
        return {}
    layers_coll = live_bridge.wait_read(lambda: doc.Layers, 15.0)
    if layers_coll is None:
        return {}
    out: dict[str, bool] = {}
    for lname in layer_names:
        ly = None
        deadline = time.monotonic() + 10.0
        while True:
            try:
                ly = layers_coll.Item(lname)
                break
            except KeyError:
                ly = None
                break
            except Exception as exc:
                if live_bridge._is_rpc_call_rejected(exc, host_obj=layers_coll) and time.monotonic() < deadline:
                    time.sleep(0.2)
                    continue
                if type(exc).__name__ == "com_error":
                    ly = None
                    break
                raise
        if ly is None:
            continue
        if bool(live_bridge.wait_read(lambda lobj=ly: lobj.LayerOn, 10.0)):
            _call_com_side_effect_once(lambda lobj=ly: setattr(lobj, "LayerOn", False), f"Layer({lname}).LayerOn=False")
        if idle is not None:
            idle()
        on_rb = bool(live_bridge.wait_read(lambda lobj=ly: lobj.LayerOn, 10.0))
        require(not on_rb, f"底图关闭图层 {lname} 未能保持关闭 (LayerOn={on_rb})")
        out[lname] = on_rb
    return out


def _call_com_side_effect_once(fn: Any, label: str) -> Any:
    """Invoke a COM side-effect call ONCE; NEVER blind-retry. Raises SideEffectOutcomeUnknownError on COM error."""
    from . import live_bridge

    try:
        return fn()
    except Exception as exc:
        if type(exc).__name__ in ("com_error", "AttributeError", "TimeoutError"):
            raise live_bridge.SideEffectOutcomeUnknownError(
                f"{label} COM 副作用调用结果未知，严禁盲重发: {type(exc).__name__}: {exc}"
            ) from exc
        raise


def _ensure_metric_fresh_doc(fresh_doc: Any, *, is_mock: bool = False) -> dict[str, int]:
    """Enforce INSUNITS=4 (mm), MEASUREMENT=1 (metric), TILEMODE=1, WORLDUCS=1 before guarded LISP (single-shot)."""
    from . import live_bridge

    has_vars = hasattr(fresh_doc, "SetVariable") and hasattr(fresh_doc, "GetVariable")
    if is_mock and not has_vars:
        return {"INSUNITS": 4, "MEASUREMENT": 1, "TILEMODE": 1, "WORLDUCS": 1}
    live_bridge.wait_read(lambda: fresh_doc.GetVariable("INSUNITS"), 10.0)
    _call_com_side_effect_once(lambda: fresh_doc.SetVariable("INSUNITS", 4), "SetVariable(INSUNITS, 4)")
    _call_com_side_effect_once(lambda: fresh_doc.SetVariable("MEASUREMENT", 1), "SetVariable(MEASUREMENT, 1)")
    _call_com_side_effect_once(lambda: fresh_doc.SetVariable("TILEMODE", 1), "SetVariable(TILEMODE, 1)")
    ins = int(live_bridge.wait_read(lambda: fresh_doc.GetVariable("INSUNITS"), 10.0))
    meas = int(live_bridge.wait_read(lambda: fresh_doc.GetVariable("MEASUREMENT"), 10.0))
    tile = int(live_bridge.wait_read(lambda: fresh_doc.GetVariable("TILEMODE"), 10.0))
    wucs = int(live_bridge.wait_read(lambda: fresh_doc.GetVariable("WORLDUCS"), 10.0))
    require(ins == 4, f"新建文档单位非毫米 (INSUNITS={ins} != 4)")
    require(meas == 1, f"新建文档非公制 (MEASUREMENT={meas} != 1)")
    require(tile == 1, f"新建文档未处于模型空间 (TILEMODE={tile} != 1)")
    require(wucs == 1, f"新建文档坐标系非 WCS (WORLDUCS={wucs} != 1)")
    return {"INSUNITS": ins, "MEASUREMENT": meas, "TILEMODE": tile, "WORLDUCS": wucs}


def _escape_lisp_str(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def build_add_ordinary_texts_lisp(add_entities: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """Build guarded LISP batch expressions creating independent ordinary TEXT entities in ModelSpace WCS with Chinese style."""
    if not add_entities:
        return []
    batches: list[tuple[int, str]] = []
    cur_parts: list[str] = ["(setq n 0)"]
    cur_count = 0
    for ent in add_entities:
        layer = _escape_lisp_str(ent["layer"])
        txt = _escape_lisp_str(ent["text"])
        style_name = _escape_lisp_str(str(ent.get("style") or DEFAULT_CHINESE_TEXT_STYLE))
        pt = ent["pt_mm"]
        h_mm = float(ent["height_mm"])
        stmt = (
            f'(if (entmakex (append (list \'(0 . "TEXT") \'(100 . "AcDbEntity") \'(410 . "Model") '
            f'(cons 8 "{layer}") \'(100 . "AcDbText") '
            f'(list 10 {float(pt[0]):.4f} {float(pt[1]):.4f} {float(pt[2]) if len(pt) > 2 else 0.0:.4f}) '
            f'(cons 40 {h_mm:.3f}) (cons 1 "{txt}")) '
            f'(if (tblsearch "STYLE" "{style_name}") (list (cons 7 "{style_name}"))))) (setq n (1+ n)))'
        )
        # Keep each guarded LISP body comfortably under 1450 chars (wrapper adds ~350 chars)
        candidate = " ".join(cur_parts + [stmt, '(print (list "ADDED" n) f)'])
        if cur_count > 0 and len(candidate) > 1350:
            batches.append((cur_count, " ".join(cur_parts + ['(print (list "ADDED" n) f)'])))
            cur_parts = ["(setq n 0)", stmt]
            cur_count = 1
        else:
            cur_parts.append(stmt)
            cur_count += 1
    if cur_count > 0:
        batches.append((cur_count, " ".join(cur_parts + ['(print (list "ADDED" n) f)'])))
    return batches


def parse_added_receipt(raw: str, expected_count: int, *, allow_legacy_mock_ok: bool = False) -> int:
    m = re.search(r'\("ADDED"\s+(\d+)\)', raw)
    if m is None:
        if allow_legacy_mock_ok and raw.strip().startswith("OK"):
            return int(expected_count)
        raise ValueError(f"新增文字回执缺少 ADDED 计数: {raw[:120]}")
    added = int(m.group(1))
    require(added == int(expected_count), f"本批实增文字数 {added} != 清单预期 {expected_count}")
    return added


def build_wblock_clean_lisp(out_dwg: Path) -> str:
    """Build guarded _.-WBLOCK copy-mode LISP (uses _.OOPS after WBLOCK so work.dwg retains ModelSpace + WCS origin)."""
    require(not os.path.lexists(out_dwg), f"WBLOCK 目标文件已存在，禁止覆盖: {out_dwg.name}")
    dst = out_dwg.as_posix()
    require(not any(ch in dst for ch in '"\r\n\\'), f"非法 WBLOCK 目标路径: {out_dwg}")
    return (
        '(setq s (ssget "_X" \'((410 . "Model")))) '
        f'(if s (progn (command "_.-WBLOCK" "{dst}" "" \'(0.0 0.0 0.0) s "") '
        '(command "_.OOPS") '
        '(print (list "WBLOCK" (sslength s) (getvar "CMDNAMES") (getvar "WORLDUCS")) f)) '
        '(print (list "WBLOCK" 0 (getvar "CMDNAMES") (getvar "WORLDUCS")) f))'
    )


def parse_wblock_receipt(raw: str) -> dict[str, Any]:
    m = re.search(r'\("WBLOCK"\s+(\d+)\s+"([^"]*)"(?:\s+(\d+))?\)', raw)
    require(m is not None, f"WBLOCK 未返回结构化回执: {raw[:120]}")
    cnt = int(m.group(1))
    cmd = m.group(2)
    wucs = int(m.group(3)) if m.group(3) is not None else 1
    require(cnt > 0, "WBLOCK 导出实体数为 0")
    require(cmd == "", f"WBLOCK 执行后未回到空闲命令状态: {cmd!r}")
    require(wucs == 1, f"WBLOCK 坐标系非 WCS (WORLDUCS={wucs})")
    return {"wblock_count": cnt, "cmdnames": cmd, "worlducs": wucs}


def build_advance_handles_lisp(count: int) -> str:
    """Advance HANDSEED in a fresh document by creating and deleting `count` POINT entities (1 <= count <= 10000)."""
    require(1 <= int(count) <= 10000, f"单批句柄推进数量超出 [1, 10000]: {count}")
    return (
        f"(repeat {int(count)} (entdel (entmakex '((0 . \"POINT\")(10 0.0 0.0 0.0))))) "
        "(setq e (entmakex '((0 . \"POINT\")(10 0.0 0.0 0.0))) h (cdr (assoc 5 (entget e)))) "
        "(entdel e) "
        '(print (list "HANDSEED" h) f)'
    )


def build_clean_import_fresh_handles_lisp(stage_dwg: Path, min_handle_int: int) -> str:
    """Purge template layers & match layer 0 TrueColor before advancing handle seed strictly past min_handle_int, then _.-INSERT."""
    src = stage_dwg.as_posix()
    require(not any(ch in src for ch in '"\r\n\\'), f"非法导入源路径: {stage_dwg}")
    require(0 <= int(min_handle_int) <= 20000, f"单步句柄偏移量超出 20000 上限（禁止静默截断，应先分批推进）: {min_handle_int}")
    advance_count = max(int(min_handle_int), 256)
    return (
        '(setvar "CLAYER" "0") '
        '(command "_.-PURGE" "_A" "*" "_N") '
        '(vlax-for k (vla-get-layers (vla-get-activedocument (vlax-get-acad-object))) '
        '(if (/= (strcase (vla-get-name k)) "0") (vl-catch-all-apply \'vla-delete (list k)))) '
        f'(setq e (tblobjname "LAYER" "0")) (if e (entmod (append (entget e) (list (cons 420 {H10_LAYER0_TRUECOLOR}))))) '
        f"(repeat {advance_count} (entdel (entmakex '((0 . \"POINT\")(10 0.0 0.0 0.0))))) "
        f'(command "_.-INSERT" "*{src}" "_non" \'(0.0 0.0 0.0) "1" "0") '
        '(setq s (ssget "_X" \'((0 . "TCH_*")(410 . "Model")))) '
        '(if s (command "RCOV" s "")) '
        '(command "_.ZOOM" "_E") '
        "(setq e (entmakex '((0 . \"POINT\")(10 0.0 0.0 0.0))) h (cdr (assoc 5 (entget e)))) "
        "(entdel e) "
        '(print (list "IMPORTED" (if s (sslength s) 0) h) f)'
    )


def parse_imported_receipt(
    raw: str,
    min_handle_int: int,
    *,
    allow_legacy_mock_ok: bool = False,
    enforce_handseed: bool = True,
) -> dict[str, Any]:
    m = re.search(r'\("IMPORTED"\s+(\d+)\s+"([A-Fa-f0-9]+)"\)', raw)
    if m is None:
        if allow_legacy_mock_ok and '("IMPORTED"' in raw:
            return {"imported_t30_count": None, "handseed": None}
        raise ValueError(f"水图独立句柄导入回执格式异常: {raw[:120]}")
    cnt = int(m.group(1))
    handseed_hex = m.group(2).upper()
    seed_int = int(handseed_hex, 16)
    require(cnt > 0, f"水图独立句柄导入 TCH_* 实体数为 0")
    if enforce_handseed:
        require(
            seed_int > int(min_handle_int),
            f"水图 HANDSEED={handseed_hex} ({seed_int}) 未严格高于风图句柄上限 {min_handle_int}",
        )
    return {"imported_t30_count": cnt, "handseed": handseed_hex, "handseed_int": seed_int}


def _normalize_fcu_tag(raw_tag: str) -> str:
    tag = str(raw_tag).strip()
    if tag.endswith("-待选"):
        return tag[:-3]
    return tag


def _extract_live_fcu_map(snap: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract FCU metadata (RUNTIME == 8) from live air/water reopen scan, including PT0, PT1, orientation_deg & port links."""
    out: dict[str, dict[str, Any]] = {}
    for h, rec in snap.get("air", {}).items():
        rt = rec.get("RUNTIME")
        if rt is not None and int(round(float(rt))) == 8:
            raw_tag = str(rec.get("S5", "")).strip()
            require(bool(raw_tag), f"盘管 {h} 缺少设备代号 S5")
            canon_tag = _normalize_fcu_tag(raw_tag)
            require(canon_tag not in out, f"同图发现重复盘管代号 {canon_tag} (raw={raw_tag})")
            pt0 = rec.get("PT0")
            require(isinstance(pt0, list) and len(pt0) == 3, f"盘管 {h} ({raw_tag}) 缺少三维坐标 PT0")
            pt1 = rec.get("PT1")
            orient = None
            if isinstance(pt1, list) and len(pt1) >= 2 and math.hypot(float(pt1[0]) - float(pt0[0]), float(pt1[1]) - float(pt0[1])) > 1e-3:
                orient = round(math.degrees(math.atan2(float(pt1[1]) - float(pt0[1]), float(pt1[0]) - float(pt0[0]))) % 360.0, 2)
            out[canon_tag] = {
                "handle": h.upper(),
                "tag": canon_tag,
                "raw_tag": raw_tag,
                "point_mm": [float(x) for x in pt0],
                "pt1_mm": [float(x) for x in pt1] if isinstance(pt1, list) and len(pt1) >= 2 else None,
                "orientation_deg": orient,
                "links": dict(rec.get("links") or {}),
            }
    return out


def verify_grid_registration(
    source_grids: list[dict[str, Any]],
    air_grids: list[dict[str, Any]],
    water_grids: list[dict[str, Any]],
    *,
    plot_window_lo: list[float] | tuple[float, float] | None = None,
    plot_window_hi: list[float] | tuple[float, float] | None = None,
    min_grids: int = 3,
    tol_mm: float = 0.5,
    require_geometric_intersections: bool = False,
) -> dict[str, Any]:
    """Enforce source-anchored >=3 non-collinear in-window grid registration across source H10, air sheet & water sheet (defeats common drift)."""
    def _to_map(rows: list[dict[str, Any]], label: str, *, check_geom_source: bool = False) -> dict[str, list[float]]:
        mp: dict[str, list[float]] = {}
        non_geom: list[str] = []
        for g in rows:
            gid = str(g.get("id", "")).strip()
            pt = g.get("point_mm")
            if not gid or not isinstance(pt, list) or len(pt) < 2:
                continue
            pt3 = [float(pt[0]), float(pt[1]), float(pt[2]) if len(pt) > 2 else 0.0]
            if plot_window_lo is not None and plot_window_hi is not None:
                x0, x1 = min(float(plot_window_lo[0]), float(plot_window_hi[0])), max(float(plot_window_lo[0]), float(plot_window_hi[0]))
                y0, y1 = min(float(plot_window_lo[1]), float(plot_window_hi[1])), max(float(plot_window_lo[1]), float(plot_window_hi[1]))
                if not (x0 <= pt3[0] <= x1 and y0 <= pt3[1] <= y1):
                    continue
            if check_geom_source and g.get("source") != "in_window_grid_line_block_intersection":
                non_geom.append(f"{gid}:{g.get('source')}")
                continue
            mp[gid] = pt3
        if check_geom_source and not mp and non_geom:
            raise ValueError(f"{label} 仅含非几何文字/旧轴网回退记录（拒绝普通文字伪造轴网）: {non_geom[:6]}")
        require(len(mp) >= min_grids, f"{label} 五层出图窗内有效轴网交点不足 {min_grids} 个: {sorted(mp)}")
        return mp

    a_map = _to_map(air_grids, "风图", check_geom_source=require_geometric_intersections)
    w_map = _to_map(water_grids, "水图", check_geom_source=require_geometric_intersections)
    if source_grids:
        s_map = _to_map(source_grids, "源图", check_geom_source=False)
        shared_ids = sorted(set(s_map) & set(a_map) & set(w_map))
    else:
        s_map = None
        shared_ids = sorted(set(a_map) & set(w_map))

    require(len(shared_ids) >= min_grids, f"源图/风图/水图窗内共同轴网交点不足 {min_grids} 个: {shared_ids}")
    pts: list[list[float]] = []
    for gid in shared_ids:
        require(math.dist(a_map[gid], w_map[gid]) <= tol_mm, f"轴网交点 {gid} 风/水跨图坐标不一致: {a_map[gid]} != {w_map[gid]}")
        if s_map is not None:
            require(
                math.dist(a_map[gid], s_map[gid]) <= tol_mm,
                f"风图轴网交点 {gid} 相对源图偏移超 {tol_mm}mm（防两图共偏作弊）: {a_map[gid]} != {s_map[gid]}",
            )
            require(
                math.dist(w_map[gid], s_map[gid]) <= tol_mm,
                f"水图轴网交点 {gid} 相对源图偏移超 {tol_mm}mm（防两图共偏作弊）: {w_map[gid]} != {s_map[gid]}",
            )
        pts.append(a_map[gid])

    non_collinear = any(
        abs((pts[j][0] - pts[i][0]) * (pts[k][1] - pts[i][1]) - (pts[j][1] - pts[i][1]) * (pts[k][0] - pts[i][0])) > 1e6
        for i in range(len(pts))
        for j in range(i + 1, len(pts))
        for k in range(j + 1, len(pts))
    )
    require(non_collinear, "窗内轴网交点共线，未满足 >=3 个不共线配准交点要求")
    return {
        "source_anchored": s_map is not None,
        "in_window_verified": plot_window_lo is not None and plot_window_hi is not None,
        "geometric_intersections_only": require_geometric_intersections,
        "matched_ids": shared_ids,
        "count": len(shared_ids),
    }


def verify_plotted_a1_pdf(
    pdf_path: Path,
    discipline: str,
    *,
    plot_window_lo: list[float] | tuple[float, float],
    plot_window_hi: list[float] | tuple[float, float],
    expected_sheet_number: str,
    expected_title: str,
    forbidden_substrings: list[str] | tuple[str, ...] = (),
    must_contain_if_searchable: list[str] | tuple[str, ...] = (),
    require_searchable_text: bool = False,
) -> dict[str, Any]:
    """Verify real plotted A1 landscape 1:150 single-page PDF: rejects R01 substitutes, checks dimensions, ink, 1:150 vector frame scale & text isolation."""
    require(pdf_path.is_file() and pdf_path.stat().st_size > 1000, f"打印 PDF 不存在或体积异常: {pdf_path}")
    sha = sha256_file(pdf_path)
    require(sha not in (RETIRED_R01_AIR_PDF_SHA, RETIRED_R01_WATER_PDF_SHA), "R01 校样 PDF 不是本次原生打印验收凭证")
    doc = pymupdf.open(str(pdf_path))
    try:
        require(doc.page_count == 1, f"{pdf_path.name} 必须为单页 A1 PDF，实际页数={doc.page_count}")
        page = doc[0]
        rect = page.rect
        require(
            abs(rect.width - A1_W_PT) < 4.5 and abs(rect.height - A1_H_PT) < 4.5,
            f"{pdf_path.name} 非 A1 横式尺寸 ({rect.width:.1f}x{rect.height:.1f} pt)",
        )
        # Raster render sanity check (rejects blank / broken exports)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(1.0, 1.0), alpha=False)
        ink_pixels = sum(1 for a in pix.samples[::15] if a < 230)
        require(ink_pixels > 500, f"{pdf_path.name} 渲染图像几乎为空白 (ink_pixels={ink_pixels})")

        # True 1:150 vector scale check from plotted geometry outer bounding box
        drawings = page.get_drawings()
        require(len(drawings) >= 10, f"{pdf_path.name} 缺少真实矢量图形 (drawings={len(drawings)})")
        xs0 = [float(d["rect"].x0) for d in drawings if d.get("rect") is not None]
        ys0 = [float(d["rect"].y0) for d in drawings if d.get("rect") is not None]
        xs1 = [float(d["rect"].x1) for d in drawings if d.get("rect") is not None]
        ys1 = [float(d["rect"].y1) for d in drawings if d.get("rect") is not None]
        span_w_mm = (max(xs1) - min(xs0)) * 25.4 / 72.0
        span_h_mm = (max(ys1) - min(ys0)) * 25.4 / 72.0
        exp_w_mm = abs(float(plot_window_hi[0]) - float(plot_window_lo[0])) / 150.0
        exp_h_mm = abs(float(plot_window_hi[1]) - float(plot_window_lo[1])) / 150.0
        require(
            abs(span_w_mm - exp_w_mm) <= 5.0 and abs(span_h_mm - exp_h_mm) <= 5.0,
            f"{pdf_path.name} 矢量图框比例偏离 1:150 (实测 {span_w_mm:.2f}x{span_h_mm:.2f} mm != 预期 {exp_w_mm:.2f}x{exp_h_mm:.2f} mm)",
        )

        text = page.get_text("text")
        require("····" not in text and "\x00" not in text, f"{pdf_path.name} 存在字形损坏或空字符")
        bad_hits = [sub for sub in forbidden_substrings if sub in text]
        require(not bad_hits, f"{pdf_path.name} PDF 文字残留旧图号/对向专业内容: {bad_hits[:8]}")
        searchable = len(text.strip()) > 0
        if require_searchable_text:
            require(searchable, f"{pdf_path.name} PDF 无可检索文字层（可能为 SHX 矢量描边，需检查 PDFSHX/字体样式）")
        if searchable:
            require(expected_sheet_number in text, f"{pdf_path.name} PDF 缺少新图号 {expected_sheet_number}")
            require(expected_title in text, f"{pdf_path.name} PDF 缺少新图名 {expected_title}")
            require("1:150" in text, f"{pdf_path.name} PDF 缺少 1:150 比例标识")
            for req_s in must_contain_if_searchable:
                require(req_s in text, f"{pdf_path.name} PDF 缺少预期文字: {req_s}")
        return {
            "pdf_sha256": sha,
            "discipline": discipline,
            "pages": doc.page_count,
            "width_mm": round(rect.width * 25.4 / 72.0, 2),
            "height_mm": round(rect.height * 25.4 / 72.0, 2),
            "vector_span_mm": [round(span_w_mm, 2), round(span_h_mm, 2)],
            "expected_1_150_mm": [round(exp_w_mm, 2), round(exp_h_mm, 2)],
            "ink_pixels_sampled": ink_pixels,
            "searchable_text": searchable,
            "text_assertions_verified": searchable,
            "requires_raster_review": not searchable,
        }
    finally:
        doc.close()


def _verify_live_cross_sheet_consistency(
    source_handles: set[str],
    air_snap: dict[str, Any],
    water_snap: dict[str, Any],
    *,
    expected_fcu_count: int = 7,
    expected_water_total_objects: int | None = None,
    min_grids: int = 3,
    air_scope: dict[str, Any] | None = None,
    water_scope: dict[str, Any] | None = None,
    source_grids: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Enforce zero handle reuse across DWGs/H10, zero cross-discipline objects, water 117-object completeness, source-anchored grids & full 7 FCU parity."""
    air_handles = {h.upper() for h in air_snap.get("air", {})} | {h.upper() for h in air_snap.get("water", {})}
    water_handles = {h.upper() for h in water_snap.get("air", {})} | {h.upper() for h in water_snap.get("water", {})}

    cross_reused = sorted(air_handles & water_handles)
    require(not cross_reused, f"真机分图跨风/水文件复用对象句柄: {cross_reused[:10]}")
    if source_handles:
        air_src_reused = sorted(air_handles & source_handles)
        water_src_reused = sorted(water_handles & source_handles)
        require(not air_src_reused, f"风图复用了源图 H10 对象句柄: {air_src_reused[:10]}")
        require(not water_src_reused, f"水图复用了源图 H10 对象句柄: {water_src_reused[:10]}")

    require(not air_snap.get("broken_air_links"), f"风图存在断裂连接: {air_snap.get('broken_air_links')}")
    require(not water_snap.get("broken_air_links"), f"水图存在盘管断裂连接: {water_snap.get('broken_air_links')}")

    # Zero cross-discipline entities on each reopened DWG
    require(len(air_snap.get("water", {})) == 0, f"风图重开后仍残留水系统对象: {len(air_snap.get('water', {}))}")
    water_non_fcu_air = [
        h
        for h, rec in water_snap.get("air", {}).items()
        if int(round(float(rec.get("RUNTIME", -1)))) != 8
    ]
    require(not water_non_fcu_air, f"水图重开后仍残留非盘管风系统对象: {water_non_fcu_air[:10]}")

    if expected_water_total_objects is not None:
        require(
            len(water_handles) == int(expected_water_total_objects),
            f"水图重开原生对象总数不符（含管件与盘管）: 实测 {len(water_handles)} != 预期 {expected_water_total_objects}",
        )

    # Full 7-FCU consistency: tag, raw_tag, XY+Z, orientation, ports, served rooms, revision
    air_fcus = _extract_live_fcu_map(air_snap)
    water_fcus = _extract_live_fcu_map(water_snap)
    require(
        len(air_fcus) == expected_fcu_count and set(air_fcus) == set(water_fcus),
        f"跨图盘管集合不一致: air={sorted(air_fcus)}, water={sorted(water_fcus)}",
    )
    air_objs_norm = {handle(k): v for k, v in air_snap.get("air", {}).items()}
    water_objs_norm = {handle(k): v for k, v in water_snap.get("water", {}).items()}
    fcu_specs_by_tag: dict[str, dict[str, Any]] = {}
    for src_scope in (air_scope, water_scope):
        if isinstance(src_scope, dict) and isinstance(src_scope.get("expected_fcu_specs"), list):
            for sp in src_scope["expected_fcu_specs"]:
                fcu_specs_by_tag[sp["tag"]] = sp
            break

    require_strict_ports = bool(fcu_specs_by_tag) or (
        isinstance(air_scope, dict) and air_scope.get("manifest_version") == "v3"
    ) or (isinstance(water_scope, dict) and water_scope.get("manifest_version") == "v3")
    require_geom_grids = (
        (isinstance(air_scope, dict) and air_scope.get("manifest_version") == "v3")
        or (isinstance(water_scope, dict) and water_scope.get("manifest_version") == "v3")
    )

    for tag in sorted(air_fcus):
        fa, fw = air_fcus[tag], water_fcus[tag]
        require(fa["raw_tag"] == fw["raw_tag"], f"盘管 {tag} 跨图原始代号不一致: {fa['raw_tag']} != {fw['raw_tag']}")
        require(math.dist(fa["point_mm"], fw["point_mm"]) <= TOL, f"盘管 {tag} 跨图位置/标高不一致: {fa['point_mm']} != {fw['point_mm']}")
        if fa["orientation_deg"] is not None and fw["orientation_deg"] is not None:
            require(
                _angular_diff_deg(fa["orientation_deg"], fw["orientation_deg"]) <= 0.5,
                f"盘管 {tag} 跨图朝向不一致: {fa['orientation_deg']} != {fw['orientation_deg']}",
            )
        # Air FCU must have valid air port 4 (and zero lingering water links); Water FCU must have valid supply(2)/return(3)
        a_links = fa["links"]
        if require_strict_ports or a_links:
            require("2" not in a_links and "3" not in a_links, f"风图盘管 {tag} 残留水管接口引用: {a_links}")
            if require_strict_ports:
                require("4" in a_links, f"风图盘管 {tag} 缺少送风端口 4（禁止断链盘管通过）: {a_links}")
            if "4" in a_links:
                require(a_links["4"] in air_objs_norm and a_links["4"] != "?", f"风图盘管 {tag} 送风端口 4 悬空: {a_links['4']}")
        w_links = fw["links"]
        if require_strict_ports or w_links:
            require("4" not in w_links, f"水图盘管 {tag} 残留风管接口引用: {w_links}")
            for wslot in ("2", "3"):
                if require_strict_ports:
                    require(wslot in w_links, f"水图盘管 {tag} 缺少水口 {wslot}（禁止断链盘管通过）: {w_links}")
                if wslot in w_links:
                    require(w_links[wslot] in water_objs_norm and w_links[wslot] != "?", f"水图盘管 {tag} 水口 {wslot} 悬空: {w_links[wslot]}")
        if tag in fcu_specs_by_tag:
            sp = fcu_specs_by_tag[tag]
            require(math.dist(fa["point_mm"], sp["wcs_mm"]) <= TOL, f"风图盘管 {tag} 偏离基线坐标")
            if sp.get("orientation_deg") is not None:
                require(
                    fa["orientation_deg"] is not None and fw["orientation_deg"] is not None,
                    f"盘管 {tag} 缺少实测朝向（v3 基线要求严格朝向核对）",
                )
                require(_angular_diff_deg(fa["orientation_deg"], float(sp["orientation_deg"])) <= 0.5, f"风图盘管 {tag} 朝向与基线不符")
                require(_angular_diff_deg(fw["orientation_deg"], float(sp["orientation_deg"])) <= 0.5, f"水图盘管 {tag} 朝向与基线不符")

    # Source-anchored >=3 non-collinear in-window grid registration
    eff_source_grids = source_grids or []
    win_lo = None
    win_hi = None
    if isinstance(air_scope, dict):
        win_lo = air_scope.get("plot_window_lo")
        win_hi = air_scope.get("plot_window_hi")
        if not eff_source_grids and isinstance(air_scope.get("expected_grid_anchors"), list):
            eff_source_grids = air_scope["expected_grid_anchors"]
    grid_audit = verify_grid_registration(
        eff_source_grids,
        air_snap.get("grids", []),
        water_snap.get("grids", []),
        plot_window_lo=win_lo,
        plot_window_hi=win_hi,
        min_grids=min_grids,
        tol_mm=TOL,
        require_geometric_intersections=require_geom_grids,
    )

    return {
        "disjoint_handles_verified": True,
        "air_handle_count": len(air_handles),
        "water_handle_count": len(water_handles),
        "cross_discipline_leaks": 0,
        "fcu_consistent_count": len(air_fcus),
        "count_equipment_once": True,
        "grid_intersections_verified": grid_audit["count"],
        "grid_registration": grid_audit,
    }


def validate_split_sheet_scope(
    scope: dict[str, Any],
    expected_discipline: str,
    *,
    required_protected_handles: set[str] | list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Validate & canonically freeze full split-sheet target scope (remove, retain, pinned baseline protected handles, seeds, PDF params, unique semantic entities)."""
    from .ledger import _semantic_entity_sig_key

    require(isinstance(scope, dict), f"{expected_discipline} 分图范围必须为字典")
    disc = scope.get("discipline")
    require(disc == expected_discipline, f"分图专业不符: 期望 {expected_discipline}, 实际 {disc}")

    def _norm_list(name: str) -> list[str]:
        raw = scope.get(name)
        require(isinstance(raw, (list, tuple, set)) and len(raw) > 0, f"分图范围缺少非空句柄列表 {name}")
        norm = [handle(h) for h in raw]
        require(len(norm) == len(set(norm)), f"分图范围 {name} 存在重复句柄")
        return sorted(norm)

    remove_h = _norm_list("remove_handles")
    retain_h = _norm_list("retain_handles")
    protected_h = _norm_list("protected_handles")
    rem_set, ret_set, prot_set = set(remove_h), set(retain_h), set(protected_h)

    prot_overlap = sorted(rem_set & prot_set)
    require(not prot_overlap, f"待移除句柄混入受保护对象句柄（拒绝同数量换包/误删）: {prot_overlap[:8]}")
    ret_overlap = sorted(rem_set & ret_set)
    require(not ret_overlap, f"待移除句柄与保留句柄存在交集: {ret_overlap[:8]}")
    missing_prot = sorted(prot_set - ret_set)
    require(not missing_prot, f"受保护句柄未全部包含于保留句柄列表中: {missing_prot[:8]}")

    # Pin ALL 128 mandatory H10 protected handles (7 FCUs + 121 5F grid/axis handles) so caller cannot swap ANY FCU or grid handle out of protected_handles!
    req_prot_set: set[str] = set()
    if required_protected_handles is not None:
        req_prot_set.update(handle(h) for h in required_protected_handles)
    if isinstance(scope.get("required_protected_handles"), (list, tuple, set)):
        req_prot_set.update(handle(h) for h in scope["required_protected_handles"])
    all_scope_h = rem_set | ret_set | prot_set
    is_h10_scope = (
        scope.get("baseline_id") == "gz-5f-h10"
        or bool(all_scope_h & H10_REQUIRED_PROTECTED_HANDLES)
    )
    is_v3_scope = scope.get("manifest_version") == "v3"
    if is_h10_scope:
        req_prot_set.update(H10_V3_REQUIRED_PROTECTED_HANDLES if is_v3_scope else H10_REQUIRED_PROTECTED_HANDLES)
    if req_prot_set:
        dropped_req = sorted(req_prot_set - prot_set)
        require(not dropped_req, f"受保护清单遗漏基线强制保护对象（拒绝替换受保护盘管/轴网句柄）: {dropped_req[:10]}")
        removed_req = sorted(req_prot_set & rem_set)
        require(not removed_req, f"待移除清单包含基线强制保护对象: {removed_req[:10]}")

    # Optional pre-WBLOCK reference reset handle (post-WBLOCK reopen ALWAYS scans a fresh live inert handle dynamically!)
    reset_h: str | None = None
    if scope.get("reset_handle") is not None:
        reset_h = handle(scope["reset_handle"])
        require(reset_h not in ret_set and reset_h not in prot_set, f"复位句柄 {reset_h} 不得位于保留或受保护集合中")

    expected_entities = scope.get("expected_entities")
    require(isinstance(expected_entities, list) and len(expected_entities) > 0, f"{disc} 分图必须冻结非空 expected_entities 语义身份清单")
    seen_sids: set[str] = set()
    seen_sigs: set[tuple[Any, ...]] = set()
    for idx_e, ent in enumerate(expected_entities):
        require(isinstance(ent, dict), f"{disc} expected_entities[{idx_e}] 必须为字典")
        sid = ent.get("semantic_id")
        require(isinstance(sid, str) and bool(sid.strip()), f"{disc} expected_entities[{idx_e}] 缺少非空 semantic_id")
        require(sid not in seen_sids, f"{disc} expected_entities 存在重复 semantic_id: {sid}")
        seen_sids.add(sid)
        if ent.get("geom_sig") is not None:
            sk = _semantic_entity_sig_key(ent)
            require(sk not in seen_sigs, f"{disc} expected_entities 存在冲突几何语义签名: {sid}")
            seen_sigs.add(sk)

    sheet_name = scope.get("sheet_name") or (AIR_DWG_NAME if disc == "air" else WATER_DWG_NAME)
    pdf_name = scope.get("pdf_name") or (AIR_PDF_NAME if disc == "air" else WATER_PDF_NAME)
    require(
        sheet_name == (AIR_DWG_NAME if disc == "air" else WATER_DWG_NAME)
        and pdf_name == (AIR_PDF_NAME if disc == "air" else WATER_PDF_NAME),
        f"分图输出文件名与出图规划不符: {sheet_name}, {pdf_name}",
    )

    out: dict[str, Any] = {
        "discipline": disc,
        "sheet_name": sheet_name,
        "pdf_name": pdf_name,
        "remove_handles": remove_h,
        "retain_handles": retain_h,
        "protected_handles": protected_h,
        "dynamic_post_wblock_reset": True,
        "expected_entities": deepcopy(expected_entities),
        "paper_name": str(scope.get("paper_name", "ISO full bleed A1 (841.00 x 594.00 毫米)")),
        "scale": str(scope.get("scale", "1:150")),
        "plot_window_lo": [float(scope["plot_window_lo"][0]), float(scope["plot_window_lo"][1])],
        "plot_window_hi": [float(scope["plot_window_hi"][0]), float(scope["plot_window_hi"][1])],
    }
    if scope.get("manifest_version") is not None:
        out["manifest_version"] = str(scope["manifest_version"])
    if scope.get("expected_source_sha256") is not None:
        exp_src_sha = str(scope["expected_source_sha256"]).lower()
        require(exp_src_sha != FORBIDDEN_W2_TRIAL_RESULT_SHA256, "分图范围禁止指向 W2 试验 result.dwg")
        out["expected_source_sha256"] = exp_src_sha
    if is_v3_scope:
        require(
            out.get("expected_source_sha256") == H10_REGISTERED_SOURCE_SHA256,
            "v3 分图范围必须严格锁定登记底图 gz-5f-h10 SHA-256",
        )
    if scope.get("baseline_id") is not None:
        out["baseline_id"] = str(scope["baseline_id"])
    if req_prot_set:
        out["required_protected_handles"] = sorted(req_prot_set)
    if reset_h is not None:
        out["reset_handle"] = reset_h

    if "text_edits" in scope and scope["text_edits"] is not None:
        raw_te = scope["text_edits"]
        require(isinstance(raw_te, list), "text_edits 必须为列表")
        norm_te: list[dict[str, Any]] = []
        seen_te: set[str] = set()
        for idx_t, te in enumerate(raw_te):
            require(isinstance(te, dict) and "handle" in te and "before" in te and "after" in te, f"text_edits[{idx_t}] 格式非法")
            th = handle(te["handle"])
            require(th not in seen_te, f"text_edits 存在重复句柄: {th}")
            require(th in ret_set and th not in rem_set, f"text_edits 句柄 {th} 必须位于 retain_handles 且不在 remove_handles")
            require(str(te["before"]) != str(te["after"]) and bool(str(te["after"]).strip()), f"text_edits[{idx_t}] 修改前后内容无效")
            seen_te.add(th)
            norm_te.append({**deepcopy(te), "handle": th, "field": "text"})
        out["text_edits"] = norm_te

    if "add_entities" in scope and scope["add_entities"] is not None:
        raw_add = scope["add_entities"]
        require(isinstance(raw_add, list), "add_entities 必须为列表")
        seen_add: set[str] = set()
        norm_add: list[dict[str, Any]] = []
        for idx_a, ae in enumerate(raw_add):
            require(isinstance(ae, dict), f"add_entities[{idx_a}] 必须为字典")
            asid = str(ae.get("semantic_id", "")).strip()
            require(bool(asid) and asid not in seen_add, f"add_entities[{idx_a}] semantic_id 无效或重复")
            require(ae.get("dxf_class") == "TEXT", f"add_entities[{idx_a}] 仅支持普通 TEXT: {ae.get('dxf_class')!r}")
            require(isinstance(ae.get("layer"), str) and bool(ae["layer"].strip()), f"add_entities[{idx_a}] 缺少 layer")
            require(isinstance(ae.get("text"), str) and bool(ae["text"].strip()), f"add_entities[{idx_a}] 缺少 text")
            pt = ae.get("pt_mm")
            require(isinstance(pt, list) and len(pt) >= 2, f"add_entities[{idx_a}] 缺少 pt_mm")
            require(float(ae.get("height_mm", 0)) > 0, f"add_entities[{idx_a}] height_mm 必须 > 0")
            seen_add.add(asid)
            norm_add.append(deepcopy(ae))
        out["add_entities"] = norm_add

    if "expected_grid_anchors" in scope and scope["expected_grid_anchors"] is not None:
        anchors = scope["expected_grid_anchors"]
        require(isinstance(anchors, list) and len(anchors) >= 3, "expected_grid_anchors 至少需要 3 个轴网交点")
        pts_a: list[list[float]] = []
        w_lo, w_hi = out["plot_window_lo"], out["plot_window_hi"]
        for ga in anchors:
            pt = ga["point_mm"]
            require(
                min(w_lo[0], w_hi[0]) <= float(pt[0]) <= max(w_lo[0], w_hi[0])
                and min(w_lo[1], w_hi[1]) <= float(pt[1]) <= max(w_lo[1], w_hi[1]),
                f"expected_grid_anchors 点 {ga.get('id')} 超出五层出图窗口",
            )
            pts_a.append([float(pt[0]), float(pt[1])])
        non_col = any(
            abs((pts_a[j][0] - pts_a[i][0]) * (pts_a[k][1] - pts_a[i][1]) - (pts_a[j][1] - pts_a[i][1]) * (pts_a[k][0] - pts_a[i][0])) > 1e6
            for i in range(len(pts_a))
            for j in range(i + 1, len(pts_a))
            for k in range(j + 1, len(pts_a))
        )
        require(non_col, "expected_grid_anchors 共线，未满足 >=3 个不共线点要求")
        out["expected_grid_anchors"] = deepcopy(anchors)
    elif is_v3_scope:
        raise ValueError("v3 分图范围必须冻结 expected_grid_anchors（>=3 个窗内不共线实测轴网交点）")

    for opt_k in ("expected_fcu_specs", "expected_zone_totals", "expected_text_assertions"):
        if scope.get(opt_k) is not None:
            out[opt_k] = deepcopy(scope[opt_k])
    for opt_num in ("expected_floor_total_m3h", "expected_duct_count", "expected_terminal_count"):
        if scope.get(opt_num) is not None:
            out[opt_num] = float(scope[opt_num]) if opt_num == "expected_floor_total_m3h" else int(scope[opt_num])
    if scope.get("require_pre_delete_bijection") is not None:
        out["require_pre_delete_bijection"] = bool(scope["require_pre_delete_bijection"])
    elif is_v3_scope:
        out["require_pre_delete_bijection"] = True
    if disc == "air":
        seeds = scope.get("zone_seeds")
        expected_zones = set(EXPECTED_H10_AIR_PER_ZONE)
        require(
            isinstance(seeds, dict) and set(seeds) == expected_zones,
            f"air zone_seeds 必须覆盖全部 7 个分区 {sorted(expected_zones)}",
        )
        out["zone_seeds"] = {z: [float(x) for x in seeds[z]] for z in sorted(seeds)}
        if isinstance(scope.get("expected_zone_counts"), dict):
            out["expected_zone_counts"] = {str(k): int(v) for k, v in sorted(scope["expected_zone_counts"].items())}
    else:
        out["water_supply_xyz"] = [float(x) for x in scope["water_supply_xyz"]]
        out["water_return_xyz"] = [float(x) for x in scope["water_return_xyz"]]
        for cnt_key in ("expected_water_total_objects", "expected_pipe_count", "expected_fitting_count", "expected_fcu_count"):
            if scope.get(cnt_key) is not None:
                out[cnt_key] = int(scope[cnt_key])
        if is_h10_scope:
            require(
                out.get("expected_water_total_objects") == H10_EXPECTED_WATER_TOTAL_OBJECTS
                and out.get("expected_pipe_count") == 54
                and out.get("expected_fitting_count") == 56
                and out.get("expected_fcu_count") == 7,
                "H10 水图必须冻结 expected_water_total_objects=117、expected_pipe_count=54、expected_fitting_count=56、expected_fcu_count=7",
            )
        needs_reopen_ents = is_h10_scope or (out.get("expected_water_total_objects") is not None)
        if needs_reopen_ents:
            require(
                isinstance(scope.get("expected_reopen_entities"), list) and len(scope["expected_reopen_entities"]) > 0,
                "水图必须冻结全量 expected_reopen_entities 语义身份清单（含管段、管件与盘管）",
            )
        if isinstance(scope.get("expected_reopen_entities"), list):
            reopen_ents = scope["expected_reopen_entities"]
            r_sids: set[str] = set()
            r_sigs: set[tuple[Any, ...]] = set()
            for idx_r, rent in enumerate(reopen_ents):
                require(isinstance(rent, dict), f"water expected_reopen_entities[{idx_r}] 必须为字典")
                rsid = rent.get("semantic_id")
                require(isinstance(rsid, str) and bool(rsid.strip()) and rsid not in r_sids, f"water expected_reopen_entities[{idx_r}] 语义 ID 无效或重复")
                r_sids.add(rsid)
                if rent.get("geom_sig") is not None:
                    rsk = _semantic_entity_sig_key(rent)
                    require(rsk not in r_sigs, f"water expected_reopen_entities 存在冲突几何语义签名: {rsid}")
                    r_sigs.add(rsk)
            if out.get("expected_water_total_objects") is not None:
                require(len(reopen_ents) == out["expected_water_total_objects"], "expected_reopen_entities 数量与 expected_water_total_objects 不符")
            out["expected_reopen_entities"] = deepcopy(reopen_ents)
    return out


def stage_live_split_sheet(
    h10_source_dwg: Path,
    job_dir: Path,
    *,
    scope: dict[str, Any],
    discipline: str,
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
    registry_path: Path | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY (per-sheet): Freeze a single Air or Water split-sheet scope into job_dir/plan.json (zero COM)."""
    from . import executor

    require(discipline in ("air", "water"), f"不支持的分图专业: {discipline!r}")
    frozen = validate_split_sheet_scope(scope, discipline)
    src_sha = sha256_file(Path(h10_source_dwg))
    require(
        src_sha != FORBIDDEN_W2_TRIAL_RESULT_SHA256,
        f"禁止使用 W2 试验结果图 {h10_source_dwg.name} ({src_sha[:12]}) 作为 G08 分图源图",
    )
    if frozen.get("expected_source_sha256"):
        require(
            src_sha == frozen["expected_source_sha256"],
            f"分图源图 SHA-256 ({src_sha}) 与冻结基线 ({frozen['expected_source_sha256']}) 不符",
        )
    op_name = "live_split_sheet_air" if discipline == "air" else "live_split_sheet_water"
    return executor.prepare_execution(
        job_dir,
        h10_source_dwg,
        {"op": op_name, "scope": frozen},
        confirmation=confirmation,
        user_prepare_confirm=user_prepare_confirm,
        project_binding=project_binding,
        registry_path=registry_path,
        batch_key=batch_key or (src_sha, "g08_split_pair"),
        sheet_role=discipline,
    )


def stage_live_split_sheets(
    h10_source_dwg: Path,
    work_root: Path,
    *,
    air_scope: dict[str, Any],
    water_scope: dict[str, Any],
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
    registry_path: Path | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze complete Air & Water split-sheet handle lists, protected sets, seeds, PDF specs & semantic entities (zero COM)."""
    frozen_air = validate_split_sheet_scope(air_scope, "air")
    frozen_water = validate_split_sheet_scope(water_scope, "water")
    require(
        frozen_air["protected_handles"] == frozen_water["protected_handles"],
        "风/水两图冻结的受保护对象集合（7 盘管+轴网）必须严格一致",
    )

    st_air = stage_live_split_sheet(
        h10_source_dwg,
        work_root / "split-air",
        scope=frozen_air,
        discipline="air",
        confirmation=confirmation,
        user_prepare_confirm=user_prepare_confirm,
        project_binding=project_binding,
        registry_path=registry_path,
        batch_key=batch_key,
    )
    st_water = stage_live_split_sheet(
        h10_source_dwg,
        work_root / "split-water",
        scope=frozen_water,
        discipline="water",
        confirmation=confirmation,
        user_prepare_confirm=user_prepare_confirm,
        project_binding=project_binding,
        registry_path=registry_path,
        batch_key=batch_key,
    )
    return {
        "status": "staged",
        "can_write": False,
        "executed": False,
        "com_touched": False,
        "work_root": str(work_root),
        "air": st_air,
        "water": st_water,
    }


def _verify_pre_delete_snapshot(discipline: str, before: dict[str, Any] | None, frozen: dict[str, Any]) -> dict[str, Any]:
    """Enforce BEFORE any entdel: source-grid registration, 1:1 bijection (Air 7-zone 210 / Water 117 & 61), and H10 baseline values."""
    from .ledger import _bijective_semantic_match, verify_split_sheet_values_and_consistency

    require(isinstance(before, dict), "删除前未采集到有效的 before 快照")
    require(not before.get("broken_air_links"), f"删除前源图风网已存在断裂链接: {before.get('broken_air_links')}")
    if isinstance(frozen.get("expected_grid_anchors"), list):
        verify_grid_registration(
            frozen["expected_grid_anchors"],
            before.get("grids", []),
            before.get("grids", []),
            plot_window_lo=frozen["plot_window_lo"],
            plot_window_hi=frozen["plot_window_hi"],
            min_grids=3,
            tol_mm=TOL,
            require_geometric_intersections=(frozen.get("manifest_version") == "v3"),
        )
    if discipline == "air":
        air_map = {handle(k): v for k, v in (before.get("air") or {}).items() if k != "broken_air_links"}
        exp_ents = frozen["expected_entities"]
        by_zone_exp: dict[str, list[dict[str, Any]]] = {}
        for e in exp_ents:
            by_zone_exp.setdefault(str(e["zone"]), []).append(e)
        by_zone_act: dict[str, list[str]] = {z: [] for z in by_zone_exp}
        for e in exp_ents:
            sh = handle(e["source_handle"])
            require(sh in air_map, f"删除前基线风图缺少源句柄 {sh} ({e['semantic_id']})")
            by_zone_act[str(e["zone"])].append(sh)
        full_map: dict[str, str] = {}
        for z in sorted(by_zone_exp):
            zm = _bijective_semantic_match(sorted(by_zone_act[z]), by_zone_exp[z], air_map, f"pre_delete_air:{z}")
            full_map.update(zm)
        val_aud = verify_split_sheet_values_and_consistency(
            "air",
            {"air": air_map, "water": {}, "texts": before.get("texts") or {}},
            frozen,
            selection_mapping=full_map,
            check_texts=False,
        )
        return {"pre_delete_air_matched": len(full_map), "values": val_aud}

    water_map = {handle(k): v for k, v in (before.get("water") or {}).items()}
    air_fcu_map = {
        handle(k): v
        for k, v in (before.get("air") or {}).items()
        if k != "broken_air_links" and int(round(float(v.get("RUNTIME", -1)))) == 8
    }
    combined = {**water_map, **air_fcu_map}
    exp_reopen = frozen.get("expected_reopen_entities") or []
    reopen_hs = [handle(e["source_handle"]) for e in exp_reopen]
    reopen_m = _bijective_semantic_match(sorted(reopen_hs), exp_reopen, combined, "pre_delete_water:117")
    exp_sel = frozen.get("expected_entities") or []
    sel_hs = [handle(e["source_handle"]) for e in exp_sel]
    sel_m = _bijective_semantic_match(sorted(sel_hs), exp_sel, combined, "pre_delete_water:61")
    return {"pre_delete_water_reopen_matched": len(reopen_m), "pre_delete_water_selection_matched": len(sel_m)}


def execute_staged_split_sheet(
    job_dir: Path,
    *,
    discipline: str,
    auth: dict[str, Any],
    final_output_dir: Path,
    user_authorized_pid: int,
    user_explicit_confirm: bool,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    min_water_handle_int: int = 0x1200,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    allow_cleared_pid: bool = False,
    budget_ms: float = 300_000.0,
    registry_path: Path | None = None,
    superseding_authorization: dict[str, Any] | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY (per-sheet): Execute ONE staged Air or Water split-sheet with its own fresh Phase 2a challenge and dynamic post-WBLOCK reset_handle."""
    from . import executor, live_bridge

    require(discipline in ("air", "water"), f"不支持的分图专业: {discipline!r}")
    plan, _, _ = ExecutionGate.load_verified_staged_plan(
        job_dir, auth["review_sha256"], expected_plan_sha256=auth["plan_sha256"]
    )
    want_op = "live_split_sheet_air" if discipline == "air" else "live_split_sheet_water"
    require(plan.get("op") == want_op, f"{discipline} 工作包类型不符: {plan.get('op')!r}")
    frozen = validate_split_sheet_scope(plan["scope"], discipline)
    eff_batch = batch_key or (plan["source_sha256"], "g08_split_pair")
    is_mock = live_app is not None

    final_output_dir.mkdir(parents=True, exist_ok=True)
    final_dwg = final_output_dir / frozen["sheet_name"]
    final_pdf = final_output_dir / frozen["pdf_name"]
    staged_dwg = job_dir / frozen["sheet_name"]
    purge_handles = frozen["remove_handles"]
    protected = set(frozen["protected_handles"])
    text_edits = list(frozen.get("text_edits") or [])
    add_entities = list(frozen.get("add_entities") or [])

    def _split_reader(a, d, wp, st, tag):
        if read_fn is not None:
            snap = read_fn(a, d, wp, st, tag)
        else:
            ro_flag = bool(live_bridge.wait_read(lambda: d.ReadOnly, 10.0))
            air, bad = live_bridge.scan_native_air(a, d, wp, read_only=ro_flag, tag=f"{tag}-air", stable=st)
            water = live_bridge.scan_native_water(a, d, wp, read_only=ro_flag, tag=f"{tag}-water", stable=st)
            grids = live_bridge.scan_native_grids(
                a,
                d,
                wp,
                read_only=ro_flag,
                tag=f"{tag}-grids",
                stable=st,
                plot_window_lo=frozen["plot_window_lo"],
                plot_window_hi=frozen["plot_window_hi"],
            )
            texts = live_bridge.scan_ordinary_texts(a, d, wp, read_only=ro_flag, tag=f"{tag}-texts", stable=st)
            snap = {"air": air, "broken_air_links": bad, "water": water, "grids": grids, "texts": texts}
        if tag == "before":
            captured["before_snap"] = snap
        return snap

    captured: dict[str, Any] = {
        "source_handles": set(),
        "before_snap": None,
        "reopen_snap": None,
        "reopen_117_map": None,
        "max_handle_int": 0x1000,
    }

    is_v3 = frozen.get("manifest_version") == "v3"

    if discipline == "air":
        def _apply_air(app, doc, work_path, stable, idle, log):
            require(set(purge_handles).isdisjoint(protected), "执行前复核发现待移除句柄含受保护对象")
            pre_aud = None
            if frozen.get("require_pre_delete_bijection"):
                pre_aud = _verify_pre_delete_snapshot("air", captured["before_snap"], frozen)
            purged_batches = 0
            purged_total = 0
            for idx in range(0, len(purge_handles), 40):
                chunk = purge_handles[idx : idx + 40]
                body = build_purge_discipline_lisp(chunk)
                p_raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"purge-air-{idx}", body, read_only=False, stable=stable)
                purged_total += parse_purge_receipt(p_raw, len(chunk), allow_legacy_mock_ok=is_mock)
                purged_batches += 1
            text_trace: list[dict[str, Any]] = []
            if text_edits:
                text_trace = live_bridge.apply_com_property_queue(
                    doc, text_edits, {}, stable, idle, log=log, use_win32_variant=not is_mock
                )
                require(len(text_trace) == len(text_edits), "风图改字回执数与清单 text_edits 不一致")
            added_total = 0
            for a_idx, (a_cnt, a_body) in enumerate(build_add_ordinary_texts_lisp(add_entities)):
                a_raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"add-air-txt-{a_idx}", a_body, read_only=False, stable=stable)
                added_total += parse_added_receipt(a_raw, a_cnt, allow_legacy_mock_ok=is_mock)
            layers_aud = _ensure_layers_visible_and_unfrozen(
                doc, AIR_REQUIRED_VISIBLE_LAYERS, is_mock=is_mock, is_v3=is_v3, stable=stable, idle=idle
            )
            rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="split-air-rcov", stable=stable)
            wb_raw = live_bridge.post_guarded_lisp(
                app, doc, work_path, "wblock-air", build_wblock_clean_lisp(staged_dwg), read_only=False, timeout_s=60.0, stable=stable
            )
            wb_info = parse_wblock_receipt(wb_raw)
            require(staged_dwg.is_file(), f"风图 WBLOCK 导出失败: {staged_dwg}")
            idle()
            _call_com_side_effect_once(lambda: doc.Regen(1), "doc.Regen(1)[air]")
            idle()
            return [{
                "op": "purge_and_wblock_air",
                "purged_handles": list(purge_handles),
                "purged_verified_count": purged_total,
                "purged_batches": purged_batches,
                "text_edits_applied": text_trace,
                "added_text_count": added_total,
                "layers_verified": layers_aud,
                "pre_delete_audit": pre_aud,
                "wblock": wb_info,
                "rcov": rcov_res,
                "output_dwg": str(staged_dwg),
            }]

        def _reopen_path_air(app, work_path, pid, host_started):
            require(staged_dwg.is_file(), f"风图最终文件未生成: {staged_dwg}")
            return staged_dwg

        def _verify_reopen_air(before, reopened):
            captured["source_handles"] = {h.upper() for h in before.get("air", {})} | {h.upper() for h in before.get("water", {})}
            captured["reopen_snap"] = reopened
            air_hs = {h.upper() for h in reopened.get("air", {})} | {h.upper() for h in reopened.get("water", {})}
            require(len(reopened.get("water", {})) == 0, f"风图重开后存在水系统对象: {len(reopened.get('water', {}))}")
            if captured["source_handles"]:
                require(air_hs.isdisjoint(captured["source_handles"]), "风图复用了 H10 源图句柄")
            captured["max_handle_int"] = max((int(h, 16) for h in air_hs), default=0x1000)
            return {"air_objects": len(reopened.get("air", {})), "water_objects": 0}

        def _select_air(app, ro_doc, reopen_dwg, ro_stable):
            from .ledger import verify_selection_contract, verify_split_sheet_values_and_consistency

            reopen_hvac = {handle(k) for k in (captured["reopen_snap"] or {}).get("air", {})} | {
                handle(k) for k in (captured["reopen_snap"] or {}).get("water", {})
            }
            # Dynamically scan a verified live inert non-TCH_* entity in the post-WBLOCK DWG (never reuse stale H10 handle!)
            live_reset_h = live_bridge.scan_inert_reset_handle(
                app, ro_doc, reopen_dwg, read_only=True, tag="inert-reset-air", stable=ro_stable, exclude_handles=reopen_hvac
            )
            zone_sels: dict[str, Any] = {}
            union_set: set[str] = set()
            for zid in sorted(frozen["zone_seeds"]):
                z_sel = live_bridge.run_xtxz_air(
                    app,
                    ro_doc,
                    reopen_dwg,
                    frozen["zone_seeds"][zid],
                    live_reset_h,
                    read_only=True,
                    tag=f"xtxz-air-{zid}",
                    stable=ro_stable,
                )
                require(live_reset_h not in set(z_sel["selected"]), f"风图分区 {zid} 选集残留动态复位句柄 {live_reset_h}")
                zone_sels[zid] = z_sel
                union_set.update(z_sel["selected"])
            sel_out = {"zones": zone_sels, "selected": sorted(union_set), "union_count": len(union_set), "dynamic_reset_handle": live_reset_h}
            if is_v3 or frozen.get("expected_zone_totals") or frozen.get("expected_text_assertions"):
                sel_aud = verify_selection_contract(sel_out, exp_sel, captured["reopen_snap"])
                val_aud = verify_split_sheet_values_and_consistency(
                    "air",
                    captured["reopen_snap"],
                    frozen,
                    selection_mapping=sel_aud.get("handle_to_semantic_id"),
                    check_texts=(not is_mock) or is_v3 or isinstance((captured["reopen_snap"] or {}).get("texts"), dict),
                )
                sel_out["value_audit"] = val_aud
            plotted = live_bridge.plot_a1_pdf(
                app,
                ro_doc,
                reopen_dwg,
                final_pdf,
                frozen["plot_window_lo"],
                frozen["plot_window_hi"],
                paper_name=frozen["paper_name"],
                tag="plot-air",
                stable=ro_stable,
            )
            if not is_mock:
                plotted["pdf_verification"] = verify_plotted_a1_pdf(
                    final_pdf,
                    "air",
                    plot_window_lo=frozen["plot_window_lo"],
                    plot_window_hi=frozen["plot_window_hi"],
                    expected_sheet_number="N-5F-A-01",
                    expected_title="五层风管平面图",
                    forbidden_substrings=("H10 - 02", "H10 - 03", "H10-FULL", "接管表"),
                )
            sel_out["pdf"] = plotted
            return sel_out

        exp_sel: dict[str, Any] = {
            "mode": "semantic_mapping",
            "discipline": "air",
            "expected_entities": frozen["expected_entities"],
            "expected_total_count": len(frozen["expected_entities"]),
        }
        if "expected_zone_counts" in frozen:
            exp_sel["expected_zone_counts"] = frozen["expected_zone_counts"]

        res = executor.execute_authorized(
            job_dir,
            auth["request_id"],
            auth["review_sha256"],
            user_authorized_pid,
            auth["fresh_challenge"],
            auth["challenge_sha256"],
            auth["confirmation"],
            _apply_air,
            expected_plan_sha256=auth["plan_sha256"],
            live_app=live_app,
            provider=provider,
            read_fn=_split_reader,
            select_fn=_select_air,
            expected_selection=exp_sel,
            verify_reopen_fn=_verify_reopen_air,
            reopen_path_fn=_reopen_path_air,
            check_untargeted_unchanged=False,
            allow_new_entities=bool(add_entities),
            user_explicit_confirm=user_explicit_confirm,
            user_license_confirmed=user_license_confirmed,
            license_basis=license_basis,
            license_declaration=license_declaration,
            allow_cleared_pid=allow_cleared_pid,
            budget_ms=budget_ms,
            registry_path=registry_path,
            superseding_authorization=superseding_authorization,
            batch_key=eff_batch,
            sheet_role="air",
        )
    else:
        water_stage_dwg = job_dir / "water_stage.dwg"

        def _apply_water(app, doc, work_path, stable, idle, log):
            require(set(purge_handles).isdisjoint(protected), "执行前复核发现待移除句柄含受保护对象")
            pre_aud = None
            if frozen.get("require_pre_delete_bijection"):
                pre_aud = _verify_pre_delete_snapshot("water", captured["before_snap"], frozen)
            purged_batches = 0
            purged_total = 0
            for idx in range(0, len(purge_handles), 40):
                chunk = purge_handles[idx : idx + 40]
                body = build_purge_discipline_lisp(chunk)
                p_raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"purge-water-{idx}", body, read_only=False, stable=stable)
                purged_total += parse_purge_receipt(p_raw, len(chunk), allow_legacy_mock_ok=is_mock)
                purged_batches += 1
            text_trace: list[dict[str, Any]] = []
            if text_edits:
                text_trace = live_bridge.apply_com_property_queue(
                    doc, text_edits, {}, stable, idle, log=log, use_win32_variant=not is_mock
                )
                require(len(text_trace) == len(text_edits), "水图改字回执数与清单 text_edits 不一致")
            added_total = 0
            for a_idx, (a_cnt, a_body) in enumerate(build_add_ordinary_texts_lisp(add_entities)):
                a_raw = live_bridge.post_guarded_lisp(app, doc, work_path, f"add-water-txt-{a_idx}", a_body, read_only=False, stable=stable)
                added_total += parse_added_receipt(a_raw, a_cnt, allow_legacy_mock_ok=is_mock)
            layers_aud = _ensure_layers_visible_and_unfrozen(
                doc, WATER_REQUIRED_VISIBLE_LAYERS, is_mock=is_mock, is_v3=is_v3, stable=stable, idle=idle
            )
            rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="split-water-rcov", stable=stable)
            wb_raw = live_bridge.post_guarded_lisp(
                app, doc, work_path, "wblock-water", build_wblock_clean_lisp(water_stage_dwg), read_only=False, timeout_s=60.0, stable=stable
            )
            wb_info = parse_wblock_receipt(wb_raw)
            require(water_stage_dwg.is_file(), f"水图 WBLOCK 导出失败: {water_stage_dwg}")
            idle()
            _call_com_side_effect_once(lambda: doc.Regen(1), "doc.Regen(1)[water]")
            idle()
            return [{
                "op": "purge_and_wblock_water",
                "purged_handles": list(purge_handles),
                "purged_verified_count": purged_total,
                "purged_batches": purged_batches,
                "text_edits_applied": text_trace,
                "added_text_count": added_total,
                "layers_verified": layers_aud,
                "pre_delete_audit": pre_aud,
                "wblock": wb_info,
                "rcov": rcov_res,
                "stage_dwg": str(water_stage_dwg),
            }]

        def _reopen_path_water(app, work_path, pid, host_started):
            doc_cnt_pre = live_bridge.wait_read(lambda: int(app.Documents.Count), 6.0)
            require(doc_cnt_pre == 0, "重建水图独立句柄空间前宿主必须为零文档")
            require(0 <= int(min_water_handle_int) <= 0x200000, f"水图句柄起点超出安全上限: {min_water_handle_int}")
            fresh_doc = _call_com_side_effect_once(lambda: app.Documents.Add(), "Documents.Add")
            live_bridge.wait_idle(app, 30.0)
            _ensure_metric_fresh_doc(fresh_doc, is_mock=is_mock)
            live_bridge.wait_idle(app, 30.0)
            _call_com_side_effect_once(lambda: fresh_doc.SaveAs(str(staged_dwg)), f"SaveAs({staged_dwg.name})")
            live_bridge.wait_idle(app, 30.0)
            remaining = int(min_water_handle_int)
            batch_idx = 0
            while remaining > 5000:
                step = min(10000, remaining)
                adv_body = build_advance_handles_lisp(step)
                live_bridge.post_guarded_lisp(
                    app, fresh_doc, staged_dwg, f"adv-water-seed-{batch_idx}", adv_body, read_only=False, timeout_s=45.0
                )
                remaining -= step
                batch_idx += 1
            import_body = build_clean_import_fresh_handles_lisp(water_stage_dwg, remaining)
            imp_raw = live_bridge.post_guarded_lisp(
                app, fresh_doc, staged_dwg, "import-water-fresh", import_body, read_only=False, timeout_s=90.0
            )
            parse_imported_receipt(
                imp_raw,
                min_water_handle_int,
                allow_legacy_mock_ok=is_mock,
                enforce_handseed=(not is_mock) or is_v3,
            )
            live_bridge.wait_idle(app, 30.0)
            _ensure_layers_visible_and_unfrozen(
                fresh_doc,
                WATER_REQUIRED_VISIBLE_LAYERS,
                is_mock=is_mock,
                is_v3=is_v3,
                idle=lambda: live_bridge.wait_idle(app, 30.0),
            )
            _ensure_layers_hidden(
                fresh_doc,
                WATER_HIDDEN_ARCH_LAYERS,
                is_mock=is_mock,
                idle=lambda: live_bridge.wait_idle(app, 30.0),
            )
            live_bridge.wait_idle(app, 30.0)
            _call_com_side_effect_once(lambda: fresh_doc.Save(), "fresh_doc.Save()")
            live_bridge.wait_idle(app, 30.0)
            _call_com_side_effect_once(lambda: fresh_doc.Close(False), "fresh_doc.Close(False)")
            live_bridge.wait_idle(app, 30.0)
            doc_cnt_after = live_bridge.wait_read(lambda: int(app.Documents.Count), 6.0)
            require(doc_cnt_after == 0, "保存独立水图后宿主未能回到零文档")
            require(staged_dwg.is_file(), f"水图最终文件未生成: {staged_dwg}")
            return staged_dwg

        def _verify_reopen_water(before, reopened):
            captured["source_handles"] = {h.upper() for h in before.get("air", {})} | {h.upper() for h in before.get("water", {})}
            captured["reopen_snap"] = reopened
            non_fcu_air = [
                h for h, rec in reopened.get("air", {}).items() if int(round(float(rec.get("RUNTIME", -1)))) != 8
            ]
            require(not non_fcu_air, f"水图重开后存在非盘管风系统对象: {non_fcu_air[:10]}")
            water_objs = reopened.get("water", {})
            fcu_objs = reopened.get("air", {})
            require(len(water_objs) > 0, "水图重开后缺少水系统原生对象")
            water_hs = {h.upper() for h in water_objs} | {h.upper() for h in fcu_objs}
            if captured["source_handles"]:
                reused_src = sorted(water_hs & captured["source_handles"])
                require(not reused_src, f"水图复用了 H10 源图句柄: {reused_src[:10]}")
            total_native = len(water_objs) + len(fcu_objs)
            if frozen.get("expected_water_total_objects") is not None:
                require(
                    total_native == frozen["expected_water_total_objects"],
                    f"水图重开原生对象总数不符（防丢管件）: 实测 {total_native} != 预期 {frozen['expected_water_total_objects']}",
                )
            if frozen.get("expected_pipe_count") is not None:
                pipe_cnt = sum(1 for r in water_objs.values() if r.get("dxf_class") == "TCH_PIPE" or r.get("kind") == "TCH_PIPE")
                require(pipe_cnt == frozen["expected_pipe_count"], f"水图重开 TCH_PIPE 数量不符: {pipe_cnt} != {frozen['expected_pipe_count']}")
            if frozen.get("expected_fitting_count") is not None:
                fit_cnt = sum(1 for r in water_objs.values() if r.get("dxf_class") == "TCH_PIPEFITTING" or r.get("kind") == "TCH_PIPEFITTING")
                require(fit_cnt == frozen["expected_fitting_count"], f"水图重开 TCH_PIPEFITTING 数量不符: {fit_cnt} != {frozen['expected_fitting_count']}")
            if frozen.get("expected_fcu_count") is not None:
                require(len(fcu_objs) == frozen["expected_fcu_count"], f"水图重开盘管数量不符: {len(fcu_objs)} != {frozen['expected_fcu_count']}")
            reopen_mapped_count = 0
            if isinstance(frozen.get("expected_reopen_entities"), list) and frozen["expected_reopen_entities"]:
                from .ledger import _bijective_semantic_match

                combined_lookup = {handle(k): v for k, v in {**water_objs, **fcu_objs}.items() if k != "broken_air_links"}
                reopen_map = _bijective_semantic_match(
                    sorted(combined_lookup),
                    frozen["expected_reopen_entities"],
                    combined_lookup,
                    "water:reopen_all_native",
                )
                captured["reopen_117_map"] = reopen_map
                reopen_mapped_count = len(reopen_map)
            return {
                "water_objects": len(water_objs),
                "fcu_objects": len(fcu_objs),
                "total_water_sheet_native_objects": total_native,
                "reopen_semantic_mapped_count": reopen_mapped_count,
            }

        def _select_water(app, ro_doc, reopen_dwg, ro_stable):
            from .ledger import verify_selection_contract, verify_split_sheet_values_and_consistency

            reopen_hvac = {handle(k) for k in (captured["reopen_snap"] or {}).get("air", {})} | {
                handle(k) for k in (captured["reopen_snap"] or {}).get("water", {})
            }
            live_reset_h = live_bridge.scan_inert_reset_handle(
                app, ro_doc, reopen_dwg, read_only=True, tag="inert-reset-water", stable=ro_stable, exclude_handles=reopen_hvac
            )
            sel = live_bridge.run_xtxz_water(
                app,
                ro_doc,
                reopen_dwg,
                frozen["water_supply_xyz"],
                frozen["water_return_xyz"],
                live_reset_h,
                read_only=True,
                tag="xtxz-water",
                stable=ro_stable,
            )
            require(live_reset_h not in set(sel["selected"]), f"水图选集残留动态复位句柄 {live_reset_h}")
            sel_out = {"selection": sel, "selected": sel["selected"], "dynamic_reset_handle": live_reset_h}
            if (
                is_v3
                or frozen.get("expected_text_assertions")
                or frozen.get("require_pre_delete_bijection")
            ):
                exp_w_sel = {
                    "mode": "semantic_mapping",
                    "discipline": "water",
                    "expected_entities": frozen["expected_entities"],
                    "expected_total_count": len(frozen["expected_entities"]),
                }
                sel_aud = verify_selection_contract(sel_out, exp_w_sel, captured["reopen_snap"])
                val_aud = verify_split_sheet_values_and_consistency(
                    "water",
                    captured["reopen_snap"],
                    frozen,
                    selection_mapping=sel_aud.get("handle_to_semantic_id"),
                    reopen_full_mapping=captured["reopen_117_map"],
                    check_texts=(not is_mock) or is_v3 or isinstance((captured["reopen_snap"] or {}).get("texts"), dict),
                )
                sel_out["value_audit"] = val_aud
            plotted = live_bridge.plot_a1_pdf(
                app,
                ro_doc,
                reopen_dwg,
                final_pdf,
                frozen["plot_window_lo"],
                frozen["plot_window_hi"],
                paper_name=frozen["paper_name"],
                tag="plot-water",
                stable=ro_stable,
            )
            if not is_mock:
                plotted["pdf_verification"] = verify_plotted_a1_pdf(
                    final_pdf,
                    "water",
                    plot_window_lo=frozen["plot_window_lo"],
                    plot_window_hi=frozen["plot_window_hi"],
                    expected_sheet_number="N-5F-W-01",
                    expected_title="五层冷冻水管平面图",
                    forbidden_substrings=("H10 - 02", "H10 - 03", "H10-FULL", "分风表", "风口"),
                )
            sel_out["pdf"] = plotted
            return sel_out

        res = executor.execute_authorized(
            job_dir,
            auth["request_id"],
            auth["review_sha256"],
            user_authorized_pid,
            auth["fresh_challenge"],
            auth["challenge_sha256"],
            auth["confirmation"],
            _apply_water,
            expected_plan_sha256=auth["plan_sha256"],
            live_app=live_app,
            provider=provider,
            read_fn=_split_reader,
            select_fn=_select_water,
            expected_selection={
                "mode": "semantic_mapping",
                "discipline": "water",
                "expected_entities": frozen["expected_entities"],
                "expected_total_count": len(frozen["expected_entities"]),
            },
            verify_reopen_fn=_verify_reopen_water,
            reopen_path_fn=_reopen_path_water,
            check_untargeted_unchanged=False,
            allow_new_entities=bool(add_entities),
            user_explicit_confirm=user_explicit_confirm,
            user_license_confirmed=user_license_confirmed,
            license_basis=license_basis,
            license_declaration=license_declaration,
            allow_cleared_pid=allow_cleared_pid,
            budget_ms=budget_ms,
            registry_path=registry_path,
            superseding_authorization=superseding_authorization,
            batch_key=eff_batch,
            sheet_role="water",
        )

    with staged_dwg.open("rb") as src_f, final_dwg.open("xb") as dst_f:
        shutil.copyfileobj(src_f, dst_f)
        dst_f.flush()
        os.fsync(dst_f.fileno())
    require(sha256_file(final_dwg) == sha256_file(staged_dwg), f"{discipline} 图最终交付文件复制校验失败")

    return {
        "discipline": discipline,
        "dwg": str(final_dwg),
        "pdf": str(final_pdf),
        "receipt": res,
        "source_handles": captured["source_handles"],
        "source_grids": (captured["before_snap"] or {}).get("grids", []),
        "reopen_snap": captured["reopen_snap"],
        "max_handle_int": captured["max_handle_int"],
        "scope": frozen,
    }


def execute_staged_split_sheets(
    work_root: Path,
    *,
    air_auth: dict[str, Any],
    water_auth: dict[str, Any] | None = None,
    water_auth_factory: Any = None,
    user_authorized_pid: int,
    user_explicit_confirm: bool,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    expected_fcu_count: int = 7,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    allow_cleared_pid: bool = False,
    budget_ms: float = 300_000.0,
    registry_path: Path | None = None,
    air_superseding_authorization: dict[str, Any] | None = None,
    water_superseding_authorization: dict[str, Any] | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Execute staged Air then Water split-sheets with dynamic post-WBLOCK reset_handles & optional per-sheet water_auth_factory."""
    require(
        (water_auth is not None) ^ (water_auth_factory is not None),
        "必须提供 water_auth 或 water_auth_factory 之一（实机推荐 water_auth_factory 在风图完成后现签水图挑战）",
    )
    jdir_air = work_root / "split-air"
    jdir_water = work_root / "split-water"

    # Pre-check both frozen plans agree on protected_handles before executing Air
    air_plan, _, _ = ExecutionGate.load_verified_staged_plan(
        jdir_air, air_auth["review_sha256"], expected_plan_sha256=air_auth["plan_sha256"]
    )
    frozen_air = validate_split_sheet_scope(air_plan["scope"], "air")
    if water_auth is not None:
        water_plan, _, _ = ExecutionGate.load_verified_staged_plan(
            jdir_water, water_auth["review_sha256"], expected_plan_sha256=water_auth["plan_sha256"]
        )
        frozen_water_pre = validate_split_sheet_scope(water_plan["scope"], "water")
        require(frozen_air["protected_handles"] == frozen_water_pre["protected_handles"], "风/水两图冻结的受保护句柄集合不一致")

    air_out = execute_staged_split_sheet(
        jdir_air,
        discipline="air",
        auth=air_auth,
        final_output_dir=work_root,
        user_authorized_pid=user_authorized_pid,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        allow_cleared_pid=allow_cleared_pid,
        budget_ms=budget_ms,
        registry_path=registry_path,
        superseding_authorization=air_superseding_authorization,
        batch_key=batch_key,
    )

    eff_water_auth = water_auth_factory() if water_auth_factory is not None else water_auth
    water_plan2, _, _ = ExecutionGate.load_verified_staged_plan(
        jdir_water, eff_water_auth["review_sha256"], expected_plan_sha256=eff_water_auth["plan_sha256"]
    )
    frozen_water = validate_split_sheet_scope(water_plan2["scope"], "water")
    require(frozen_air["protected_handles"] == frozen_water["protected_handles"], "风/水两图冻结的受保护句柄集合不一致")

    water_out = execute_staged_split_sheet(
        jdir_water,
        discipline="water",
        auth=eff_water_auth,
        final_output_dir=work_root,
        user_authorized_pid=user_authorized_pid,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        min_water_handle_int=air_out["max_handle_int"] + 0x200,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        allow_cleared_pid=allow_cleared_pid,
        budget_ms=budget_ms,
        registry_path=registry_path,
        superseding_authorization=water_superseding_authorization,
        batch_key=batch_key,
    )

    cross_audit = _verify_live_cross_sheet_consistency(
        air_out["source_handles"] | water_out["source_handles"],
        air_out["reopen_snap"],
        water_out["reopen_snap"],
        expected_fcu_count=expected_fcu_count,
        expected_water_total_objects=frozen_water.get("expected_water_total_objects"),
        air_scope=frozen_air,
        water_scope=frozen_water,
        source_grids=air_out.get("source_grids") or water_out.get("source_grids") or None,
    )

    res_air = air_out["receipt"]
    res_water = water_out["receipt"]
    is_mock = live_app is not None
    return {
        "execution_mode": "mock_com_test" if is_mock else "real_live_t30_com",
        "deliverable_eligible": res_air["deliverable_eligible"] and res_water["deliverable_eligible"],
        "air_dwg": air_out["dwg"],
        "water_dwg": water_out["dwg"],
        "air_pdf": air_out["pdf"],
        "water_pdf": water_out["pdf"],
        "cross_sheet_audit": cross_audit,
        "sheets": {"air": res_air, "water": res_water},
    }


def execute_live_split_sheets(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Retired single-call wrapper: fails closed to enforce strict 2-phase separation & full handle-list scope freeze."""
    raise PermissionError(
        "禁止单次调用串联准备、授权与执行；请分阶段调用 "
        "stage_live_split_sheets -> authorize_zero_doc_session -> execute_staged_split_sheets"
    )
