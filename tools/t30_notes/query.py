"""Reference-only queries, exact raw model comparisons and paired supplemental projections."""

import re
from collections import Counter, defaultdict
from eng import require
from t30_recovery import compare as lineage
from t30_recovery.store import focus_key, short
from t30_resave import store as base
from t30_local.model import fingerprint
from . import codec

UNKNOWN = ("rejected", "no_literal_or_target", "reference_gap")


def small(v):
    return {
        k: v[k]
        for k in ("handle", "dxf_class", "layer", "scope", "owner", "hidden", "state", "record_sha256")
    }


def issues(a):
    s = a.s
    out = [small(v) | dict(reason=v.get("reason")) for v in a.notes.values() if v["state"] in UNKNOWN]
    for h in s.frame.native - set(s.rows) - set(a.notes):
        owner, cl, ly, hide = s.w.headers[h]
        out.append(
            dict(
                handle=h,
                dxf_class=cl,
                owner=owner,
                scope=s.frame.location(h),
                layer=ly,
                hidden=hide,
                record_sha256=s.frame.hashes[h],
                state="core_rejected" if h in s.rejected else "unmapped_class",
                reason=s.rejected.get(h, {}).get("reason"),
            )
        )
    require(len(out) == a.summary["no_usable_projection"], "未核总数不符")
    return sorted(out, key=lambda v: int(v["handle"], 16))


def needle(text):
    require(
        text is None or short(text) and len(text) <= 96 and text.strip() and codec.visible(text),
        "仅限 1–96 字字面检索",
    )
    return text.casefold() if text else None


def find(a, kind, scope, text, focus, offset, limit):
    k = focus_key(focus)
    word = needle(text)
    require(kind is None or kind in codec.CLASSES, "未知专业类")
    require(scope in ("all", "model", "paper", "definition"), "未知范围")
    require(not k or (not offset and k in a.notes), "非本版补充对象或指定句柄后又指定了偏移")
    data = []
    for h, v in a.notes.items():
        if k and k != h or kind and kind != v["dxf_class"] or scope != "all" and scope != v["scope"]:
            continue
        if word and not any(word in x.casefold() for x in v["literals"]):
            continue
        data.append(
            small(v)
            | dict(
                literals=v["literals"],
                literal_count=sum(bool(x) for x in v["literals"]),
                reason=v.get("reason"),
                target_handles=[x["target"] for x in v["links"]],
                sheet_rows=len(v["lines"]),
            )
        )
    return base.paged(data, offset, limit)


def references(a, focus, relation, offset, limit):
    k = focus_key(focus)
    classes = {
        "all": (codec.MULTI, codec.EQUIP),
        "dimension": (codec.MULTI,),
        "equipment": (codec.EQUIP,),
    }
    require(relation in classes, "未知引用种类")
    require(
        k is None
        or (k in a.notes and a.notes[k]["dxf_class"] in classes[relation])
        or (k in a.s.frame.native and a.s.w.headers[k][1] == "TCH_PIPE"),
        "非本版多管标注、设备或管线",
    )
    data = []
    for h, v in a.notes.items():
        if v["dxf_class"] not in classes[relation]:
            continue
        for j, t in enumerate(v["links"], 1):
            if k and k not in (h, t["target"]):
                continue
            data.append(dict(origin=small(v), slot=j, **t))
    return dict(
        focus_state=a.notes[k]["state"] if k in a.notes else "pipe" if k else None,
        order="stored_reference_order_not_flow",
        coverage="仅回查已接受的多管/设备记录；无匹配不代表没有关联",
        **base.paged(data, offset, limit),
    )


def lines(a, sheet=None, serial=None, text=None, scope="all"):
    k = focus_key(sheet)
    q = needle(text)
    require(
        scope in ("all", "model", "definition", "paper")
        and (not k or k in a.notes and a.notes[k]["state"] == "sheet_rows"),
        "表格身份、布局或范围不符",
    )
    require(serial is None or type(serial) is int and 1 <= serial <= 999999, "序号异常")
    data = []
    for h, v in a.notes.items():
        if k and k != h or scope != "all" and v["scope"] != scope:
            continue
        for row in v["lines"]:
            if serial is not None and str(serial) != row["serial"]:
                continue
            if q and not any(
                q in row[n].casefold() for n in ("name", "spec", "unit", "quantity", "remark")
            ):
                continue
            data.append(dict(sheet=h, scope=v["scope"], owner=v["owner"], hidden=v["hidden"], **row))
    return sorted(data, key=lambda r: (int(r["serial"]), int(r["sheet"], 16)))


FIELD = ("S4", "S5", "EquParm_AirCap", "EquParm_Refri", "EquParm_AirCap_Mid", "EquParm_Refri_Mid")


def is_equipment(r):
    return (
        r["unit"] == "台"
        and r["name"]
        in {
            "风机盘管",
            "新风机",
            "水机主机",
            "冷却水泵",
            "冷冻水泵",
            "空气处理机",
            "轴流式方形冷却塔",
            "排气扇",
            "送风机",
            "排风机",
            "加压送风机",
        }
        and re.fullmatch(r"[A-Za-z][A-Za-z0-9Ⅰ-Ⅻ /._-]{1,63}", r["spec"]) is not None
    )


