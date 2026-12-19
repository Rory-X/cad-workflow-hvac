"""Source, SHA-256, version, lock, and path boundary guard for t30_locator."""

from pathlib import Path
import os
from eng import BASE, require
from t30_local import model
from t30_local.model import ALIASES, valid_hash
from t30_engine.versions import ALIAS
from t30_resave import store as resave_store


def guard(source, expected_sha256, *, expected_version=None):
    """Verify v1.18.0 parent pins, source path boundary, lock absence, and exact SHA-256."""
    from . import reader

    reader.require_parent()
    valid_hash(expected_sha256)
    require(
        type(source) is str and 0 < len(source) < 500 and not any(ord(c) < 32 for c in source),
        "需要具体图纸路径或已登记别名",
    )
    p = Path(source)
    blocked_prefixes = ("branch-", "stretch-", "project-", "local-")

    def screened(q):
        return not any(part in (".", "..") or part.lower().startswith(blocked_prefixes) for part in q.parts)

    require(
        screened(p)
        and (
            source in ALIASES
            or source in ALIAS
            or any(p.is_relative_to(BASE / k) for k in ("inbox", "runs"))
        ),
        "仅限登记别名、已归档样本或获准的 inbox/runs 独立副本",
    )
    path = resave_store.stamp(source, expected_sha256)
    require(
        screened(path)
        and (source in ALIASES or source in ALIAS or path == p)
        and not any(os.path.lexists(path.with_suffix(x)) for x in (".dwl", ".dwl2")),
        "工作区路径、指纹或 CAD 文件锁不符",
    )
    if expected_version is not None:
        require(
            type(expected_version) is str and expected_version in ("AC1015", "AC1018", "AC1021", "AC1032"),
            "未知期望版本：" + str(expected_version),
        )
    return path


def verify_version(actual_version, expected_version):
    """Reject version mismatches explicitly."""
    if expected_version is not None:
        require(
            actual_version == expected_version,
            f"版本不匹配：期望 {expected_version}，实测 {actual_version}",
        )


def verify_page_bounds(offset, limit):
    require(
        type(offset) is int and 0 <= offset <= 150000 and type(limit) is int and 1 <= limit <= 36,
        "分页范围超限（offset 0..150000，limit 1..36）",
    )


def paged(rows, offset, limit):
    verify_page_bounds(offset, limit)
    require((not rows and offset == 0) or 0 <= offset < len(rows), "分页起点超界")
    return dict(
        matched=len(rows),
        items=rows[offset : offset + limit],
        next_offset=offset + limit if offset + limit < len(rows) else None,
        ordered_set_sha256=model.fingerprint(rows),
    )
