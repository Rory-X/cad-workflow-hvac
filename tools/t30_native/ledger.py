"""G03 7-stage timing ledger, fsynced journal, 3-mode transaction runners (SimHost / Mock COM / Real Live COM), strict selection contract, deliverable validator, and 6-fault harness."""

from __future__ import annotations

from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, Callable

from .guard import (
    CONFIRM_EXECUTE,
    CONFIRM_PREPARE,
    ExecutionGate,
    ZeroDocLock,
    check_regular_file,
    valid_hash,
    verify_baseline_recovery,
    verify_host_identity,
)
from .intent_registry import (
    BLOCKING_INTENT_STATES,
    IntentRegistry,
    compute_semantic_intent_sha256,
    resolve_registry_path,
)
from .log_replay import SegmentedDbmodTracker
from .model import (
    SimHost,
    check_safe_path,
    fingerprint,
    handle,
    is_binary_ac1032_dwg,
    once_json,
    read_json,
    require,
    save_sim_dwg,
    sha256_file,
)

STAGES = (
    "host_verify",
    "baseline_capture",
    "native_read",
    "write",
    "save",
    "reopen",
    "selection",
)

AIR_FORBIDDEN_CLASSES = frozenset({"TCH_PIPE", "TCH_PIPEFITTING", "TCH_PIPEVALVE", "TCH_PIPEMULTDIM"})
WATER_FORBIDDEN_CLASSES = frozenset({"TCH_DBHVACDUCT", "TCH_DBHFITTING", "TCH_HVACDIMENSION"})


class TimingLedger:
    """Records exact start/end/duration across the 7 mandatory execution stages with budget enforcement."""

    def __init__(self, budget_ms: float = 120_000.0) -> None:
        require(budget_ms > 0, "时间预算必须大于 0")
        self.budget_ms = float(budget_ms)
        self.created_ns = time.monotonic_ns()
        self.records: dict[str, dict[str, Any]] = {
            name: {
                "stage": name,
                "status": "pending",
                "start_ns": None,
                "end_ns": None,
                "duration_ms": None,
                "detail": None,
            }
            for name in STAGES
        }
        self._active: str | None = None

    def elapsed_ms(self) -> float:
        return (time.monotonic_ns() - self.created_ns) / 1e6

    def check_budget(self, stage: str) -> None:
        if self.elapsed_ms() > self.budget_ms:
            raise TimeoutError(f"阶段 {stage} 超过时间预算 {self.budget_ms} ms")

    def begin(self, stage: str) -> None:
        require(stage in self.records, f"未知计时阶段: {stage}")
        require(self._active is None, f"上一阶段 {self._active} 尚未结束")
        self.check_budget(stage)
        self._active = stage
        self.records[stage]["status"] = "started"
        self.records[stage]["start_ns"] = time.monotonic_ns()

    def end(self, stage: str, detail: Any = None) -> dict[str, Any]:
        require(self._active == stage, f"结束阶段 {stage} 与当前阶段 {self._active} 不匹配")
        end_ns = time.monotonic_ns()
        rec = self.records[stage]
        rec["end_ns"] = end_ns
        rec["duration_ms"] = round((end_ns - rec["start_ns"]) / 1e6, 4)
        rec["status"] = "completed"
        rec["detail"] = detail
        self._active = None
        self.check_budget(stage)
        return rec

    def fail(self, stage: str, reason: str) -> None:
        end_ns = time.monotonic_ns()
        rec = self.records[stage]
        if rec["start_ns"] is None:
            rec["start_ns"] = end_ns
        rec["end_ns"] = end_ns
        rec["duration_ms"] = round((end_ns - rec["start_ns"]) / 1e6, 4)
        rec["status"] = "failed"
        rec["detail"] = reason
        self._active = None

    def run_stage(self, stage: str, fn: Callable[[], Any]) -> Any:
        self.begin(stage)
        try:
            out = fn()
        except Exception as exc:
            self.fail(stage, f"{type(exc).__name__}: {exc}")
            raise
        self.end(stage)
        return out

    def summary(self) -> dict[str, Any]:
        ordered = [self.records[s] for s in STAGES]
        stage_sum = round(sum(float(r["duration_ms"] or 0.0) for r in ordered), 4)
        total_ms = round(self.elapsed_ms(), 4)
        data = {
            "stages": ordered,
            "stage_sum_ms": stage_sum,
            "total_duration_ms": total_ms,
            "unassigned_inter_stage_ms": round(total_ms - stage_sum, 4),
            "budget_ms": self.budget_ms,
            "all_completed": all(r["status"] == "completed" for r in ordered),
        }
        data["ledger_sha256"] = fingerprint(data)
        return data


