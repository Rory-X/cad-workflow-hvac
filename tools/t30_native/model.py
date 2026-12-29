"""Core T30 native object schema, deterministic fingerprinting, and high-fidelity simulated host."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Any

VERSION = "1.0.0"
BASE = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[2]))
PYTHON_EXE = Path(os.environ.get("CAD_WORKFLOW_PYTHON", str(BASE / "venv/Scripts/python.exe")))
# Deterministic simulation defaults only. Real processes use cad_runtime.select(True).
ACAD_IMAGE = Path("simulated/acad.exe")
THVAC_PROFILE = "THvac30V1"

# Safety invariants: never touch live acad.exe PID -1 or retired H14/H15 tickets/jobs.
LOCKED_LIVE_PID = -1
RETIRED_H14_JOB = "retired-job-a"
RETIRED_H15_JOB = "retired-job-b"
RETIRED_TOKENS = frozenset(
    {
        RETIRED_H14_JOB,
        RETIRED_H15_JOB,
        "H15_PREPARE_3PORT_SHIFT_COPY",
        "H15_LICENSED_EXCLUSIVE_3PORT_SHIFT_COPY",
        "H16_PREPARE_TRUSTED_PROJECT_COPY",
        "H16_AUTHORIZED_EMPTY_T30_PROPERTY_COPY",
    }
)

T30_CLASSES = {
    "TCH_DBHVACDUCT": "TDbHvacDuct",
    "TCH_DBHEQUIPMENT": "TDbHvacEquipment",
    "TCH_DBHFITTING": "TDbHvacFitting",
    "TCH_PIPE": "TDbPipe",
    "TCH_PIPEFITTING": "TDbPipeFitting",
    "TCH_PIPEVALVE": "TDbPipeValve",
    "TCH_HVACDIMENSION": "TDbHvacDimension",
    "TCH_PIPEMULTDIM": "TDbPipeMultDim",
    "TCH_SHEET": "TDbSheet",
    "TextEntity": "AcDbText",
}

ALLOWED_READ_ROOTS = (
    (BASE / "runs").resolve(),
    (BASE / "inbox").resolve(),
    (BASE / "deliverables/AG-HVAC-progress").resolve(),
)

RUNTIME_KINDS = {
    1: "duct",
    2: "elbow",
    4: "reducer",
    5: "tee",
    6: "flex",
    8: "fcu",
    9: "flange",
    11: "terminal",
}

KIND_TO_RUNTIME = {v: k for k, v in RUNTIME_KINDS.items()}
AIR_KINDS = frozenset({"fcu", "flex", "duct", "tee", "reducer", "elbow", "flange", "terminal"})
WATER_KINDS = frozenset({"pipe", "pipe_fitting", "pipe_valve"})
ANNOTATION_KINDS = frozenset({"air_dim", "water_dim", "text", "schedule_table"})
TOL = 0.15


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def fingerprint(data: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    ).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def handle(h: Any) -> str:
    require(
        isinstance(h, str) and bool(re.fullmatch(r"[0-9a-fA-F]{1,16}", h)) and int(h, 16) > 0,
        f"句柄必须为非零十六进制字符串: {h!r}",
    )
    return h.upper()


def valid_hash(value: Any) -> str:
    require(
        isinstance(value, str) and bool(re.fullmatch(r"[a-f0-9]{64}", value)),
        f"必须提供 64 位小写 SHA-256 摘要: {value!r}",
    )
    return value


def once_json(path: Path, data: Any) -> None:
    with path.open("x", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2, allow_nan=False)
        fp.flush()
        os.fsync(fp.fileno())


def read_json(path: Path) -> Any:
    def _no_dup(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out = dict(pairs)
        require(len(out) == len(pairs), f"JSON 存在重复键: {path.name}")
        return out

    def _no_const(token: str) -> None:
        raise ValueError(f"JSON 含非法常量 {token}: {path.name}")

    return json.loads(
        path.read_text(encoding="utf-8-sig"),
        object_pairs_hook=_no_dup,
        parse_constant=_no_const,
    )


def point_dist(p: list[float] | tuple[float, ...], start: list[float] | tuple[float, ...], end: list[float] | tuple[float, ...]) -> float:
    delta = [b - a for a, b in zip(start, end)]
    s = sum(x * x for x in delta)
    ratio = max(0.0, min(1.0, sum((x - a) * d for x, a, d in zip(p, start, delta)) / s)) if s else 0.0
    return math.dist(p, [a + t * d for a, t, d in zip(start, [ratio] * len(delta), delta)])


def section_for(obj: dict[str, Any], slot: str) -> tuple[float, float]:
    kind = obj["kind"]
    fields = obj.get("fields", {})
    if kind in ("duct", "flange", "flex"):
        return float(fields["R2"]), float(fields["R3"])
    if kind in ("tee", "reducer", "elbow"):
        if slot == "1":
            return float(fields["R5"]), float(fields["R6" if kind == "reducer" else "R3"])
        if slot == "2":
            return float(fields["R7"]), float(fields["R3" if kind == "tee" else "R8"])
        if kind == "tee" and slot == "3":
            return float(fields["R9"]), float(fields["R10"])
    raise ValueError(f"对象 {obj.get('handle')} 槽位 {slot} 缺少截面数据")


def endpoint_for(obj: dict[str, Any], slot: str) -> list[float] | None:
    kind = obj["kind"]
    geom = obj.get("geometry", {})
    if kind == "duct":
        return geom.get({"1": "START", "2": "END"}.get(slot, ""))
    if kind in ("reducer", "tee", "flange", "elbow"):
        return geom.get({"1": "PT0", "2": "PT2", "3": "PT3"}.get(slot, ""))
    if kind == "flex":
        return geom.get({"1": "PT0", "2": "PT2"}.get(slot, "PT0"))
    if kind in ("fcu", "terminal"):
        return geom.get("PT0")
    if kind == "pipe":
        if "start" in geom and "end" in geom:
            return geom.get({"1": "start", "2": "end"}.get(slot, ""))
        return geom.get({"1": "lo", "2": "hi"}.get(slot, ""))
    if kind == "pipe_fitting":
        return geom.get("lo")
    return None


@dataclass
class SimObject:
    """In-memory representation of a T30 native object or annotation."""

    handle: str
    dxf_class: str
    object_name: str
    layer: str
    kind: str
    fields: dict[str, Any] = field(default_factory=dict)
    geometry: dict[str, Any] = field(default_factory=dict)
    ports: dict[str, str] = field(default_factory=dict)
    text: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    visible: bool = True

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "handle": self.handle,
            "dxf_class": self.dxf_class,
            "object_name": self.object_name,
            "layer": self.layer,
            "kind": self.kind,
            "fields": deepcopy(self.fields),
            "geometry": deepcopy(self.geometry),
            "ports": deepcopy(self.ports),
            "visible": self.visible,
        }
        if self.text is not None:
            out["text"] = self.text
        if self.extra:
            out["extra"] = deepcopy(self.extra)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SimObject":
        return cls(
            handle=handle(data["handle"]),
            dxf_class=data["dxf_class"],
            object_name=data["object_name"],
            layer=data["layer"],
            kind=data["kind"],
            fields=deepcopy(data.get("fields", {})),
            geometry=deepcopy(data.get("geometry", {})),
            ports=deepcopy(data.get("ports", {})),
            text=data.get("text"),
            extra=deepcopy(data.get("extra", {})),
            visible=bool(data.get("visible", True)),
        )


def serialize_sim_dwg(doc_payload: dict[str, Any]) -> bytes:
    return (
        json.dumps(doc_payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")


def save_sim_dwg(path: Path, doc_payload: dict[str, Any]) -> str:
    raw = serialize_sim_dwg(doc_payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fp:
        fp.write(raw)
        fp.flush()
        os.fsync(fp.fileno())
    return sha256_bytes(raw)


def check_safe_path(
    path: Path,
    *,
    is_dir: bool = False,
    limit: int = 100 * 1024**2,
    allowed_roots: tuple[Path, ...] | None = None,
) -> Path:
    """Enforce regular file/directory, zero symlinks/reparse points/hardlinks, and optional workspace root whitelist."""
    require(path.is_absolute() and ".." not in path.parts, f"必须为无相对跳转的绝对路径: {path}")
    for part in (path, *path.parents):
        attrs = getattr(part.lstat(), "st_file_attributes", 0)
        require(not (attrs & 1024), f"拒绝重解析点/符号链接/联接点路径: {part}")
    resolved = path.resolve(strict=True)
    require(resolved == path, f"规范路径不一致: {path}")
    if allowed_roots is not None:
        if not any(resolved.is_relative_to(r.resolve()) for r in allowed_roots):
            raise PermissionError(f"路径超出只读允许白名单目录: {path}")
    if is_dir:
        require(resolved.is_dir(), f"目标目录不存在: {path}")
        return resolved
    st = resolved.stat()
    require(resolved.is_file() and st.st_nlink == 1, f"拒绝非常规文件或硬链接: {path}")
    require(0 <= st.st_size <= limit, f"文件大小超限: {path}")
    return resolved


def is_binary_ac1032_dwg(path: Path) -> bool:
    """Verify file begins with real binary AutoCAD 2018+ (AC1032) header (5 zero bytes at offset 6..10, >=1024B) and is NOT a simulated JSON or ASCII spoof."""
    safe = check_safe_path(path, is_dir=False)
    if safe.stat().st_size < 1024:
        return False
    with safe.open("rb") as fp:
        head = fp.read(128)
    if len(head) < 128 or not head.startswith(b"AC1032"):
        return False
    # Real AutoCAD 2018+/2024 AC1032 binary header ALWAYS has 5 NUL bytes at offsets 6..10 (414331303332 0000000000)
    if head[6:11] != b"\x00\x00\x00\x00\x00":
        return False
    if b"T30_NATIVE_SIM_DWG_V1" in head or head.lstrip().startswith(b"{"):
        return False
    # Reject all-zero dummy buffers and pure printable ASCII payloads after offset 11
    tail = head[11:]
    if not any(b != 0 for b in tail):
        return False
    if all(0x20 <= b <= 0x7E or b in (0x09, 0x0A, 0x0D) for b in tail):
        return False
    return True


def load_sim_dwg(path: Path, *, allowed_roots: tuple[Path, ...] | None = None) -> tuple[dict[str, Any], str]:
    safe_path = check_safe_path(path, is_dir=False, allowed_roots=allowed_roots)
    raw = safe_path.read_bytes()
    digest = sha256_bytes(raw)
    data = json.loads(raw.decode("utf-8"))
    require(isinstance(data, dict) and data.get("format") == "T30_NATIVE_SIM_DWG_V1", "非合法原生模拟 DWG 文件")
    return data, digest


class SimDocument:
    """Simulated T30 Document with native object store, DBMOD, ReadOnly, WCS/INSUNITS, and XTXZ selection."""

    def __init__(self, path: Path, payload: dict[str, Any], read_only: bool = False, initial_dbmod: int | None = None):
        self.path = path
        self.full_name = str(path)
        self.read_only = read_only
        self.saved = True
        self.dbmod = (4 if read_only else 0) if initial_dbmod is None else initial_dbmod
        if self.dbmod & 1:
            self.saved = False
        self.version = payload.get("version", "AC1032")
        self.units = payload.get("units", "Millimeters")
        self.insunits = 4 if self.units == "Millimeters" else 0
        self.tilemode = int(payload.get("tilemode", 1))
        self.ucsorg = tuple(payload.get("ucsorg", (0, 0, 0)))
        self.ucsxdir = tuple(payload.get("ucsxdir", (1, 0, 0)))
        self.ucsydir = tuple(payload.get("ucsydir", (0, 1, 0)))
        self.layers: dict[str, dict[str, Any]] = deepcopy(
            payload.get(
                "layers",
                {
                    "0": {"on": True, "lock": False, "freeze": False},
                    "DUCT-送风管": {"on": True, "lock": False, "freeze": False},
                    "DUCT-送风管件": {"on": True, "lock": False, "freeze": False},
                    "DUCT-送风法兰": {"on": True, "lock": False, "freeze": False},
                    "DUCT-送风设备": {"on": True, "lock": False, "freeze": False},
                    "DUCT-风口": {"on": True, "lock": False, "freeze": False},
                    "PIPE-空冷供水": {"on": True, "lock": False, "freeze": False},
                    "PIPE-空冷回水": {"on": True, "lock": False, "freeze": False},
                    "VPIPE-空冷供水": {"on": True, "lock": False, "freeze": False},
                    "VPIPE-空冷回水": {"on": True, "lock": False, "freeze": False},
                    "HVAC-标注": {"on": True, "lock": False, "freeze": False},
                    "HVAC-设备表": {"on": True, "lock": False, "freeze": False},
                    "ARCH-底图": {"on": True, "lock": False, "freeze": False},
                },
            )
        )
        self.objects: dict[str, SimObject] = {
            handle(h): SimObject.from_dict(row) for h, row in payload.get("objects", {}).items()
        }
        self.metadata: dict[str, Any] = deepcopy(payload.get("metadata", {}))
        self.proxy_count: int = int(payload.get("proxy_count", 0))
        self.closed = False

    def ensure_writable(self, obj: SimObject | None = None) -> None:
        require(not self.closed, "文档已关闭")
        require(not self.read_only, "只读文档禁止写入")
        if obj is not None:
            layer_info = self.layers.get(obj.layer, {"on": True, "lock": False, "freeze": False})
            require(
                layer_info.get("on", True)
                and not layer_info.get("lock", False)
                and not layer_info.get("freeze", False)
                and obj.visible,
                f"对象 {obj.handle} 所在图层锁定/冻结/关闭或对象不可见",
            )

    def mark_dirty(self) -> None:
        self.dbmod |= 1
        self.saved = False

    def get_object(self, h: str) -> SimObject:
        key = handle(h)
        require(key in self.objects, f"未找到句柄 {key}")
        return self.objects[key]

    def set_field(self, h: str, field_path: str, value: Any) -> None:
        obj = self.get_object(h)
        self.ensure_writable(obj)
        if field_path == "text":
            obj.text = str(value)
        elif field_path.startswith("fields."):
            sub = field_path.split(".", 1)[1]
            obj.fields[sub] = value
        elif field_path.startswith("geometry."):
            sub = field_path.split(".", 1)[1]
            obj.geometry[sub] = list(value)
        elif field_path.startswith("ports."):
            sub = field_path.split(".", 1)[1]
            if value is None:
                obj.ports.pop(sub, None)
            else:
                obj.ports[sub] = handle(value)
        elif field_path.startswith("extra."):
            sub = field_path.split(".", 1)[1]
            obj.extra[sub] = deepcopy(value)
        else:
            raise ValueError(f"不支持写入字段 {field_path}")
        self.mark_dirty()

    def add_object(self, obj: SimObject) -> None:
        self.ensure_writable()
        require(obj.handle not in self.objects, f"句柄已存在 {obj.handle}")
        if obj.layer not in self.layers:
            self.layers[obj.layer] = {"on": True, "lock": False, "freeze": False}
        self.objects[obj.handle] = obj
        self.mark_dirty()

    def remove_object(self, h: str) -> None:
        key = handle(h)
        obj = self.get_object(key)
        self.ensure_writable(obj)
        del self.objects[key]
        self.mark_dirty()

    def to_payload(self) -> dict[str, Any]:
        return {
            "format": "T30_NATIVE_SIM_DWG_V1",
            "version": self.version,
            "units": self.units,
            "tilemode": self.tilemode,
            "ucsorg": list(self.ucsorg),
            "ucsxdir": list(self.ucsxdir),
            "ucsydir": list(self.ucsydir),
            "proxy_count": self.proxy_count,
            "layers": deepcopy(self.layers),
            "metadata": deepcopy(self.metadata),
            "objects": {h: self.objects[h].to_dict() for h in sorted(self.objects)},
        }

    def save(self) -> str:
        self.ensure_writable()
        digest = save_sim_dwg(self.path, self.to_payload())
        self.dbmod = 0
        self.saved = True
        return digest

    def snapshot(self) -> dict[str, Any]:
        return {h: self.objects[h].to_dict() for h in sorted(self.objects)}

    def xtxz_select(self, discipline: str, seed_handle: str | None = None) -> dict[str, Any]:
        """Simulate T30 native XTXZ system selection strictly from persisted port/topology links."""
        require(discipline in ("air", "water"), f"未知选集专业: {discipline}")
        require(self.proxy_count == 0, "存在 ACAD_PROXY_ENTITY，系统选集拒绝")
        adj: dict[str, set[str]] = {}
        allowed_kinds = (AIR_KINDS - {"terminal"}) if discipline == "air" else WATER_KINDS | {"fcu"}

        for h, obj in self.objects.items():
            if obj.kind not in allowed_kinds:
                continue
            adj.setdefault(h, set())
            if discipline == "air":
                if obj.kind == "fcu":
                    for slot in ("4",):
                        if slot in obj.ports:
                            peer = obj.ports[slot]
                            if peer in self.objects and self.objects[peer].kind in allowed_kinds:
                                adj[h].add(peer)
                                adj.setdefault(peer, set()).add(h)
                else:
                    for slot, peer in obj.ports.items():
                        if peer in self.objects and self.objects[peer].kind in allowed_kinds:
                            # Require reciprocal link for non-FCU air objects
                            if h in self.objects[peer].ports.values():
                                adj[h].add(peer)
                                adj.setdefault(peer, set()).add(h)
            else:
                if obj.kind == "fcu":
                    for slot in ("2", "3"):
                        if slot in obj.ports:
                            peer = obj.ports[slot]
                            if peer in self.objects and self.objects[peer].kind in WATER_KINDS:
                                adj[h].add(peer)
                                adj.setdefault(peer, set()).add(h)
                else:
                    for slot, peer in obj.ports.items():
                        if peer in self.objects and self.objects[peer].kind in WATER_KINDS:
                            if h in self.objects[peer].ports.values():
                                adj[h].add(peer)
                                adj.setdefault(peer, set()).add(h)

        if seed_handle is None:
            # Pick first FCU or root object of that discipline
            seeds = [
                h
                for h in sorted(adj)
                if self.objects[h].kind == "fcu"
                or (discipline == "air" and self.objects[h].kind == "duct")
                or (discipline == "water" and self.objects[h].kind == "pipe")
            ]
            require(bool(seeds), f"未找到 {discipline} 系统选集起点")
            seed_handle = seeds[0]
        else:
            seed_handle = handle(seed_handle)
            require(seed_handle in adj, f"选集起点 {seed_handle} 不属于 {discipline} 原生网络")

        visited: set[str] = set()
        stack = [seed_handle]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            for nxt in sorted(adj.get(cur, ())):
                if nxt not in visited:
                    stack.append(nxt)

        # In T30 air XTXZ, connected terminals mapped to leaf ducts are also included
        if discipline == "air":
            visited_ducts = {h for h in visited if self.objects[h].kind == "duct"}
            for h, obj in self.objects.items():
                if obj.kind == "terminal":
                    duct_ref = obj.extra.get("duct_handle") or obj.ports.get("1")
                    if duct_ref in visited_ducts:
                        visited.add(h)

        return {
            "discipline": discipline,
            "seed": seed_handle,
            "selected": sorted(visited),
            "count": len(visited),
            "prompt": "所选系统无连接错误。",
        }


class SimHost:
    """High-fidelity simulated AutoCAD 2024 + THvac30V1 desktop host for deterministic & fault testing."""

    def __init__(self, pid: int = 99001, host_started: int = 1765700000000, elevated: bool = False):
        require(pid != LOCKED_LIVE_PID, f"禁止在模拟宿主中使用真实锁定 PID {LOCKED_LIVE_PID}")
        self.pid = pid
        self.host_started = host_started
        self.elevated = elevated
        self.profile = THVAC_PROFILE
        self.exe_path = ACAD_IMAGE
        self.is_quiescent = True
        self.cmdnames = ""
        self.cmdactive = 0
        self.documents: list[SimDocument] = []
        self.faults: dict[str, Any] = {}
        self.write_operations_count = 0
        self.save_operations_count = 0

    @property
    def active_document(self) -> SimDocument | None:
        return self.documents[-1] if self.documents else None

    def inject_fault(self, fault_name: str, detail: Any = True) -> None:
        self.faults[fault_name] = detail

    def clear_fault(self, fault_name: str) -> None:
        self.faults.pop(fault_name, None)

    def _trigger_fault(self, phase: str) -> None:
        if self.faults.get("timeout_on") == phase:
            raise TimeoutError(f"模拟宿主在阶段 {phase} 发生超时")
        if self.faults.get("pid_switch_on") == phase:
            self.pid += 1
            self.host_started += 500
        if self.faults.get("doc_switch_on") == phase:
            dummy = SimDocument(
                Path("CAD_WORKFLOW_ROOT/runs/injected_other_doc.dwg"),
                {"format": "T30_NATIVE_SIM_DWG_V1", "objects": {}},
                read_only=False,
            )
            self.documents.append(dummy)

    def open_document(self, path: Path, read_only: bool = False) -> SimDocument:
        require(self.is_quiescent, "CAD 正忙，禁止打开")
        if self.faults.get("unsaved_preexisting_doc"):
            raise RuntimeError("存在未保存的预置文档，拒绝打开")
        require(len(self.documents) == 0, "当前宿主非零文档，拒绝接管")
        payload, _ = load_sim_dwg(path)
        initial_dbmod = 1 if (not read_only and self.faults.get("unsaved_on_open")) else None
        doc = SimDocument(path, payload, read_only=read_only, initial_dbmod=initial_dbmod)
        self.documents.append(doc)
        return doc

    def close_document(self, doc: SimDocument) -> None:
        require(doc in self.documents, "目标文档不在宿主会话中")
        doc.closed = True
        self.documents.remove(doc)

    def snapshot_provider(self):
        """Return a snapshot provider bound to this SimHost for Guard dual-snapshot checks."""
        host = self

        class _Provider:
            def scan(self) -> list[tuple[int, int]]:
                return [(host.pid, 24)]

            def probe(self, pid: int) -> dict[str, Any]:
                require(pid == host.pid, "宿主 PID 不一致")
                return {
                    "pid": host.pid,
                    "start_ms": host.host_started,
                    "exe": str(host.exe_path),
                    "elevated": host.elevated,
                    "running": True,
                }

        return _Provider()
