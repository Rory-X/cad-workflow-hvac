"""Read-only AC1032 named map variant 32. Never accepted by existing write/route adapters.
This is not a general DWG decoder: accept only explicit signatures, roles, field and handle layouts.
"""

from collections import Counter
from functools import lru_cache
import math
import re
from eng import require
from t30_disk import codec as c, evidence, store as disk
from hvac_stage.store import sha, run_locked
from localcad import SHELL
from t30_local import model
from . import VERSION

HEADER = "00001000000000000000000000000000000000000000000000000000000101100101000000"
TAIL = "0100000001010000001010100100000001"
SCOPE = "仅 AC1032 中实测的标记 32 数据族，模型空间顶层。按公用头、命名属性或固定数值模式读取，非 COM、系统选集或设计值。不转换单位，不推断双向关系，不改图。"
EQUIP = "TCH_DBHEQUIPMENT"
DUCT = "TCH_DBHVACDUCT"
FITTING = "TCH_DBHFITTING"


def fields(r, b, ids):
    h, cl, layer = r[:3]
    sub = b.data[74:86]
    skip = 0
    if cl == DUCT:
        require(sub == "100000001100" and b.data[86:102] == "0001010000001110", "duct variant")
        b.pos = 102
    elif cl == FITTING or cl == EQUIP and sub == "100000001000":
        require(sub == "100000001000", "part variant")
        flag = int(b.data[86:94], 2)
        require(flag in (14, 18, 22, 26, 30, 34) and (cl == EQUIP or flag == 14), "reference prefix")
        skip = (flag - 14) // 4
        b.pos = 94
    elif cl in (EQUIP, c.DIM):
        require(sub == "100000000010", "label or equipment variant")
        b.pos = 86
    else:
        raise ValueError("unrecognized map")
    t = c.Bits(r[8], min(65536, r[7]))
    require(t.string(True) == c.BEGIN, "map marker")
    props = {}
    types = {}
    refs = []
    for _ in range(300):
        name = t.string(True)
        if name == c.END:
            break
        require(name and c.safe_label(name) and name not in props, "map key")
        k = b.bs()
        types[name] = k
        if k == 3:
            v = b.bs()
        elif k == 5:
            v = round(b.bd(), 6)
        elif k == 8:
            v = t.string(True)
        elif k in (16389, 16391):
            require(b.num(16) == 0, "point prefix")
            v = b.point()
        elif k in (19, 21):
            refs.append((name, k))
            v = None
        else:
            raise ValueError("property type")
        props[name] = v
    else:
        raise ValueError("map end")
    require(props.get("DXF", cl) == cl, "class mismatch in map")
    require(all(k == 4 for k, _ in ids[:skip]) and len(ids) >= skip + len(refs), "missing references")
    for i, (key, k) in enumerate(refs):
        mode, j = ids[skip + i]
        require(mode == (4 if k == 19 else 5), "map handle type")
        props[key] = j
    ports = {}
    for n, k in types.items():
        if n.startswith("IdCNT"):
            require(
                re.fullmatch(r"IdCNT[1-9][0-9]?", n) and (k == 19 or k == 3 and props[n] == 0),
                "slot key or type",
            )
            if props[n] not in (0, "0"):
                ports[n[5:]] = props[n]
        if n in ("Pt0", "Pt1", "Pt2", "Pt3", "Pt4", "Pt6", "Pt7", "Start", "End"):
            require(k == 16389, "point type")
        if n in ("R2", "R3", "R5", "R6", "R7", "R8", "R9", "R10", "R27", "R28"):
            require(k == 5, "real type")
        if n in ("S0", "S1", "S3", "S4", "S5") or n in (
            "EquParm_AirCap",
            "EquParm_Refri",
            "EquParm_AirCap_Mid",
            "EquParm_Refri_Mid",
            "EquParm_WaterCap",
            "EquParm_WtrRes",
        ):
            if n == "EquParm_AirCap" and k == 5 and props.get("Runtime") == 12:
                require(0 < props[n] < 1e7, "air volume outside test range")
            else:
                require(k == 8 and c.safe_label(props[n]), "unknown text layout")
    require(h not in ports.values(), "self link")
    tail = b.data[b.pos :]
    suffix = ids[skip + len(refs) :]
    extra = []
    rt = props.get("Runtime")
    label = cl == c.DIM
    if label:
        require(
            tail == "0100000010"
            and not suffix
            and not skip
            and props.get("DXF") == cl
            and {"Pt6", "Pt7", "S0", "S1"} <= props.keys()
            and not ports,
            "dimension variant",
        )
        kind = "hvac_dimension"
    else:
        require(
            types.get("Runtime") == 3 and props.get("FitSrv") == "HvacFit" and props.get("S3"),
            "runtime or service missing",
        )
        if cl == DUCT:
            require(
                rt == 1
                and {"Start", "End", "I0", "R2", "R3"} <= props.keys()
                and types["I0"] == 3
                and props["I0"] == 0
                and min(props["R2"], props["R3"]) > 0
                and math.dist(props["Start"], props["End"]) > 0.001,
                "duct geometry",
            )
            if tail == TAIL:
                count = 0
            else:
                require(
                    len(tail) == 42
                    and tail[:24] == "010000000101000000101001"
                    and tail[32:] == "0100000001",
                    "unknown duct extension",
                )
                count = int(tail[24:32], 2)
                require(1 <= count <= 32, "extension budget")
            require([k for k, _ in suffix] == [5, 5] + [4] * count, "duct extension references")
            extra = [j for _, j in suffix[2:] if j != "0"]
            kind = "duct"
        else:
            require(
                tail == (TAIL if cl == FITTING else "010000000101000000100100000001"),
                "unknown fitting/equipment extension",
            )
            require(
                [k for k, _ in suffix] == [5, 5, 4] and suffix[-1][1] == h,
                "equipment/fitting self-reference",
            )
            require("Pt0" in props, "missing location")
            if cl == FITTING and rt == 9:
                require({"R2", "R3", "Pt2"} <= props.keys(), "missing flange data")
            if cl == FITTING:
                kind = {2: "elbow", 4: "reducer", 5: "tee", 7: "air_part_7", 9: "flange"}.get(
                    rt, "air_fitting"
                )
            elif rt == 8 and props.get("S4") == "风机盘管":
                kind = "fcu"
            elif rt == 11 and props.get("S4") in ("风口", "电动风口"):
                kind = "terminal"
            elif rt == 6 and props.get("S4") == "风阀":
                kind = "flex" if props.get("S5") in ("柔性风管", "软接头") else "air_valve"
            else:
                kind = "air_equipment"
    obj = c.base(h, cl, layer, kind, 32)
    obj["ports"] = ports
    obj["geometry"] = {
        k.upper(): props[k]
        for k in ("Start", "End", "Pt0", "Pt1", "Pt2", "Pt3", "Pt4", "Pt6", "Pt7")
        if k in props
    }
    obj["fields"] = {
        k: props[k]
        for k in (
            "I0",
            "R2",
            "R3",
            "R5",
            "R6",
            "R7",
            "R8",
            "R9",
            "R10",
            "R27",
            "R28",
            "S0",
            "S1",
            "S3",
            "S4",
            "S5",
            "EquParm_AirCap",
            "EquParm_Refri",
            "EquParm_AirCap_Mid",
            "EquParm_Refri_Mid",
            "EquParm_WaterCap",
            "EquParm_WtrRes",
        )
        if k in props
    }
    if not label:
        obj["fields"]["RUNTIME"] = rt
    obj["auxiliary"] = [v for _, v in ids[:skip] if v != "0"]
    obj["other_references"] = extra
    if kind == "fcu":
        named = {}
        for n in range(4):
            x = props.get("XData1_" + str(n))
            if not x or types.get("XData1_" + str(n)) != 8:
                continue

            def extract(key):
                parts = re.findall(r"\{HEQUIF_" + key + r"\|([^{}]{1,120})\}", x)
                return parts[0] if len(parts) == 1 else None

            if extract(r"sNumber\|3") != str(n):
                continue
            name = extract(r"sName\|8")
            point = extract(r"ptPoint\|16389")
            width = extract(r"dWidht\|5")
            height = extract(r"dHeight\|5")
            if name not in ("冷凝水口", "冷水供水口", "冷水回水口", "风管方接口") or not point:
                continue
            q = [float(z) for z in point.split(",")]
            require(len(q) == 3 and all(abs(z) < 1e10 for z in q), "invalid interface")
            named[str(n + 1)] = dict(name=name, xyz=q, width_raw=width, height_raw=height)
        obj["interface_hints"] = named
    return obj