class Journal:
    """Append-only fsynced JSONL execution log."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fp = path.open("x", encoding="utf-8")

    def log(self, phase: str, **fields: Any) -> None:
        row = {"time_ns": time.time_ns(), "phase": phase, **fields}
        self._fp.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
        self._fp.flush()
        os.fsync(self._fp.fileno())

    def close(self) -> None:
        self._fp.close()


def diagnose_job(job_dir: Path, registry_path: Path | None = None) -> dict[str, Any]:
    """Read-only post-interrupt diagnosis including IntentRegistry state. Never permits blind retry once consumed or blocked."""
    consumed = (job_dir / "consumed.json").exists()
    receipt = (job_dir / "receipt.json").exists()
    failure = (job_dir / "failure.json").exists()
    events = []
    if (job_dir / "journal.jsonl").exists():
        for line in (job_dir / "journal.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    baseline = verify_baseline_recovery(job_dir) if (job_dir / "baseline.json").exists() else {"baseline_intact": False}

    intent_sha = None
    intent_state = None
    batch_status = None
    if (job_dir / "plan.json").is_file() and (job_dir / "baseline.json").is_file():
        try:
            plan_d = read_json(job_dir / "plan.json")
            base_d = read_json(job_dir / "baseline.json")
            src_sha = base_d.get("source_sha256")
            if isinstance(plan_d, dict) and isinstance(src_sha, str):
                intent_sha = compute_semantic_intent_sha256(plan_d, src_sha)
        except Exception:
            intent_sha = None

    reg_path = resolve_registry_path(job_dir, registry_path=registry_path)
    if reg_path.is_file():
        try:
            reg = IntentRegistry(reg_path)
            snap = reg.read_snapshot()
            if intent_sha and intent_sha in snap.get("intents", {}):
                intent_state = snap["intents"][intent_sha].get("state")
                bkey = snap["intents"][intent_sha].get("batch_key")
                if bkey and isinstance(snap.get("batches"), dict) and bkey in snap["batches"]:
                    batch_status = snap["batches"][bkey]
            elif (job_dir / "consumed.json").is_file():
                cons_d = read_json(job_dir / "consumed.json")
                rid = cons_d.get("request_id")
                if rid and rid in snap.get("requests", {}):
                    intent_state = snap["requests"][rid].get("state")
                    intent_sha = snap["requests"][rid].get("semantic_intent_sha256") or intent_sha
        except Exception:
            pass

    may_retry = False if (consumed or intent_state in BLOCKING_INTENT_STATES) else True
    return {
        "job_id": job_dir.name,
        "consumed": consumed,
        "has_receipt": receipt,
        "has_failure": failure,
        "may_retry": may_retry,
        "last_phase": events[-1]["phase"] if events else None,
        "phases": [e["phase"] for e in events],
        "baseline_intact": baseline["baseline_intact"],
        "semantic_intent_sha256": intent_sha,
        "intent_state": intent_state,
        "batch_status": batch_status,
    }


def _extract_selected_list(obj: Any, label: str) -> list[str]:
    require(isinstance(obj, dict), f"{label} 选集结果必须为字典")
    require(obj.get("skipped") is not True, f"{label} 选集不得返回 skipped=True")
    if isinstance(obj.get("selected"), list):
        raw = obj["selected"]
    elif isinstance(obj.get("selection"), dict) and isinstance(obj["selection"].get("selected"), list):
        raw = obj["selection"]["selected"]
    else:
        raise ValueError(f"{label} 选集缺少 selected 句柄列表")
    norm = [handle(h) for h in raw]
    require(bool(norm), f"{label} 选集为空，拒绝通过验收")
    require(len(norm) == len(set(norm)), f"{label} 选集包含重复句柄")
    return sorted(norm)


def _check_cross_discipline_handles(handles_list: list[str], discipline: str, reopened: dict[str, Any]) -> None:
    """Reject any cross-discipline entity present in selected handles using reopened snapshot."""
    air_map = {handle(k): v for k, v in (reopened.get("air") or {}).items() if k != "broken_air_links"}
    water_map = {handle(k): v for k, v in (reopened.get("water") or {}).items()}
    if discipline == "air":
        for h in handles_list:
            if h in water_map:
                raise ValueError(f"风系统选集混入水系统对象句柄: {h}")
            rec = air_map.get(h)
            if isinstance(rec, dict) and rec.get("dxf_class") in AIR_FORBIDDEN_CLASSES:
                raise ValueError(f"风系统选集混入跨专业类型 {rec.get('dxf_class')}: {h}")
    elif discipline == "water":
        for h in handles_list:
            rec = air_map.get(h)
            if isinstance(rec, dict):
                cls = rec.get("dxf_class")
                rt = rec.get("RUNTIME")
                if cls in WATER_FORBIDDEN_CLASSES or (rt is not None and int(round(float(rt))) != 8):
                    raise ValueError(f"水系统选集混入非盘管风系统对象 {h} (class={cls}, RUNTIME={rt})")
    else:
        raise ValueError(f"未知专业类型: {discipline}")


def _num_close(actual: Any, expected: Any, tol: float = 0.5) -> bool:
    if actual is None or expected is None:
        return False
    try:
        return abs(float(actual) - float(expected)) <= tol
    except (TypeError, ValueError):
        return False


def _pt_close(got_pt: Any, want_pt: Any, tol_mm: float = 0.5) -> bool:
    if not isinstance(got_pt, (list, tuple)) or not isinstance(want_pt, (list, tuple)):
        return False
    if len(got_pt) != len(want_pt):
        return False
    return math.dist([float(x) for x in got_pt], [float(x) for x in want_pt]) <= tol_mm


def _semantic_entity_matches(rec: dict[str, Any], exp: dict[str, Any], tol_mm: float = 0.5) -> bool:
    """Check whether a reopened object record strictly matches an expected semantic identity descriptor (no permissive missing-field bypasses)."""
    if "dxf_class" in exp and exp["dxf_class"] is not None:
        got_cls = rec.get("dxf_class") or rec.get("kind")
        if got_cls != exp["dxf_class"]:
            return False
    if "allowed_layers" in exp and exp["allowed_layers"] is not None:
        allowed = {str(x) for x in exp["allowed_layers"] if x is not None}
        got_layer = rec.get("layer")
        if got_layer is None or str(got_layer) not in allowed:
            return False
    elif "layer" in exp and exp["layer"] is not None:
        got_layer = rec.get("layer")
        if got_layer is None or str(got_layer) != str(exp["layer"]):
            return False
    if "runtime" in exp and exp["runtime"] is not None:
        rt = rec.get("RUNTIME")
        if rt is None or int(round(float(rt))) != int(exp["runtime"]):
            return False
    if "systype" in exp and exp["systype"] is not None:
        if rec.get("SYSTYPE") != exp["systype"]:
            return False
    if "fitting_type" in exp and exp["fitting_type"] is not None:
        got_ft = rec.get("FITTINGTYPE") if rec.get("FITTINGTYPE") is not None else rec.get("FittingType")
        if got_ft is None or str(got_ft) != str(exp["fitting_type"]):
            return False
    if "fcu_tag" in exp and exp["fcu_tag"] is not None:
        got_s5 = str(rec.get("S5", "")).strip()
        want_tag = str(exp["fcu_tag"]).strip()
        raw_tag = str(exp.get("raw_fcu_tag", "")).strip()
        got_norm = got_s5[:-3] if got_s5.endswith("-待选") else got_s5
        valid_tags = {want_tag} | ({raw_tag} if raw_tag else set())
        if not got_s5 or (got_s5 not in valid_tags and got_norm != want_tag):
            return False
    if "dn" in exp and exp["dn"] is not None:
        got_dn = rec.get("DNDIAMETER") if rec.get("DNDIAMETER") is not None else rec.get("DNDiameter")
        if got_dn is None or not _num_close(got_dn, exp["dn"], tol=0.5):
            return False
    if "width_mm" in exp and exp["width_mm"] is not None:
        got_w = rec.get("R2")
        if got_w is None or not _num_close(got_w, exp["width_mm"], tol=0.5):
            return False
    if "height_mm" in exp and exp["height_mm"] is not None:
        got_h = rec.get("R3")
        if got_h is None or not _num_close(got_h, exp["height_mm"], tol=0.5):
            return False
    if "length_mm" in exp and exp["length_mm"] is not None:
        got_len = rec.get("LENGTH") if rec.get("LENGTH") is not None else rec.get("Length")
        if got_len is None or not _num_close(got_len, exp["length_mm"], tol=1.0):
            return False
    if "geom_sig" in exp and exp["geom_sig"] is not None:
        got_pt = rec.get("PT0") or rec.get("START") or rec.get("lo")
        if not _pt_close(got_pt, exp["geom_sig"], tol_mm=tol_mm):
            return False
    if "end_sig" in exp and exp["end_sig"] is not None:
        got_end = rec.get("END") or rec.get("PT2") or rec.get("hi")
        if got_end is None or not _pt_close(got_end, exp["end_sig"], tol_mm=tol_mm):
            return False
    return True


def _semantic_entity_sig_key(exp: dict[str, Any]) -> tuple[Any, ...]:
    def _qpt(pt: Any) -> tuple[float, ...] | None:
        if isinstance(pt, (list, tuple)):
            return tuple(round(float(x), 1) for x in pt)
        return None

    return (
        exp.get("zone"),
        exp.get("dxf_class"),
        exp.get("runtime"),
        exp.get("systype"),
        exp.get("fitting_type"),
        exp.get("fcu_tag"),
        exp.get("dn"),
        exp.get("width_mm"),
        exp.get("height_mm"),
        round(float(exp["length_mm"]), 1) if exp.get("length_mm") is not None else None,
        _qpt(exp.get("geom_sig")),
        _qpt(exp.get("end_sig")),
    )


def _bijective_semantic_match(
    handles_list: list[str],
    expected_entities: list[dict[str, Any]],
    reopened_lookup: dict[str, dict[str, Any]],
    scope_label: str,
) -> dict[str, str]:
    """Enforce exact 1:1 bijective mapping between selected reopened handles and expected semantic identities.
    NOTE: This verifies object IDENTITY ('找对对象' via class/layer/section/endpoints/endpoints-within-0.5mm),
    NOT numerical airflow (R27), zone totals, ordinary texts, or schedule consistency — pair with
    verify_split_sheet_values_and_consistency() for full value verification."""
    if len(handles_list) != len(expected_entities):
        raise ValueError(
            f"{scope_label} 选集数量与语义预期不符: 实测 {len(handles_list)} != 预期 {len(expected_entities)}"
        )
    # Verify every selected handle exists in reopened snapshot
    missing_in_reopen = [h for h in handles_list if h not in reopened_lookup]
    require(not missing_in_reopen, f"{scope_label} 选集包含重开快照中不存在的句柄: {missing_in_reopen[:10]}")

    # Build adjacency for exact maximum bipartite matching (Kuhn's algorithm)
    adj: list[list[int]] = []
    for h in handles_list:
        rec = reopened_lookup[h]
        cands = [j for j, exp in enumerate(expected_entities) if _semantic_entity_matches(rec, exp)]
        adj.append(cands)

    match_exp: list[int] = [-1] * len(expected_entities)

    def _dfs(u: int, seen: list[bool]) -> bool:
        for v in adj[u]:
            if seen[v]:
                continue
            seen[v] = True
            if match_exp[v] == -1 or _dfs(match_exp[v], seen):
                match_exp[v] = u
                return True
        return False

    matched = 0
    for u in range(len(handles_list)):
        if _dfs(u, [False] * len(expected_entities)):
            matched += 1

    if matched != len(expected_entities):
        unmatched_exp = [expected_entities[j].get("semantic_id", j) for j, u in enumerate(match_exp) if u == -1]
        matched_u = {u for u in match_exp if u != -1}
        unmatched_act = [handles_list[u] for u in range(len(handles_list)) if u not in matched_u]
        raise ValueError(
            f"{scope_label} 1:1 语义映射失败（存在遗漏或错配成员）: unmatched_expected={unmatched_exp[:8]}, unmatched_actual={unmatched_act[:8]}"
        )
    return {handles_list[u]: str(expected_entities[j].get("semantic_id", f"entity-{j}")) for j, u in enumerate(match_exp)}


def verify_selection_contract(
    sel: Any,
    expected_selection: dict[str, Any] | None,
    reopened: dict[str, Any],
) -> dict[str, Any]:
    """Strictly verify selection membership: rejects undefined/empty expectation, missing, extra, wrong-same-count, and cross-discipline leakage."""
    require(
        isinstance(expected_selection, dict) and bool(expected_selection),
        "缺少明确的预期选集契约 expected_selection，禁止放行未定义选集",
    )
    require(isinstance(sel, dict) and sel.get("skipped") is not True, "选集结果无效或返回 skipped=True")
    mode = expected_selection.get("mode")
    require(mode in ("exact_handles", "dual_system", "semantic_mapping", "dual_semantic"), f"不支持的选集契约模式: {mode!r}")

    reopened_air = {handle(k): v for k, v in (reopened.get("air") or {}).items() if k != "broken_air_links"}
    reopened_water = {handle(k): v for k, v in (reopened.get("water") or {}).items()}
    reopened_objs = {handle(k): v for k, v in (reopened.get("objects") or {}).items()}
    reopened_lookup = {**reopened_objs, **reopened_water, **reopened_air}
    require(bool(reopened_lookup), "重开快照为空，无法核验选集句柄真实存在于图纸中")

    if mode == "exact_handles":
        disc = expected_selection.get("discipline")
        require(disc in ("air", "water"), f"exact_handles 缺少有效专业 discipline: {disc!r}")
        raw_want = expected_selection.get("handles")
        require(isinstance(raw_want, (list, tuple, set)) and len(raw_want) > 0, "exact_handles 预期句柄集合不得为空")
        want_set = {handle(h) for h in raw_want}
        actual_list = _extract_selected_list(sel, disc)
        actual_set = set(actual_list)

        missing_in_reopen = sorted(actual_set - set(reopened_lookup))
        require(not missing_in_reopen, f"{disc} 选集包含重开快照中不存在的幽灵句柄: {missing_in_reopen[:10]}")
        _check_cross_discipline_handles(actual_list, disc, reopened)

        forbidden = {handle(h) for h in (expected_selection.get("forbidden_handles") or ())}
        leaked_forbidden = sorted(forbidden & actual_set)
        require(not leaked_forbidden, f"{disc} 选集包含禁止/已删句柄: {leaked_forbidden}")

        missing = sorted(want_set - actual_set)
        extra = sorted(actual_set - want_set)
        require(
            not missing and not extra,
            f"{disc} 选集成员与预期集合不严格相等: missing={missing[:10]}, extra={extra[:10]}",
        )
        return {
            "verified": True,
            "mode": mode,
            "discipline": disc,
            "expected_count": len(want_set),
            "actual_count": len(actual_set),
            "missing": [],
            "extra": [],
            "cross_discipline_leaks": 0,
        }

    if mode == "dual_system":
        raw_air = expected_selection.get("air_handles")
        raw_water = expected_selection.get("water_handles")
        raw_overlap = expected_selection.get("expected_overlap")
        require(
            isinstance(raw_air, (list, tuple, set)) and len(raw_air) > 0
            and isinstance(raw_water, (list, tuple, set)) and len(raw_water) > 0
            and isinstance(raw_overlap, (list, tuple, set)) and len(raw_overlap) > 0,
            "dual_system 必须明确非空的 air_handles、water_handles 与 expected_overlap",
        )
        require("air" in sel and "water" in sel, "dual_system 选集结果必须同时包含 air 与 water")
        actual_air = _extract_selected_list(sel["air"], "air")
        actual_water = _extract_selected_list(sel["water"], "water")
        missing_in_reopen = sorted((set(actual_air) | set(actual_water)) - set(reopened_lookup))
        require(not missing_in_reopen, f"双系统选集包含重开快照中不存在的幽灵句柄: {missing_in_reopen[:10]}")
        _check_cross_discipline_handles(actual_air, "air", reopened)
        _check_cross_discipline_handles(actual_water, "water", reopened)

        want_air = {handle(h) for h in raw_air}
        want_water = {handle(h) for h in raw_water}
        want_overlap = sorted({handle(h) for h in raw_overlap})

        miss_a, extra_a = sorted(want_air - set(actual_air)), sorted(set(actual_air) - want_air)
        miss_w, extra_w = sorted(want_water - set(actual_water)), sorted(set(actual_water) - want_water)
        require(not miss_a and not extra_a, f"双系统风选集成员不符: missing={miss_a[:8]}, extra={extra_a[:8]}")
        require(not miss_w and not extra_w, f"双系统水选集成员不符: missing={miss_w[:8]}, extra={extra_w[:8]}")

        forbidden = {handle(h) for h in (expected_selection.get("forbidden_handles") or ())}
        require(forbidden.isdisjoint(set(actual_air) | set(actual_water)), "双系统选集混入已删/禁止句柄")

        actual_overlap = sorted(set(actual_air) & set(actual_water))
        require(actual_overlap == want_overlap, f"双系统风水设备交集不符: 实测={actual_overlap} != 预期={want_overlap}")
        return {
            "verified": True,
            "mode": mode,
            "air_count": len(actual_air),
            "water_count": len(actual_water),
            "overlap": actual_overlap,
            "cross_discipline_leaks": 0,
        }

    if mode == "dual_semantic":
        def _verify_one_dual_sem(z_sel: Any, z_exp: dict[str, Any], z_lbl: str) -> tuple[list[str], list[str], list[str]]:
            require(isinstance(z_sel, dict) and "air" in z_sel and "water" in z_sel, f"{z_lbl} dual_semantic 选集必须同时包含 air 与 water")
            act_air = _extract_selected_list(z_sel["air"], f"{z_lbl}:air")
            act_water = _extract_selected_list(z_sel["water"], f"{z_lbl}:water")
            missing_reop = sorted((set(act_air) | set(act_water)) - set(reopened_lookup))
            require(not missing_reop, f"{z_lbl} dual_semantic 选集包含重开快照中不存在的幽灵句柄: {missing_reop[:10]}")
            _check_cross_discipline_handles(act_air, "air", reopened)
            _check_cross_discipline_handles(act_water, "water", reopened)

            forb = {handle(h) for h in (z_exp.get("forbidden_handles") or ())}
            require(forb.isdisjoint(set(act_air) | set(act_water)), f"{z_lbl} dual_semantic 选集混入已删/禁止句柄")

            req_air = {handle(h) for h in (z_exp.get("required_air_handles") or ())}
            miss_req_a = sorted(req_air - set(act_air))
            require(not miss_req_a, f"{z_lbl} dual_semantic 风选集缺少必选句柄: {miss_req_a[:8]}")

            req_water = {handle(h) for h in (z_exp.get("required_water_handles") or ())}
            miss_req_w = sorted(req_water - set(act_water))
            require(not miss_req_w, f"{z_lbl} dual_semantic 水选集缺少必选句柄: {miss_req_w[:8]}")

            if z_exp.get("expected_air_count") is not None:
                require(len(act_air) == int(z_exp["expected_air_count"]), f"{z_lbl} 风选集数量 {len(act_air)} != {z_exp['expected_air_count']}")
            if z_exp.get("min_air_count") is not None:
                require(len(act_air) >= int(z_exp["min_air_count"]), f"{z_lbl} 风选集数量 {len(act_air)} < {z_exp['min_air_count']}")
            if z_exp.get("expected_water_count") is not None:
                require(len(act_water) == int(z_exp["expected_water_count"]), f"{z_lbl} 水选集数量 {len(act_water)} != {z_exp['expected_water_count']}")
            if z_exp.get("min_water_count") is not None:
                require(len(act_water) >= int(z_exp["min_water_count"]), f"{z_lbl} 水选集数量 {len(act_water)} < {z_exp['min_water_count']}")

            n_terms = sum(1 for h in act_air if int(round(float(reopened_lookup[h].get("RUNTIME", -1)))) == 11)
            n_ducts = sum(
                1
                for h in act_air
                if reopened_lookup[h].get("dxf_class") == "TCH_DBHVACDUCT" or int(round(float(reopened_lookup[h].get("RUNTIME", -1)))) == 1
            )
            n_fcus = sum(1 for h in act_air if int(round(float(reopened_lookup[h].get("RUNTIME", -1)))) == 8)
            pipes = [reopened_lookup[h] for h in act_water if reopened_lookup[h].get("dxf_class") == "TCH_PIPE"]
            n_pipes = len(pipes)
            pipe_sys = {rec.get("SYSTYPE") for rec in pipes}

            if z_exp.get("expected_terminal_count") is not None:
                require(n_terms == int(z_exp["expected_terminal_count"]), f"{z_lbl} 风口数 {n_terms} != {z_exp['expected_terminal_count']}")
            if z_exp.get("expected_duct_count") is not None:
                require(n_ducts == int(z_exp["expected_duct_count"]), f"{z_lbl} 直风管数 {n_ducts} != {z_exp['expected_duct_count']}")
            if z_exp.get("min_duct_count") is not None:
                require(n_ducts >= int(z_exp["min_duct_count"]), f"{z_lbl} 直风管数 {n_ducts} < {z_exp['min_duct_count']}")
            if z_exp.get("expected_fcu_count") is not None:
                require(n_fcus == int(z_exp["expected_fcu_count"]), f"{z_lbl} 盘管数 {n_fcus} != {z_exp['expected_fcu_count']}")
            if z_exp.get("expected_water_pipe_count") is not None:
                require(n_pipes == int(z_exp["expected_water_pipe_count"]), f"{z_lbl} 水管段数 {n_pipes} != {z_exp['expected_water_pipe_count']}")
            if z_exp.get("min_water_pipe_count") is not None:
                require(n_pipes >= int(z_exp["min_water_pipe_count"]), f"{z_lbl} 水管段数 {n_pipes} < {z_exp['min_water_pipe_count']}")
            if z_exp.get("required_water_systypes") is not None:
                want_sys = {str(x) for x in z_exp["required_water_systypes"]}
                require(want_sys <= pipe_sys, f"{z_lbl} 水选集缺少必需水系统类型: {sorted(want_sys - pipe_sys)}")

            act_ov = sorted(set(act_air) & set(act_water))
            require(bool(act_ov), f"{z_lbl} 风水选集无共同盘管交集")
            if z_exp.get("expected_overlap") is not None:
                want_ov = sorted(handle(h) for h in z_exp["expected_overlap"])
                require(act_ov == want_ov, f"{z_lbl} 风水设备交集不符: 实测={act_ov} != 预期={want_ov}")
            if z_exp.get("expected_overlap_fcu_tags") is not None:
                require(
                    all(int(round(float(reopened_lookup[h].get("RUNTIME", -1)))) == 8 for h in act_ov),
                    f"{z_lbl} 风水交集含非盘管对象: {act_ov}",
                )
                got_tags = sorted(str(reopened_lookup[h].get("S5", "")).strip() for h in act_ov)
                want_tags = sorted(str(t).strip() for t in z_exp["expected_overlap_fcu_tags"])
                require(got_tags == want_tags, f"{z_lbl} 交集盘管代号不符: 实测={got_tags} != 预期={want_tags}")
            return act_air, act_water, act_ov

        if isinstance(expected_selection.get("zones"), dict):
            exp_zones = expected_selection["zones"]
            require(bool(exp_zones), "dual_semantic zones 契约不能为空")
            require(isinstance(sel.get("zones"), dict), "多分区 dual_semantic 选集结果必须包含 zones 字典")
            require(set(sel["zones"]) == set(exp_zones), f"dual_semantic 分区集合不符: {sorted(sel['zones'])} != {sorted(exp_zones)}")
            seen_air_z: set[str] = set()
            seen_water_z: set[str] = set()
            all_ov: list[str] = []
            for zk in sorted(exp_zones):
                za, zw, zov = _verify_one_dual_sem(sel["zones"][zk], exp_zones[zk], f"zone:{zk}")
                require(seen_air_z.isdisjoint(za), f"跨分区风选集出现重叠句柄 ({zk}): {sorted(seen_air_z & set(za))[:6]}")
                require(seen_water_z.isdisjoint(zw), f"跨分区水选集出现重叠句柄 ({zk}): {sorted(seen_water_z & set(zw))[:6]}")
                seen_air_z.update(za)
                seen_water_z.update(zw)
                all_ov.extend(zov)
            return {
                "verified": True,
                "mode": mode,
                "air_count": len(seen_air_z),
                "water_count": len(seen_water_z),
                "overlap": sorted(set(all_ov)),
                "zones_verified": sorted(exp_zones),
                "cross_discipline_leaks": 0,
            }

        act_air, act_water, act_ov = _verify_one_dual_sem(sel, expected_selection, "single")
        return {
            "verified": True,
            "mode": mode,
            "air_count": len(act_air),
            "water_count": len(act_water),
            "overlap": act_ov,
            "cross_discipline_leaks": 0,
        }

    # mode == "semantic_mapping" (for handle-changing exports: split_sheets / generator)
    disc = expected_selection.get("discipline")
    require(disc in ("air", "water"), f"semantic_mapping 缺少有效 discipline: {disc!r}")
    exp_entities = expected_selection.get("expected_entities")
    require(isinstance(exp_entities, list) and len(exp_entities) > 0, "semantic_mapping 必须提供非空 expected_entities")

    seen_sids: set[str] = set()
    seen_geom_sigs: set[tuple[Any, ...]] = set()
    for idx_e, ent in enumerate(exp_entities):
        require(isinstance(ent, dict), f"expected_entities[{idx_e}] 必须为字典")
        sid = ent.get("semantic_id")
        require(isinstance(sid, str) and bool(sid.strip()), f"expected_entities[{idx_e}] 缺少非空 semantic_id")
        require(sid not in seen_sids, f"expected_entities 存在重复 semantic_id: {sid}")
        seen_sids.add(sid)
        if ent.get("geom_sig") is not None:
            sig_key = _semantic_entity_sig_key(ent)
            require(sig_key not in seen_geom_sigs, f"expected_entities 存在不可区分的重复语义几何签名: {sid} ({sig_key})")
            seen_geom_sigs.add(sig_key)

    if "expected_total_count" in expected_selection and expected_selection["expected_total_count"] is not None:
        require(
            int(expected_selection["expected_total_count"]) == len(exp_entities),
            f"expected_total_count ({expected_selection['expected_total_count']}) 与 expected_entities 数量 ({len(exp_entities)}) 不符",
        )

    declared_zones = {ent.get("zone") for ent in exp_entities if isinstance(ent.get("zone"), str) and ent.get("zone")}
    requires_zones = isinstance(expected_selection.get("expected_zone_counts"), dict) or len(declared_zones) > 1
    if requires_zones:
        require(isinstance(sel.get("zones"), dict), "多分区语义选集契约要求返回按分区拆分的 zones 字典")

    if isinstance(sel.get("zones"), dict):
        # Per-zone bijective mapping (e.g., G08 7-zone air XTXZ)
        by_zone_exp: dict[str, list[dict[str, Any]]] = {}
        for ent in exp_entities:
            z = ent.get("zone")
            require(isinstance(z, str) and bool(z), "按分区选集时每个预期实体必须声明 zone")
            by_zone_exp.setdefault(z, []).append(ent)
        exp_zone_counts = expected_selection.get("expected_zone_counts")
        if isinstance(exp_zone_counts, dict):
            actual_exp_counts = {z: len(items) for z, items in by_zone_exp.items()}
            require(actual_exp_counts == exp_zone_counts, f"expected_zone_counts 与实体清单不符: {actual_exp_counts} != {exp_zone_counts}")
        actual_zones = set(sel["zones"])
        require(actual_zones == set(by_zone_exp), f"选集分区集合不符: 实测={sorted(actual_zones)} != 预期={sorted(by_zone_exp)}")
        full_mapping: dict[str, str] = {}
        seen_handles: set[str] = set()
        for z in sorted(by_zone_exp):
            z_handles = _extract_selected_list(sel["zones"][z], f"{disc}:{z}")
            _check_cross_discipline_handles(z_handles, disc, reopened)
            overlap_z = seen_handles & set(z_handles)
            require(not overlap_z, f"跨分区选集出现重叠句柄 ({z}): {sorted(overlap_z)[:6]}")
            seen_handles.update(z_handles)
            z_map = _bijective_semantic_match(z_handles, by_zone_exp[z], reopened_lookup, f"{disc}:{z}")
            full_mapping.update(z_map)
        require(len(full_mapping) == len(set(full_mapping.values())) == len(exp_entities), "语义映射结果存在重复 semantic_id 或数量不符")
        # Enforce top-level selected & union_count consistency with per-zone union
        if "selected" in sel:
            top_selected = _extract_selected_list(sel, f"{disc}:top_selected")
            require(
                set(top_selected) == seen_handles,
                f"顶层 selected 与各分区并集不一致: diff={sorted(set(top_selected) ^ seen_handles)[:8]}",
            )
        if "union_count" in sel:
            uc = sel["union_count"]
            require(
                type(uc) is int and uc >= 0 and uc == len(seen_handles),
                f"顶层 union_count ({uc!r}) 与各分区去重并集数 ({len(seen_handles)}) 不符",
            )
        return {
            "verified": True,
            "mode": mode,
            "discipline": disc,
            "zones_verified": sorted(by_zone_exp),
            "mapped_count": len(full_mapping),
            "cross_discipline_leaks": 0,
            "handle_to_semantic_id": full_mapping,
        }

    actual_list = _extract_selected_list(sel, disc)
    _check_cross_discipline_handles(actual_list, disc, reopened)
    mapping = _bijective_semantic_match(actual_list, exp_entities, reopened_lookup, disc)
    require(len(mapping) == len(set(mapping.values())) == len(exp_entities), "语义映射结果存在重复 semantic_id")
    return {
        "verified": True,
        "mode": mode,
        "discipline": disc,
        "mapped_count": len(mapping),
        "cross_discipline_leaks": 0,
        "handle_to_semantic_id": mapping,
    }


def _collect_reopen_text_strings(snap: dict[str, Any]) -> list[str]:
    texts_map = snap.get("texts")
    if not isinstance(texts_map, dict):
        return []
    out: list[str] = []
    for rec in texts_map.values():
        if isinstance(rec, dict) and isinstance(rec.get("text"), str):
            out.append(rec["text"])
    return out


def _verify_text_assertions_on_snap(
    texts_list: list[str],
    assertions: dict[str, Any],
    discipline_label: str,
) -> dict[str, Any]:
    joined = "\n".join(texts_list)
    forbid = list(assertions.get("must_forbid_substrings") or [])
    leaked = [sub for sub in forbid if sub in joined]
    require(not leaked, f"{discipline_label} 普通文字/表注残留禁止子串（未清理干净或串入对向专业）: {leaked[:8]}")
    exact_req = list(assertions.get("must_contain_exact") or [])
    exact_set = {t.strip() for t in texts_list}
    missing = [txt for txt in exact_req if txt.strip() not in exact_set]
    require(not missing, f"{discipline_label} 缺少必须落地的独立图名/表头/说明文字: {missing[:8]}")
    return {"checked_texts": len(texts_list), "exact_required_verified": len(exact_req), "forbidden_hits": 0}


def verify_split_sheet_values_and_consistency(
    discipline: str,
    reopened_snap: dict[str, Any],
    scope: dict[str, Any],
    *,
    selection_mapping: dict[str, str] | None = None,
    reopen_full_mapping: dict[str, str] | None = None,
    check_texts: bool = True,
) -> dict[str, Any]:
    """Verify numerical engineering VALUES, per-zone/floor totals, ordinary texts, schedule parity, and 117-vs-61 water separation.
    Strictly distinct from _bijective_semantic_match (which only checks object IDENTITY)."""
    require(discipline in ("air", "water"), f"不支持的分图核验专业: {discipline!r}")
    air_map = {handle(k): v for k, v in (reopened_snap.get("air") or {}).items() if k != "broken_air_links"}
    water_map = {handle(k): v for k, v in (reopened_snap.get("water") or {}).items()}
    texts_list = _collect_reopen_text_strings(reopened_snap)

    if discipline == "air":
        require(len(water_map) == 0, f"风图实值核验发现残留水系统对象: {len(water_map)}")
        expected_entities = scope.get("expected_entities") or []
        by_sid = {e["semantic_id"]: e for e in expected_entities if isinstance(e, dict) and "semantic_id" in e}

        r27_checked = 0
        zone_terminal_totals: dict[str, float] = {}
        duct_count = 0
        terminal_count = 0

        if selection_mapping:
            for h_raw, sid in selection_mapping.items():
                h = handle(h_raw)
                rec = air_map.get(h)
                require(isinstance(rec, dict), f"风图选集映射句柄 {h} 不存在于快照中")
                exp = by_sid.get(sid)
                require(exp is not None, f"未知风图语义 ID: {sid}")
                cls = rec.get("dxf_class") or rec.get("kind")
                rt = rec.get("RUNTIME")
                rt_i = int(round(float(rt))) if rt is not None else -1
                if cls == "TCH_DBHVACDUCT" or rt_i == 1:
                    duct_count += 1
                elif rt_i == 11:
                    terminal_count += 1
                    r27_val = rec.get("R27")
                    require(r27_val is not None, f"风口 {h} ({sid}) 缺少实测风量 R27")
                    z = exp.get("zone")
                    if z:
                        zone_terminal_totals[z] = zone_terminal_totals.get(z, 0.0) + float(r27_val)
                if "expected_r27" in exp and exp["expected_r27"] is not None:
                    actual_r27 = rec.get("R27")
                    require(actual_r27 is not None, f"{h} ({sid}) 缺少原生风量 R27（禁止用身份匹配代替实值核对）")
                    require(
                        abs(float(actual_r27) - float(exp["expected_r27"])) <= 0.5,
                        f"{h} ({sid}) 原生风量实值不符: 实测 {actual_r27} != 预期 {exp['expected_r27']}",
                    )
                    r27_checked += 1
        else:
            # Direct native scan verification when selection_mapping not yet computed (e.g., pre-deletion H10 check)
            id_lookup = {str(e.get("source_handle", "")).upper(): e for e in expected_entities if e.get("source_handle")}
            for h, exp in id_lookup.items():
                rec = air_map.get(h)
                require(isinstance(rec, dict), f"写前基线缺少预期风网对象 {h}")
                cls = rec.get("dxf_class") or rec.get("kind")
                rt = rec.get("RUNTIME")
                rt_i = int(round(float(rt))) if rt is not None else -1
                if cls == "TCH_DBHVACDUCT" or rt_i == 1:
                    duct_count += 1
                elif rt_i == 11:
                    terminal_count += 1
                    r27_val = rec.get("R27")
                    require(r27_val is not None, f"写前风口 {h} 缺少实测风量 R27")
                    z = exp.get("zone")
                    if z:
                        zone_terminal_totals[z] = zone_terminal_totals.get(z, 0.0) + float(r27_val)
                if "expected_r27" in exp and exp["expected_r27"] is not None:
                    actual_r27 = rec.get("R27")
                    require(actual_r27 is not None, f"{h} 写前缺少原生风量 R27")
                    require(
                        abs(float(actual_r27) - float(exp["expected_r27"])) <= 0.5,
                        f"{h} 写前风量不符: 实测 {actual_r27} != 预期 {exp['expected_r27']}",
                    )
                    r27_checked += 1

        if scope.get("expected_duct_count") is not None:
            require(duct_count == int(scope["expected_duct_count"]), f"风图风管段数不符: {duct_count} != {scope['expected_duct_count']}")
        if scope.get("expected_terminal_count") is not None:
            require(terminal_count == int(scope["expected_terminal_count"]), f"风图末端风口数不符: {terminal_count} != {scope['expected_terminal_count']}")

        exp_zone_totals = scope.get("expected_zone_totals")
        if isinstance(exp_zone_totals, dict) and exp_zone_totals:
            for z, want_q in sorted(exp_zone_totals.items()):
                got_q = zone_terminal_totals.get(z, 0.0)
                require(
                    abs(got_q - float(want_q)) <= 0.5,
                    f"风图分区 {z} 末端风量合计不符: 实测 {got_q} != 预期 {want_q}",
                )
        exp_floor_total = scope.get("expected_floor_total_m3h")
        if exp_floor_total is not None and zone_terminal_totals:
            got_floor = sum(zone_terminal_totals.values())
            require(
                abs(got_floor - float(exp_floor_total)) <= 1.0,
                f"风图全层总循环送风量不符: 实测 {got_floor} != 预期 {exp_floor_total}",
            )

        text_audit: dict[str, Any] = {"skipped": True}
        if check_texts and isinstance(scope.get("expected_text_assertions"), dict):
            assertions = scope["expected_text_assertions"]
            text_audit = _verify_text_assertions_on_snap(texts_list, assertions, "风图")
            # Schedule-vs-native airflow parity check on callouts (e.g. 'FCU-W2     2950' -> 2950 vs W2 total)
            if isinstance(exp_zone_totals, dict) and exp_zone_totals:
                for t in texts_list:
                    m_fcu = re.match(r"^(FCU-[A-Z]\d)\s+(\d+(?:\.\d+)?)$", t.strip())
                    if m_fcu:
                        z_code = m_fcu.group(1).split("-", 1)[1]
                        txt_q = float(m_fcu.group(2))
                        if z_code in zone_terminal_totals:
                            require(
                                abs(txt_q - zone_terminal_totals[z_code]) <= 0.5,
                                f"风图分风标注 {t!r} 与原生实测风量 {zone_terminal_totals[z_code]} 不一致",
                            )
                if exp_floor_total is not None:
                    for t in texts_list:
                        m_tot = re.search(r"循环送风合计\s*([0-9,]+)\s*m3/h", t)
                        if m_tot:
                            sum_txt = float(m_tot.group(1).replace(",", ""))
                            require(
                                abs(sum_txt - sum(zone_terminal_totals.values())) <= 1.0,
                                f"风图合计说明文字 ({sum_txt}) 与原生总风量 ({sum(zone_terminal_totals.values())}) 不一致",
                            )
            # Check top schedule zone airflow texts if exact zone_flow_callout_handles / pairs declared
            for row_pair in assertions.get("zone_text_flow_checks", []):
                prefix = str(row_pair["prefix"])
                z_code = str(row_pair["zone"])
                want_q = int(round(zone_terminal_totals.get(z_code, float(row_pair["expected_flow"]))))
                matched_lines = [t for t in texts_list if prefix in t]
                require(bool(matched_lines), f"风图缺少预期风量标注前导串: {prefix!r}")
                require(
                    any(str(want_q) in t for t in matched_lines),
                    f"风图文字 {prefix!r} ({matched_lines}) 与原生实测 {z_code}={want_q} m3/h 不一致",
                )

        return {
            "discipline": "air",
            "r27_checked_count": r27_checked,
            "duct_count": duct_count,
            "terminal_count": terminal_count,
            "zone_terminal_totals": zone_terminal_totals,
            "floor_total_m3h": round(sum(zone_terminal_totals.values()), 3),
            "text_audit": text_audit,
        }

    # Water verification: strict non-substitutability between 117 full reopen and 61 XTXZ selection!
    non_fcu_air = [
        h for h, rec in air_map.items() if int(round(float(rec.get("RUNTIME", -1)))) != 8
    ]
    require(not non_fcu_air, f"水图实值核验发现残留非盘管风系统对象: {non_fcu_air[:8]}")

    if reopen_full_mapping is not None and selection_mapping is not None:
        reopen_hs = {handle(h) for h in reopen_full_mapping}
        xtxz_hs = {handle(h) for h in selection_mapping}
        extra_xtxz = sorted(xtxz_hs - reopen_hs)
        require(not extra_xtxz, f"水图 XTXZ 选集出现未纳入 117 全量核验的对象: {extra_xtxz[:8]}")
        only_reopen_fittings = reopen_hs - xtxz_hs
        expected_117_total = scope.get("expected_water_total_objects")
        expected_61_total = len(scope.get("expected_entities") or [])
        if expected_117_total is not None:
            require(len(reopen_hs) == int(expected_117_total), f"水图全量核验数 {len(reopen_hs)} != {expected_117_total}")
        if expected_61_total:
            require(len(xtxz_hs) == int(expected_61_total), f"水图 XTXZ 选集数 {len(xtxz_hs)} != {expected_61_total}")
        # Ensure fitting remainder count is genuinely pipe fittings, NEVER omitted pipes/FCUs
        for fh in only_reopen_fittings:
            rec = water_map.get(fh)
            require(
                isinstance(rec, dict) and (rec.get("dxf_class") == "TCH_PIPEFITTING" or rec.get("kind") == "TCH_PIPEFITTING"),
                f"水图 117 与 61 差集必须全部为 TCH_PIPEFITTING（不可用 117 掩盖遗漏管段/盘管）: {fh}",
            )

    pipes_dn_checked = 0
    for h, rec in water_map.items():
        cls = rec.get("dxf_class") or rec.get("kind")
        if cls == "TCH_PIPE":
            require(rec.get("SYSTYPE") in ("空冷供水", "空冷回水"), f"水管 {h} 系统类型异常: {rec.get('SYSTYPE')!r}")
            dn = rec.get("DNDIAMETER") if rec.get("DNDIAMETER") is not None else rec.get("DNDiameter")
            require(dn is not None and float(dn) >= 20.0, f"水管 {h} 缺少有效公称直径 DN: {dn!r}")
            pipes_dn_checked += 1

    text_audit = {"skipped": True}
    if check_texts and isinstance(scope.get("expected_text_assertions"), dict):
        assertions = scope["expected_text_assertions"]
        text_audit = _verify_text_assertions_on_snap(texts_list, assertions, "水图")

    return {
        "discipline": "water",
        "pipes_dn_checked": pipes_dn_checked,
        "fcu_count": len(air_map),
        "reopen_117_and_xtxz_61_distinct_verified": bool(reopen_full_mapping is not None and selection_mapping is not None),
        "text_audit": text_audit,
    }


def validate_formal_deliverable(
    receipt: dict[str, Any],
    dwg_path: Path,
    *,
    job_dir: Path | None = None,
) -> dict[str, Any]:
    """Replay the historical work-copy chain. The separate native trial gates delivery."""
    from . import live_bridge, modifier

    require(isinstance(receipt, dict), "回执必须为字典对象")
    require(job_dir is not None, "正式交付核验必须提供完整工作包目录 job_dir，拒绝无证据链孤立回执")
    safe_dwg = check_safe_path(dwg_path, is_dir=False)
    if not is_binary_ac1032_dwg(safe_dwg):
        raise ValueError(f"拒绝非真实二进制 AC1032 原生 DWG（模拟 JSON 或 ASCII 伪造文件不得作为正式交付物）: {safe_dwg.name}")

    mode = receipt.get("execution_mode")
    if mode != "real_live_t30_com":
        raise ValueError(f"非真实 CAD 宿主执行模式 ({mode!r}) 只能计入测试，不得进入正式交付包")
    if receipt.get("mock_com_harness") is not False:
        raise ValueError("Mock COM 测试夹具不得冒充真实 CAD 交付物")
    if receipt.get("live_cad_verified") is not True:
        raise ValueError("回执缺少 live_cad_verified=True 实机证明")
    if receipt.get("work_copy_eligible") is not True or receipt.get("deliverable_eligible") is not False:
        raise ValueError("回执未限定为工作副本")
    if receipt.get("verified_output") is not True or receipt.get("status") != "verified_copy":
        raise ValueError("回执未达到真实 verified_copy 验收状态")
    if receipt.get("binary_ac1032_verified") is not True:
        raise ValueError("回执缺少 binary_ac1032_verified=True 证明")
    if (
        receipt.get("license_status") not in live_bridge.VALID_VERIFIED_LICENSE_STATUSES
        or receipt.get("license_verified") is not True
        or receipt.get("negative_signal_detected") is not False
        or not isinstance(receipt.get("license_basis"), str)
        or len(receipt["license_basis"].strip()) < 8
    ):
        raise ValueError(f"回执许可状态或外部依据未独立核实 ({receipt.get('license_status')!r})，拒绝正式交付")
    if receipt.get("license_status") == "valid_official_trial":
        decl_sum = receipt.get("license_declaration_summary")
        rem = decl_sum.get("remaining_days") if isinstance(decl_sum, dict) else None
        lbl = decl_sum.get("license_manager_label") if isinstance(decl_sum, dict) else None
        if (
            receipt.get("license_category") != "valid_official_trial"
            or receipt.get("corroborated_official_trial") is not True
            or receipt.get("commercial_deliverable_allowed") is True
            or not isinstance(decl_sum, dict)
            or decl_sum.get("declared_license_type") != "valid_official_trial"
            or decl_sum.get("purpose") != "non_commercial_evaluation"
            or decl_sum.get("licensing_service_running") is not True
            or type(rem) is not int
            or not (1 <= rem <= 60)
            or not isinstance(lbl, str)
            or not lbl.strip()
            or ("试用" not in lbl and "trial" not in lbl.casefold())
        ):
            raise ValueError("正式试用许可回执内部字段不一致或缺少非商业评估/许可管理器/有效天数佐证，拒绝正式交付")
    if receipt.get("license_status") == "valid_educational" or receipt.get("license_category") == "valid_educational":
        if receipt.get("commercial_deliverable_allowed") is True or not (
            receipt.get("evaluation_only") is True or receipt.get("educational_only") is True
        ):
            raise ValueError("教育许可禁止声明 commercial_deliverable_allowed=True，必须标记 evaluation_only/educational_only=True")
    if receipt.get("source_unchanged") is not True or receipt.get("baseline_intact") is not True:
        raise ValueError("回执缺少源图未变或基线完整证据")

    require(isinstance(receipt.get("job_id"), str) and bool(receipt["job_id"].strip()), "回执缺少有效 job_id")
    require(isinstance(receipt.get("request_id"), str) and bool(receipt["request_id"].strip()), "回执缺少有效 request_id")
    valid_hash(receipt.get("plan_sha256", ""))
    valid_hash(receipt.get("source_sha256", ""))
    valid_hash(receipt.get("result_sha256", ""))
    require(
        receipt["source_sha256"] != receipt["result_sha256"],
        "拒绝未发生实际改动的原图（source_sha256 == result_sha256）冒充正式交付物",
    )

    timing = receipt.get("timing")
    require(isinstance(timing, dict) and timing.get("all_completed") is True, "回执 7 阶段计时未全部完成")
    stage_rows = timing.get("stages")
    require(
        isinstance(stage_rows, list)
        and [r.get("stage") for r in stage_rows if isinstance(r, dict)] == list(STAGES)
        and all(r.get("status") == "completed" for r in stage_rows),
        "回执缺少全部 7 个已完成的计时阶段证据",
    )

    reopen_audit = receipt.get("reopen_audit")
    require(
        isinstance(reopen_audit, dict) and reopen_audit.get("broken_air_links_count") == 0,
        "回执缺少重开零断裂链接证据",
    )
    has_reopen_proof = int(reopen_audit.get("verified_expected_changes", 0)) > 0 or (
        isinstance(reopen_audit.get("custom"), dict) and len(reopen_audit["custom"]) > 0
    )
    require(has_reopen_proof, "回执缺少重开实测变更或分图/重接自定义复核证据")

    require(isinstance(receipt.get("selection"), dict) and bool(receipt["selection"]), "回执缺少实际 selection 选集记录")
    sel_audit = receipt.get("selection_audit")
    require(
        isinstance(sel_audit, dict)
        and sel_audit.get("verified") is True
        and sel_audit.get("cross_discipline_leaks") == 0
        and sel_audit.get("mode") in ("exact_handles", "dual_system", "semantic_mapping", "dual_semantic")
        and (
            int(sel_audit.get("actual_count", 0)) > 0
            or int(sel_audit.get("mapped_count", 0)) > 0
            or int(sel_audit.get("air_count", 0)) > 0
        ),
        "回执缺少有效非空成员选集验收证据",
    )

    actual_sha = sha256_file(safe_dwg)
    require(receipt.get("result_sha256") == actual_sha, "回执 result_sha256 与磁盘 DWG 指纹不符")

    # Mandatory full on-disk evidence-chain replay inside job_dir!
    safe_jdir = check_safe_path(job_dir, is_dir=True)
    require(safe_jdir.name == receipt["job_id"], f"job_dir 名称 {safe_jdir.name} 与回执 job_id {receipt['job_id']} 不符")
    for req_name in (
        "receipt.json",
        "attempt.json",
        "consumed.json",
        "issued_challenge.json",
        "reopened.json",
        "plan.json",
        "baseline.json",
        "review.json",
        "manifest.json",
    ):
        check_regular_file(safe_jdir / req_name)

    disk_receipt = read_json(safe_jdir / "receipt.json")
    disk_attempt = read_json(safe_jdir / "attempt.json")
    disk_consumed = read_json(safe_jdir / "consumed.json")
    disk_issued = read_json(safe_jdir / "issued_challenge.json")
    disk_reopened = read_json(safe_jdir / "reopened.json")
    disk_plan = read_json(safe_jdir / "plan.json")
    disk_baseline = read_json(safe_jdir / "baseline.json")
    disk_review = read_json(safe_jdir / "review.json")
    disk_manifest = read_json(safe_jdir / "manifest.json")

    require(disk_receipt == receipt, "工作包磁盘 receipt.json 与提交回执不一致")
    require(isinstance(disk_baseline.get("base_copy"), str) and bool(disk_baseline["base_copy"]), "baseline.json 缺少 base_copy 路径")
    base_copy_path = check_regular_file(Path(disk_baseline["base_copy"]))
    require(base_copy_path.resolve().parent == safe_jdir.resolve(), "baseline.json base_copy 路径超出当前工作包目录")
    base_sha = sha256_file(base_copy_path)

    # Recompute plan_sha256, review_sha256, challenge_sha256, and manifest file hashes from disk
    recomputed_plan_sha = fingerprint({k: v for k, v in disk_plan.items() if k != "plan_sha256"})
    recomputed_review_sha = fingerprint({k: v for k, v in disk_review.items() if k != "review_sha256"})
    recomputed_ch_sha = fingerprint({k: v for k, v in disk_issued.items() if k != "challenge_sha256"})

    manifest_files = disk_manifest.get("files")
    require(isinstance(manifest_files, dict), "manifest.json 缺少 files 摘要表")
    require(
        manifest_files.get("base") == base_sha
        and manifest_files.get("baseline.json") == sha256_file(safe_jdir / "baseline.json")
        and manifest_files.get("plan.json") == sha256_file(safe_jdir / "plan.json")
        and manifest_files.get("review.json") == sha256_file(safe_jdir / "review.json"),
        "manifest.json 与磁盘 base/baseline/plan/review 文件摘要不一致",
    )
    require(
        base_sha
        == disk_baseline.get("source_sha256")
        == disk_plan.get("source_sha256")
        == disk_review.get("source_sha256")
        == disk_manifest.get("source_sha256")
        == disk_issued.get("source_sha256")
        == disk_attempt.get("source_sha256")
        == disk_consumed.get("source_sha256")
        == receipt["source_sha256"],
        "全证据链 source_sha256 核对不一致",
    )
    require(
        recomputed_plan_sha
        == disk_plan.get("plan_sha256")
        == disk_review.get("plan_sha256")
        == disk_manifest.get("plan_sha256")
        == disk_issued.get("plan_sha256")
        == disk_attempt.get("plan_sha256")
        == disk_consumed.get("plan_sha256")
        == receipt["plan_sha256"],
        "全证据链 plan_sha256 核对不一致",
    )
    require(
        recomputed_review_sha
        == disk_review.get("review_sha256")
        == disk_manifest.get("review_sha256")
        == disk_issued.get("review_sha256")
        == disk_attempt.get("review_sha256")
        == disk_consumed.get("review_sha256"),
        "全证据链 review_sha256 核对不一致",
    )
    require(
        recomputed_ch_sha
        == disk_issued.get("challenge_sha256")
        == disk_attempt.get("challenge_sha256")
        == disk_consumed.get("challenge_sha256"),
        "全证据链 challenge_sha256 核对不一致",
    )
    require(
        disk_attempt.get("request_id") == disk_consumed.get("request_id") == receipt["request_id"]
        and disk_attempt == disk_consumed,
        "attempt.json 与 consumed.json 或 request_id 不一致",
    )
    require(
        disk_issued.get("job_dir") == str(safe_jdir.resolve())
        and disk_issued.get("pid") == disk_attempt.get("pid")
        and disk_issued.get("host_started") == disk_attempt.get("host_started"),
        "issued_challenge.json 与 job_dir 或 attempt.json 宿主身份不一致",
    )

    # Require non-empty native HVAC entities & zero broken_air_links in disk_reopened (reject {"air": {}})
    require(isinstance(disk_reopened, dict), "工作包 reopened.json 必须为字典")
    require(len(disk_reopened.get("broken_air_links") or []) == 0, "工作包 reopened.json 存在断裂链接 broken_air_links")
    has_reopened_entities = bool(
        (isinstance(disk_reopened.get("air"), dict) and any(k != "broken_air_links" for k in disk_reopened["air"]))
        or (isinstance(disk_reopened.get("water"), dict) and len(disk_reopened["water"]) > 0)
    )
    require(has_reopened_entities, "工作包 reopened.json 不含任何实测原生风/水对象（拒绝空快照）")

    # Replay verify_selection_contract against frozen disk_plan & disk_reopened!
    op = disk_plan.get("op")
    if op in ("live_split_sheet_air", "live_split_sheet_water"):
        scope = disk_plan.get("scope")
        require(isinstance(scope, dict), "分图冻结计划缺少 scope")
        plan_expected_sel: dict[str, Any] = {
            "mode": "semantic_mapping",
            "discipline": scope["discipline"],
            "expected_entities": scope["expected_entities"],
            "expected_total_count": len(scope["expected_entities"]),
        }
        if isinstance(scope.get("expected_zone_counts"), dict):
            plan_expected_sel["expected_zone_counts"] = scope["expected_zone_counts"]
    else:
        plan_expected_sel = disk_plan.get("expected_selection")
        require(isinstance(plan_expected_sel, dict) and bool(plan_expected_sel), "冻结 plan.json 缺少 expected_selection 契约")

    replayed_sel_audit = verify_selection_contract(receipt["selection"], plan_expected_sel, disk_reopened)
    require(replayed_sel_audit == sel_audit, "重放 verify_selection_contract 结果与回执 selection_audit 不一致（拒绝伪造计数）")

    # Replay operation-specific reopen integrity proofs!
    op = disk_plan.get("op")
    disk_pg, disk_lo, disk_al, disk_swaps = _derive_plan_integrity_rules(disk_plan)
    if op == "live_modification":
        disk_edits = disk_plan.get("edits")
        require(isinstance(disk_edits, list) and len(disk_edits) > 0, "live_modification 冻结 plan.json 缺少非空 edits")
        scopes_list = modifier.validate_authorized_scopes(disk_plan.get("authorized_scopes"), disk_edits)
        if disk_pg:
            require("resize" in scopes_list, "冻结 live_modification 含 parametric_geometry_handles 但缺少 resize 范围")
        disk_before = read_json(check_regular_file(safe_jdir / "before.json"))
        replayed_reopen = _verify_live_reopen_integrity(
            disk_before,
            disk_reopened,
            expected_changes=disk_edits,
            allowed_changed_handles={handle(e["handle"]) for e in disk_edits} | disk_pg,
            allowed_removed_handles=set(),
            com_values_equal_fn=live_bridge._com_values_equal,
            check_untargeted_unchanged=True,
            allow_new_entities=False,
            require_texts=True,
            parametric_geometry_handles=disk_pg,
            links_only_handles=disk_lo,
            allow_links_on_expected_handles=disk_al,
            relink_swap_rules=disk_swaps,
        )
        require(
            replayed_reopen["verified_expected_changes"] == len(disk_edits),
            f"重放 live_modification 重开变更数不符: {replayed_reopen['verified_expected_changes']} != {len(disk_edits)}",
        )
    elif op in ("live_splice_merge", "live_gap_repair"):
        disk_edits = disk_plan.get("edits") or []
        disk_before = read_json(check_regular_file(safe_jdir / "before.json"))
        disk_removed = {handle(h) for h in (disk_plan.get("remove_handles") or [])}
        disk_allowed = {handle(e["handle"]) for e in disk_edits} | disk_lo | disk_al
        if op == "live_splice_merge":
            disk_allowed.add(handle(disk_plan["survivor"]))
        else:
            disk_allowed.update({handle(disk_plan["duct"]), handle(disk_plan["target"])})
        replayed_reopen = _verify_live_reopen_integrity(
            disk_before,
            disk_reopened,
            expected_changes=disk_edits,
            allowed_changed_handles=disk_allowed,
            allowed_removed_handles=disk_removed,
            com_values_equal_fn=live_bridge._com_values_equal,
            check_untargeted_unchanged=True,
            allow_new_entities=False,
            require_texts=False,
            parametric_geometry_handles=disk_pg,
            links_only_handles=disk_lo,
            allow_links_on_expected_handles=disk_al,
            relink_swap_rules=disk_swaps,
        )
        require(
            replayed_reopen["verified_expected_changes"] == len(disk_edits),
            f"重放 {op} 重开变更数不符: {replayed_reopen['verified_expected_changes']} != {len(disk_edits)}",
        )
    elif op == "live_axial_reconnect":
        disk_before = read_json(check_regular_file(safe_jdir / "before.json"))
        disk_wf_shift = _derive_water_fitting_recreation_shift(disk_plan)
        disk_allowed = {handle(h) for h in (disk_plan.get("expected_moving") or [])}
        _verify_live_reopen_integrity(
            disk_before,
            disk_reopened,
            expected_changes=None,
            allowed_changed_handles=disk_allowed,
            allowed_removed_handles=set(),
            com_values_equal_fn=live_bridge._com_values_equal,
            check_untargeted_unchanged=True,
            allow_new_entities=False,
            require_texts=False,
            water_fitting_recreation_shift=disk_wf_shift,
        )
    elif op == "live_non_axial_reconnect":
        disk_before = read_json(check_regular_file(safe_jdir / "before.json"))
        disk_removed = {handle(h) for h in (disk_plan.get("erase_handles") or [])}
        disk_allowed = (
            {handle(h) for h in (disk_plan.get("move_handles") or [])}
            | disk_lo
            | {handle(h) for h in (disk_plan.get("extended_water_header_handles") or [])}
        )
        _verify_live_reopen_integrity(
            disk_before,
            disk_reopened,
            expected_changes=None,
            allowed_changed_handles=disk_allowed,
            allowed_removed_handles=disk_removed,
            com_values_equal_fn=live_bridge._com_values_equal,
            check_untargeted_unchanged=True,
            allow_new_entities=True,
            require_texts=False,
            links_only_handles=disk_lo,
        )
        reop_air = disk_reopened.get("air") or {}
        reop_water = disk_reopened.get("water") or {}
        for rh in disk_removed:
            require(rh not in reop_air and rh not in reop_water, f"重放 non_axial_reconnect 发现残留已删句柄 {rh}")
        fcu_h = handle(disk_plan["fcu_handle"])
        b_pt = (disk_before.get("air") or {}).get(fcu_h, {}).get("PT0")
        r_pt = reop_air.get(fcu_h, {}).get("PT0")
        require(isinstance(b_pt, list) and isinstance(r_pt, list) and len(b_pt) == len(r_pt) == 3, f"盘管 {fcu_h} 缺少 PT0")
        exp_pt = [float(b_pt[0]) + float(disk_plan["dx_mm"]), float(b_pt[1]) + float(disk_plan["dy_mm"]), float(b_pt[2])]
        require(math.dist(exp_pt, [float(x) for x in r_pt]) <= 0.5, f"盘管 {fcu_h} 重开位移不符: {r_pt} vs {exp_pt}")
    elif op == "live_generation":
        if disk_plan.get("live_strategy") == "continuous_fghz_seed_sblg":
            from . import generator

            generator._verify_live_generation_reopen_conserved(disk_plan["compiled"], disk_reopened)
    elif op in ("live_split_sheet_air", "live_split_sheet_water"):
        from . import split_sheets

        disc = "air" if op == "live_split_sheet_air" else "water"
        scope = split_sheets.validate_split_sheet_scope(disk_plan["scope"], disc)
        disk_before = read_json(check_regular_file(safe_jdir / "before.json"))
        before_hs = {handle(k) for k in (disk_before.get("air") or {}) if k != "broken_air_links"} | {
            handle(k) for k in (disk_before.get("water") or {})
        }
        w_objs = disk_reopened.get("water") or {}
        f_objs = disk_reopened.get("air") or {}
        reopen_hs = {handle(k) for k in f_objs if k != "broken_air_links"} | {handle(k) for k in w_objs}
        if before_hs:
            reused_src = sorted(reopen_hs & before_hs)
            require(not reused_src, f"分图 reopened.json 复用了源图 before.json 句柄: {reused_src[:10]}")
        reopen_full_map: dict[str, str] | None = None
        if disc == "air":
            require(len(w_objs) == 0, f"风图 reopened.json 混入水系统对象: {len(w_objs)}")
        else:
            non_fcu = [h for h, rec in f_objs.items() if h != "broken_air_links" and int(round(float(rec.get("RUNTIME", -1)))) != 8]
            require(not non_fcu, f"水图 reopened.json 混入非盘管风对象: {non_fcu[:6]}")
            if scope.get("expected_water_total_objects") is not None:
                require(
                    len(w_objs) + len(f_objs) == int(scope["expected_water_total_objects"]),
                    f"水图 reopened.json 总对象数不符: {len(w_objs) + len(f_objs)} != {scope['expected_water_total_objects']}",
                )
            if isinstance(scope.get("expected_reopen_entities"), list) and scope["expected_reopen_entities"]:
                combined_lookup = {handle(k): v for k, v in {**w_objs, **f_objs}.items() if k != "broken_air_links"}
                reopen_full_map = _bijective_semantic_match(
                    sorted(combined_lookup),
                    scope["expected_reopen_entities"],
                    combined_lookup,
                    "water:formal_deliverable_reopen",
                )
        is_v3_or_valued = (
            scope.get("manifest_version") == "v3"
            or isinstance(scope.get("expected_zone_totals"), dict)
            or isinstance(scope.get("expected_text_assertions"), dict)
            or bool(scope.get("require_pre_delete_bijection"))
        )
        if is_v3_or_valued:
            has_texts = isinstance(disk_reopened.get("texts"), dict) and len(disk_reopened["texts"]) > 0
            if isinstance(scope.get("expected_text_assertions"), dict):
                require(has_texts, f"{disc} 分图 reopened.json 缺少实测普通文字快照 texts（禁止跳过文字检查）")
            replayed_val_audit = verify_split_sheet_values_and_consistency(
                disc,
                disk_reopened,
                scope,
                selection_mapping=replayed_sel_audit.get("handle_to_semantic_id"),
                reopen_full_mapping=reopen_full_map,
                check_texts=isinstance(scope.get("expected_text_assertions"), dict),
            )
            sel_val_audit = (receipt.get("selection") or {}).get("value_audit")
            if isinstance(sel_val_audit, dict):
                require(
                    sel_val_audit == replayed_val_audit,
                    "重放 verify_split_sheet_values_and_consistency 结果与回执 value_audit 不一致（拒绝篡改/过时回执）",
                )
            if isinstance(scope.get("expected_grid_anchors"), list):
                split_sheets.verify_grid_registration(
                    scope["expected_grid_anchors"],
                    disk_reopened.get("grids") or [],
                    disk_reopened.get("grids") or [],
                    plot_window_lo=scope.get("plot_window_lo"),
                    plot_window_hi=scope.get("plot_window_hi"),
                    require_geometric_intersections=(scope.get("manifest_version") == "v3"),
                )

    db_attr = receipt.get("dbmod_attribution")
    if isinstance(db_attr, dict):
        fin_db = int(db_attr.get("final_dbmod", 0))
        init_db = int(db_attr.get("initial_dbmod", 0))
        require(not (fin_db & (2 | 32)), f"回执 DBMOD 归因包含禁止符号表/字段位: final_dbmod={fin_db}")
        if (fin_db & 1) and not (init_db & 1):
            w_proof = db_attr.get("water_xtxz_bit1_proof")
            require(
                isinstance(w_proof, dict)
                and w_proof.get("water_xtxz_executed") is True
                and w_proof.get("disk_sha_unchanged") is True
                and w_proof.get("water_geometry_and_props_unchanged") is True
                and w_proof.get("unexpected_entity_diffs") == [],
                "回执含只读 DBMOD bit 1 但缺少完整水系统 XTXZ 无副作用证明",
            )

    return {
        "formal_deliverable_valid": False,
        "work_copy_verified": True,
        "next": "deliver → native trial",
        "execution_mode": mode,
        "dwg_path": str(safe_dwg),
        "dwg_sha256": actual_sha,
        "job_artifacts_verified": True,
        "replayed_selection_mode": replayed_sel_audit["mode"],
    }


def execute_controlled_transaction(
    job_dir: Path,
    request_id: str,
    review_sha256: str,
    expected_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    host_obj: SimHost,
    apply_fn: Callable[[Any], list[dict[str, Any]]],
    *,
    expected_plan_sha256: str | None = None,
    budget_ms: float = 120_000.0,
    discipline_check: str = "air",
    post_write_drop_hook: Callable[[], None] | None = None,
    registry_path: Path | None = None,
    superseding_authorization: dict[str, Any] | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
    sheet_role: str | None = None,
) -> dict[str, Any]:
    """Execute one single-shot, 7-stage timed transaction against SimHost (test-only: verified_output=False, deliverable_eligible=False)."""
    ledger = TimingLedger(budget_ms=budget_ms)
    provider = host_obj.snapshot_provider()
    reg = IntentRegistry(resolve_registry_path(job_dir, registry_path=registry_path, is_live_real=False))

    def _host_verify():
        return ExecutionGate.consume_single_shot(
            job_dir,
            request_id,
            review_sha256,
            expected_pid,
            fresh_challenge,
            challenge_sha256,
            confirmation,
            host_obj,
            provider=provider,
            expected_plan_sha256=expected_plan_sha256,
            registry_path=reg.registry_path,
            is_live_real=False,
            superseding_authorization=superseding_authorization,
            batch_key=batch_key,
            sheet_role=sheet_role,
        )

    try:
        attempt = ledger.run_stage("host_verify", _host_verify)
    except Exception as exc:
        if (job_dir / "consumed.json").exists() and not (job_dir / "failure.json").exists():
            _record_pre_failure(job_dir, "simulated_host", type(exc).__name__, str(exc), ledger)
        raise
    intent_sha = attempt["semantic_intent_sha256"]
    side_effects_started = False
    journal = Journal(job_dir / "journal.jsonl")
    work_path = job_dir / "work.dwg"
    base_copy = Path(read_json(job_dir / "baseline.json")["base_copy"])
    result_path = job_dir / "result.dwg"

    try:
        journal.log("enter", mode="simulated_host", pid=attempt["pid"], plan_sha256=attempt["plan_sha256"])
        with ZeroDocLock(
            job_dir / "host.lock",
            host_obj,
            attempt["pid"],
            attempt["host_started"],
            provider=provider,
        ):
            def _baseline_capture():
                verify_baseline_recovery(job_dir)
                with base_copy.open("rb") as src, work_path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    os.fsync(dst.fileno())
                check_regular_file(work_path)
                require(sha256_file(work_path) == attempt["source_sha256"], "工作副本基线指纹不符")

            ledger.run_stage("baseline_capture", _baseline_capture)
            journal.log("baseline_capture", work_sha256=attempt["source_sha256"])

            doc = host_obj.open_document(work_path, read_only=False)
            try:
                require(doc.dbmod in (0, 4), "工作副本载入即已修改（DBMOD 非零），停止")

                def _native_read():
                    host_obj._trigger_fault("native_read")
                    verify_host_identity(attempt["pid"], attempt["host_started"], provider)
                    require(len(host_obj.documents) == 1 and host_obj.active_document is doc, "文档发生切换")
                    snap = doc.snapshot()
                    once_json(job_dir / "before.json", snap)
                    return snap

                before = ledger.run_stage("native_read", _native_read)
                journal.log("native_read", count=len(before))

                def _write():
                    nonlocal side_effects_started
                    host_obj._trigger_fault("write")
                    verify_host_identity(attempt["pid"], attempt["host_started"], provider)
                    require(len(host_obj.documents) == 1 and host_obj.active_document is doc, "写前文档发生切换")
                    side_effects_started = True
                    reg.transition_state(
                        request_id=request_id,
                        semantic_intent_sha256=intent_sha,
                        new_state="consumed_with_side_effects",
                        side_effects_started=True,
                        detail={"phase": "write"},
                    )
                    host_obj.write_operations_count += 1
                    changes = apply_fn(doc)
                    after_mem = doc.snapshot()
                    once_json(job_dir / "changed.json", after_mem)
                    return changes

                changes = ledger.run_stage("write", _write)
                journal.log("write", changes=len(changes))

                def _save():
                    host_obj._trigger_fault("save")
                    verify_host_identity(attempt["pid"], attempt["host_started"], provider)
                    require(len(host_obj.documents) == 1 and host_obj.active_document is doc, "保存前文档切换")
                    host_obj.save_operations_count += 1
                    new_sha = doc.save()
                    require(doc.saved and doc.dbmod == 0, "保存未确认")
                    return new_sha

                saved_sha = ledger.run_stage("save", _save)
                journal.log("save", sha256=saved_sha)
            finally:
                if doc in host_obj.documents:
                    host_obj.close_document(doc)

            if post_write_drop_hook is not None:
                post_write_drop_hook()

            def _reopen():
                host_obj._trigger_fault("reopen")
                verify_host_identity(attempt["pid"], attempt["host_started"], provider)
                ro_doc = host_obj.open_document(work_path, read_only=True)
                require(ro_doc.read_only and ro_doc.dbmod in (0, 4), "只读重开状态异常")
                reopened = ro_doc.snapshot()
                once_json(job_dir / "reopened.json", reopened)
                return reopened, ro_doc

            reopened, ro_doc = ledger.run_stage("reopen", _reopen)
            journal.log("reopen", count=len(reopened))

            try:
                def _selection():
                    host_obj._trigger_fault("selection")
                    sel = ro_doc.xtxz_select(discipline_check)
                    require(sel["prompt"] == "所选系统无连接错误。", "系统选集返回错误")
                    return sel

                sel = ledger.run_stage("selection", _selection)
                journal.log("selection", count=sel["count"])
            finally:
                if ro_doc in host_obj.documents:
                    host_obj.close_document(ro_doc)

        with work_path.open("rb") as src, result_path.open("xb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())

        timing = ledger.summary()
        receipt = {
            "status": "simulated_test_passed",
            "execution_mode": "simulated_host",
            "test_passed": True,
            "live_cad_verified": False,
            "verified_output": False,
            "deliverable_eligible": False,
            "binary_ac1032_verified": False,
            "job_id": job_dir.name,
            "request_id": request_id,
            "plan_sha256": attempt["plan_sha256"],
            "source_sha256": attempt["source_sha256"],
            "result_sha256": sha256_file(result_path),
            "changes": changes,
            "selection": sel,
            "timing": timing,
            "baseline_intact": verify_baseline_recovery(job_dir)["baseline_intact"],
        }
        once_json(job_dir / "receipt.json", receipt)
        reg.transition_state(
            request_id=request_id,
            semantic_intent_sha256=intent_sha,
            new_state="consumed_terminal",
            verified=True,
            side_effects_started=side_effects_started,
            detail={"result_sha256": receipt["result_sha256"], "status": receipt["status"]},
        )
        journal.log("complete", result_sha256=receipt["result_sha256"])
        return receipt
    except Exception as exc:
        reg.transition_state(
            request_id=request_id,
            semantic_intent_sha256=intent_sha,
            new_state="unknown_interrupted",
            verified=False,
            side_effects_started=side_effects_started,
            detail={"error": type(exc).__name__, "reason": str(exc)[:180]},
        )
        journal.log("stopped", error=type(exc).__name__, reason=str(exc)[:180])
        if not (job_dir / "failure.json").exists():
            once_json(
                job_dir / "failure.json",
                {
                    "status": "stopped_check_files",
                    "execution_mode": "simulated_host",
                    "test_passed": False,
                    "verified_output": False,
                    "deliverable_eligible": False,
                    "error": type(exc).__name__,
                    "reason": str(exc)[:240],
                    "may_retry": False,
                    "timing_partial": {s: ledger.records[s] for s in STAGES},
                },
            )
        raise
    finally:
        journal.close()


def _extract_reopened_value(snap: dict[str, Any], h: str, field: str) -> tuple[bool, Any]:
    """Locate a handle's measured field/geometry/text in a live reopen snapshot."""
    key_h = handle(h)
    rec = None
    for bucket in ("air", "water", "objects", "texts"):
        b = snap.get(bucket)
        if isinstance(b, dict) and key_h in b:
            rec = b[key_h]
            break
    if rec is None or not isinstance(rec, dict):
        return False, None
    if field.startswith("fields."):
        sub = field.split(".", 1)[1]
        if isinstance(rec.get("fields"), dict) and sub in rec["fields"]:
            return True, rec["fields"][sub]
        for cand in (sub, sub.upper(), f"HVAC_{sub.upper()}"):
            if cand in rec:
                return True, rec[cand]
        return False, None
    if field.startswith("geometry."):
        sub = field.split(".", 1)[1]
        if isinstance(rec.get("geometry"), dict) and sub in rec["geometry"]:
            return True, rec["geometry"][sub]
        for cand in (sub, sub.upper(), f"HVAC_{sub.upper()}"):
            if cand in rec:
                return True, rec[cand]
        return False, None
    if field == "text":
        for cand in ("text", "TEXT", "TextString"):
            if cand in rec:
                return True, rec[cand]
        return False, None
    return False, None


