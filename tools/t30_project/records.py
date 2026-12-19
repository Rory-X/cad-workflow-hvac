"""Hash every AC1032 entity read by the pinned reader, including off-model blocks. No writes or UI."""

from pathlib import Path
from functools import lru_cache
import re
from eng import require
from localcad import SHELL
from hvac_stage.store import sha, regular, run_locked
from t30_local import model
from t30_disk import store

SCRIPT = Path(__file__).resolve().with_name("guard.ps1")
GUARD_SHA = "c1763f6cc3c09008d15a0505d6eaa99d5f8e8bed9d19f5e431a185e7b3a95da5"
EXTERNAL = (
    "external_blocks",
    "external_content",
    "external_dictionary",
    "image_definitions",
    "pdf_definitions",
    "other_proxy",
    "off_model_native",
)


@lru_cache(maxsize=3)
def _records(path, key):
    v = run_locked(
        [
            str(SHELL),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(SCRIPT),
            "-Drawing",
            str(path),
            "-Fingerprint",
            key,
        ],
        seconds=185,
    )
    require(
        v["sha256"] == key and v["version"] == "AC1032" and v["units"] == "Millimeters",
        "不是预期的毫米存储版次",
    )
    require(
        len(v["signatures"]) == v["total_scanned"] == sum(b[3] for b in v["blocks"])
        and 0 < v["top"] <= v["total_scanned"] <= 400000,
        "实体数量不符",
    )
    require(
        all(
            re.fullmatch(r"[A-F0-9]{1,16}", h)
            and re.fullmatch(r"[0-9A-F]{1,16}:[0-9]+:[0-9]+:[0-9a-f]{64}", sig)
            for h, sig in v["signatures"].items()
        ),
        "记录签名结构不符",
    )
    require(
        len(set(k[0] for k in v["layers"])) == len(v["layers"])
        and len(set(k[0] for k in v["blocks"])) == len(v["blocks"]),
        "重复块或图层",
    )
    v["layers"].sort()
    v["blocks"].sort()
    v["structure_sha256"] = model.fingerprint(
        {k: d for k, d in v.items() if k not in ("signatures", "sha256")}
    )
    v["records_sha256"] = model.fingerprint(v["signatures"])
    return v


def scan(source, key):
    model.valid_hash(key)
    p, _ = store.disk_source(source, key)
    require(sha(SCRIPT) == GUARD_SHA and sha(regular(p)) == key, "读取器或输入文件变化")
    data = _records(p, key)
    require(sha(regular(p)) == key and sha(SCRIPT) == GUARD_SHA, "读取中变化")
    return data


def describe(v):
    return dict(
        model=v["top"],
        native=v["native"],
        entities=v["total_scanned"],
        off_model=v["total_scanned"] - v["top"],
        blocks=len(v["blocks"]),
        layers=len(v["layers"]),
        outside_supported={k: v[k] for k in EXTERNAL if v[k]},
        extra_raw_only_types=v["uncovered_top"],
        records_sha256=v["records_sha256"],
        structure_sha256=v["structure_sha256"],
    )


def compare(a, b, allow):
    require(type(allow) is list and len(allow) <= 256, "允许集过大")
    ids = {model.handle(h) for h in allow}
    x, y = a["signatures"], b["signatures"]
    require(len(ids) == len(allow) and ids <= x.keys(), "重复或不存在的允许对象")
    changed = sorted(k for k in x.keys() & y.keys() if x[k] != y[k])
    added = sorted(y.keys() - x.keys())
    removed = sorted(x.keys() - y.keys())
    out = sorted(set(changed) - ids)
    missing = sorted(ids - set(changed))
    structure = a["structure_sha256"] == b["structure_sha256"]
    same_set = structure and not (added or removed or out or missing)
    return dict(
        source_sha256=a["sha256"],
        candidate_sha256=b["sha256"],
        source=describe(a),
        candidate=describe(b),
        structure_matches=structure,
        changed=changed[:100],
        changed_count=len(changed),
        unexpected=out[:100],
        unexpected_count=len(out),
        missing=missing[:100],
        missing_count=len(missing),
        added=added[:100],
        added_count=len(added),
        removed=removed[:100],
        removed_count=len(removed),
        truncated=max(map(len, (changed, added, removed, missing))) > 100,
        raw_change_set_matches=same_set,
        unchanged_entity_records=len(x) - len(removed) - len(changed),
        same_file=a["sha256"] == b["sha256"],
        can_write=False,
        scope="逐个实体记录比对：含模型、布局、块定义内已读实体；签名包括所属块、类型、引用区位置与实体数据。非全库字节等价，不含全部字典、表、附属对象及未解码实体；差异不等于属性正确。",
    )


def compare_files(source, source_sha256, candidate, candidate_sha256, allowed_handles):
    a = scan(source, source_sha256)
    b = scan(candidate, candidate_sha256)
    store.disk_source(source, source_sha256)
    return compare(a, b, allowed_handles)
