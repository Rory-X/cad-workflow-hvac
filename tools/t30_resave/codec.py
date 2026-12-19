"""只读新增解析：恢复另存后的 22072/21816。输入为已校验类、所属块、句柄的 AC1032 三流。
不使用另一张图的字段作为默认值；未见过的尾段、引用类、点布局或值类型均拒绝。
"""

import math
import re
from eng import require
from t30_disk import codec as c

DUCT = "TCH_DBHVACDUCT"
FIT = "TCH_DBHFITTING"
EQUIP = "TCH_DBHEQUIPMENT"
TITLE = "TCH_DRAWINGNAME"
NUMERIC = ("R2", "R3", "R5", "R6", "R7", "R8", "R9", "R10", "R27", "R28")
TEXT = (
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
POINTS = ("Start", "End", "Pt0", "Pt1", "Pt2", "Pt3", "Pt4", "Pt6", "Pt7")
GUID = r"\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}"


def props(b, t):
    d = {}
    types = {}
    refs = []
    for _ in range(320):
        key = t.string(True)
        if key == c.END:
            break
        require(key and c.safe_label(key) and key not in d, "map key")
        k = b.bs()
        types[key] = k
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
            refs.append((key, k))
            v = None
        else:
            raise ValueError("map value type")
        d[key] = v
    else:
        raise ValueError("unclosed map")
    require(re.fullmatch(GUID, t.string(True)), "map boundary")
    for name, k in types.items():
        if name.startswith("IdCNT"):
            require(
                re.fullmatch(r"IdCNT[1-5]", name) and (k == 19 or (k == 3 and d[name] == 0)),
                "wrong port type",
            )
        if name in NUMERIC:
            require(k == 5, "numeric type")
        if name in TEXT:
            require(
                (k == 8 and c.safe_label(d[name]))
                or (name == "EquParm_AirCap" and d.get("Runtime") == 12 and k == 5),
                "text type",
            )
        if name in POINTS:
            require(k == 16389, "wrong point")
        if name in ("Runtime", "I0"):
            require(k == 3, "integer type")
    return d, types, refs


def ports_for(kind, h, refs, links, rt):
    # The equipment prefix and the handle map are distinct arrays. Never shift port numbering to force a match.
    count = len(refs)
    skip = len(links) - count - 3 if kind == EQUIP else 0
    require(0 <= skip <= 5 and (not skip or rt == 8) and all(k == 4 for k, v in links[:skip]), "prefix")
    require(len(links) >= skip + count, "reference length")
    ports = {}
    for (key, k), (code, v) in zip(refs, links[skip : skip + count], strict=True):
        require(code == (4 if k == 19 else 5), "wrong reference class")
        if key.startswith("IdCNT") and v != "0":
            ports[key[5:]] = v
    require(h not in ports.values(), "self link")
    return ports, [v for _, v in links[:skip] if v != "0"], links[skip + count :]


def tips(d, types):
    info = {}
    for i, role in enumerate(("冷凝水口", "冷水供水口", "冷水回水口", "风管方接口")):
        field = "XData1_" + str(i)
        require(types.get(field) == 8, "equipment hint type")
        s = d[field]

        def extract(key):
            m = re.findall(r"\{HEQUIF_" + key + r"\|([^{}]{1,120})\}", s)
            return m[0] if len(m) == 1 else None

        pt = extract(r"ptPoint\|16389")
        require(
            pt and extract(r"sName\|8") == role and extract(r"sNumber\|3") == str(i),
            "equipment hint identity",
        )
        xyz = [float(x) for x in pt.split(",")]
        require(
            len(xyz) == 3 and all(math.isfinite(v) and abs(v) < 1e10 for v in xyz),
            "equipment hint point",
        )
        info[str(i + 1)] = dict(
            name=role, xyz=xyz, width_raw=extract(r"dWidht\|5"), height_raw=extract(r"dHeight\|5")
        )
    return info


def compact_duct(h, layer, b, t, d, types, keys, ports, aux, rest, prefix):
    # No direct section here. Missing S3 alone is never an identification rule.
    require(
        len(prefix) == 7
        and d.keys()
        <= {
            "DClnFlag",
            "DV_ALIGNTYPE",
            "DXF",
            "End",
            "FitSrv",
            "I15",
            "I16",
            "I17",
            "I18",
            "IdCNT1",
            "IdCNT2",
            "R0",
            "R27",
            "Runtime",
            "Start",
        }
        and d.get("DXF") == DUCT
        and d.get("FitSrv", "HvacFit") == "HvacFit"
        and types.get("Runtime") == types.get("I17") == types.get("I18") == 3
        and d["Runtime"] == 1
        and "R27" in d
        and keys == [("IdCNT1", 19), ("IdCNT2", 19)]
        and not aux,
        "compact duct identity",
    )
    require(b.take(36) == "010000001100010101010000010000010101", "compact axis marker")
    g = {"START": b.point(True), "END": b.point(True)}
    require(math.dist(g["START"], g["END"]) > 0.001, "invalid compact axis")
    tail = b.data[b.pos :]
    require(
        (len(tail), tail[-36:])
        in {
            (36, "100110010000010000010101101010101010"),
            (100, "111100010000010000010101101010101010"),
            (164, "111100010000010000010101101010101010"),
            (164, "111001010000010000010101101010101010"),
        },
        "compact tail",
    )
    for _ in range(28):
        t.string(True)
    svc = t.string(True)
    require(svc and c.safe_label(svc) and layer == "DUCT-" + svc + "管", "compact service")
    n = len(rest) - 11
    require(0 <= n <= 2 and [q for q, v in rest] == [5, 5] + [4] * n + [5] * 9, "compact references")
    refs = [v for q, v in rest[2 : 2 + n] if v != "0"]
    require(h not in refs and len(refs) == len(set(refs)), "compact duplicate tap")
    o = c.base(h, DUCT, layer, "duct", 22072)
    o.update(
        fields=dict(RUNTIME=1, R27=d["R27"], S3=svc),
        geometry=g,
        ports=ports,
        auxiliary=[],
        other_references=refs,
        storage_variant="indirect_section",
        warnings=["no_direct_section"],
    )
    backup = {
        name.upper(): d[name] for name in ("Start", "End") if name in d and d[name] != g[name.upper()]
    }
    if backup:
        o["historic_points_not_wcs"] = backup
        o["warnings"].append("secondary_points_not_used")
    return o


def air(h, cl, layer, b, t, links, prefix):
    d, types, keys = props(b, t)
    rt = d.get("Runtime")
    tail = b.data[b.pos :]
    require(d.get("DXF", cl) == cl, "conflicting embedded class")
    ports, aux, rest = ports_for(cl, h, keys, links, rt)
    more = []
    if cl == DUCT and not {"I0", "R2", "R3", "S3"} & d.keys():
        return compact_duct(h, layer, b, t, d, types, keys, ports, aux, rest, prefix)
    if cl == c.DIM:
        require(
            len(prefix) == 5
            and d.get("DXF") == cl
            and {"Pt6", "Pt7", "S0", "S1"} <= d.keys()
            and keys == [("Id1", 21)]
            and not (rest or ports or aux)
            and tail == "0100000011"
            and rt is None,
            "dimension layout",
        )
        kind = "hvac_dimension"
    else:
        require(
            d.get("FitSrv") == "HvacFit" and types.get("Runtime") == 3 and d.get("S3"),
            "missing service identity",
        )
        if cl == DUCT:
            require(
                len(prefix) == 7
                and rt == 1
                and d.get("I0") == 0
                and min(d["R2"], d["R3"]) > 0
                and math.dist(d["Start"], d["End"]) > 0.001,
                "duct body",
            )
            require(
                len(tail) in (340, 468) and b.take(36) == "010000001100010101010000010000010101",
                "duct variant",
            )
            require(
                b.point(True) == d["Start"]
                and b.point(True) == d["End"]
                and b.take(36) == "100110010000010000010101101010101010"
                and b.pos == len(b.data),
                "duct axis copies",
            )
            n = len(rest) - 11
            require(
                0 <= n <= 3 and [q for q, v in rest] == [5, 5] + [4] * n + [5] * 9,
                "duct tail reference roles",
            )
            more = [v for q, v in rest[2 : 2 + n] if v != "0"]
            require(h not in more and len(more) == len(set(more)), "duct tap identity")
            kind = "duct"
        elif cl in (FIT, EQUIP):
            require(
                [k for k, v in rest] == [5, 5, 4] and rest[-1][1] == h and "Pt0" in d,
                "fitting or equipment self",
            )
            if cl == FIT:
                require(
                    len(prefix) == 6
                    and tail == "010000001100010101010000001100010101000101010100000010"
                    and "Pt2" in d
                    and rt in (2, 4, 5, 7, 9, 10),
                    "fitting signature",
                )
                kind = {
                    2: "elbow",
                    4: "reducer",
                    5: "tee",
                    7: "air_part_7",
                    9: "flange",
                    10: "air_fitting",
                }[rt]
            else:
                require(
                    tail == "0100000011000101010100000011000101010100000001"
                    and rt in (6, 8, 11, 12)
                    and len(prefix) == (5 if rt in (11, 12) else 6),
                    "equipment signature",
                )
                kind = "air_equipment"
                if rt == 8 and d.get("S4") == "风机盘管":
                    kind = "fcu"
                if rt == 11 and d.get("S4") in ("风口", "电动风口"):
                    kind = "terminal"
                if rt == 6 and d.get("S4") == "风阀":
                    kind = "flex" if d.get("S5") in ("柔性风管", "软接头") else "air_valve"
        else:
            raise ValueError("not supported")
    obj = c.base(h, cl, layer, kind, 22072)
    obj["geometry"] = {k.upper(): d[k] for k in POINTS if k in d}
    obj["fields"] = {k: d[k] for k in ("I0",) + NUMERIC + TEXT if k in d}
    if rt is not None:
        obj["fields"]["RUNTIME"] = rt
    obj.update(ports=ports, auxiliary=aux, other_references=more)
    if kind == "fcu":
        obj["interface_hints"] = tips(d, types)
    return obj


def other(h, cl, layer, tag, b, t, links, prefix):
    require(t.string(True) == c.END and re.fullmatch(GUID, t.string(True)), "other record marker")
    mode = [q for q, v in links]
    n = len(mode)
    o = c.base(
        h,
        cl,
        layer,
        {
            TITLE: "drawing_name",
            "TCH_PIPE": "pipe",
            "TCH_PIPEFITTING": "pipe_fitting",
            "TCH_PIPEVALVE": "pipe_valve",
        }[cl],
        tag,
    )
    if cl == TITLE:
        require(
            len(prefix) == 5
            and mode == [5, 5]
            and b.data[:42] == "000011100001010110010000010000010101101010",
            "title version",
        )
        b.pos = 42
        pt = b.point(True)
        require(b.pos == len(b.data), "unexpected title tail")
        t.string(True)
        title = t.string(True)
        scale = t.string(True)
        require(
            title and c.safe_label(title) and re.fullmatch(r"[1-9][0-9]{0,3}:[1-9][0-9]{0,4}", scale),
            "title fields",
        )
        o.update(fields=dict(title=title, scale=scale), geometry=dict(PT0=pt))
    elif cl == "TCH_PIPEFITTING":
        require(
            1 <= n <= 4 and mode == [4] * n and all(v != "0" for _, v in links),
            "fitting empty or unknown reference",
        )
        require(
            (
                (tag == 22072 and len(prefix) == 5 and b.take(16) == "0000000100000000")
                or (
                    tag == 21816
                    and len(prefix) == 6
                    and prefix[5] == "SPEC_FITING"
                    and b.take(27) == "000000011000000000100000000"
                )
            )
            and b.num(8) == n
            and b.take(16) == "0000010000010101",
            "water fitting count",
        )
        p = b.point(True)
        o.update(geometry=dict(PT0=p), ports={str(i + 1): v for i, (_, v) in enumerate(links)})
        detail = []
        for i in range(n):
            b.point()
            require(
                b.take(16) == ("0000001000010101" if i == n - 1 else "0000010000010101"),
                "fitting slot marker",
            )
            q = b.point(True)
            detail.append(q)
        require(b.pos == len(b.data), "fitting trailing data")
        o["repeat_points"] = detail
    elif cl == "TCH_PIPEVALVE":
        require(
            len(prefix) == 6
            and prefix[5] == "PROP_ISELVALUE"
            and mode == [4, 5, 5]
            and b.data[:45]
            in (
                "000011100001010101000000011000000001000010101",
                "000011100001010101000000011010000001000010101",
            ),
            "valve structure",
        )
        b.pos = 45
        pt = b.point(True)
        b.point()
        require(b.data[b.pos :] == "0000001100010101", "valve termination")
        o.update(geometry=dict(PT0=pt), auxiliary=[links[0][1]] if links[0][1] != "0" else [])
    elif cl == "TCH_PIPE":
        words = prefix[7:]
        if "PIPE_BOX_VISIBLE" in words:
            opts = [
                "ARROW_COLOR",
                "LINKED_DIM_TEXT",
                "PIPE_ARROW_LAYERID",
                "PIPE_BOX_ANGLE",
                "PIPE_BOX_COLOR",
                "PIPE_BOX_LEN",
                "PIPE_BOX_VISIBLE",
                "PIPE_BOX_WIDTH",
                "PIPE_OUTER_DN",
                "PIPE_SYSTEM_NAME",
                "PIPE_THICK",
                "TEXT_COLOR",
            ]
            require(
                len(words) == 14
                and words[:2] + words[3:11] + words[12:] == opts
                and b.num(8) == 12
                and b.data[405:435] == "000100000101110000001000010101",
                "water box keys",
            )
            dn = words[2]
            svc = words[11]
            require(
                re.fullmatch(r"DN[1-9][0-9]{0,3}", dn)
                and c.safe_label(svc)
                and svc
                and layer.removeprefix("V") == "PIPE-" + svc,
                "water box service",
            )
            b.pos = 435
            a = b.point(True)
            z = b.point(True)
            require(
                len(b.data) - b.pos == 214
                and b.data[-22:] in ("0000010000010000010101", "0000000000010000010101")
                and math.dist(a, z) > 0.001
                and 5 <= n <= 7
                and mode == [5] + [4] * (n - 3) + [5, 5],
                "water box structure",
            )
            o.update(
                fields=dict(SYSTYPE=svc, DN_LABEL=dn),
                geometry=dict(START=a, END=z),
                ports={str(i + 1): v for i, (_, v) in enumerate(links[1:3]) if v != "0"},
                other_references=[v for _, v in links[3:-2] if v != "0"],
                auxiliary=[],
                storage_variant="water_box",
                warnings=["linked_text_is_not_a_measured_dn"],
            )
            require(h not in o["ports"].values(), "pipe self port")
            return o
        require(
            7 <= len(words) <= 11
            and words.count("PIPE_SYSTEM_NAME") == words.count("LINKED_DIM_TEXT") == 1,
            "key count",
        )
        s = words.index("PIPE_SYSTEM_NAME") + 1
        i = words.index("LINKED_DIM_TEXT") + 1
        svc = words[s]
        label = words[i]
        require(
            svc and c.safe_label(svc) and re.fullmatch(r"DN[1-9][0-9]{0,3}", label),
            "not a known linked DN",
        )
        opts = [q for v, q in enumerate(words) if v not in (s, i)]
        allowed = [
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
            opts == [k for k in allowed if k in opts]
            and set(allowed) - {"PIPE_DIM_DN_TYPE", "PIPE_OUTER_DN", "PIPE_SHOWFLOW", "PIPE_THICK"}
            <= set(opts)
            and ("PIPE_THICK" in opts) == ("PIPE_OUTER_DN" in opts)
            and b.num(8) == len(opts),
            "water key order",
        )
        b.pos = (
            96
            + 18 * ("PIPE_DIM_DN_TYPE" in opts)
            + 152 * ("PIPE_OUTER_DN" in opts)
            + 3 * ("PIPE_SHOWFLOW" in opts)
        )
        require(
            b.data[b.pos - 30 : b.pos]
            in ("000100000101110000001000010101", "010100000101110000001000010101"),
            "water axis marker",
        )
        a = b.point(True)
        z = b.point(True)
        require(
            math.dist(a, z) > 0.001
            and len(b.data) - b.pos in (150, 214)
            and b.data.endswith("0000010000010000010101"),
            "pipe terminator",
        )
        require(5 <= n <= 9 and mode == [5] + [4] * (n - 3) + [5, 5], "pipe link pattern")
        o.update(
            fields=dict(SYSTYPE=svc, DN_LABEL=label),
            geometry=dict(START=a, END=z),
            ports={str(i + 1): v for i, (_, v) in enumerate(links[1:3]) if v != "0"},
            other_references=[v for _, v in links[3:-2] if v != "0"],
            auxiliary=[],
        )
        if layer.removeprefix("V") != "PIPE-" + svc:
            o["warnings"].append("service_spelling")
        o["warnings"].append("linked_text_is_not_a_measured_dn")
    require(h not in o["ports"].values(), "self port")
    return o


def decode(r):
    require(type(r) is list and len(r) == 9, "record fields")
    h, cl, layer, n, v, hn, hr, tn, tr = r
    require(
        re.fullmatch(r"[1-9A-F][0-9A-F]{0,15}", h)
        and cl in c.AIR | c.WATER | {TITLE, c.DIM}
        and 0 < tn <= 65536,
        "scope",
    )
    b = c.Bits(v, n, True)
    tag = b.bs()
    require(
        (cl == "TCH_PIPEFITTING" and tag == 21816)
        or tag == (21816 if cl in ("TCH_PIPE", "TCH_PIPEVALVE") else 22072),
        "record tag",
    )
    links = c.handles(hr, hn)
    t = c.Bits(tr, tn)
    prefix = []
    for i in range(25):
        word = t.string(True)
        if word == c.BEGIN:
            break
        require(c.safe_label(word), "header word")
        prefix.append(word)
    else:
        raise ValueError("map start")
    if cl in c.AIR or cl == c.DIM:
        return air(h, cl, layer, b, t, links, prefix)
    return other(h, cl, layer, tag, b, t, links, prefix)