def water(r, b, ids):
    h, cl, layer = r[:3]
    sub = b.data[74:86]
    flag = int(b.data[86:94], 2)
    t = c.Bits(r[8], min(r[7], 65536))
    prefix = []
    for i in range(20):
        key = t.string(True)
        if key == c.BEGIN:
            break
        require(c.safe_label(key), "pipe metadata")
        prefix.append(key)
    else:
        raise ValueError("no water marker")
    require(t.string(True) == c.END, "unexpected water map")
    if cl == "TCH_PIPE":
        require(sub == "100000001100" and flag in (20, 24, 28), "pipe prefix")
        for k in ("LINKED_DIM_TEXT", "PIPE_SYSTEM_NAME"):
            require(prefix.count(k) == 1 and prefix[-1] != k, "missing service or label")
        svc = prefix[prefix.index("PIPE_SYSTEM_NAME") + 1]
        dn = prefix[prefix.index("LINKED_DIM_TEXT") + 1]
        require(svc and re.fullmatch(r"DN[1-9][0-9]{0,3}", dn), "unknown linked DN")
        options = [
            k
            for i, k in enumerate(prefix)
            if i not in (prefix.index("LINKED_DIM_TEXT") + 1, prefix.index("PIPE_SYSTEM_NAME") + 1)
        ]
        ordered = [
            "ARROW_COLOR",
            "LINKED_DIM_TEXT",
            "PIPE_ARROW_LAYERID",
            "PIPE_DIM_DN_TYPE",
            "PIPE_OUTER_DN",
            "PIPE_SHOWFLOW",
            "PIPE_SYSTEM_NAME",
            "PIPE_THICK",
            "TEXT_COLOR",
        ]
        require(
            options == [k for k in ordered if k in options]
            and {"ARROW_COLOR", "TEXT_COLOR"} <= set(options)
            and ("PIPE_OUTER_DN" in options) == ("PIPE_THICK" in options),
            "unsupported pipe header keys",
        )
        b.pos = 186 + sum(
            v
            for k, v in [
                ("PIPE_ARROW_LAYERID", 10),
                ("PIPE_DIM_DN_TYPE", 18),
                ("PIPE_OUTER_DN", 152),
                ("PIPE_SHOWFLOW", 3),
            ]
            if k in options
        )
        a, z = b.point(), b.point()
        require(math.dist(a, z) > 0.001, "pipe length")
        skip = (flag - 20) // 4
        offset = skip + int("PIPE_ARROW_LAYERID" in options)
        refs = ids[offset:-2]
        require(
            len(refs) >= 2
            and len(refs) <= 64
            and [k for k, _ in ids[:offset]] == [4] * skip + [5] * (offset - skip)
            and all(k == 4 for k, j in refs)
            and all(k == 5 for k, j in ids[-2:]),
            "pipe reference slots",
        )
        o = c.base(h, cl, layer, "pipe", 32)
        o.update(
            geometry=dict(START=a, END=z),
            fields=dict(SYSTYPE=svc, DN_LABEL=dn),
            auxiliary=[j for _, j in ids[:skip] if j != "0"],
            ports={str(i + 1): j for i, (_, j) in enumerate(refs[:2]) if j != "0"},
            other_references=[j for _, j in refs[2:] if j != "0"],
        )
        o["warnings"] = ["linked_dn_not_diameter_or_flow_direction"]
        if layer.removeprefix("V") != "PIPE-" + svc:
            o["warnings"].append("service_layer_spelling_differs")
    elif cl == "TCH_PIPEFITTING":
        require(
            sub == "100000000010"
            and flag == 1
            and not prefix
            and 1 <= len(ids) <= 4
            and all(k == 4 and j != "0" for k, j in ids)
            and int(b.data[102:110], 2) == len(ids),
            "pipe fitting signature",
        )
        b.pos = 150
        o = c.base(h, cl, layer, "pipe_fitting", 32)
        o["geometry"] = {"PT0": b.point()}
        o["ports"] = {str(i + 1): j for i, (_, j) in enumerate(ids)}
    else:
        require(
            cl == "TCH_PIPEVALVE"
            and sub == "100000000001"
            and flag == 1
            and prefix == ["PROP_ISELVALUE"]
            and [k for k, _ in ids] == [4, 5, 5],
            "water valve signature",
        )
        b.pos = 113
        o = c.base(h, cl, layer, "pipe_valve", 32)
        o["geometry"] = {"PT0": b.point()}
        o["auxiliary"] = [ids[0][1]] if ids[0][1] != "0" else []
        o["warnings"] = ["valve_point_not_proof_of_connection"]
    require(h not in o["ports"].values(), "self reference")
    return o


