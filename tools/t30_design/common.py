"""Shared validation, traceability envelope, and deterministic fingerprinting for G09."""

import hashlib
import json
import math
import re
from typing import Any

from eng import require


def fingerprint(data: Any) -> str:
    """Return canonical SHA-256 hex digest for JSON-serializable data."""
    blob = json.dumps(
        data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf8")
    return hashlib.sha256(blob).hexdigest()


def short_id(value: Any, desc: str = "标识") -> str:
    """Validate short provenance/basis identifier."""
    require(
        isinstance(value, str)
        and bool(re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fff_][A-Za-z0-9\u4e00-\u9fff_.:/-]{0,63}", value)),
        f"{desc}须为非空短标识",
    )
    return value


def num(v: Any, name: str, lo: float = 0.0, hi: float = 1e7, allow_zero: bool = False) -> float:
    """Validate finite numeric value within [lo, hi] or (lo, hi]."""
    require(
        type(v) in (int, float)
        and math.isfinite(v)
        and (v >= lo if allow_zero else v > lo)
        and v <= hi,
        f"数值范围错误：{name}",
    )
    return float(v)


def closed_keys(obj: Any, required_keys: list[str], optional_keys: list[str] | None = None) -> dict:
    """Validate dictionary has all required keys and no unexpected keys."""
    require(isinstance(obj, dict), "输入必须为对象")
    req = set(required_keys)
    opt = set(optional_keys or [])
    keys = set(obj.keys())
    missing = sorted(req - keys)
    extra = sorted(keys - (req | opt))
    require(not missing, f"缺少必填字段：{missing}")
    require(not extra, f"存在未定义字段：{extra}")
    return obj


def envelope(
    *,
    category: str,
    status: str,
    formula: str,
    input_source: Any,
    units: dict[str, str],
    tolerance: str,
    result: dict[str, Any],
    missing: list[str] | None = None,
    issues: list[str] | None = None,
    scope: str = "",
) -> dict[str, Any]:
    """Build a uniform traceable calculation output envelope."""
    payload = {
        "category": category,
        "status": status,
        "formula": formula,
        "input_source": input_source,
        "units": units,
        "tolerance": tolerance,
        "missing": list(missing or []),
        "issues": list(issues or []),
        "result": result,
        "can_write": False,
        "engineering_clearance": False,
        "scope": scope,
    }
    payload["result_sha256"] = fingerprint(payload)
    return payload