def _authorized_record_keys(fields_set: set[str]) -> tuple[set[str], set[str], set[str]]:
    """Return allowed (top_keys, fields_subkeys, geom_subkeys) for a handle's expected_changes."""
    top_keys: set[str] = set()
    fields_sub: set[str] = set()
    geom_sub: set[str] = set()
    for f in fields_set:
        if f.startswith("fields."):
            sub = f.split(".", 1)[1]
            fields_sub.add(sub)
            top_keys.update({sub, sub.upper(), f"HVAC_{sub.upper()}"})
        elif f.startswith("geometry."):
            sub = f.split(".", 1)[1]
            geom_sub.add(sub)
            top_keys.update({sub, sub.upper(), f"HVAC_{sub.upper()}"})
        elif f == "text":
            top_keys.update({"text", "TEXT", "TextString"})
        else:
            top_keys.add(f)
    return top_keys, fields_sub, geom_sub


_PARAMETRIC_GEOM_FIELDS = frozenset({"START", "END", "PT0", "PT1", "PT2", "PT3"})


def _verify_parametric_geometry_sanity(
    h: str,
    bucket: str,
    b_rec: dict[str, Any],
    r_rec: dict[str, Any],
    *,
    max_shift_mm: float = 1000.0,
) -> None:
    """Enforce bounded parametric geometry recomputation & port-slot permutation with identical neighbor set."""
    for container_key in (None, "geometry"):
        if container_key is None:
            b_cont = b_rec
            r_cont = r_rec
        else:
            b_sub = b_rec.get(container_key)
            r_sub = r_rec.get(container_key)
            if not isinstance(b_sub, dict) or not isinstance(r_sub, dict):
                continue
            b_cont = b_sub
            r_cont = r_sub
        for gk in sorted(_PARAMETRIC_GEOM_FIELDS):
            bv = b_cont.get(gk)
            rv = r_cont.get(gk)
            if bv == rv or (bv is None and rv is None):
                continue
            if (
                not isinstance(bv, (list, tuple))
                or not isinstance(rv, (list, tuple))
                or len(bv) != 3
                or len(rv) != 3
            ):
                raise RuntimeError(
                    f"参数化邻接几何 {h}.{gk} ({bucket}) 结构异常: {bv!r} -> {rv!r}"
                )
            bv3 = [float(x) for x in bv]
            rv3 = [float(x) for x in rv]
            if not all(math.isfinite(x) for x in bv3 + rv3):
                raise RuntimeError(f"参数化邻接几何 {h}.{gk} ({bucket}) 含非有限坐标")
            shift = math.dist(bv3, rv3)
            dz = abs(rv3[2] - bv3[2])
            if shift > max_shift_mm or dz > 0.5:
                raise RuntimeError(
                    f"参数化邻接几何 {h}.{gk} ({bucket}) 偏移超限 (shift={shift:.3f}mm, dz={dz:.3f}mm)"
                )

    if b_rec.get("links") != r_rec.get("links"):
        b_links = b_rec.get("links")
        r_links = r_rec.get("links")
        if not isinstance(b_links, dict) or not isinstance(r_links, dict):
            raise RuntimeError(f"参数化改径对象 {h} ({bucket}) links 类型异常: {b_links!r} -> {r_links!r}")
        if len(b_links) != len(r_links) or sorted(str(v) for v in b_links.values()) != sorted(
            str(v) for v in r_links.values()
        ):
            raise RuntimeError(
                f"参数化改径对象 {h} ({bucket}) 邻接连通集合发生非重排变化: {b_links!r} -> {r_links!r}"
            )


