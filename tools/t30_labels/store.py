"""Two independent passes through one fixed reader: fields vs. common-object reactor sets."""

from pathlib import Path
from functools import lru_cache
from collections import defaultdict, Counter
from eng import BASE, require
from hvac_stage.store import regular, run_locked, sha
from localcad import SHELL
from t30_disk import store
from t30_local.model import handle, valid_hash

BRIDGE = Path(__file__).resolve().with_name("links.ps1")
BRIDGE_SHA = "4521044fc691abdfe4dbe309bdbe98684d63480064103230d707b54d5e4ca0c8"
DLL_SHA = "35dd60d4f18ac6eedf5caf70e279ec572b34548993aaf2b50c8a2bdeaa4ef1f5"
TAG = "TCH_HVACDIMENSION"
DUCT = "TCH_DBHVACDUCT"
CLASSES = {TAG, DUCT}


def valid(h):
    return handle(h) == h and not h.startswith("0")


def name(s, limit=256):
    return type(s) is str and 1 <= len(s) <= limit and not any(ord(x) < 32 for x in s)


def join(data, payload):
    """Never match by file name, number proximity or the string on the dimension."""
    s = data["summary"]
    require(
        all(s[k] == payload[k] for k in ("sha256", "version", "units", "top")),
        "多次读取的版次、单位或模型数量不同",
    )
    require(
        type(payload["items"]) is list and len(payload["items"]) <= min(25000, s["top"]),
        "模型记录数量异常",
    )
    source = data["rows"] | data["unsupported"]
    heads = {}
    ins = defaultdict(set)
    cost = 0
    for row in payload["items"]:
        require(type(row) is list and len(row) == 8, "公共头格式有误")
        h, cls, layer, flags, on, plot, raw, resolved = row
        require(
            valid(h)
            and h not in heads
            and name(cls)
            and name(layer, 512)
            and type(flags) is int
            and 0 <= flags <= 65535
            and type(on) is bool
            and type(plot) is bool,
            "公共头身份有误",
        )
        require(
            type(raw) is list
            and type(resolved) is list
            and max(len(raw), len(resolved)) <= 256
            and all(x == "0" or valid(x) for x in raw)
            and len(raw) == len(set(raw)),
            "引用集合有误",
        )
        cost += len(raw) + len(resolved)
        require(cost <= 80000, "引用过多")
        peers = {}
        for pair in resolved:
            require(
                type(pair) is list
                and len(pair) == 2
                and valid(pair[0])
                and pair[0] not in peers
                and name(pair[1]),
                "目标解析重复或格式错误",
            )
            peers[pair[0]] = pair[1]
        if h in source:
            require(
                (source[h]["dxf_class"], source[h]["layer"]) == (cls, layer), "双索引图层或类型冲突 " + h
            )
        if cls in CLASSES:
            require(h in source, "属性读取遗漏 " + h)
        issues = []
        if set(raw) != peers.keys():
            issues.append("unresolved_or_extra_peer")
        out = set(raw) | peers.keys()
        if h in out:
            issues.append("self_reference")
        for j in out:
            ins[j].add(h)
        heads[h] = dict(
            handle=h,
            dxf_class=cls,
            layer=layer,
            flags=flags,
            on=on,
            plottable=plot,
            raw_set=sorted(raw),
            resolved=dict(sorted(peers.items())),
            outgoing=sorted(out),
            issues=issues,
        )
    require(
        {h for h, t in source.items() if t["dxf_class"] in CLASSES}
        == {h for h, t in heads.items() if t["dxf_class"] in CLASSES},
        "公共头遗漏专业标注或直段",
    )
    for h, t in heads.items():
        t["incoming"] = sorted(ins[h])
        bad = t["issues"]
        for j, cls in t["resolved"].items():
            if j in heads and cls != heads[j]["dxf_class"]:
                bad.append("resolved_class_disagrees")
        if t["dxf_class"] not in CLASSES:
            continue
        if not t["incoming"] and not t["outgoing"]:
            continue
        if t["incoming"] != t["outgoing"]:
            bad.append("one_way_or_conflicting")
        if max(len(t["incoming"]), len(t["outgoing"])) > 1:
            bad.append("multiple_reactors")
        for j in set(t["incoming"] + t["outgoing"]):
            if j not in heads:
                bad.append("outside_relevant_top_set")
            elif {t["dxf_class"], heads[j]["dxf_class"]} != CLASSES:
                bad.append("wrong_peer_class")
        t["issues"] = sorted(set(bad))
    counts = Counter(t["dxf_class"] for t in heads.values())
    return dict(
        data=data,
        heads=heads,
        coverage=dict(
            dimensions=counts[TAG],
            ducts=counts[DUCT],
            unparsed_dimensions=sum(t["dxf_class"] == TAG for t in data["unsupported"].values()),
            unparsed_ducts=sum(t["dxf_class"] == DUCT for t in data["unsupported"].values()),
            other_top_senders=sum(n for k, n in counts.items() if k not in CLASSES),
            unparsed_selected=s["unmapped_selected"],
            other_classes_count=sum(s["other_classes"].values()),
        ),
    )


def guard():
    require(
        sha(BRIDGE) == BRIDGE_SHA and sha(regular(BASE / "bin/ACadSharp.dll")) == DLL_SHA,
        "读桥或 DLL 有变化",
    )


@lru_cache(maxsize=3)
def _read(path, key):
    return run_locked(
        [
            str(SHELL),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(BRIDGE),
            "-Drawing",
            str(path),
            "-Fingerprint",
            key,
        ],
        seconds=145,
    )


def current(source, key):
    guard()
    require(store.disk_source(source, key)[1] == key, "处理期间文件改变")


def load(source, expected):
    p, key = store.disk_source(source, valid_hash(expected))
    guard()
    idx = store.load(source, key)
    out = join(idx, _read(p, key))
    current(source, key)
    return out