def decode(r):
    b = c.Bits(r[4], r[3], True)
    require(b.data.startswith(HEADER) and b.bs() == 32, "not supported layout 32")
    ids = c.handles(r[6], r[5])
    return water(r, b, ids) if r[1] in c.WATER else fields(r, b, ids)


def build(payload, old):
    s = old["summary"]
    require(
        payload["version"] == s["version"] == "AC1032"
        and s["sha256"] == payload["sha256"]
        and s["top"] == payload["top"]
        and s["units"] == payload["units"]
        and s["tch"] == payload["native"]
        and s["selected_records"] == len(payload["items"]) <= 10000,
        "图纸范围或指纹错误",
    )
    profiles = Counter()
    rows = {}
    bad = {}
    seen = set()
    for r in payload["items"]:
        h, cl, layer = r[:3]
        ref = old["unsupported"].get(h, old["rows"].get(h))
        require(
            h not in seen and ref and cl == ref["dxf_class"] and layer == ref["layer"],
            "对象重合或类型不符",
        )
        seen.add(h)
        try:
            obj = decode(r)
            rows[h] = obj
            profiles[obj["kind"]] += 1
        except (ValueError, IndexError, TypeError, KeyError, OverflowError) as ex:
            bad[h] = dict(
                handle=h,
                dxf_class=cl,
                layer=layer,
                reason=str(ex)[:85] if type(ex) is ValueError else type(ex).__name__,
            )
    require(
        rows and set(seen) == (set(old["rows"]) | set(old["unsupported"])),
        "未发现受支持的 32 族或索引不全",
    )
    evidence.connect(rows)
    summary = {
        **s,
        "engine_version": VERSION,
        "parsed": len(rows),
        "unmapped_selected": len(bad),
        "rejections": dict(Counter(v["reason"] for v in bad.values())),
        "unsupported_examples": list(bad.values())[:8],
        "kinds": dict(profiles),
        "directed_link_evidence": dict(Counter(e["basis"] for v in rows.values() for e in v["links"])),
        "scope": SCOPE,
        "inferred_sections": 0,
        "alternate_points": 0,
        "warnings": ["不含块内、外参及布局；字段不是现场重开值。", "未覆盖记录和单位另核。"],
        "layout_tag": 32,
        "write_allowed": False,
    }
    summary.pop("edges", None)
    return dict(summary=summary, rows=rows, unsupported=bad)


@lru_cache(maxsize=2)
def _family(p, key):
    return run_locked(
        [
            str(SHELL),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(disk.SCRIPT),
            "-Drawing",
            str(p),
            "-Fingerprint",
            key,
        ],
        seconds=145,
    )


def load(source, key, old=None):
    p, key = disk.disk_source(source, model.valid_hash(key))
    old = old or disk.load(source, key)
    require(
        old["summary"]["version"] == "AC1032" and sha(disk.SCRIPT) == disk.READER_SHA,
        "只接受 AC1032 和固定读桥",
    )
    result = build(_family(p, key), old)
    require(
        disk.disk_source(source, key)[1] == key and sha(disk.SCRIPT) == disk.READER_SHA, "读入期间有变化"
    )
    return result