def _verify_relink_swap(
    h: str,
    bucket: str,
    b_links: Any,
    r_links: Any,
    old_removed: set[str],
    new_allowed: set[str],
) -> None:
    """Verify neighbor handle swap after splice-merge (dropped handles subset of removed, added subset of allowed)."""
    if not isinstance(b_links, dict) or not isinstance(r_links, dict):
        raise RuntimeError(f"重连对象 {h} ({bucket}) links 类型异常: {b_links!r} -> {r_links!r}")
    b_cnt = Counter(str(v).upper() for v in b_links.values())
    r_cnt = Counter(str(v).upper() for v in r_links.values())
    dropped = b_cnt - r_cnt
    added = r_cnt - b_cnt
    bad_drop = sorted(set(dropped) - {handle(x) for x in old_removed})
    bad_add = sorted(set(added) - {handle(x) for x in new_allowed})
    if bad_drop or bad_add or sum(dropped.values()) != sum(added.values()):
        raise RuntimeError(
            f"重连对象 {h} ({bucket}) links 替换超范围: dropped={dict(dropped)}, added={dict(added)}, "
            f"old_removed={sorted(old_removed)}, new_allowed={sorted(new_allowed)}"
        )


def _derive_plan_integrity_rules(
    plan: dict[str, Any],
) -> tuple[set[str], set[str], set[str], dict[str, tuple[set[str], set[str]]]]:
    """Derive (parametric_geometry_handles, links_only_handles, allow_links_on_expected, relink_swap_rules) from frozen plan."""
    op = plan.get("op")
    pg_handles: set[str] = set()
    links_only: set[str] = set()
    allow_links_expected: set[str] = set()
    relink_rules: dict[str, tuple[set[str], set[str]]] = {}
    if op == "live_modification":
        pg_handles = {handle(h) for h in (plan.get("parametric_geometry_handles") or [])}
    elif op == "live_non_axial_reconnect":
        links_only = {handle(h) for h in (plan.get("relinked_neighbor_handles") or [])}
    elif op == "live_splice_merge":
        surv_h = handle(plan["survivor"])
        rem_set = {handle(h) for h in (plan.get("remove_handles") or [])}
        relink_set = {handle(h) for h in (plan.get("relinked_neighbor_handles") or [])}
        allow_links_expected = {surv_h}
        links_only = relink_set
        for rh in relink_set:
            relink_rules[rh] = (rem_set, {surv_h})
        if relink_set:
            relink_rules[surv_h] = (rem_set, relink_set)
    elif op == "live_gap_repair":
        dh = handle(plan["duct"])
        th = handle(plan["target"])
        allow_links_expected = {dh}
        links_only = {th}
    return pg_handles, links_only, allow_links_expected, relink_rules


