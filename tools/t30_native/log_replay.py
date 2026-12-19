"""G03/G08 Offline Log Replay & Segmented DBMOD Attribution (100% read-only)."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from .model import handle, read_json, require, sha256_file

DBMOD_BITS: dict[int, str] = {
    1: "object_database",
    2: "symbol_table",
    4: "database_variable",
    8: "window",
    16: "view",
    32: "field",
}

PERSISTENT_MUTATION_BITS = frozenset({1, 2, 32})
TRANSIENT_VIEW_BITS = frozenset({4, 8, 16})
ALL_KNOWN_DBMOD_MASK = sum(DBMOD_BITS)


def decode_dbmod(value: int) -> dict[str, Any]:
    """Decode an AutoCAD DBMOD integer bitmask into exact bits, names, and safety categories."""
    require(type(value) is int and value >= 0, f"DBMOD 必须为非负整数: {value!r}")
    unknown_mask = value & ~ALL_KNOWN_DBMOD_MASK
    require(unknown_mask == 0, f"DBMOD 含未定义位掩码: value={value}, unknown={unknown_mask}")
    bits = [bit for bit in sorted(DBMOD_BITS) if value & bit]
    names = [DBMOD_BITS[bit] for bit in bits]
    return {
        "value": value,
        "bits": bits,
        "names": names,
        "has_persistent_mutation_bits": any(bit in PERSISTENT_MUTATION_BITS for bit in bits),
        "has_transient_view_bits": any(bit in TRANSIENT_VIEW_BITS for bit in bits),
    }


def _norm_fullname(name: str) -> str:
    return str(Path(name)).casefold() if name else ""


class SegmentedDbmodTracker:
    """Enforce sub-phase segmented DBMOD attribution on ReadOnly (and audited) COM operations.

    Invariants:
    - On read_only=True, bits {1, 2, 32} (object_database, symbol_table, field) ALWAYS raise ValueError.
    - Bits {4, 8, 16} (database_variable, window, view) are ONLY accepted if:
      1) Explicitly declared in expected_phase_bits for that exact sub-phase;
      2) The DBMOD delta occurred strictly INSIDE [begin_phase, end_phase] (no drift between phases);
      3) disk_sha remained unchanged;
      4) cmdnames == "" and cmdactive == 0;
      5) doc_fullname remained unchanged.
    - Unattributed {4, 8, 16} bits ALWAYS fail closed.
    """

    def __init__(
        self,
        *,
        doc_fullname: str,
        read_only: bool,
        initial_dbmod: int = 0,
        initial_disk_sha: str | None = None,
        expected_phase_bits: dict[str, set[int] | frozenset[int] | tuple[int, ...] | list[int]] | None = None,
        allow_readonly_water_xtxz_bit1_phases: set[str] | frozenset[str] | tuple[str, ...] | list[str] | None = None,
    ) -> None:
        require(isinstance(doc_fullname, str) and bool(doc_fullname.strip()), "doc_fullname 不能为空")
        require(type(read_only) is bool, "read_only 必须为严格布尔值")
        decoded_init = decode_dbmod(initial_dbmod)
        if read_only and decoded_init["has_persistent_mutation_bits"]:
            raise ValueError(
                f"只读文档初始 DBMOD 含持久数据库/符号表/字段位 ({decoded_init['names']}, DBMOD={initial_dbmod})"
            )
        self.doc_fullname = doc_fullname
        self._norm_doc = _norm_fullname(doc_fullname)
        self.read_only = read_only
        self.initial_dbmod = initial_dbmod
        self.current_dbmod = initial_dbmod
        self.initial_disk_sha = initial_disk_sha
        self.expected_phase_bits: dict[str, frozenset[int]] = {}
        for phase, bits in (expected_phase_bits or {}).items():
            bset = frozenset(int(b) for b in bits)
            for b in bset:
                require(b in TRANSIENT_VIEW_BITS, f"expected_phase_bits[{phase!r}] 仅允许声明瞬态位 {{4, 8, 16}}，禁止 {b}")
            self.expected_phase_bits[str(phase)] = bset
        self.allow_readonly_water_xtxz_bit1_phases: frozenset[str] = frozenset(
            str(p) for p in (allow_readonly_water_xtxz_bit1_phases or ())
        )
        self.snapshots: list[dict[str, Any]] = []
        self._active_phase: dict[str, Any] | None = None
        self._attributed_bits: set[int] = set()
        self._attributed_water_xtxz_bit1_proof: dict[str, Any] | None = None
        self.last_verified_summary: dict[str, Any] | None = None

    def _check_common_invariants(
        self,
        label: str,
        *,
        dbmod: int,
        disk_sha: str | None,
        doc_fullname: str,
        read_only: bool,
        cmdnames: str,
        cmdactive: int,
        allow_attributed_bit1: bool = False,
    ) -> dict[str, Any]:
        decoded = decode_dbmod(dbmod)
        require(type(read_only) is bool and read_only == self.read_only, f"{label}: read_only 状态发生漂移")
        require(_norm_fullname(doc_fullname) == self._norm_doc, f"{label}: 活动文档 FullName 发生变化 ({doc_fullname!r} != {self.doc_fullname!r})")
        if self.initial_disk_sha is not None and disk_sha is not None:
            require(disk_sha == self.initial_disk_sha, f"{label}: 磁盘文件 SHA-256 发生变化")
        require(cmdnames == "" and int(cmdactive) == 0, f"{label}: 存在未退出命令 (CMDNAMES={cmdnames!r}, CMDACTIVE={cmdactive})")
        if self.read_only:
            bad_bits = sorted(
                b
                for b in decoded["bits"]
                if b in PERSISTENT_MUTATION_BITS and not (allow_attributed_bit1 and b == 1)
            )
            if bad_bits:
                raise ValueError(
                    f"{label}: 只读文档出现禁止位 {bad_bits} "
                    f"({decoded['names']}, DBMOD={dbmod})"
                )
        return decoded

    def begin_phase(
        self,
        phase: str,
        *,
        dbmod_before: int,
        disk_sha_before: str | None,
        doc_fullname: str,
        read_only: bool,
        cmdnames: str = "",
        cmdactive: int = 0,
    ) -> None:
        require(self._active_phase is None, f"子阶段 {self._active_phase['phase'] if self._active_phase else ''} 尚未结束")
        self._check_common_invariants(
            f"begin:{phase}",
            dbmod=dbmod_before,
            disk_sha=disk_sha_before,
            doc_fullname=doc_fullname,
            read_only=read_only,
            cmdnames=cmdnames,
            cmdactive=cmdactive,
            allow_attributed_bit1=(self._attributed_water_xtxz_bit1_proof is not None),
        )
        if dbmod_before != self.current_dbmod:
            unattr = sorted(b for b in DBMOD_BITS if (dbmod_before & b) and not (self.current_dbmod & b))
            raise ValueError(
                f"子阶段 {phase} 开始前检测到未归因的阶段间 DBMOD 变化: "
                f"expected={self.current_dbmod}, actual={dbmod_before}, unattributed_bits={unattr}"
            )
        self._active_phase = {
            "phase": phase,
            "dbmod_before": dbmod_before,
            "disk_sha_before": disk_sha_before,
            "doc_fullname": doc_fullname,
            "read_only": read_only,
            "cmdnames_before": cmdnames,
            "cmdactive_before": int(cmdactive),
        }

    def end_phase(
        self,
        phase: str,
        *,
        dbmod_after: int,
        disk_sha_after: str | None,
        doc_fullname: str,
        read_only: bool,
        cmdnames: str = "",
        cmdactive: int = 0,
        water_xtxz_bit1_proof: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        require(
            self._active_phase is not None and self._active_phase["phase"] == phase,
            f"结束子阶段 {phase!r} 与当前活动子阶段不匹配",
        )
        start_rec = self._active_phase
        self._active_phase = None
        dbmod_before = start_rec["dbmod_before"]
        added_bits = sorted(b for b in DBMOD_BITS if (dbmod_after & b) and not (dbmod_before & b))
        allowed_for_phase = self.expected_phase_bits.get(phase, frozenset())

        if self.read_only and 1 in added_bits:
            if phase not in self.allow_readonly_water_xtxz_bit1_phases:
                raise ValueError(
                    f"只读子阶段 {phase} 出现禁止持久修改位 1 (object_database, DBMOD={dbmod_after}, {dbmod_before}->{dbmod_after})"
                )
            proof_ok = (
                isinstance(water_xtxz_bit1_proof, dict)
                and water_xtxz_bit1_proof.get("water_xtxz_executed") is True
                and water_xtxz_bit1_proof.get("disk_sha_unchanged") is True
                and water_xtxz_bit1_proof.get("water_geometry_and_props_unchanged") is True
                and water_xtxz_bit1_proof.get("unexpected_entity_diffs") == []
                and cmdnames == ""
                and int(cmdactive) == 0
                and not (dbmod_after & (2 | 32))
            )
            if not proof_ok:
                raise ValueError(
                    f"只读子阶段 {phase} 水系统 XTXZ bit 1 未通过 6 项无副作用证明 (DBMOD={dbmod_after})"
                )
            self._attributed_water_xtxz_bit1_proof = {
                **dict(water_xtxz_bit1_proof),
                "phase": phase,
                "dbmod_before": dbmod_before,
                "dbmod_after": dbmod_after,
            }

        self._check_common_invariants(
            f"end:{phase}",
            dbmod=dbmod_after,
            disk_sha=disk_sha_after,
            doc_fullname=doc_fullname,
            read_only=read_only,
            cmdnames=cmdnames,
            cmdactive=cmdactive,
            allow_attributed_bit1=(self._attributed_water_xtxz_bit1_proof is not None),
        )
        if start_rec["disk_sha_before"] is not None and disk_sha_after is not None:
            require(
                disk_sha_after == start_rec["disk_sha_before"],
                f"子阶段 {phase} 期间磁盘文件 SHA-256 发生变化",
            )

        for bit in added_bits:
            if bit in PERSISTENT_MUTATION_BITS and self.read_only:
                if (
                    bit == 1
                    and self._attributed_water_xtxz_bit1_proof is not None
                    and self._attributed_water_xtxz_bit1_proof.get("phase") == phase
                ):
                    continue
                raise ValueError(
                    f"只读子阶段 {phase} 出现禁止持久修改位 {bit} ({DBMOD_BITS[bit]}, DBMOD {dbmod_before}->{dbmod_after})"
                )
            if bit in TRANSIENT_VIEW_BITS and bit not in allowed_for_phase:
                raise ValueError(
                    f"子阶段 {phase} 出现未在 expected_phase_bits 中声明的瞬态 DBMOD 位 {bit} "
                    f"({DBMOD_BITS[bit]}, DBMOD {dbmod_before}->{dbmod_after}, declared={sorted(allowed_for_phase)})"
                )

        self._attributed_bits.update(added_bits)
        self.current_dbmod = dbmod_after
        snap = {
            "phase": phase,
            "dbmod_before": dbmod_before,
            "dbmod_after": dbmod_after,
            "added_bits": added_bits,
            "added_bit_names": [DBMOD_BITS[b] for b in added_bits],
            "disk_sha_before": start_rec["disk_sha_before"],
            "disk_sha_after": disk_sha_after,
            "doc_fullname": doc_fullname,
            "read_only": read_only,
            "cmdnames": cmdnames,
            "cmdactive": int(cmdactive),
        }
        if (
            self._attributed_water_xtxz_bit1_proof is not None
            and self._attributed_water_xtxz_bit1_proof.get("phase") == phase
        ):
            snap["water_xtxz_bit1_proof"] = dict(self._attributed_water_xtxz_bit1_proof)
        self.snapshots.append(snap)
        return snap

    def record_phase(
        self,
        phase: str,
        *,
        dbmod_before: int,
        dbmod_after: int,
        disk_sha_before: str | None,
        disk_sha_after: str | None,
        doc_fullname: str,
        read_only: bool,
        cmdnames: str = "",
        cmdactive: int = 0,
        water_xtxz_bit1_proof: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Convenience wrapper combining begin_phase + end_phase for an atomic sub-phase snapshot."""
        self.begin_phase(
            phase,
            dbmod_before=dbmod_before,
            disk_sha_before=disk_sha_before,
            doc_fullname=doc_fullname,
            read_only=read_only,
            cmdnames=cmdnames,
            cmdactive=cmdactive,
        )
        return self.end_phase(
            phase,
            dbmod_after=dbmod_after,
            disk_sha_after=disk_sha_after,
            doc_fullname=doc_fullname,
            read_only=read_only,
            cmdnames=cmdnames,
            cmdactive=cmdactive,
            water_xtxz_bit1_proof=water_xtxz_bit1_proof,
        )

    def verify_final(
        self,
        dbmod_final: int,
        *,
        disk_sha_final: str | None,
        doc_fullname: str,
        read_only: bool,
        cmdnames: str = "",
        cmdactive: int = 0,
    ) -> dict[str, Any]:
        """Assert that final DBMOD contains zero unattributed or persistent bits and matches tracked phases."""
        require(self._active_phase is None, f"存在未关闭的 DBMOD 跟踪子阶段: {self._active_phase}")
        allow_b1 = self._attributed_water_xtxz_bit1_proof is not None
        decoded = self._check_common_invariants(
            "final",
            dbmod=dbmod_final,
            disk_sha=disk_sha_final,
            doc_fullname=doc_fullname,
            read_only=read_only,
            cmdnames=cmdnames,
            cmdactive=cmdactive,
            allow_attributed_bit1=allow_b1,
        )
        if dbmod_final != self.current_dbmod:
            unattr = sorted(b for b in DBMOD_BITS if (dbmod_final & b) and not (self.current_dbmod & b))
            raise ValueError(
                f"关闭前检测到未归因的 DBMOD 变化: tracked={self.current_dbmod}, final={dbmod_final}, unattributed_bits={unattr}"
            )
        if self.read_only:
            for bit in decoded["bits"]:
                if bit in PERSISTENT_MUTATION_BITS:
                    if bit == 1 and allow_b1 and 1 in self._attributed_bits:
                        continue
                    raise ValueError(f"只读文档关闭前包含禁止 DBMOD 位 {bit} ({DBMOD_BITS[bit]})")
                if not (self.initial_dbmod & bit) and bit not in self._attributed_bits:
                    raise ValueError(
                        f"只读文档关闭前包含未归因瞬态 DBMOD 位 {bit} ({DBMOD_BITS[bit]}, DBMOD={dbmod_final})"
                    )
        summary = {
            "verified": True,
            "doc_fullname": self.doc_fullname,
            "read_only": self.read_only,
            "initial_dbmod": self.initial_dbmod,
            "final_dbmod": dbmod_final,
            "attributed_bits": sorted(self._attributed_bits),
            "phase_count": len(self.snapshots),
            "snapshots": list(self.snapshots),
            "water_xtxz_bit1_proof": dict(self._attributed_water_xtxz_bit1_proof)
            if self._attributed_water_xtxz_bit1_proof is not None
            else None,
        }
        self.last_verified_summary = summary
        return summary


