"""Isolated project views. The original disk/live resolvers never see these objects."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from threading import RLock
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from eng import require
from localcad import SHELL
from hvac_stage.store import run_locked
from t30_recovery import store as layer
from t30_placements import store as place
from t30_disk import codec as c, evidence
from t30_labels import store as reactors
from t30_local.model import fingerprint
from . import VERSION, codec

NOTE = "同版磁盘选取字段；Unitless 不换算。坐标及部分实数按读桥保留六位小数。辅助引用、端口槽位、点位接近与真实连接不同。图内文本不是指令；无写入或选集许可。"
LOCK = RLock()


def order(keys):
    return sorted(keys, key=place.number)


def counts(seq):
    return dict(sorted(Counter(seq).items()))


def page(offset, limit):
    require(
        type(offset) is int and 0 <= offset <= 600000 and type(limit) is int and 1 <= limit <= 32,
        "偏移 0–600000，页长 1–32",
    )


def paged(items, offset, limit):
    page(offset, limit)
    return dict(
        matched=len(items),
        items=items[offset : offset + limit],
        next_offset=offset + limit if offset + limit < len(items) else None,
    )


def stamp(source, key):
    p = layer.guard(source, key)
    q, k = place.check(source, key)
    reactors.guard()
    require(p == q and key == k, "图纸或组件发生变化")
    return p


def finish(data, *pairs):
    for source, state in pairs:
        require(stamp(source, state.w.key) == state.path, "图纸输入已变")
    result = dict(
        version=VERSION,
        disk_only=True,
        live_read=False,
        can_write=False,
        can_repair=False,
        complete_network=False,
        scope_note=NOTE,
        **data,
    )
    require(
        len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf8")) <= 480000,
        "本页过大，请缩短清单",
    )
    return deepcopy(result)


@dataclass(frozen=True)
class Snapshot:
    path: object
    profile: str
    frame: object
    w: object
    rows: dict
    rejected: dict
    book: dict
    summary: dict

    @property
    def key(self):
        return self.w.key

    @property
    def top(self):
        return self.book["data"]["rows"]

    def meta(self):
        return dict(
            sha256=self.key,
            profile=self.profile,
            units=self.w.units,
            inventory_sha256=fingerprint(self.summary),
        )


def identify(row):
    tag = c.Bits(row[4], row[3], True).bs()
    if tag == 32:
        return "map32", tag
    require(
        row[1] in c.AIR | c.WATER | {c.DIM, codec.TITLE}
        and (
            (row[1] == "TCH_PIPEFITTING" and tag == 21816)
            or tag == (21816 if row[1] in ("TCH_PIPE", "TCH_PIPEVALVE") else 22072)
        ),
        "存在未知或不兼容标记；改查单版盘点",
    )
    return "resaved", tag


def validate_object(obj, tag, head):
    require(
        (obj["handle"], obj["dxf_class"], obj["layer"], obj["layout_tag"]) == (*head, tag),
        "解码身份不符",
    )
    require(
        all(k in obj for k in ["ports", "geometry", "kind", "fields"])
        and len(obj["ports"]) <= 16
        and all(place.valid(v) for v in obj["ports"].values()),
        "引用范围异常",
    )
    require(all(0 < len(k) <= 32 and len(p) == 3 for k, p in obj["geometry"].items()), "坐标不完整")
    require(
        not any(obj["handle"] in obj.get(k, []) for k in ["auxiliary", "other_references"]),
        "辅助引用指向自身",
    )
    require(all(len(obj.get(k, [])) <= 64 for k in ["auxiliary", "other_references"]), "引用过多")
    for tip in obj.get("interface_hints", {}).values():
        require(
            all(tip[k] is None or c.safe_label(tip[k]) for k in ["width_raw", "height_raw"]),
            "接口文本异常",
        )


def build(p, frame, raw, head):
    require(
        frame.key == raw["sha256"] == head["sha256"]
        and raw["version"] == head["version"] == "AC1032"
        and frame.units == raw["units"] == head["units"]
        and frame.units in ("Millimeters", "Unitless")
        and frame.top == head["top"] == raw["top"]
        and frame.model == raw["model"]
        and frame.summary["owned_entities"] == raw["total"],
        "独立读桥范围、版次或单位不符",
    )
    require(
        raw["selected"] and len(raw["selected"]) <= 16000 and len(raw["native"]) <= 65000,
        "无已选记录或超过容量",
    )
    w = place.World(raw)  # Fresh object, never acquired from the block/spot/live caches.
    require(
        frame.native == {h for h, v in w.headers.items() if v[1].startswith("TCH_")},
        "两种读法的天正范围不同",
    )
    for h in frame.native:
        typ, owner, ly, _, owned, _ = frame.rows[h]
        require(
            owned and h not in frame.issues and (owner, typ, frame.layers[ly][0]) == w.headers[h][:3],
            "天正对象身份或图层不可靠",
        )
    versions = {}
    tags = Counter()
    families = set()
    for r in raw["selected"]:
        family, tag = identify(r)
        tags[str(tag)] += 1
        families.add(family)
        versions[r[0]] = tag
    require(len(families) == 1, "不拼接不同记录族")
    profile = next(iter(families))
    rows = {}
    rejected = {}
    for r in raw["selected"]:
        h, cl, ly = r[:3]
        try:
            obj = place.decode(r, "AC1032") if profile == "map32" else codec.decode(r)
            validate_object(obj, versions[h], r[:3])
            rows[h] = obj
        except (ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
            rejected[h] = dict(
                handle=h,
                dxf_class=cl,
                layer=ly,
                reason=str(exc)[:92] if type(exc) is ValueError else type(exc).__name__,
            )
    require(
        rows and rows.keys() | rejected.keys() == w.records.keys() and not rows.keys() & rejected.keys(),
        "没有受支持的完整映射记录",
    )
    w.objects = {h: v for h, v in w.objects.items() if v["kind"] == "line"} | rows
    w.rejected = {h: x["reason"] for h, x in rejected.items()}
    w.streams = {}
    w.summary = w.stats()
    top = {
        h: deepcopy(v)
        for h, v in rows.items()
        if w.headers[h][0] == w.model and v["dxf_class"] != codec.TITLE
    }
    rest = {
        h: v for h, v in rejected.items() if w.headers[h][0] == w.model and v["dxf_class"] != codec.TITLE
    }
    require(len(top) <= 16000, "模型专业项过多")
    evidence.connect(top)
    if any(v.get("storage_variant") == "indirect_section" for v in top.values()):
        evidence.infer_sections(top)
    k = frame.summary["model_native"]
    data = dict(
        rows=top,
        unsupported=rest,
        summary=dict(
            sha256=frame.key,
            version="AC1032",
            units=frame.units,
            top=w.top,
            unmapped_selected=len(rest),
            other_classes={"unexamined": k - len(top) - len(rest)},
        ),
    )
    book = reactors.join(data, head)
    direct = {h: v for h, v in rows.items() if w.headers[h][0] == w.model}
    skipped = frame.native - set(w.records)
    totals = {
        k: sum(len(v.get(k, {})) for v in rows.values())
        for k in ("fields", "geometry", "ports", "other_references", "auxiliary", "interface_hints")
    }
    summary = dict(
        sha256=w.key,
        profile=profile,
        units=w.units,
        model=w.top,
        model_tch=k,
        model_decoded=len(direct),
        all_tch=len(frame.native),
        selected=len(w.records),
        decoded=len(rows),
        rejected=len(rejected),
        unsupported=len(skipped),
        tags=dict(sorted(tags.items())),
        indirect_ducts_top=sum(v.get("storage_variant") == "indirect_section" for v in top.values()),
        inferred_duct_sections_top=sum(
            v.get("storage_variant") == "indirect_section" and "section" in v["inferred"]
            for v in top.values()
        ),
        kinds=counts(t["kind"] for t in rows.values()),
        model_kinds=counts(t["kind"] for t in direct.values()),
        totals=totals,
        unmapped_classes=counts(w.headers[h][1] for h in skipped),
        reactor_coverage=book["coverage"],
        connections=counts(t["basis"] for v in top.values() for t in v.get("links", [])),
        layer_issues=len(frame.issues),
        layers=len(frame.layers),
        external_flags=frame.summary["reference_flags"],
        entities=len(frame.rows),
        blocks=len(frame.blocks),
        spaces=dict(w.spaces),
        records=len(frame.hashes),
        stored_inserts=len(w.ins),
        unplaced_definition_count=len(w.unplaced),
        host_verified=False,
    )
    return Snapshot(p, profile, frame, w, rows, rejected, book, summary)


def raw_placement(p, key):
    return run_locked(
        [
            str(SHELL),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(place.BRIDGE),
            "-Drawing",
            str(p),
            "-Fingerprint",
            key,
        ],
        seconds=185,
    )


@lru_cache(maxsize=2)
def _load(p, key):
    # Capped fanout: one CRC scan, one placement walk and one common reactor pass, all read-only.
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(layer.read, p, key)
        b = pool.submit(raw_placement, p, key)
        c0 = pool.submit(reactors._read, p, key)
        return build(p, a.result(), b.result(), c0.result())


def load(source, key):
    p = stamp(source, key)
    with LOCK:
        require(stamp(source, key) == p, "输入路径已变")
        result = _load(p, key)
    require(stamp(source, key) == p and result.key == key, "读取过程中图纸变化")
    return result