def _verify_targeted_record_only_authorized_fields(
    h: str,
    bucket: str,
    b_rec: dict[str, Any],
    r_rec: dict[str, Any],
    allowed_fields: set[str],
    *,
    allow_parametric_geometry: bool = False,
    allow_links_change: bool = False,
    relink_swap_rule: tuple[set[str], set[str]] | None = None,
) -> None:
    """Reject unexpected drift on OTHER fields of a targeted handle (e.g. R2 drifting during R27 edit)."""
    top_allow, f_sub_allow, g_sub_allow = _authorized_record_keys(allowed_fields)
    if allow_parametric_geometry:
        top_allow = set(top_allow) | set(_PARAMETRIC_GEOM_FIELDS)
        g_sub_allow = set(g_sub_allow) | set(_PARAMETRIC_GEOM_FIELDS)
        _verify_parametric_geometry_sanity(h, bucket, b_rec, r_rec)
    for k in sorted(set(b_rec) | set(r_rec)):
        if k in top_allow:
            continue
        if k == "links" and b_rec.get(k) != r_rec.get(k):
            if allow_links_change:
                if relink_swap_rule is not None:
                    _verify_relink_swap(h, bucket, b_rec.get(k), r_rec.get(k), relink_swap_rule[0], relink_swap_rule[1])
                continue
            if allow_parametric_geometry:
                continue
        if k == "fields" and isinstance(b_rec.get(k), dict) and isinstance(r_rec.get(k), dict):
            for sk in sorted(set(b_rec[k]) | set(r_rec[k])):
                if sk in f_sub_allow:
                    continue
                if b_rec[k].get(sk) != r_rec[k].get(sk):
                    raise RuntimeError(
                        f"目标对象 {h} ({bucket}) 未授权字段 fields.{sk} 发生偏移: {b_rec[k].get(sk)!r} -> {r_rec[k].get(sk)!r}"
                    )
            continue
        if k == "geometry" and isinstance(b_rec.get(k), dict) and isinstance(r_rec.get(k), dict):
            for sk in sorted(set(b_rec[k]) | set(r_rec[k])):
                if sk in g_sub_allow:
                    continue
                if b_rec[k].get(sk) != r_rec[k].get(sk):
                    raise RuntimeError(
                        f"目标对象 {h} ({bucket}) 未授权字段 geometry.{sk} 发生偏移: {b_rec[k].get(sk)!r} -> {r_rec[k].get(sk)!r}"
                    )
            continue
        if b_rec.get(k) != r_rec.get(k):
            if (
                bucket == "texts"
                and "text" in allowed_fields
                and k == "PT0"
                and b_rec.get("dxf_class") == "TEXT"
                and r_rec.get("dxf_class") == "TEXT"
                and (int(b_rec.get("h_align", 0)) != 0 or int(b_rec.get("v_align", 0)) != 0)
                and b_rec.get("h_align") == r_rec.get("h_align")
                and b_rec.get("v_align") == r_rec.get("v_align")
                and isinstance(b_rec.get("PT1"), list)
                and b_rec.get("PT1") == r_rec.get("PT1")
                and isinstance(b_rec.get("PT0"), (list, tuple))
                and isinstance(r_rec.get("PT0"), (list, tuple))
                and len(b_rec["PT0"]) == 3
                and len(r_rec["PT0"]) == 3
            ):
                b_pt0 = [float(x) for x in b_rec["PT0"]]
                r_pt0 = [float(x) for x in r_rec["PT0"]]
                if (
                    all(math.isfinite(x) for x in b_pt0 + r_pt0)
                    and abs(r_pt0[2] - b_pt0[2]) <= 0.5
                    and math.dist(b_pt0, r_pt0) <= 2000.0
                ):
                    continue
            raise RuntimeError(
                f"目标对象 {h} ({bucket}) 未授权字段 {k} 发生偏移: {b_rec.get(k)!r} -> {r_rec.get(k)!r}"
            )


def _derive_water_fitting_recreation_shift(plan: dict[str, Any]) -> tuple[float, float] | None:
    """Return expected (dx_mm, dy_mm) for water TCH_PIPEFITTING reactor recreations ONLY on live_axial_reconnect."""
    if plan.get("op") == "live_axial_reconnect":
        return (float(plan["dx_mm"]), float(plan["dy_mm"]))
    return None