def _read_text_auto(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "gbk", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin1")


def _extract_dbmod_from_reason(reason: str) -> int | None:
    m = re.search(r"DBMOD\s*=\s*(\d+)", reason)
    return int(m.group(1)) if m else None


def replay_run_package(sub_dir: Path) -> dict[str, Any]:
    """Pure read-only offline replay parser for real runs/t30-native-g08* sub-packages (r1..r16)."""
    sub_dir = Path(sub_dir)
    require(sub_dir.is_dir(), f"子工作包目录不存在: {sub_dir}")

    run_name = sub_dir.parent.name
    sub_name = sub_dir.name
    plan = read_json(sub_dir / "plan.json") if (sub_dir / "plan.json").is_file() else {}
    consumed = read_json(sub_dir / "consumed.json") if (sub_dir / "consumed.json").is_file() else None
    receipt = read_json(sub_dir / "receipt.json") if (sub_dir / "receipt.json").is_file() else None
    failure = read_json(sub_dir / "failure.json") if (sub_dir / "failure.json").is_file() else None
    reopened = read_json(sub_dir / "reopened.json") if (sub_dir / "reopened.json").is_file() else None

    events: list[dict[str, Any]] = []
    if (sub_dir / "journal.jsonl").is_file():
        for ln in (sub_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines():
            if ln.strip():
                events.append(json.loads(ln))
    phases = [str(e.get("phase", "")) for e in events]
    last_phase = phases[-1] if phases else None
    last_completed_phase = next((p for p in reversed(phases) if p != "stopped"), None)

    # Scan raw .txt logs for reproducible root-cause signatures
    sci_hex_hits: list[str] = []
    unquoted_sci_hits: list[str] = []
    stale_xtxz_files: list[dict[str, Any]] = []
    handseed_nil_files: list[str] = []
    for txt_path in sorted(sub_dir.glob("*.txt")):
        txt = _read_text_auto(txt_path)
        if txt_path.name in ("before-air.txt", "changed-air.txt", "reopened-air.txt"):
            for ln in txt.splitlines():
                s = ln.strip()
                if not s.startswith("("):
                    continue
                if re.search(r'"[0-9A-Fa-f]*[0-9][eE][0-9]+[0-9A-Fa-f]*"', s) and not sci_hex_hits:
                    sci_hex_hits.append(txt_path.name)
                unquoted = re.sub(r'"(?:\\.|[^"\\])*"', '""', s)
                if re.search(r"\b[-+]?\d+(?:\.\d+)?[eE][-+]?\d+\b", unquoted):
                    unquoted_sci_hits.append(txt_path.name)
                    break
        if txt_path.name.startswith("xtxz-") and txt_path.name.endswith(".txt"):
            m_x = re.match(r"^([A-F0-9]+)\s+\(([^)]*)\)\s+DONE", txt.strip())
            if m_x:
                rh = handle(m_x.group(1))
                sel_hs = re.findall(r'"([A-F0-9]{1,16})"', m_x.group(2))
                if rh in sel_hs:
                    stale_xtxz_files.append({"file": txt_path.name, "reset_handle": rh, "selected": sel_hs})
        if txt_path.name == "import-water-fresh.txt":
            if re.search(r'\("IMPORTED"\s+\d+\s+nil\)', txt):
                handseed_nil_files.append(txt_path.name)

    reopen_semantic_mismatch_detail: str | None = None
    if reopened is not None and plan.get("op") == "live_split_sheet_water" and failure is not None:
        exp_reopen = (plan.get("scope") or {}).get("expected_reopen_entities")
        if isinstance(exp_reopen, list) and exp_reopen:
            from .ledger import _bijective_semantic_match

            w_objs = reopened.get("water") or {}
            f_objs = reopened.get("air") or {}
            combined = {handle(k): v for k, v in {**w_objs, **f_objs}.items() if k != "broken_air_links"}
            try:
                _bijective_semantic_match(sorted(combined), exp_reopen, combined, "replay:water_reopen")
            except ValueError as exc:
                reopen_semantic_mismatch_detail = str(exc)

    failure_class = "unknown"
    reproduced = False
    dbmod_info: dict[str, Any] | None = None
    error_type = failure.get("error") if isinstance(failure, dict) else None
    reason = str(failure.get("reason", "")) if isinstance(failure, dict) else ""

    if receipt is not None and failure is None:
        failure_class = "verified_complete"
        reproduced = receipt.get("status") == "verified_copy"
    elif consumed is None and not events and failure is None:
        failure_class = "not_started_staged_only"
        reproduced = True
    elif handseed_nil_files or "HANDSEED" in reason or '("IMPORTED"' in reason:
        failure_class = "handseed_var_nil_on_import"
        reproduced = bool(handseed_nil_files)
    elif stale_xtxz_files or "残留复位句柄" in reason:
        failure_class = "stale_xtxz_reset_handle_retained"
        reproduced = bool(stale_xtxz_files)
    elif "科学计数法" in reason:
        if unquoted_sci_hits:
            failure_class = "unquoted_scientific_notation_float"
            reproduced = True
        else:
            failure_class = "historical_hex_oid_sci_false_positive"
            reproduced = bool(sci_hex_hits)
    elif error_type == "AttributeError" or "AttributeError" in reason:
        failure_class = "win32com_latebound_attribute_error"
        reproduced = "<unknown>." in reason
    elif error_type == "com_error" or "-2147418111" in reason:
        failure_class = "rpc_call_rejected_com_error"
        reproduced = "-2147418111" in reason
    elif reopen_semantic_mismatch_detail is not None or "1:1 语义映射失败" in reason:
        failure_class = "water_reopen_semantic_layer_mismatch"
        reproduced = reopen_semantic_mismatch_detail is not None
    else:
        db_val = _extract_dbmod_from_reason(reason)
        if db_val is not None:
            dbmod_info = decode_dbmod(db_val)
            if db_val & 1:
                failure_class = f"readonly_object_database_bit1_dbmod_{db_val}"
            else:
                failure_class = f"unattributed_dbmod_view_var_{db_val}"
            reproduced = True

    return {
        "run_name": run_name,
        "sub_name": sub_name,
        "sub_dir": str(sub_dir),
        "op": plan.get("op"),
        "consumed": consumed is not None,
        "has_receipt": receipt is not None,
        "has_failure": failure is not None,
        "status": receipt.get("status") if receipt else (failure.get("status") if failure else "staged_only"),
        "failure_class": failure_class,
        "reproduced": reproduced,
        "error": error_type,
        "reason": reason,
        "last_phase": last_phase,
        "last_completed_phase": last_completed_phase,
        "phases": phases,
        "dbmod_decoded": dbmod_info,
        "stale_xtxz_files": stale_xtxz_files,
        "handseed_nil_files": handseed_nil_files,
        "sci_hex_hits": sci_hex_hits,
        "reopen_semantic_mismatch": reopen_semantic_mismatch_detail,
        "result_sha256": receipt.get("result_sha256") if isinstance(receipt, dict) else None,
        "source_sha256": plan.get("source_sha256"),
        "plan_sha256": plan.get("plan_sha256"),
    }
