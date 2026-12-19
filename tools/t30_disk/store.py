"""Read authorized file bytes only, without any property lookup in archived models."""

from pathlib import Path
from functools import lru_cache
from eng import require, BASE
from t30_local.model import resolve, valid_hash
from localcad import SHELL
from hvac_stage.store import regular, run_locked, sha
from .pins import READER_SHA, H13_FILES
from .evidence import index

SCRIPT = Path(__file__).resolve().with_name("records.ps1")


def disk_source(source, expected=None):
    require(type(source) is str and 0 < len(source) <= 499, "invalid source")
    if source in H13_FILES:
        label, ref = H13_FILES[source]
        p = regular(BASE / "validation/t30_h13/20261213-verified/DWG" / label)
        require(sha(p) == ref, "归档不符")
    else:
        p = resolve(source)
    key = sha(p)
    require(expected is None or valid_hash(expected) == key, "图纸指纹不符，请重新查询")
    return p, key


@lru_cache(maxsize=3)
def _read(p, key):
    payload = run_locked(
        [
            str(SHELL),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(SCRIPT),
            "-Drawing",
            str(p),
            "-Fingerprint",
            key,
        ],
        seconds=145,
    )
    require(payload.get("sha256") == key, "文件在读取时变化")
    return index(payload)


def load(source, expected=None):
    p, key = disk_source(source, expected)
    require(sha(SCRIPT) == READER_SHA, "磁盘接口变更")
    data = _read(p, key)
    require(data["summary"]["sha256"] == key == sha(p) and sha(SCRIPT) == READER_SHA, "读取期间发现变化")
    return data