def _water_xtxz_entity_diffs(
    reop_w: dict[str, Any],
    post_w: dict[str, Any],
) -> tuple[list[str], list[dict[str, str]]]:
    """Compare water snapshot before/after ReadOnly XTXZ, permitting ONLY PIPE<->VPIPE same-system toggles on TCH_PIPEFITTING."""
    unexpected: list[str] = []
    benign_toggles: list[dict[str, str]] = []
    for h in sorted(set(reop_w) | set(post_w)):
        b = reop_w.get(h)
        a = post_w.get(h)
        if b == a:
            continue
        if (
            isinstance(b, dict)
            and isinstance(a, dict)
            and b.get("dxf_class") == "TCH_PIPEFITTING"
            and a.get("dxf_class") == "TCH_PIPEFITTING"
            and {k: v for k, v in b.items() if k != "layer"} == {k: v for k, v in a.items() if k != "layer"}
        ):
            b_lay = str(b.get("layer", ""))
            a_lay = str(a.get("layer", ""))
            b_parts = b_lay.split("-", 1)
            a_parts = a_lay.split("-", 1)
            if (
                len(b_parts) == 2
                and len(a_parts) == 2
                and b_parts[0] in ("PIPE", "VPIPE")
                and a_parts[0] in ("PIPE", "VPIPE")
                and b_parts[1] == a_parts[1]
            ):
                benign_toggles.append({"handle": h, "before_layer": b_lay, "after_layer": a_lay})
                continue
        unexpected.append(h)
    return unexpected, benign_toggles


def _verify_water_fitting_recreation_bijection(
    b_dict: dict[str, Any],
    r_dict: dict[str, Any],
    inferred_changed: set[str],
    dx_mm: float,
    dy_mm: float,
) -> tuple[set[str], set[str]]:
    """Enforce exact 1-to-1 conservation and (dx_mm, dy_mm) translation bijection for reactor-recreated water TCH_PIPEFITTING joints."""
    missing_all = sorted(set(b_dict) - set(r_dict))
    added_all = sorted(set(r_dict) - set(b_dict))
    if not missing_all and not added_all:
        return set(), set()
    for mh in missing_all:
        rec = b_dict.get(mh)
        if mh not in inferred_changed or not isinstance(rec, dict) or rec.get("dxf_class") != "TCH_PIPEFITTING":
            raise RuntimeError(f"同轴拉伸水系统出现非预期丢失对象: {mh}")
    for ah in added_all:
        rec = r_dict.get(ah)
        if not isinstance(rec, dict) or rec.get("dxf_class") != "TCH_PIPEFITTING":
            raise RuntimeError(f"同轴拉伸水系统出现非预期新增对象: {ah}")
    if len(added_all) != len(missing_all):
        raise RuntimeError(
            f"同轴拉伸水系统管件重建数量不守恒: erased={len(missing_all)}, created={len(added_all)}"
        )

    unmatched_added = set(added_all)
    for mh in missing_all:
        b_rec = b_dict[mh]
        b_lo = b_rec.get("lo")
        b_hi = b_rec.get("hi")
        if (
            not isinstance(b_lo, (list, tuple))
            or not isinstance(b_hi, (list, tuple))
            or len(b_lo) != 3
            or len(b_hi) != 3
        ):
            raise RuntimeError(f"同轴拉伸水系统原管件 {mh} 缺少合法 3D 包围盒")
        exp_lo = [float(b_lo[0]) + dx_mm, float(b_lo[1]) + dy_mm, float(b_lo[2])]
        exp_hi = [float(b_hi[0]) + dx_mm, float(b_hi[1]) + dy_mm, float(b_hi[2])]
        b_sys = str(b_rec.get("layer", "")).split("-", 1)[-1]
        matched: str | None = None
        for ah in sorted(unmatched_added):
            r_rec = r_dict[ah]
            r_lo = r_rec.get("lo")
            r_hi = r_rec.get("hi")
            if (
                not isinstance(r_lo, (list, tuple))
                or not isinstance(r_hi, (list, tuple))
                or len(r_lo) != 3
                or len(r_hi) != 3
            ):
                continue
            r_sys = str(r_rec.get("layer", "")).split("-", 1)[-1]
            if (
                r_rec.get("FITTINGTYPE") == b_rec.get("FITTINGTYPE")
                and r_rec.get("INUMBER") == b_rec.get("INUMBER")
                and r_sys == b_sys
                and math.dist(exp_lo, [float(x) for x in r_lo]) <= 0.5
                and math.dist(exp_hi, [float(x) for x in r_hi]) <= 0.5
            ):
                matched = ah
                break
        if matched is None:
            raise RuntimeError(
                f"同轴拉伸水系统管件 {mh} 重建位移/属性无法一一配准 (dx={dx_mm}, dy={dy_mm})"
            )
        unmatched_added.remove(matched)
    return set(missing_all), set(added_all)


