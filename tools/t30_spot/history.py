"""Historical T30 re-open evidence. Never infer this from a matching handle in a new project."""

from eng import BASE, require
from hvac_stage.store import regular, sha, decode
from . import plan, assess

ROOT = BASE / "validation/t30_h13/20261213-verified/证据"
PAIRS = {
    "h13-02": (
        "ccfbe4ab36d1f04899608d0e9832035f41d928df14eae04429a27ebf3b6f7d1d",
        "6454ebe3ea7020f20779ac3632a766611119d69f299a2f2b0de291c16898c219",
    ),
    "h13-03": (
        "5456a5f85772e947cf350478c33b1e4950a3508583acca543847bacd62955069",
        "b5df9dce8bb5c061e589373e7cee225c6db6cec8716a028a41f32dbcbd001c5c",
    ),
    "h13-04": (
        "8bd1b717230c70209aebe3f0f336463f961bc7563180358a960b7828cdee238f",
        "003d48d4ca8ce6ff9f1ace13e0776e25bb6ad5dafddefc6b5e61c11964d1d301",
    ),
}


def load(source, key):
    require(source in PAIRS, "只允许三份已有独立重开帧的历史试件")
    rec, obs = PAIRS[source]
    p = ROOT / source[-2:]
    r = regular(p / "receipt.json")
    f = regular(p / "reopened.json")
    require(sha(r) == rec and sha(f) == obs, "归档文件变更")
    meta = decode(r)
    data = decode(f)
    require(
        meta["verified_output"] is True
        and meta["result_sha256"] == key
        and sha(r) == rec
        and sha(f) == obs,
        "历史回读与图纸指纹不符",
    )
    return data


def replay(source, key, handles, digest):
    frame = load(source, key)
    batch = plan.resolve(source, key, handles, digest)
    observed = {}
    for h, r in batch.rows.items():
        require(h in frame, "历史帧未覆盖 " + h)
        o = frame[h]
        slots = None if r["kind"] in assess.WATER else sorted(o["ports"])
        observed[h] = {
            k: o[k]
            for k in ("handle", "dxf_class", "object_name", "layer", "kind", "fields", "geometry")
        } | dict(port_slots=slots)
    result = assess.report(batch, observed, "archived_reopen")
    plan.guard(source, key)
    require(frame == load(source, key), "试件证据已变")
    return result