def compare_row(a, sheet, serial, offset, limit):
    require(sheet is not None and serial is not None, "须给定表与序号")
    rows = lines(a, sheet, serial, scope="model")
    require(len(rows) == 1, "没有唯一模型顶层表行")
    r = rows[0]
    require(is_equipment(r), "仅核带型号的设备行，不按规格文字配对材料")
    word = r["spec"]
    pool = []
    others = Counter()
    grouped = defaultdict(list)
    alternate = []
    for h in base.order(a.s.rows):
        v = a.s.rows[h]
        f = v["fields"]
        if v["kind"] not in ("air_equipment", "fcu"):
            continue
        scope = a.s.frame.location(h)
        if f.get("S5") != word:
            if scope == "model" and f.get("S4") == word:
                alternate.append(h)
            continue
        if scope != "model":
            others[scope] += 1
            continue
        props = {x: f.get(x) for x in FIELD}
        pool.append(
            dict(
                handle=h,
                kind=v["kind"],
                layer=v["layer"],
                hidden=a.s.w.headers[h][3],
                has_slot4="4" in v["ports"],
                points=v["geometry"],
                raw_fields=props,
            )
        )
        grouped[tuple(props.values())].append(h)
    # Only compare decimal tokens in explicitly spelled single-value flow remarks. Do not convert units or speeds.
    m = re.fullmatch(r"风量([0-9]{1,8})m³/h(?:，| ).+", r["remark"])
    val = m[1] if m else None
    groups = []
    for v, h in grouped.items():
        raw = dict(zip(FIELD, v, strict=True))
        cr = {}
        for name in ("EquParm_AirCap", "EquParm_AirCap_Mid"):
            cr[name] = None if not val or not raw[name] else raw[name] == val
        groups.append(dict(fields=raw, records=len(h), example=h[0], same_flow_token=cr))
    return dict(
        row=r,
        single_flow_token=val,
        model_raw_groups=groups[:32],
        declared_slot4_count=sum(x["has_slot4"] for x in pool),
        s4_only_candidates=dict(
            records=len(alternate), examples=alternate[:5], excluded_from_counts=True
        ),
        raw_flow_summary={
            n: dict(
                observed=base.counts(
                    x["raw_fields"][n] for x in pool if x["raw_fields"][n] is not None
                ),
                missing=sum(x["raw_fields"][n] is None for x in pool),
            )
            for n in ("EquParm_AirCap", "EquParm_AirCap_Mid")
        },
        groups_count=len(groups),
        groups_truncated=len(groups) > 32,
        excluded_other_scopes=dict(others),
        same_count_number=len(pool) == int(r["quantity"]),
        model_match="exact_S5_only",
        quantity_verified=False,
        ratings_verified=False,
        comparison_note="仅按型号原文 S5 对照模型顶层设备记录，同号记录可能跨分图复绘、未按楼层去重。原值的单位、风档和工况未核；数字相等不等同设备表核定。",
        **base.paged(pool, offset, limit),
    )


def difference(x, y):
    out = dict(
        handle=(x or y)["handle"],
        before=small(x) if x else None,
        after=small(y) if y else None,
        raw_same=bool(x and y and x["record_sha256"] == y["record_sha256"]),
        changed=[],
    )
    if not x or not y:
        return out | dict(result="added" if y else "removed")
    if any(x[k] != y[k] for k in ("owner", "dxf_class", "scope")):
        return out | dict(result="identity_change")
    if x["state"] in UNKNOWN or y["state"] in UNKNOWN:
        return out | dict(result="unverified")
    changed = [
        k
        for k in ("state", "layer", "hidden", "reactors", "literals", "links", "lines")
        if x[k] != y[k]
    ]
    return out | dict(result="different" if changed else "matching_projection", changed=changed)


def compare(a, b, view, focus, offset, limit):
    x, y = a.s, b.s
    require(
        x.key != y.key
        and x.frame.key == x.key
        and y.frame.key == y.key
        and (x.profile, y.profile) in (("map32", "resaved"), ("resaved", "resaved")),
        "只核原版到另存版或两份不同另存版",
    )
    common = lineage.same_scope(x.frame, y.frame)
    same = sum(x.w.headers[h][:2] == y.w.headers[h][:2] for h in x.frame.native & y.frame.native)
    require(
        same and same >= 0.8 * max(len(x.frame.native), len(y.frame.native)), "天正同类同归属交集不足"
    )
    k = focus_key(focus)
    require(
        view in ("all", "different", "unverified")
        and (k is None or not offset and view == "all" and (k in a.notes or k in b.notes)),
        "筛选范围错误",
    )
    ids = a.notes.keys() | b.notes.keys()
    rows = [difference(a.notes.get(h), b.notes.get(h)) for h in base.order(ids)]
    selected = [
        v
        for v in rows
        if (not k or v["handle"] == k)
        and (
            view == "all"
            or view == "unverified"
            and v["result"] == "unverified"
            or view == "different"
            and v["result"] not in ("unverified", "matching_projection")
        )
    ]
    return dict(
        verified_equivalence=False,
        prior_plan_usable=False,
        records=len(ids),
        model_overlap=common,
        native_overlap=same,
        raw_changed=sum(not r["raw_same"] for r in rows),
        counts=base.counts(r["result"] for r in rows),
        changes=base.counts(c for r in rows for c in r["changed"]),
        review_sha256=fingerprint(rows),
        **base.paged(selected, offset, limit),
    )
