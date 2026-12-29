"""Strictly read-only live AutoCAD 2024 + Tangent T30 (THvac30V1) COM inspection bridge.

HARD INVARIANTS:
- NEVER sets any COM property, NEVER calls Save/SaveAs/Close/Open/Switch/Kill/SendCommand/PostCommand.
- Captures pre-read and post-read document stamps (FullName, ReadOnly, Saved, DBMOD, CMDNAMES, Documents.Count)
  and asserts zero mutation (pre == post) on every inspection call.
- ModelSpace iteration strictly uses O(N) _NewEnum (`for obj in ms:`), NEVER O(N^2) `ms.Item(i)`.
- Active PID -1 is permitted strictly in read-only inspection mode only; write gates remain fail-closed.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import math
from pathlib import Path
from typing import Any

from .live_bridge import (
    T30_USER_INI,
    THVAC_PROFILE,
    acquire_live_com_mutex,
    assess_runtime_dimensions,
    connect_live_t30,
    probe_local_licensing_metadata,
)
from .model import handle, require, sha256_file

MAX_READ_HANDLES = 64
MAX_MODELSPACE_SCAN = 100_000

_AIR_CLASSES = frozenset({"TDbHvacDuct", "TDbHvacFitting", "TDbHvacEquipment"})
_WATER_CLASSES = frozenset({"TDbPipe", "TDbPipeFitting"})
_TEXT_CLASSES = frozenset({"AcDbText", "AcDbMText"})


def _com_pt(val: Any) -> list[float] | None:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        return [round(float(x), 4) for x in val]
    return None


def _safe_prop(obj: Any, name: str, unavailable: list[str] | None = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception as exc:
        if unavailable is not None:
            unavailable.append(f"{name}:{type(exc).__name__}")
        return None


def _capture_doc_stamp(app: Any, doc: Any) -> dict[str, Any]:
    return {
        "documents_count": int(app.Documents.Count),
        "doc_name": str(doc.Name),
        "doc_full_name": str(doc.FullName),
        "read_only": bool(doc.ReadOnly),
        "saved": bool(doc.Saved),
        "dbmod": int(doc.GetVariable("DBMOD")),
        "cmdnames": str(doc.GetVariable("CMDNAMES")),
        "cmdactive": int(doc.GetVariable("CMDACTIVE")),
    }


def _assert_zero_mutation(pre: dict[str, Any], post: dict[str, Any]) -> None:
    require(
        pre == post,
        f"只读核查期间检测到活动文档状态发生意外变化: pre={pre!r} post={post!r}",
    )


def _disk_sha_if_regular(full_name: str) -> str | None:
    if not full_name:
        return None
    try:
        p = Path(full_name)
        if p.is_file():
            return sha256_file(p)
    except OSError:
        return None
    return None


def _point_to_seg_xy(p: list[float], a: list[float], b: list[float]) -> tuple[float, float]:
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    if l2 <= 0.0:
        return math.hypot(p[0] - a[0], p[1] - a[1]), 0.0
    t = max(0.0, min(1.0, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / l2))
    return math.hypot(p[0] - (a[0] + t * vx), p[1] - (a[1] + t * vy)), t


def _extract_com_entity_record(obj: Any) -> dict[str, Any]:
    cls = str(_safe_prop(obj, "ObjectName") or "")
    h = str(_safe_prop(obj, "Handle") or "").upper()
    layer = str(_safe_prop(obj, "Layer") or "")
    oid = _safe_prop(obj, "ObjectID")
    unavail: list[str] = []
    rec: dict[str, Any] = {
        "handle": h,
        "object_name": cls,
        "layer": layer,
        "object_id_low32": (int(oid) & 0xFFFFFFFF) if oid is not None else None,
        "fields": {},
        "geometry": {},
        "ports_raw_id": {},
        "unavailable_props": unavail,
        "read_source": "live_com_readonly",
    }

    if cls in _AIR_CLASSES:
        rt = _safe_prop(obj, "Hvac_Runtime", unavail)
        if rt is not None:
            rec["fields"]["RUNTIME"] = int(rt)
        for fk, prop in (
            ("R2", "Hvac_R2"),
            ("R3", "Hvac_R3"),
            ("R5", "Hvac_R5"),
            ("R6", "Hvac_R6"),
            ("R7", "Hvac_R7"),
            ("R8", "Hvac_R8"),
            ("R9", "Hvac_R9"),
            ("R10", "Hvac_R10"),
            ("R27", "Hvac_R27"),
            ("R28", "Hvac_R28"),
        ):
            val = _safe_prop(obj, prop, unavail)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                rec["fields"][fk] = round(float(val), 6)
        for fk, prop in (("S3", "Hvac_S3"), ("S4", "Hvac_S4"), ("S5", "Hvac_S5")):
            val = _safe_prop(obj, prop, unavail)
            if isinstance(val, str) and val != "":
                rec["fields"][fk] = val
        for gk, prop in (
            ("START", "Hvac_Start"),
            ("END", "Hvac_End"),
            ("PT0", "Hvac_Pt0"),
            ("PT1", "Hvac_Pt1"),
            ("PT2", "Hvac_Pt2"),
            ("PT3", "Hvac_Pt3"),
        ):
            pt = _com_pt(_safe_prop(obj, prop, unavail))
            if pt is not None:
                rec["geometry"][gk] = pt
        for slot in ("1", "2", "3", "4"):
            pval = _safe_prop(obj, f"Hvac_IdCNT{slot}", unavail)
            if isinstance(pval, int) and pval != 0:
                rec["ports_raw_id"][slot] = int(pval) & 0xFFFFFFFF

    elif cls in _WATER_CLASSES:
        for fk, prop in (
            ("SYSTYPE", "SysType"),
            ("FLOWDIR", "FlowDir"),
            ("MODELTYPE", "ModelType"),
            ("FITTINGTYPE", "FittingType"),
        ):
            val = _safe_prop(obj, prop, unavail)
            if isinstance(val, str) and val != "":
                rec["fields"][fk] = val
        for fk, prop in (
            ("DNDIAMETER", "DNDiameter"),
            ("LENGTH", "Length"),
            ("SELEVATION", "SElevation"),
            ("EELEVATION", "EElevation"),
            ("GRADIENT", "Gradient"),
            ("INUMBER", "INumber"),
        ):
            val = _safe_prop(obj, prop, unavail)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
                rec["fields"][fk] = round(float(val), 6)
        try:
            lo, hi = obj.GetBoundingBox()
            pt_lo, pt_hi = _com_pt(lo), _com_pt(hi)
            if pt_lo is not None:
                rec["geometry"]["lo"] = pt_lo
            if pt_hi is not None:
                rec["geometry"]["hi"] = pt_hi
        except Exception as exc:
            unavail.append(f"GetBoundingBox:{type(exc).__name__}")

    elif cls in _TEXT_CLASSES:
        txt = _safe_prop(obj, "TextString", unavail)
        if txt is not None:
            rec["fields"]["text"] = str(txt)
        pt = _com_pt(_safe_prop(obj, "InsertionPoint", unavail))
        if pt is not None:
            rec["geometry"]["PT0"] = pt

    return rec


def inspect_active_document_state(
    app_override: Any = None,
    *,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    authorization_scope: str = "read_only",
    provider: Any = None,
    ini_path: Path | None = T30_USER_INI,
) -> dict[str, Any]:
    """Strictly read-only inspection of running AutoCAD + THvac30V1 + active document + 5 orthogonal dimensions."""
    with acquire_live_com_mutex(app_override=app_override):
        app, info = connect_live_t30(
            app_override=app_override,
            verify_arx=True,
            require_licensed=False,
            user_license_confirmed=user_license_confirmed,
            license_basis=license_basis,
            license_declaration=license_declaration,
            provider=provider,
            ini_path=ini_path,
        )
        local_meta = probe_local_licensing_metadata() if app_override is None else {}
        if info["documents"] == 0:
            dims = assess_runtime_dimensions(
                caption=info["caption"],
                documents_count=0,
                active_doc_read_only=None,
                active_doc_name=None,
                profile=info["profile"], selected_profile=(info.get("runtime") or {}).get("profile", THVAC_PROFILE),
                arx_count=info["arx_count"],
                essentials_loaded=info["essentials_loaded"],
                license_gate=info,
                authorization_scope=authorization_scope,
                local_licensing_meta=local_meta,
            )
            return {
                **info,
                "active_document": None,
                "stamp_identical_zero_mutation": True,
                "runtime_dimensions": dims,
                "can_write": False,
            }

        doc = app.ActiveDocument
        pre = _capture_doc_stamp(app, doc)

        def _sysvar(name: str) -> Any:
            try:
                v = doc.GetVariable(name)
                return list(v) if isinstance(v, tuple) else v
            except Exception:
                return None

        layouts = []
        try:
            for i in range(int(doc.Layouts.Count)):
                layouts.append(str(doc.Layouts.Item(i).Name))
        except Exception:
            pass

        layers_total = 0
        layers_on = 0
        layers_frozen = 0
        layers_locked = 0
        try:
            layers_total = int(doc.Layers.Count)
            for i in range(layers_total):
                lyr = doc.Layers.Item(i)
                if bool(lyr.LayerOn):
                    layers_on += 1
                if bool(lyr.Freeze):
                    layers_frozen += 1
                if bool(lyr.Lock):
                    layers_locked += 1
        except Exception:
            pass

        post = _capture_doc_stamp(app, doc)
        _assert_zero_mutation(pre, post)

    dims = assess_runtime_dimensions(
        caption=info["caption"],
        documents_count=info["documents"],
        active_doc_read_only=pre["read_only"],
        active_doc_name=pre["doc_name"],
        profile=info["profile"], selected_profile=(info.get("runtime") or {}).get("profile", THVAC_PROFILE),
        arx_count=info["arx_count"],
        essentials_loaded=info["essentials_loaded"],
        license_gate=info,
        authorization_scope=authorization_scope,
        local_licensing_meta=local_meta,
    )
    active_doc = {
        **pre,
        "insunits": _sysvar("INSUNITS"),
        "measurement": _sysvar("MEASUREMENT"),
        "tilemode": _sysvar("TILEMODE"),
        "worlducs": _sysvar("WORLDUCS"),
        "ucsorg": _sysvar("UCSORG"),
        "layouts": layouts,
        "layers_summary": {
            "total": layers_total,
            "on": layers_on,
            "off": max(0, layers_total - layers_on),
            "frozen": layers_frozen,
            "locked": layers_locked,
        },
        "disk_sha256": _disk_sha_if_regular(pre["doc_full_name"]),
    }
    return {
        **info,
        "active_document": active_doc,
        "stamp_identical_zero_mutation": True,
        "runtime_dimensions": dims,
        "can_write": False,
    }


def read_active_handles(
    handles: list[str],
    app_override: Any = None,
    *,
    max_handles: int = MAX_READ_HANDLES,
    provider: Any = None,
    ini_path: Path | None = T30_USER_INI,
) -> dict[str, Any]:
    """Read a bounded batch of active-document handles via COM HandleToObject (strictly read-only)."""
    require(isinstance(handles, list) and len(handles) > 0, "handles 必须为非空句柄列表")
    require(all(isinstance(h, str) for h in handles), "handles 每项必须为非空字符串")
    require(type(max_handles) is int and 1 <= max_handles <= MAX_READ_HANDLES, f"max_handles 必须在 1..{MAX_READ_HANDLES} 之间的严格整数")
    require(len(handles) <= max_handles, f"单次读取句柄数不能超过 {max_handles} 个（实际 {len(handles)}）")
    norm_handles = [handle(h) for h in handles]

    with acquire_live_com_mutex(app_override=app_override):
        app, info = connect_live_t30(
            app_override=app_override,
            verify_arx=True,
            require_licensed=False,
            provider=provider,
            ini_path=ini_path,
        )
        require(info["documents"] > 0, "当前宿主无打开文档（documents == 0）")
        doc = app.ActiveDocument
        pre = _capture_doc_stamp(app, doc)

        items: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for h in norm_handles:
            try:
                obj = doc.HandleToObject(h)
            except Exception:
                missing.append(h)
                continue
            if obj is None:
                missing.append(h)
                continue
            items[h] = _extract_com_entity_record(obj)

        oid_to_handle = {
            rec["object_id_low32"]: h
            for h, rec in items.items()
            if rec.get("object_id_low32") is not None
        }
        for rec in items.values():
            resolved_ports: dict[str, str] = {}
            for slot, rid in rec.get("ports_raw_id", {}).items():
                if rid in oid_to_handle:
                    resolved_ports[slot] = oid_to_handle[rid]
            rec["ports_resolved_in_batch"] = resolved_ports

        post = _capture_doc_stamp(app, doc)
        _assert_zero_mutation(pre, post)

    return {
        "can_write": False,
        "pid": info["pid"],
        "doc_name": pre["doc_name"],
        "read_only": pre["read_only"],
        "dbmod": pre["dbmod"],
        "stamp_identical_zero_mutation": True,
        "requested_count": len(norm_handles),
        "found_count": len(items),
        "missing_handles": missing,
        "items": items,
    }


def scan_active_hvac_summary(
    app_override: Any = None,
    *,
    max_entities: int = MAX_MODELSPACE_SCAN,
    include_objects: bool = False,
    provider: Any = None,
    ini_path: Path | None = T30_USER_INI,
) -> dict[str, Any]:
    """Read-only O(N) _NewEnum census of active ModelSpace native HVAC/water objects & 0.0mm terminal projections."""
    require(type(max_entities) is int and 1 <= max_entities <= MAX_MODELSPACE_SCAN, f"max_entities 必须为 1..{MAX_MODELSPACE_SCAN} 整数")
    with acquire_live_com_mutex(app_override=app_override):
        app, info = connect_live_t30(
            app_override=app_override,
            verify_arx=True,
            require_licensed=False,
            provider=provider,
            ini_path=ini_path,
        )
        require(info["documents"] > 0, "当前宿主无打开文档（documents == 0）")
        doc = app.ActiveDocument
        pre = _capture_doc_stamp(app, doc)
        ms = doc.ModelSpace
        ms_count = int(ms.Count)
        require(ms_count <= max_entities, f"ModelSpace 实体数 {ms_count} 超过上限 {max_entities}")

        counts_by_cls: Counter[str] = Counter()
        air_objects: dict[str, dict[str, Any]] = {}
        water_objects: dict[str, dict[str, Any]] = {}
        oid_to_handle: dict[int, str] = {}

        # Strict O(N) COM _NewEnum traversal — NEVER ms.Item(i)!
        for obj in ms:
            cls = str(_safe_prop(obj, "ObjectName") or "")
            counts_by_cls[cls] += 1
            if cls in _AIR_CLASSES or cls in _WATER_CLASSES:
                rec = _extract_com_entity_record(obj)
                h = rec["handle"]
                if not h:
                    continue
                if rec.get("object_id_low32") is not None:
                    oid_to_handle[rec["object_id_low32"]] = h
                if cls in _AIR_CLASSES:
                    air_objects[h] = rec
                else:
                    water_objects[h] = rec

        post = _capture_doc_stamp(app, doc)
        _assert_zero_mutation(pre, post)

    unresolved_ports: list[dict[str, Any]] = []
    for h, rec in air_objects.items():
        ports: dict[str, str] = {}
        for slot, rid in rec.get("ports_raw_id", {}).items():
            peer = oid_to_handle.get(rid)
            if peer:
                ports[slot] = peer
            else:
                unresolved_ports.append({"handle": h, "slot": slot, "raw_id": rid})
        rec["ports"] = ports

    # Match Runtime-11 terminals onto Runtime-1 ducts by perpendicular XY distance <= 1.0 mm
    terminal_matches: list[dict[str, Any]] = []
    ducts = [r for r in air_objects.values() if r["fields"].get("RUNTIME") == 1]
    for h, rec in sorted(air_objects.items()):
        if rec["fields"].get("RUNTIME") != 11:
            continue
        pt0 = rec["geometry"].get("PT0")
        if not pt0:
            continue
        best_hit = None
        for drec in ducts:
            a, b = drec["geometry"].get("START"), drec["geometry"].get("END")
            if a and b:
                dxy, seg_t = _point_to_seg_xy(pt0, a, b)
                if dxy <= 1.0 and (best_hit is None or dxy < best_hit["perp_xy_mm"]):
                    best_hit = {
                        "terminal_handle": h,
                        "duct_handle": drec["handle"],
                        "perp_xy_mm": round(dxy, 4),
                        "seg_t": round(seg_t, 4),
                        "dz_mm": round(abs(pt0[2] - a[2]), 4),
                    }
        if best_hit is not None:
            terminal_matches.append(best_hit)

    out: dict[str, Any] = {
        "can_write": False,
        "pid": info["pid"],
        "doc_name": pre["doc_name"],
        "read_only": pre["read_only"],
        "dbmod": pre["dbmod"],
        "stamp_identical_zero_mutation": True,
        "modelspace_total": ms_count,
        "air_native_count": len(air_objects),
        "water_native_count": len(water_objects),
        "ordinary_cad_count": ms_count - len(air_objects) - len(water_objects),
        "unresolved_air_ports": unresolved_ports,
        "terminal_duct_matches_count": len(terminal_matches),
        "terminal_duct_matches": terminal_matches,
        "native_annotation_counts": {
            "TDbHvacDimension": int(counts_by_cls.get("TDbHvacDimension", 0)),
            "TDbSheet": int(counts_by_cls.get("TDbSheet", 0)),
            "TDbWall": int(counts_by_cls.get("TDbWall", 0)),
        },
        "counts_by_object_name": dict(counts_by_cls.most_common()),
        "water_com_port_pointers_available": False,
    }
    if include_objects:
        out["air_objects"] = air_objects
        out["water_objects"] = water_objects
    return out
