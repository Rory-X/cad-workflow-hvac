"""Ordinary (non-TCH) dimensions on XY planes. Observe, do not change the units, scale or text."""

from functools import lru_cache
from pathlib import Path
import math
import re
import statistics
from collections import Counter
from eng import require
from hvac_stage.store import sha, run_locked, closed
from localcad import SHELL
from t30_local import model
from t30_placements import store, geometry as g, issues, query as q
from . import VERSION

SCRIPT = Path(__file__).resolve().with_name("survey.ps1")
PIN = "d6c672cc27f18494a2fa1d066ccb61a2cddc045210156e2a5a5ad7c76abe397b"
BASIS = "顶层普通对齐与线性标注的平面端点和缓存文字；不是天正尺寸、视口显示或实物量测。数值比和图名不能确认物理单位、局部缩放、成图比例或自动改值。"


def guard(source, key):
    p, k = store.check(source, key)
    require(
        SCRIPT.is_file()
        and SCRIPT.resolve() == SCRIPT
        and not any(f.lstat().st_file_attributes & 1024 for f in (SCRIPT, *SCRIPT.parents))
        and sha(SCRIPT) == PIN,
        "普通标注读桥改变",
    )
    return p, k


@lru_cache(maxsize=2)
def read(p, key):
    return run_locked(
        [
            str(SHELL),
            "-NoProfile",
            "-NoLogo",
            "-NonInteractive",
            "-File",
            str(SCRIPT),
            "-Drawing",
            str(p),
            "-Fingerprint",
            key,
        ],
        seconds=155,
    )


def load(source, key):
    path, k = guard(source, key)
    w = store.load(source, key)
    raw = read(path, k)
    require(
        (w.key, w.top, w.version, w.units) == (raw["sha256"], raw["top"], raw["version"], raw["units"])
        and len(raw["dimensions"]) <= 10000
        and len(raw["outlines"]) <= 45001,
        "图形和读桥范围不符",
    )
    require(guard(source, k) == (path, k), "版次变化")
    return w, raw


def window(w, area):
    if area is None:
        return None
    if type(area) is dict and "bounds" in area:
        b = closed(area, ["bounds"])["bounds"]
        require(
            type(b) is list and len(b) == 4 and all(g.num(i) for i in b) and b[0] < b[2] and b[1] < b[3],
            "绝对范围为有限递增 [xmin,ymin,xmax,ymax]",
        )
        return dict(bounds=b, candidate_only=True)
    return issues.window(w, area)


def inside(pt, b):
    return b[0] <= pt[0] <= b[2] and b[1] <= pt[1] <= b[3]


def metric(v):
    h = v["id"]
    a, b = v["a"], v["b"]
    theta = v["angle"]
    aligned = v["class"] == "DimensionAligned"
    require(
        store.valid(h)
        and v["class"] in ("DimensionAligned", "DimensionLinear")
        and g.vector(a)
        and g.vector(b)
        and g.vector(v["normal"])
        and store.name(v["layer"])
        and (theta is None if aligned else g.num(theta, 1e4)),
        "标注端点或类型无效",
    )
    require(
        type(v["custom"]) is str
        and type(v["override"]) is type(v["hidden"]) is bool
        and type(v["display"]) is list
        and len(v["display"]) <= 6,
        "标注容器异常",
    )
    flags = []
    custom = bool(v["custom"])
    shown = None
    txt = None
    length = None
    if v["normal"] != [0, 0, 1]:
        flags.append("non_xy_normal")
    elif aligned and abs(a[2] - b[2]) > 1e-6:
        flags.append("aligned_nonplanar")
    else:
        length = (
            math.dist(a[:2], b[:2])
            if aligned
            else abs((a[0] - b[0]) * math.cos(theta) + (a[1] - b[1]) * math.sin(theta))
        )
        if length < 1e-6:
            flags.append("zero_length")
    if (
        v["override"]
        or v["format"] != "Decimal"
        or v["precision"] != 0
        or v["base_factor"] != 1
        or v["rounding"] != 0
    ):
        flags.append("style_outside_profile")
    if len(v["display"]) == 1:
        txt, string = v["display"][0]
        require(store.valid(txt) and type(string) is str, "无效缓存文本")
        match = re.fullmatch(r"(?:\\A1;)?([0-9]{1,10})", string)
        if match:
            shown = int(match[1])
    if shown is None or not v["block"]:
        flags.append("no_single_simple_text")
    if custom and (shown is None or v["custom"] != str(shown)):
        flags.append("explicit_content_unconfirmed")
    if v["hidden"]:
        flags.append("hidden")
    gap = length - shown if not flags else None
    if gap is None:
        state = "not_compared"
    elif abs(abs(gap) - 0.5) < 1e-6:
        state = "rounding_boundary"
    else:
        state = ("explicit_" if custom else "automatic_") + ("agrees" if abs(gap) < 0.5 else "differs")
    return dict(
        handle=h,
        kind="aligned" if aligned else "linear",
        style=v["style"],
        layer=v["layer"],
        cached_text_handle=txt,
        dimension_block=v["block"],
        first=a,
        second=b,
        angle_rad=theta,
        xy_length=length,
        explicit_text=custom,
        integer_display=shown,
        xy_minus_display=gap,
        ratio=length / shown if gap is not None and shown else None,
        delta_z=b[2] - a[2],
        state=state,
        flags=flags,
    )


def ledger(w, raw, area=None):
    view = window(w, area)
    dims = raw["dimensions"]
    rows = []
    seen = set()
    for v in dims:
        h = v["id"]
        require(
            h not in seen
            and h not in w.headers
            and h not in w.ins
            and h not in w.blocks
            and v["layer"] in w.layers,
            "标注身份或图层冲突",
        )
        seen.add(h)
        a = metric(v)
        p = a["first"]
        r = a["second"]
        if view and not (inside(p, view["bounds"]) and inside(r, view["bounds"])):
            continue
        a["layer_flags"] = w.layer_flags(v["layer"])
        rows.append(a)
    return view, sorted(rows, key=lambda item: store.number(item["handle"]))


def stats(rows):
    ratios = [d["ratio"] for d in rows if d["ratio"] is not None]
    return dict(
        count=len(rows),
        states=dict(Counter(r["state"] for r in rows)),
        explicit=sum(r["explicit_text"] for r in rows),
        different_z=sum(abs(r["delta_z"]) > 1e-6 for r in rows),
        ratios=len(ratios),
        median_ratio=statistics.median(ratios) if ratios else None,
    )


def audit(w, raw, area=None, filter="review", focus=None, offset=0, limit=12):
    q.paging(offset, limit)
    require(filter in ("review", "all", "explicit", "unresolved"), "筛选项无效")
    view, rows = ledger(w, raw, area)
    h = model.handle(focus) if focus is not None else None

    def match(d):
        if h and h != d["handle"]:
            return False
        if filter == "review":
            return d["state"] != "automatic_agrees" or bool(d["layer_flags"])
        if filter == "explicit":
            return d["explicit_text"]
        return filter == "all" or d["state"] in ("not_compared", "rounding_boundary")

    return dict(
        version=VERSION,
        sha256=w.key,
        units=w.units,
        measurement_header=raw["header_measurement"],
        whole_count=len(raw["dimensions"]),
        window=view,
        window_rule="both_xy_endpoints",
        summary=stats(rows),
        explicit_stats=stats([r for r in rows if r["explicit_text"]]),
        scope=BASIS,
        physical_scale_verified=False,
        can_write=False,
        ledger_sha256=model.fingerprint([w.key, view, rows]),
        filter=filter,
        **q.page([d for d in rows if match(d)], offset, limit),
    )