def _verify_live_reopen_integrity(
    before: dict[str, Any],
    reopened: dict[str, Any],
    *,
    expected_changes: list[dict[str, Any]] | None,
    allowed_changed_handles: set[str] | None,
    allowed_removed_handles: set[str] | None,
    com_values_equal_fn: Callable[[str, Any, Any], bool],
    check_untargeted_unchanged: bool = True,
    allow_new_entities: bool = False,
    require_texts: bool = False,
    parametric_geometry_handles: set[str] | None = None,
    links_only_handles: set[str] | None = None,
    allow_links_on_expected_handles: set[str] | None = None,
    relink_swap_rules: dict[str, tuple[set[str], set[str]]] | None = None,
    water_fitting_recreation_shift: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Enforce broken_air_links == [], expected field readback parity, targeted single-field precision, zero unauthorized adds/deletes, and zero untargeted air/water/text drift."""
    broken = reopened.get("broken_air_links")
    if broken is None and isinstance(reopened.get("air"), dict):
        broken = reopened["air"].get("broken_air_links")
    if broken:
        raise RuntimeError(f"重开后检测到断裂风网双向引用 broken_air_links={broken}")

    if require_texts:
        if not isinstance(before.get("texts"), dict) or not isinstance(reopened.get("texts"), dict):
            raise RuntimeError("live_modification 必须在改前与重开快照中包含 texts 普通文字字典以核验普通文字零漂移")

    verified_changes = 0
    inferred_changed: set[str] = {handle(x) for x in (allowed_changed_handles or set())}
    removed_set: set[str] = {handle(x) for x in (allowed_removed_handles or set())}
    pg_set: set[str] = {handle(x) for x in (parametric_geometry_handles or set())}
    lo_set: set[str] = {handle(x) for x in (links_only_handles or set())}
    al_set: set[str] = {handle(x) for x in (allow_links_on_expected_handles or set())}
    swap_map: dict[str, tuple[set[str], set[str]]] = {
        handle(k): v for k, v in (relink_swap_rules or {}).items()
    }
    expected_fields_by_handle: dict[str, set[str]] = {}
    if expected_changes:
        for ch in expected_changes:
            if not isinstance(ch, dict) or "handle" not in ch or "field" not in ch or "after" not in ch:
                continue
            h = handle(ch["handle"])
            inferred_changed.add(h)
            expected_fields_by_handle.setdefault(h, set()).add(str(ch["field"]))
            found, measured = _extract_reopened_value(reopened, h, ch["field"])
            if not found or not com_values_equal_fn(ch["field"], measured, ch["after"]):
                raise RuntimeError(
                    f"重开实测值与预期变更不符 ({h}.{ch['field']}: 实测={measured!r} != 预期={ch['after']!r})"
                )
            verified_changes += 1

    untargeted_checked = 0
    targeted_precision_checked = 0
    if check_untargeted_unchanged:
        for bucket in ("air", "water", "texts"):
            b_map = before.get(bucket)
            r_map = reopened.get(bucket)
            if not isinstance(b_map, dict) and not isinstance(r_map, dict):
                continue
            b_dict = {handle(k): v for k, v in (b_map or {}).items() if k != "broken_air_links"}
            r_dict = {handle(k): v for k, v in (r_map or {}).items() if k != "broken_air_links"}

            # 1. Reject unauthorized newly added entities
            recreated_removed: set[str] = set()
            recreated_added: set[str] = set()
            if bucket == "water" and water_fitting_recreation_shift is not None:
                recreated_removed, recreated_added = _verify_water_fitting_recreation_bijection(
                    b_dict,
                    r_dict,
                    inferred_changed,
                    water_fitting_recreation_shift[0],
                    water_fitting_recreation_shift[1],
                )
            if not allow_new_entities:
                added = sorted((set(r_dict) - set(b_dict)) - recreated_added)
                if added:
                    raise RuntimeError(f"重开后检测到未授权新增对象 ({bucket}): {added[:10]}")

            # 2. Check removals, untargeted zero-drift, and targeted field-level zero-drift
            for h, b_rec in sorted(b_dict.items()):
                if h in removed_set or h in recreated_removed:
                    continue
                if h not in r_dict:
                    raise RuntimeError(f"对象 {h} ({bucket}) 在重开后意外丢失")
                r_rec = r_dict[h]
                if h in inferred_changed:
                    if h in expected_fields_by_handle and isinstance(b_rec, dict) and isinstance(r_rec, dict):
                        _verify_targeted_record_only_authorized_fields(
                            h,
                            bucket,
                            b_rec,
                            r_rec,
                            expected_fields_by_handle[h],
                            allow_parametric_geometry=(h in pg_set),
                            allow_links_change=(h in al_set or h in lo_set),
                            relink_swap_rule=swap_map.get(h),
                        )
                        targeted_precision_checked += 1
                    elif h in pg_set and isinstance(b_rec, dict) and isinstance(r_rec, dict):
                        _verify_targeted_record_only_authorized_fields(
                            h,
                            bucket,
                            b_rec,
                            r_rec,
                            set(),
                            allow_parametric_geometry=True,
                            allow_links_change=False,
                        )
                        targeted_precision_checked += 1
                    elif h in lo_set and isinstance(b_rec, dict) and isinstance(r_rec, dict):
                        _verify_targeted_record_only_authorized_fields(
                            h,
                            bucket,
                            b_rec,
                            r_rec,
                            set(),
                            allow_parametric_geometry=False,
                            allow_links_change=True,
                            relink_swap_rule=swap_map.get(h),
                        )
                        targeted_precision_checked += 1
                    continue
                if r_rec != b_rec:
                    raise RuntimeError(f"非目标对象 {h} ({bucket}) 在重开后发生未授权偏移")
                untargeted_checked += 1

    return {
        "broken_air_links_count": 0,
        "verified_expected_changes": verified_changes,
        "targeted_field_precision_checked": targeted_precision_checked,
        "untargeted_entities_verified_unchanged": untargeted_checked,
    }


def _enforce_frozen_plan_contract(
    plan: dict[str, Any],
    *,
    expected_selection: dict[str, Any] | None,
    expected_changes: list[dict[str, Any]] | None,
    allowed_changed_handles: set[str] | list[str] | None,
    allowed_removed_handles: set[str] | list[str] | None,
    has_reopen_path_fn: bool = False,
    check_untargeted_unchanged: bool = True,
    allow_new_entities: bool = False,
) -> tuple[list[dict[str, Any]] | None, set[str] | None, set[str] | None, list[str] | None]:
    """Bind direct execute_authorized/execute_live_t30_transaction calls strictly to frozen job_dir/plan.json and its execution strategy matrix."""
    from . import modifier

    op = plan.get("op")
    # Strict execution strategy matrix bound to plan["op"] (P0-01)
    if has_reopen_path_fn:
        require(
            op in ("live_split_sheet_air", "live_split_sheet_water"),
            f"策略矩阵拒绝：op={op!r} 不允许使用 reopen_path_fn（仅限分图导出）",
        )
    if not check_untargeted_unchanged:
        require(
            op in ("live_split_sheet_air", "live_split_sheet_water", "live_generation"),
            f"策略矩阵拒绝：op={op!r} 不允许关闭 check_untargeted_unchanged 非目标零漂移检查",
        )
    if allow_new_entities:
        has_split_adds = op in ("live_split_sheet_air", "live_split_sheet_water") and bool(
            (plan.get("scope") or {}).get("add_entities")
        )
        require(
            op in ("live_generation", "live_non_axial_reconnect") or has_split_adds,
            f"策略矩阵拒绝：op={op!r} 不允许开启 allow_new_entities 新增实体权限",
        )

    frozen_scopes: list[str] | None = None
    plan_edits: list[dict[str, Any]] | None = None

    if "expected_selection" in plan and isinstance(plan["expected_selection"], dict):
        require(
            expected_selection == plan["expected_selection"],
            "调用方 expected_selection 与冻结 plan.json 中的 expected_selection 不一致",
        )

    if "authorized_scopes" in plan and plan["authorized_scopes"] is not None:
        raw_plan_edits = plan.get("edits") if isinstance(plan.get("edits"), list) else []
        if raw_plan_edits:
            frozen_scopes = modifier.validate_authorized_scopes(plan["authorized_scopes"], raw_plan_edits)
        else:
            frozen_scopes = sorted(plan["authorized_scopes"])
        if expected_changes is not None:
            modifier.validate_authorized_scopes(frozen_scopes, expected_changes)

    if isinstance(plan.get("edits"), list):
        plan_edits = [{**dict(e), "handle": handle(e["handle"])} for e in plan["edits"]]
        if expected_changes is not None:
            norm_caller = [{**dict(e), "handle": handle(e["handle"])} for e in expected_changes]
            require(norm_caller == plan_edits, "调用方 expected_changes 与冻结 plan.json 中的 edits 不一致")
        else:
            expected_changes = plan_edits

    plan_changed_ceiling: set[str] | None = None
    plan_removed_ceiling: set[str] | None = None
    plan_pg_ceiling, plan_lo_ceiling, _, _ = _derive_plan_integrity_rules(plan)
    if op == "live_modification":
        require(plan_edits is not None and len(plan_edits) > 0, "live_modification 冻结计划缺少 edits")
        if plan_pg_ceiling:
            require("resize" in (frozen_scopes or []), "冻结 live_modification 含 parametric_geometry_handles 但缺少 resize 范围")
        plan_changed_ceiling = {handle(e["handle"]) for e in plan_edits} | plan_pg_ceiling
        plan_removed_ceiling = set()
    elif op == "live_axial_reconnect":
        plan_changed_ceiling = {handle(h) for h in plan.get("expected_moving", [])}
        plan_removed_ceiling = set()
    elif op == "live_non_axial_reconnect":
        plan_changed_ceiling = (
            {handle(h) for h in plan.get("move_handles", [])}
            | {handle(h) for h in (plan.get("relinked_neighbor_handles") or [])}
            | {handle(h) for h in (plan.get("extended_water_header_handles") or [])}
        )
        plan_removed_ceiling = {handle(h) for h in plan.get("erase_handles", [])}
    elif op == "live_non_axial_reconnect":
        links_only = {handle(h) for h in (plan.get("relinked_neighbor_handles") or [])}
    elif op == "live_splice_merge":
        plan_changed_ceiling = {handle(plan["survivor"])} | plan_lo_ceiling
        plan_removed_ceiling = {handle(h) for h in plan.get("remove_handles", [])}
    elif op == "live_gap_repair":
        plan_changed_ceiling = {handle(plan["duct"]), handle(plan["target"])}
        plan_removed_ceiling = set()
    elif op in ("live_split_sheet_air", "live_split_sheet_water"):
        scope = plan.get("scope", {})
        plan_removed_ceiling = {handle(h) for h in scope.get("remove_handles", [])}
        plan_changed_ceiling = {
            handle(te["handle"])
            for te in (scope.get("text_edits") or [])
            if isinstance(te, dict) and "handle" in te
        }
        protected_set = {handle(h) for h in scope.get("protected_handles", [])}
        require(plan_removed_ceiling.isdisjoint(protected_set), "冻结分图范围包含受保护句柄")
        if isinstance(expected_selection, dict):
            require(
                expected_selection.get("mode") == "semantic_mapping"
                and expected_selection.get("expected_entities") == scope.get("expected_entities"),
                "分图选集契约与冻结 scope.expected_entities 不符",
            )

    if plan_changed_ceiling is not None and allowed_changed_handles is not None:
        caller_chg = {handle(h) for h in allowed_changed_handles}
        extra_chg = sorted(caller_chg - plan_changed_ceiling)
        require(not extra_chg, f"调用方 allowed_changed_handles 超出冻结 plan.json 范围: {extra_chg[:8]}")
    if plan_removed_ceiling is not None and allowed_removed_handles is not None:
        caller_rem = {handle(h) for h in allowed_removed_handles}
        extra_rem = sorted(caller_rem - plan_removed_ceiling)
        require(not extra_rem, f"调用方 allowed_removed_handles 超出冻结 plan.json 范围: {extra_rem[:8]}")

    return expected_changes, plan_changed_ceiling, plan_removed_ceiling, frozen_scopes


def _append_replay_rejection(job_dir: Path, request_id: str, existing_markers: list[str]) -> None:
    """Append duplicate/replay rejection audit event to replay_rejections.jsonl without polluting failure.json."""
    if not job_dir.is_dir():
        return
    rec = {
        "time_ns": time.time_ns(),
        "event": "duplicate_submission_rejected",
        "request_id": request_id,
        "existing_markers": existing_markers,
    }
    log_path = job_dir / "replay_rejections.jsonl"
    with log_path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(rec, ensure_ascii=False, allow_nan=False) + "\n")
        fp.flush()
        os.fsync(fp.fileno())


def _record_pre_failure(job_dir: Path, exec_mode: str, err_type: str, reason: str, ledger: TimingLedger) -> None:
    if job_dir.is_dir() and not (job_dir / "failure.json").exists():
        once_json(
            job_dir / "failure.json",
            {
                "status": "stopped_check_files",
                "execution_mode": exec_mode,
                "test_passed": False,
                "verified_output": False,
                "deliverable_eligible": False,
                "error": err_type,
                "reason": reason[:240],
                "may_retry": False,
                "timing_partial": {s: ledger.records[s] for s in STAGES},
            },
        )


def execute_live_t30_transaction(
    job_dir: Path,
    request_id: str,
    review_sha256: str,
    expected_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    apply_fn: Callable[..., list[dict[str, Any]]],
    *,
    expected_plan_sha256: str | None = None,
    read_fn: Callable[..., dict[str, Any]] | None = None,
    select_fn: Callable[..., dict[str, Any]] | None = None,
    expected_selection: dict[str, Any] | None = None,
    expected_changes: list[dict[str, Any]] | None = None,
    allowed_changed_handles: set[str] | list[str] | None = None,
    allowed_removed_handles: set[str] | list[str] | None = None,
    verify_reopen_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    reopen_path_fn: Callable[[Any, Path, int, int], Path] | None = None,
    check_untargeted_unchanged: bool = True,
    allow_new_entities: bool = False,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    app_override: Any = None,
    provider: Any = None,
    budget_ms: float = 240_000.0,
    allow_live_pid: bool = False,
    registry_path: Path | None = None,
    superseding_authorization: dict[str, Any] | None = None,
    batch_key: str | tuple[str, str] | list[str] | None = None,
    sheet_role: str | None = None,
) -> dict[str, Any]:
    """Execute one single-shot, 7-stage timed transaction separating `mock_com_test` from `real_live_t30_com`."""
    from . import live_bridge, modifier

    is_mock = app_override is not None
    exec_mode = "mock_com_test" if is_mock else "real_live_t30_com"
    ledger = TimingLedger(budget_ms=budget_ms)
    reg = IntentRegistry(resolve_registry_path(job_dir, registry_path=registry_path, is_live_real=(not is_mock)))

    # P2-01: Reject duplicate/replay submissions BEFORE any failure.json creation (never pollute completed receipts!)
    existing_markers = [m for m in ("attempt.json", "consumed.json", "receipt.json", "failure.json") if os.path.lexists(job_dir / m)]
    if existing_markers:
        _append_replay_rejection(job_dir, request_id, existing_markers)
        raise RuntimeError(f"任务 {job_dir.name} 已存在状态标记 {existing_markers}，单次执行门禁拒绝重复提交")

    # Mandatory selection callback & explicit expected_selection contract BEFORE touching COM!
    if select_fn is None:
        msg = "真机/Mock 事务禁止跳过选集验证: select_fn 不能为 None"
        _record_pre_failure(job_dir, exec_mode, "ValueError", msg, ledger)
        raise ValueError(msg)
    if not isinstance(expected_selection, dict) or not expected_selection:
        msg = "真机/Mock 事务必须提供非空的预期选集契约 expected_selection，禁止未定义选集放行"
        _record_pre_failure(job_dir, exec_mode, "ValueError", msg, ledger)
        raise ValueError(msg)

    # Pre-verify frozen plan.json AND execution strategy matrix BEFORE consuming single-shot challenge!
    staged_plan, _staged_review, _staged_manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=expected_plan_sha256
    )
    (
        bound_expected_changes,
        plan_changed_ceiling,
        plan_removed_ceiling,
        frozen_scopes,
    ) = _enforce_frozen_plan_contract(
        staged_plan,
        expected_selection=expected_selection,
        expected_changes=expected_changes,
        allowed_changed_handles=allowed_changed_handles,
        allowed_removed_handles=allowed_removed_handles,
        has_reopen_path_fn=reopen_path_fn is not None,
        check_untargeted_unchanged=check_untargeted_unchanged,
        allow_new_entities=allow_new_entities,
    )
    require_texts_flag = staged_plan.get("op") == "live_modification"
    plan_pg_handles, plan_links_only, plan_allow_links_expected, plan_relink_rules = _derive_plan_integrity_rules(
        staged_plan
    )
    plan_wf_shift = _derive_water_fitting_recreation_shift(staged_plan)

    def _host_verify():
        app, info = live_bridge.connect_live_t30(
            app_override=app_override,
            provider=provider,
            require_licensed=True,
            user_license_confirmed=user_license_confirmed,
            license_basis=license_basis,
            license_declaration=license_declaration,
        )
        if not is_mock:
            require(info["runtime"]["release"] == "24.3" and info["runtime"]["generation"] == "30V1"
                    and info["profile"] == "THvac30V1"
                    and info["runtime"]["language"] == "zh-CN", "当前配置仅适用受限原生验收，禁止复用 T30 命令")
        require(info["pid"] == expected_pid, f"实时宿主 PID {info['pid']} 与授权 {expected_pid} 不符")
        attempt = ExecutionGate.consume_single_shot(
            job_dir,
            request_id,
            review_sha256,
            expected_pid,
            fresh_challenge,
            challenge_sha256,
            confirmation,
            app,
            provider=provider,
            expected_plan_sha256=expected_plan_sha256,
            allow_live_pid=allow_live_pid,
            registry_path=reg.registry_path,
            is_live_real=(not is_mock),
            superseding_authorization=superseding_authorization,
            batch_key=batch_key,
            sheet_role=sheet_role,
        )
        return app, info, attempt

    try:
        app, info, attempt = ledger.run_stage("host_verify", _host_verify)
    except Exception as exc:
        if (job_dir / "consumed.json").exists() and not (job_dir / "failure.json").exists():
            _record_pre_failure(job_dir, exec_mode, type(exc).__name__, str(exc), ledger)
        raise
    intent_sha = attempt["semantic_intent_sha256"]
    side_effects_started = False
    journal = Journal(job_dir / "journal.jsonl")
    work_path = job_dir / "work.dwg"
    baseline_meta = read_json(job_dir / "baseline.json")
    source_path = Path(baseline_meta["source_path"])
    base_copy = Path(baseline_meta["base_copy"])
    result_path = job_dir / "result.dwg"

    def _default_read(a, d, wp, st, tag):
        ro_flag = bool(live_bridge.wait_read(lambda: d.ReadOnly, 10.0))
        air, bad = live_bridge.scan_native_air(a, d, wp, read_only=ro_flag, tag=f"{tag}-air", stable=st)
        water = live_bridge.scan_native_water(a, d, wp, read_only=ro_flag, tag=f"{tag}-water", stable=st)
        texts = live_bridge.scan_ordinary_texts(a, d, wp, read_only=ro_flag, tag=f"{tag}-texts", stable=st)
        return {"air": air, "broken_air_links": bad, "water": water, "texts": texts}

    reader_cb = read_fn if read_fn is not None else _default_read

    try:
        journal.log("enter", mode=exec_mode, pid=attempt["pid"], plan_sha256=attempt["plan_sha256"])
        with live_bridge.acquire_live_com_mutex(app_override=app_override):
            with ZeroDocLock(
                job_dir / "host.lock",
                app,
                attempt["pid"],
                attempt["host_started"],
                provider=provider,
                allow_live_pid=allow_live_pid,
            ):
                def _baseline_capture():
                    verify_baseline_recovery(job_dir)
                    check_regular_file(source_path)
                    if not is_mock:
                        require(is_binary_ac1032_dwg(source_path), "真实 CAD 执行拒绝非二进制 AC1032 源图纸")
                    require(sha256_file(source_path) == attempt["source_sha256"], "写前源图纸文件已被外部修改")
                    with base_copy.open("rb") as src, work_path.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                        dst.flush()
                        os.fsync(dst.fileno())
                    check_regular_file(work_path)
                    require(sha256_file(work_path) == attempt["source_sha256"], "工作副本基线指纹不符")

                ledger.run_stage("baseline_capture", _baseline_capture)
                journal.log("baseline_capture", work_sha256=attempt["source_sha256"])

                _open_t0 = time.monotonic_ns()
                doc, stable, _ = live_bridge.open_isolated_copy(
                    app,
                    work_path,
                    attempt["source_sha256"],
                    attempt["pid"],
                    attempt["host_started"],
                    read_only=False,
                    provider=provider,
                    open_settle_s=0.0 if is_mock else 1.5,
                    allow_live_pid=allow_live_pid,
                )
                journal.log(
                    "open_isolated_copy",
                    duration_ms=round((time.monotonic_ns() - _open_t0) / 1e6, 4),
                    work_dwg=work_path.name,
                )

                def idle() -> None:
                    live_bridge.wait_idle(app)

                try:
                    def _native_read():
                        snap = reader_cb(app, doc, work_path, stable, "before")
                        once_json(job_dir / "before.json", snap)
                        return snap

                    before = ledger.run_stage("native_read", _native_read)
                    journal.log("native_read", ok=True)

                    def _write():
                        nonlocal side_effects_started
                        side_effects_started = True
                        reg.transition_state(
                            request_id=request_id,
                            semantic_intent_sha256=intent_sha,
                            new_state="consumed_with_side_effects",
                            side_effects_started=True,
                            detail={"phase": "write"},
                        )
                        changes = apply_fn(app, doc, work_path, stable, idle, journal.log)
                        changed = reader_cb(app, doc, work_path, stable, "changed")
                        once_json(job_dir / "changed.json", changed)
                        return changes, changed

                    changes, changed = ledger.run_stage("write", _write)
                    journal.log("write", changes=len(changes))

                    # P0-01: Enforce scope/ceilings AND pre-save zero-drift BEFORE save_and_confirm!
                    eff_expected = bound_expected_changes
                    if eff_expected is None and reopen_path_fn is None and isinstance(changes, list):
                        eff_expected = [
                            c
                            for c in changes
                            if isinstance(c, dict) and "handle" in c and "field" in c and "after" in c
                        ]
                    if frozen_scopes is not None and isinstance(changes, list):
                        field_changes = [
                            c for c in changes if isinstance(c, dict) and "handle" in c and "field" in c
                        ]
                        if field_changes:
                            modifier.validate_authorized_scopes(frozen_scopes, field_changes)

                    eff_allowed_changed: set[str] = (
                        set(plan_changed_ceiling)
                        if plan_changed_ceiling is not None
                        else {handle(h) for h in (allowed_changed_handles or ())}
                    )
                    eff_allowed_removed: set[str] = (
                        set(plan_removed_ceiling)
                        if plan_removed_ceiling is not None
                        else {handle(h) for h in (allowed_removed_handles or ())}
                    )
                    if plan_changed_ceiling is not None and isinstance(changes, list):
                        for c in changes:
                            if not isinstance(c, dict):
                                continue
                            if "handle" in c:
                                ch_h = handle(c["handle"])
                                require(ch_h in plan_changed_ceiling, f"写阶段返回值含超范围目标句柄: {ch_h}")
                            for tc in c.get("text_edits_applied") or []:
                                if isinstance(tc, dict) and "handle" in tc:
                                    tc_h = handle(tc["handle"])
                                    require(tc_h in plan_changed_ceiling, f"写阶段改字返回值含超范围句柄: {tc_h}")
                    if plan_removed_ceiling is not None and isinstance(changes, list):
                        for c in changes:
                            if not isinstance(c, dict):
                                continue
                            for k_rem in ("removed_handles", "purged_handles"):
                                for rh in c.get(k_rem, []) or []:
                                    r_h = handle(rh)
                                    require(r_h in plan_removed_ceiling, f"写阶段返回值含超范围删除句柄: {r_h}")
                    if plan_changed_ceiling is None and plan_removed_ceiling is None and isinstance(changes, list):
                        for c in changes:
                            if not isinstance(c, dict):
                                continue
                            if "handle" in c:
                                eff_allowed_changed.add(handle(c["handle"]))
                            if "fcu" in c:
                                eff_allowed_changed.add(handle(c["fcu"]))
                            if isinstance(c.get("stretch"), dict):
                                for sh in c["stretch"].get("cross", []):
                                    eff_allowed_changed.add(handle(sh))
                            for k_list in ("moved_handles", "changed_handles"):
                                for mh in c.get(k_list, []) or []:
                                    eff_allowed_changed.add(handle(mh))
                            for k_rem in ("removed_handles", "purged_handles"):
                                for rh in c.get(k_rem, []) or []:
                                    eff_allowed_removed.add(handle(rh))

                    if reopen_path_fn is None and check_untargeted_unchanged:
                        _verify_live_reopen_integrity(
                            before,
                            changed,
                            expected_changes=eff_expected,
                            allowed_changed_handles=eff_allowed_changed,
                            allowed_removed_handles=eff_allowed_removed,
                            com_values_equal_fn=live_bridge._com_values_equal,
                            check_untargeted_unchanged=True,
                            allow_new_entities=allow_new_entities,
                            require_texts=require_texts_flag,
                            parametric_geometry_handles=plan_pg_handles,
                            links_only_handles=plan_links_only,
                            allow_links_on_expected_handles=plan_allow_links_expected,
                            relink_swap_rules=plan_relink_rules,
                            water_fitting_recreation_shift=plan_wf_shift,
                        )
                    elif plan_removed_ceiling is not None and isinstance(before, dict) and isinstance(changed, dict):
                        before_hvac = {handle(k) for k in (before.get("air") or {}) if k != "broken_air_links"} | {
                            handle(k) for k in (before.get("water") or {})
                        }
                        changed_hvac = {handle(k) for k in (changed.get("air") or {}) if k != "broken_air_links"} | {
                            handle(k) for k in (changed.get("water") or {})
                        }
                        unauth_del = sorted((before_hvac - changed_hvac) - plan_removed_ceiling)
                        require(not unauth_del, f"保存前复核发现超范围删除受保护/保留对象: {unauth_del[:10]}")

                    def _save():
                        new_sha = live_bridge.save_and_confirm(app, doc, work_path, attempt["source_sha256"], stable)
                        live_bridge.close_verified(app, doc, work_path, new_sha, stable, read_only=False)
                        return new_sha

                    saved_sha = ledger.run_stage("save", _save)
                    journal.log("save", sha256=saved_sha)
                finally:
                    # Per G03/H14 rules, on failure DO NOT blind close!
                    pass

                reopen_target = work_path
                reopen_sha = saved_sha
                if reopen_path_fn is not None:
                    reopen_target = Path(reopen_path_fn(app, work_path, attempt["pid"], attempt["host_started"]))
                    check_regular_file(reopen_target)
                    reopen_sha = sha256_file(reopen_target)
                    require(reopen_sha != attempt["source_sha256"], "重建后的目标图纸与源图摘要相同")

                ro_state: dict[str, Any] = {
                    "doc": None,
                    "stable": None,
                    "closed": False,
                    "initial_dbmod": 0,
                    "tracker": None,
                    "dbmod_attribution": None,
                }
                is_water_sel = (
                    expected_selection.get("mode") in ("dual_system", "dual_semantic")
                    or expected_selection.get("discipline") == "water"
                )

                def _reopen():
                    if not is_mock:
                        require(is_binary_ac1032_dwg(reopen_target), "重开目标文件非真实二进制 AC1032 DWG")
                    ro_doc_local, ro_stable_local, ro_init_dbmod = live_bridge.reopen_readonly(
                        app,
                        reopen_target,
                        reopen_sha,
                        attempt["pid"],
                        attempt["host_started"],
                        provider=provider,
                        open_settle_s=0.0 if is_mock else 1.2,
                        allow_live_pid=allow_live_pid,
                    )
                    ro_state["doc"] = ro_doc_local
                    ro_state["stable"] = ro_stable_local
                    ro_state["initial_dbmod"] = ro_init_dbmod
                    ro_full_name = str(live_bridge.wait_read(lambda: ro_doc_local.FullName, 6.0))
                    ro_tracker = SegmentedDbmodTracker(
                        doc_fullname=ro_full_name,
                        read_only=True,
                        initial_dbmod=ro_init_dbmod,
                        initial_disk_sha=reopen_sha,
                        expected_phase_bits={"selection": {4, 8, 16}},
                        allow_readonly_water_xtxz_bit1_phases=({"selection"} if is_water_sel else None),
                    )
                    ro_state["tracker"] = ro_tracker
                    ro_tracker.begin_phase(
                        "reopen_read",
                        dbmod_before=int(live_bridge.wait_read(lambda: ro_doc_local.GetVariable("DBMOD"), 6.0)),
                        disk_sha_before=sha256_file(reopen_target),
                        doc_fullname=str(live_bridge.wait_read(lambda: ro_doc_local.FullName, 6.0)),
                        read_only=bool(live_bridge.wait_read(lambda: ro_doc_local.ReadOnly, 6.0)),
                        cmdnames=str(live_bridge.wait_read(lambda: ro_doc_local.GetVariable("CMDNAMES"), 6.0)),
                        cmdactive=int(live_bridge.wait_read(lambda: ro_doc_local.GetVariable("CMDACTIVE"), 6.0)),
                    )
                    reopened = reader_cb(app, ro_doc_local, reopen_target, ro_stable_local, "reopened")
                    ro_tracker.end_phase(
                        "reopen_read",
                        dbmod_after=int(live_bridge.wait_read(lambda: ro_doc_local.GetVariable("DBMOD"), 6.0)),
                        disk_sha_after=sha256_file(reopen_target),
                        doc_fullname=str(live_bridge.wait_read(lambda: ro_doc_local.FullName, 6.0)),
                        read_only=bool(live_bridge.wait_read(lambda: ro_doc_local.ReadOnly, 6.0)),
                        cmdnames=str(live_bridge.wait_read(lambda: ro_doc_local.GetVariable("CMDNAMES"), 6.0)),
                        cmdactive=int(live_bridge.wait_read(lambda: ro_doc_local.GetVariable("CMDACTIVE"), 6.0)),
                    )
                    once_json(job_dir / "reopened.json", reopened)
                    check_regular_file(source_path)
                    if sha256_file(source_path) != attempt["source_sha256"]:
                        raise RuntimeError("重开复核发现源图纸文件被篡改，拒绝验收")
                    reopen_audit = _verify_live_reopen_integrity(
                        before,
                        reopened,
                        expected_changes=eff_expected,
                        allowed_changed_handles=eff_allowed_changed,
                        allowed_removed_handles=eff_allowed_removed,
                        com_values_equal_fn=live_bridge._com_values_equal,
                        check_untargeted_unchanged=check_untargeted_unchanged and reopen_path_fn is None,
                        allow_new_entities=allow_new_entities,
                        require_texts=require_texts_flag,
                        parametric_geometry_handles=plan_pg_handles,
                        links_only_handles=plan_links_only,
                        allow_links_on_expected_handles=plan_allow_links_expected,
                        relink_swap_rules=plan_relink_rules,
                        water_fitting_recreation_shift=plan_wf_shift,
                    )
                    if verify_reopen_fn is not None:
                        extra_audit = verify_reopen_fn(before, reopened)
                        if isinstance(extra_audit, dict):
                            reopen_audit["custom"] = extra_audit
                    return ro_doc_local, ro_stable_local, reopened, reopen_audit

                try:
                    ro_doc, ro_stable, reopened, reopen_audit = ledger.run_stage("reopen", _reopen)
                    journal.log("reopen", ok=True, **reopen_audit)

                    def _selection():
                        tracker: SegmentedDbmodTracker = ro_state["tracker"]
                        tracker.begin_phase(
                            "selection",
                            dbmod_before=int(live_bridge.wait_read(lambda: ro_doc.GetVariable("DBMOD"), 6.0)),
                            disk_sha_before=sha256_file(reopen_target),
                            doc_fullname=str(live_bridge.wait_read(lambda: ro_doc.FullName, 6.0)),
                            read_only=bool(live_bridge.wait_read(lambda: ro_doc.ReadOnly, 6.0)),
                            cmdnames=str(live_bridge.wait_read(lambda: ro_doc.GetVariable("CMDNAMES"), 6.0)),
                            cmdactive=int(live_bridge.wait_read(lambda: ro_doc.GetVariable("CMDACTIVE"), 6.0)),
                        )
                        sel = select_fn(app, ro_doc, reopen_target, ro_stable)
                        sel_audit = verify_selection_contract(sel, expected_selection, reopened)
                        db_after_sel = int(live_bridge.wait_read(lambda: ro_doc.GetVariable("DBMOD"), 6.0))
                        sha_after_sel = sha256_file(reopen_target)
                        water_proof: dict[str, Any] | None = None
                        if is_water_sel and (db_after_sel & 1) and not (ro_state["initial_dbmod"] & 1):
                            if expected_selection.get("mode") == "dual_semantic":
                                if isinstance(sel.get("zones"), dict):
                                    z_w = [zv.get("water") for zv in sel["zones"].values() if isinstance(zv, dict)]
                                    water_xtxz_ok = bool(z_w) and all(
                                        isinstance(sw, dict)
                                        and sw.get("discipline") == "water"
                                        and int(sw.get("count", 0)) > 0
                                        and "所选系统无连接错误。" in str(sw.get("prompt", ""))
                                        for sw in z_w
                                    )
                                else:
                                    sel_w = sel.get("water")
                                    water_xtxz_ok = (
                                        isinstance(sel_w, dict)
                                        and sel_w.get("discipline") == "water"
                                        and int(sel_w.get("count", 0)) > 0
                                        and "所选系统无连接错误。" in str(sel_w.get("prompt", ""))
                                    )
                            else:
                                sel_w = sel.get("water") if expected_selection.get("mode") == "dual_system" else sel
                                water_xtxz_ok = (
                                    isinstance(sel_w, dict)
                                    and sel_w.get("discipline") == "water"
                                    and int(sel_w.get("count", 0)) > 0
                                    and "所选系统无连接错误。" in str(sel_w.get("prompt", ""))
                                )
                            if not is_mock:
                                post_w = live_bridge.scan_native_water(
                                    app,
                                    ro_doc,
                                    reopen_target,
                                    read_only=True,
                                    tag="post-sel-water-proof",
                                    stable=ro_stable,
                                )
                            else:
                                post_w = (
                                    reader_cb(app, ro_doc, reopen_target, ro_stable, "post-sel-water-proof") or {}
                                ).get("water") or {}
                            reop_w = reopened.get("water") or {}
                            unexpected_diffs, benign_toggles = _water_xtxz_entity_diffs(reop_w, post_w)
                            sha_after_proof = sha256_file(reopen_target)
                            db_after_sel = int(live_bridge.wait_read(lambda: ro_doc.GetVariable("DBMOD"), 6.0))
                            water_proof = {
                                "water_xtxz_executed": water_xtxz_ok,
                                "disk_sha_unchanged": (sha_after_sel == reopen_sha == sha_after_proof),
                                "water_geometry_and_props_unchanged": (len(unexpected_diffs) == 0),
                                "unexpected_entity_diffs": unexpected_diffs,
                                "benign_riser_layer_toggles": benign_toggles,
                                "checked_water_count": len(post_w),
                                "dbmod_after": db_after_sel,
                            }
                        tracker.end_phase(
                            "selection",
                            dbmod_after=db_after_sel,
                            disk_sha_after=sha256_file(reopen_target),
                            doc_fullname=str(live_bridge.wait_read(lambda: ro_doc.FullName, 6.0)),
                            read_only=bool(live_bridge.wait_read(lambda: ro_doc.ReadOnly, 6.0)),
                            cmdnames=str(live_bridge.wait_read(lambda: ro_doc.GetVariable("CMDNAMES"), 6.0)),
                            cmdactive=int(live_bridge.wait_read(lambda: ro_doc.GetVariable("CMDACTIVE"), 6.0)),
                            water_xtxz_bit1_proof=water_proof,
                        )
                        live_bridge.close_verified(
                            app,
                            ro_doc,
                            reopen_target,
                            reopen_sha,
                            ro_stable,
                            read_only=True,
                            initial_dbmod=ro_state["initial_dbmod"],
                            dbmod_ledger=tracker,
                        )
                        ro_state["dbmod_attribution"] = tracker.last_verified_summary
                        ro_state["closed"] = True
                        return sel, sel_audit

                    sel, sel_audit = ledger.run_stage("selection", _selection)
                    journal.log("selection", ok=True, mode=sel_audit["mode"])
                finally:
                    # Per G03/H14/D01 rules, on failure NEVER silently blind-close ro_doc!
                    pass

        with reopen_target.open("rb") as src, result_path.open("xb") as dst:
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())

        check_regular_file(source_path)
        require(sha256_file(source_path) == attempt["source_sha256"], "落盘前源图纸文件发生变更")
        binary_ac1032_ok = (not is_mock) and is_binary_ac1032_dwg(result_path)

        timing = ledger.summary()
        receipt = {
            "status": "mock_com_test_passed" if is_mock else "verified_copy",
            "execution_mode": exec_mode,
            "test_passed": True,
            "mock_com_harness": is_mock,
            "live_cad_verified": not is_mock,
            "verified_output": (not is_mock) and binary_ac1032_ok,
            "work_copy_eligible": (not is_mock) and binary_ac1032_ok,
            "deliverable_eligible": False,
            "native_delivery": "unverified",
            "runtime_id": info.get("runtime_id"),
            "binary_ac1032_verified": binary_ac1032_ok,
            "license_category": info.get("license_category"),
            "license_status": info["license_status"],
            "license_verified": info["license_verified"],
            "negative_signal_detected": info["negative_signal_detected"],
            "corroborated_official_trial": info.get("corroborated_official_trial", False),
            "evaluation_only": info["license_status"] in ("valid_official_trial", "valid_educational"),
            "educational_only": info["license_status"] == "valid_educational",
            "commercial_deliverable_allowed": (
                info["license_status"] not in ("valid_official_trial", "valid_educational")
                and bool(info.get("license_verified"))
            ),
            "license_basis": info["license_basis"],
            "license_declaration_summary": info.get("license_declaration_summary"),
            "job_id": job_dir.name,
            "request_id": request_id,
            "plan_sha256": attempt["plan_sha256"],
            "source_sha256": attempt["source_sha256"],
            "source_unchanged": True,
            "result_sha256": sha256_file(result_path),
            "changes": changes,
            "reopen_audit": reopen_audit,
            "selection": sel,
            "selection_audit": sel_audit,
            "dbmod_attribution": ro_state["dbmod_attribution"],
            "timing": timing,
            "baseline_intact": verify_baseline_recovery(job_dir)["baseline_intact"],
        }
        grant_binding = _staged_review.get("grant_binding")
        if grant_binding and not is_mock:
            from workspace_auth import require_project
            grant = require_project(source=source_path, binding=grant_binding, native=True)
            require(grant.runtime_id == info["runtime_id"], "项目宿主组合变化")
            receipt["project_output"] = str(Path(grant.output) / (job_dir.name + ".dwg"))
        receipt_path = job_dir / "receipt.json"
        once_json(receipt_path, receipt)
        if not is_mock:
            try:
                validate_formal_deliverable(receipt, result_path, job_dir=job_dir)
                if grant_binding:
                    from workspace_auth import export_verified
                    export_verified(source_path, job_dir, grant_binding, receipt["result_sha256"], native=True)
            except Exception:
                rejected_path = job_dir / "rejected_receipt.json"
                if receipt_path.exists() and not rejected_path.exists():
                    os.replace(receipt_path, rejected_path)
                raise
        reg.transition_state(
            request_id=request_id,
            semantic_intent_sha256=intent_sha,
            new_state="consumed_terminal",
            verified=True,
            side_effects_started=side_effects_started,
            detail={"result_sha256": receipt["result_sha256"], "status": receipt["status"]},
        )
        journal.log("complete", result_sha256=receipt["result_sha256"], status=receipt["status"])
        return receipt
    except Exception as exc:
        reg.transition_state(
            request_id=request_id,
            semantic_intent_sha256=intent_sha,
            new_state="unknown_interrupted",
            verified=False,
            side_effects_started=side_effects_started,
            detail={
                "error": type(exc).__name__,
                "reason": str(exc)[:180],
                "side_effect_outcome_unknown": isinstance(exc, live_bridge.SideEffectOutcomeUnknownError),
            },
        )
        journal.log("stopped", error=type(exc).__name__, reason=str(exc)[:180])
        _record_pre_failure(job_dir, exec_mode, type(exc).__name__, str(exc), ledger)
        raise
    finally:
        journal.close()


def run_fault_injection_suite(scratch_root: Path) -> dict[str, Any]:
    """Run all 6 mandatory G03 fault injection scenarios on SimHost (test-only; deliverable_eligible=False)."""
    sample_dwg = scratch_root / "sample_source.dwg"
    sample_payload = {
        "format": "T30_NATIVE_SIM_DWG_V1",
        "version": "AC1032",
        "units": "Millimeters",
        "objects": {
            "100": {
                "handle": "100",
                "dxf_class": "TCH_DBHVACDUCT",
                "object_name": "TDbHvacDuct",
                "layer": "DUCT-送风管",
                "kind": "duct",
                "fields": {"RUNTIME": 1, "R2": 500.0, "R3": 200.0, "R27": 1800.0, "S3": "送风", "S18": "SF"},
                "geometry": {"START": [4000.0, 7000.0, 3000.0], "END": [8000.0, 7000.0, 3000.0]},
                "ports": {},
            }
        },
    }
    save_sim_dwg(sample_dwg, sample_payload)

    def _mutate(doc):
        doc.set_field("100", "fields.R27", 2000.0)
        return [{"handle": "100", "field": "fields.R27", "before": 1800.0, "after": 2000.0}]

    results: dict[str, Any] = {}

    def _prepare(name: str, host: SimHost):
        case_root = scratch_root / f"case-{name}"
        case_root.mkdir(parents=True, exist_ok=True)
        jdir = case_root / f"job-{name}"
        st = ExecutionGate.stage_plan(
            jdir,
            sample_dwg,
            {"target": "100", "flow": 2000.0},
            confirmation=CONFIRM_PREPARE,
            user_prepare_confirm=True,
        )
        ch = ExecutionGate.issue_challenge(
            jdir,
            st["review_sha256"],
            host.pid,
            host,
            provider=host.snapshot_provider(),
            expected_plan_sha256=st["plan_sha256"],
        )
        return jdir, st, ch

    # 1. Timeout fault
    h1 = SimHost(pid=99101)
    h1.inject_fault("timeout_on", "write")
    j1, st1, ch1 = _prepare("timeout", h1)
    caught1 = False
    try:
        execute_controlled_transaction(
            j1, "req-timeout-001", st1["review_sha256"], h1.pid, ch1["fresh_challenge"], ch1["challenge_sha256"], CONFIRM_EXECUTE, h1, _mutate, expected_plan_sha256=st1["plan_sha256"]
        )
    except TimeoutError:
        caught1 = True
    rec1 = verify_baseline_recovery(j1, scratch_root / "rec-timeout")
    diag1 = diagnose_job(j1)
    require(caught1 and h1.write_operations_count == 0 and not diag1["may_retry"] and rec1["baseline_intact"], "timeout fault failed")
    results["timeout"] = {"rejected": True, "writes": h1.write_operations_count, "may_retry": diag1["may_retry"], "recovery": rec1}

    # 2. Duplicate request fault
    h2 = SimHost(pid=99102)
    j2, st2, ch2 = _prepare("duplicate", h2)
    r2_first = execute_controlled_transaction(
        j2, "req-dup-001", st2["review_sha256"], h2.pid, ch2["fresh_challenge"], ch2["challenge_sha256"], CONFIRM_EXECUTE, h2, _mutate, expected_plan_sha256=st2["plan_sha256"]
    )
    dup_blocked = False
    try:
        execute_controlled_transaction(
            j2, "req-dup-002", st2["review_sha256"], h2.pid, ch2["fresh_challenge"], ch2["challenge_sha256"], CONFIRM_EXECUTE, h2, _mutate, expected_plan_sha256=st2["plan_sha256"]
        )
    except ValueError:
        dup_blocked = True
    rec2 = verify_baseline_recovery(j2, scratch_root / "rec-duplicate")
    require(
        dup_blocked
        and h2.write_operations_count == 1
        and r2_first["test_passed"]
        and r2_first["status"] == "simulated_test_passed"
        and r2_first["verified_output"] is False
        and r2_first["deliverable_eligible"] is False
        and rec2["baseline_intact"],
        "duplicate fault failed",
    )
    results["duplicate_request"] = {"second_rejected": True, "writes": h2.write_operations_count, "recovery": rec2}

    # 3. Host PID switch fault
    h3 = SimHost(pid=99103)
    h3.inject_fault("pid_switch_on", "write")
    j3, st3, ch3 = _prepare("pid-switch", h3)
    pid_caught = False
    try:
        execute_controlled_transaction(
            j3, "req-pid-001", st3["review_sha256"], h3.pid, ch3["fresh_challenge"], ch3["challenge_sha256"], CONFIRM_EXECUTE, h3, _mutate, expected_plan_sha256=st3["plan_sha256"]
        )
    except ValueError:
        pid_caught = True
    rec3 = verify_baseline_recovery(j3, scratch_root / "rec-pid")
    require(pid_caught and h3.write_operations_count == 0 and rec3["baseline_intact"], "pid switch fault failed")
    results["host_pid_switch"] = {"rejected": True, "writes": h3.write_operations_count, "recovery": rec3}

    # 4. Document switch fault
    h4 = SimHost(pid=99104)
    h4.inject_fault("doc_switch_on", "write")
    j4, st4, ch4 = _prepare("doc-switch", h4)
    doc_caught = False
    try:
        execute_controlled_transaction(
            j4, "req-doc-001", st4["review_sha256"], h4.pid, ch4["fresh_challenge"], ch4["challenge_sha256"], CONFIRM_EXECUTE, h4, _mutate, expected_plan_sha256=st4["plan_sha256"]
        )
    except ValueError:
        doc_caught = True
    rec4 = verify_baseline_recovery(j4, scratch_root / "rec-doc")
    require(doc_caught and h4.write_operations_count == 0 and rec4["baseline_intact"], "doc switch fault failed")
    results["doc_switch"] = {"rejected": True, "writes": h4.write_operations_count, "recovery": rec4}

    # 5. Unsaved doc fault
    h5 = SimHost(pid=99105)
    h5.inject_fault("unsaved_on_open", True)
    j5, st5, ch5 = _prepare("unsaved-doc", h5)
    unsaved_caught = False
    try:
        execute_controlled_transaction(
            j5, "req-unsaved-001", st5["review_sha256"], h5.pid, ch5["fresh_challenge"], ch5["challenge_sha256"], CONFIRM_EXECUTE, h5, _mutate, expected_plan_sha256=st5["plan_sha256"]
        )
    except ValueError:
        unsaved_caught = True
    rec5 = verify_baseline_recovery(j5, scratch_root / "rec-unsaved")
    require(unsaved_caught and h5.write_operations_count == 0 and rec5["baseline_intact"], "unsaved doc fault failed")
    results["unsaved_doc"] = {"rejected": True, "writes": h5.write_operations_count, "recovery": rec5}

    # 6. Post-write dropped response fault
    h6 = SimHost(pid=99106)
    j6, st6, ch6 = _prepare("drop-resp", h6)

    def _drop_after_save():
        raise ConnectionError("模拟写后响应丢失")

    drop_caught = False
    try:
        execute_controlled_transaction(
            j6,
            "req-drop-001",
            st6["review_sha256"],
            h6.pid,
            ch6["fresh_challenge"],
            ch6["challenge_sha256"],
            CONFIRM_EXECUTE,
            h6,
            _mutate,
            expected_plan_sha256=st6["plan_sha256"],
            post_write_drop_hook=_drop_after_save,
        )
    except ConnectionError:
        drop_caught = True
    retry_blocked = False
    try:
        execute_controlled_transaction(
            j6, "req-drop-002", st6["review_sha256"], h6.pid, ch6["fresh_challenge"], ch6["challenge_sha256"], CONFIRM_EXECUTE, h6, _mutate, expected_plan_sha256=st6["plan_sha256"]
        )
    except ValueError:
        retry_blocked = True
    diag6 = diagnose_job(j6)
    rec6 = verify_baseline_recovery(j6, scratch_root / "rec-drop")
    require(
        drop_caught
        and retry_blocked
        and h6.write_operations_count == 1
        and h6.save_operations_count == 1
        and not diag6["may_retry"]
        and rec6["baseline_intact"],
        "post-write drop fault failed",
    )
    results["post_write_dropped_response"] = {
        "dropped_caught": True,
        "retry_blocked": True,
        "writes": h6.write_operations_count,
        "saves": h6.save_operations_count,
        "may_retry": diag6["may_retry"],
        "recovery": rec6,
    }

    return {
        "all_passed": True,
        "execution_mode": "simulated_host",
        "deliverable_eligible": False,
        "live_cad_verified": False,
        "fault_count": 6,
        "faults": results,
    }
