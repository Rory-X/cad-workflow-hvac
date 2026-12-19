"""Minimal bounded data readers for observed TCH record families.

Input is a named object's remaining DWG data / handle / string streams, after
ACadSharp has already checked class and handle identity. These are file fields,
not active properties. Do not publish arbitrary maps, evaluate expressions, or
interpret opaque data beyond the explicitly supported structural patterns.
"""

import base64
import struct
import math
import re
from eng import require

BEGIN = "TDBXDATAMAP_BLOCK_BEGIN_"
END = "TDBXDATAMAP_BLOCK_END_"
AIR = {"TCH_DBHVACDUCT", "TCH_DBHFITTING", "TCH_DBHEQUIPMENT"}
WATER = {"TCH_PIPE", "TCH_PIPEFITTING", "TCH_PIPEVALVE"}
MODERN = "AC1032"
BYTES = tuple(f"{i:08b}" for i in range(256))


class Bits:
    def __init__(self, data, size, ceil=False):
        require(
            type(size) is int and 0 <= size <= 524288 and type(data) is str and len(data) <= 90000,
            "invalid data size",
        )
        blob = base64.b64decode(data, validate=True)
        required = (size + 7) // 8 if ceil else size // 8
        require(len(blob) == required, "record truncated")
        self.data = "".join(BYTES[x] for x in blob)[:size]
        self.pos = 0

    def take(self, n):
        stop = self.pos + n
        require(0 <= n <= 65536 and stop <= len(self.data), "truncated field")
        raw = self.data[self.pos : stop]
        self.pos = stop
        return raw

    def num(self, n):
        return int(self.take(n), 2)

    def bytes(self, n):
        return self.num(n * 8).to_bytes(n, "big") if n else b""

    def bs(self):
        c = self.num(2)
        if c == 0:
            return int.from_bytes(self.bytes(2), "little", signed=True)
        if c == 1:
            return self.num(8)
        return 0 if c == 2 else 256

    def bd(self):
        code = self.num(2)
        require(code != 3, "invalid real code")
        v = struct.unpack("<d", self.bytes(8))[0] if code == 0 else 1.0 if code == 1 else 0.0
        require(math.isfinite(v) and abs(v) < 1.0e12 and (v == 0 or abs(v) > 1e-200), "invalid real")
        return v

    def string(self, wide):
        n = self.bs()
        require(0 <= n <= 4096, "unsupported string length")
        s = (
            self.bytes(n * (2 if wide else 1))
            .decode("utf-16le" if wide else "gbk", errors="strict")
            .rstrip("\0")
        )
        require("\0" not in s, "invalid string")
        return s

    def point(self, shifted=False):
        xyz = [round(self.bd(), 6) for _ in range(3)]
        require(all(abs(v) < 1e10 for v in xyz), "point range")
        return [xyz[2], xyz[0], xyz[1]] if shifted else xyz


def handles(encoded, n):
    require(0 <= n <= 65536, "handle size")
    b = Bits(encoded, n)
    result = []
    while b.pos < len(b.data):
        typ = b.num(4)
        size = b.num(4)
        require(typ in (2, 3, 4, 5) and size <= 8, "unsupported handle family")
        result.append((typ, format(int.from_bytes(b.bytes(size), "big"), "X")))
        require(len(result) <= 512, "unbounded reference list")
    return result


def safe_label(s):
    return type(s) is str and len(s) <= 90 and not any(ord(x) < 32 for x in s)


def map_data(row, version):
    h, cls, layer, n, raw, hn, hr, tn, tr = row
    b = Bits(raw, n, True)
    tag = b.bs()
    links = handles(hr, hn)
    newer = tag == 22072
    require(
        (tag == 20 and version in ("AC1015", "AC1018", "AC1021")) or (newer and version == MODERN),
        "unsupported air version",
    )
    if not newer:
        require(len(b.data) >= 115, "short legacy header")
        sub = b.data[74:86]
        require(sub in ("100000000010", "100000001000"), "unknown legacy header")
        b.pos = 96 if cls == "TCH_HVACDIMENSION" else (106 if sub == "100000000010" else 114)
    split = version in ("AC1021", MODERN)
    text = Bits(tr, min(tn, 65536)) if split else b

    def read():
        return text.string(split)

    for _ in range(14 if newer else 1):
        if read() == BEGIN:
            break
    else:
        raise ValueError("no named property map")
    props = {}
    refkeys = []
    kinds = {}
    for _ in range(320):
        name = read()
        if name == END:
            break
        require(safe_label(name) and name and name not in props, "duplicate or unsupported property")
        kind = b.bs()
        kinds[name] = kind
        if kind == 3:
            v = b.bs()
        elif kind == 5:
            v = round(b.bd(), 6)
        elif kind == 8:
            v = read()
        elif kind in (16389, 16391):
            require(b.num(16) == 0, "unsupported point layout")
            v = b.point()
        elif kind in (19, 21):
            refkeys.append((name, kind))
            v = None
        else:
            raise ValueError("unsupported property type")
        props[name] = v
    else:
        raise ValueError("unclosed map")
    if cls == "TCH_HVACDIMENSION":
        require(
            props.get("DXF") == cls
            and tag == 20
            and all(kinds.get(k) == 16389 for k in ("Pt6", "Pt7"))
            and all(kinds.get(k) == 8 and safe_label(props[k]) for k in ("S0", "S1")),
            "unconfirmed dimension",
        )
        return tag, props, {}
    require(
        "Runtime" in props and kinds["Runtime"] == 3 and props.get("DXF", cls) == cls,
        "unconfirmed runtime or class",
    )
    for name, value in props.items():
        if name.startswith("IdCNT"):
            require(
                (kinds[name] == 19 or (tag == 20 and value == 0 and kinds[name] == 3))
                and re.fullmatch("IdCNT[1-9][0-9]?", name),
                "unsupported port slot",
            )
        if name in ("Start", "End", "Pt0", "Pt1", "Pt2", "Pt3"):
            require(kinds[name] == 16389, "invalid point type")
        if name == "I0":
            require(kinds[name] == 3, "invalid shape flag")
        if name in ("R2", "R3", "R5", "R6", "R7", "R8", "R9", "R10", "R27", "R28"):
            require(kinds[name] == 5, "invalid numeric type")
        if name in ("S3", "S4", "S5"):
            require(safe_label(value), "unsupported label")

    # Slot order is defined by the map, never by comparing value ranges or UUIDs.
    def matches(start):
        return (
            start >= 0
            and start + len(refkeys) <= len(links)
            and all(links[start + i][0] == (4 if typ == 19 else 5) for i, (_, typ) in enumerate(refkeys))
        )

    if any(s.startswith("IdCNT") for s, _ in refkeys):
        if newer:
            start = 0
            require(matches(start), "modern handle type sequence")
        else:
            anchor = next((i for i, (key, _) in enumerate(refkeys) if key == "Thisid"), None)
            if anchor is None:
                # Older copied instances can omit Thisid. Accept only the tightly bounded
                # suffix variant, with all IDs in map order and none pointing to self.
                index = len(links) - len(refkeys)
                offsets = (
                    [index]
                    if index in (2, 3)
                    and matches(index)
                    and all(x != h for _, x in links[index:])
                    and all(typ == 5 or (typ == 4 and x == h) for typ, x in links[:index])
                    else []
                )
                props["disk_suffix_reference"] = True
            else:
                offsets = [
                    i - anchor for i, (_, v) in enumerate(links) if v == h and matches(i - anchor)
                ]
            require(len(offsets) == 1, "ambiguous legacy self-reference")
            start = offsets[0]
        for i, (key, _) in enumerate(refkeys):
            props[key] = links[start + i][1]
    ports = {key[5:]: v for key, v in props.items() if key.startswith("IdCNT") and v and v != "0"}
    require(h not in ports.values(), "self-referencing port")
    if newer and cls == "TCH_DBHVACDUCT":
        require(b.take(36) == "010000001100010101010000010000010101", "unsupported duct tail")
        for label in ("Start", "End"):
            if label in props:
                props["stored_" + label] = props[label]
        props["Start"] = b.point(shifted=True)
        props["End"] = b.point(shifted=True)
        require(
            len(b.data) - b.pos in (36, 100, 164)
            and b.data[-36:]
            in (
                "100110010000010000010101101010101010",
                "111100010000010000010101101010101010",
                "111001010000010000010101101010101010",
            ),
            "unknown end geometry",
        )
        if "S3" not in props:
            for _ in range(29):
                read()
            s = read()
            require(safe_label(s) and s, "missing system name")
            props["S3"] = s
    return tag, props, ports


def base(h, cl, layer, kind, tag):
    return dict(
        handle=h,
        dxf_class=cl,
        layer=layer,
        kind=kind,
        layout_tag=tag,
        fields={},
        geometry={},
        ports={},
        inferred={},
        warnings=[],
    )


def air_record(row, version):
    h, cl, layer = row[:3]
    tag, props, ports = map_data(row, version)
    rt = props["Runtime"]
    s4 = props.get("S4")
    s5 = props.get("S5")
    if cl == "TCH_DBHVACDUCT":
        require(rt == 1, "unexpected duct runtime")
        kind = "duct"
        require(
            "Start" in props and "End" in props and math.dist(props["Start"], props["End"]) > 0.001,
            "invalid duct span",
        )
    elif cl == "TCH_DBHFITTING":
        kind = {2: "elbow", 4: "reducer", 5: "tee", 9: "flange"}.get(rt, "air_fitting")
    else:
        kind = "air_equipment"
        if rt == 8 and s4 == "风机盘管":
            kind = "fcu"
        elif rt == 6 and s4 == "风阀" and s5 in ("柔性风管", "软接头"):
            kind = "flex"
        elif rt == 11 and s4 == "风口":
            kind = "terminal"
    out = base(h, cl, layer, kind, tag)
    out["ports"] = ports
    out["fields"] = {
        "RUNTIME": rt,
        **{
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
                "S3",
                "S4",
                "S5",
            )
            if k in props
        },
    }
    out["geometry"] = {
        k.upper(): props[k] for k in ("Start", "End", "Pt0", "Pt1", "Pt2", "Pt3") if k in props
    }
    for key in ("Start", "End"):
        if "stored_" + key in props and math.dist(props["stored_" + key], props[key]) > 0.15:
            out.setdefault("historic_points_not_wcs", {})[key.upper()] = props["stored_" + key]
            out["warnings"].append("stored_" + key + "_not_current_geometry")
    if kind in ("air_equipment", "air_fitting"):
        out["warnings"].append("runtime_or_subtype_not_qualified")
    if props.get("disk_suffix_reference"):
        out["warnings"].append("legacy_suffix_without_named_self_reference")
    if kind == "flex":
        out["warnings"].append("flex_map_values_not_com_dimensions")
    if tag == 20:
        out["warnings"].append("legacy_schema_no_normalized_dimensions")
    return out


def water_record(row, version):
    h, cl, layer, n, raw, hn, hr, tn, tr = row
    b = Bits(raw, n, True)
    tag = b.bs()
    links = handles(hr, hn)
    modern = tag == 21816
    require(
        modern and version == MODERN or tag in (16, 20) and version in ("AC1015", "AC1018"),
        "unsupported pipe version",
    )
    k = {"TCH_PIPE": "pipe", "TCH_PIPEFITTING": "pipe_fitting", "TCH_PIPEVALVE": "pipe_valve"}[cl]
    out = base(h, cl, layer, k, tag)
    out["geometry"] = {}
    if modern:
        if k == "pipe":
            require(
                b.data[400:435].endswith("0000101110000001000010101") and links and links[0][0] == 5,
                "unconfirmed pipe header",
            )
            b.pos = 435
            t = Bits(tr, min(tn, 65536))
            strings = []
            for _ in range(64):
                v = t.string(True)
                if v == BEGIN:
                    break
                strings.append(v)
            else:
                raise ValueError("missing pipe field boundary")
            for key, label in [("PIPE_SYSTEM_NAME", "SYSTYPE"), ("LINKED_DIM_TEXT", "DN_LABEL")]:
                require(strings.count(key) == 1 and strings[-1] != key, "missing pipe metadata")
                value = strings[strings.index(key) + 1]
                require(safe_label(value), "bad pipe metadata")
                out["fields"][label] = value
            require(
                out["fields"]["SYSTYPE"]
                and layer.removeprefix("V") == "PIPE-" + out["fields"]["SYSTYPE"],
                "pipe service conflicts with layer",
            )
            if re.fullmatch(r"DN[1-9][0-9]{0,3}", out["fields"]["DN_LABEL"]):
                out["inferred"]["DNDIAMETER"] = dict(
                    value=int(out["fields"]["DN_LABEL"][2:]), basis="linked_dn_label_only"
                )
            links = links[1:]
        elif k == "pipe_fitting":
            b.pos = 69
        else:
            raise ValueError("unsupported modern valve layout")
    else:
        sub = b.data[74:86]
        require(
            (tag == 20 and sub == "100000000010")
            or (tag == 16 and (sub == "100000000000" or (k == "pipe" and sub == "100000000100"))),
            "unknown water header",
        )
        b.pos = (
            {"pipe": 118, "pipe_fitting": 152, "pipe_valve": 102}[k]
            - (2 if tag == 16 else 0)
            + (8 if tag == 16 and sub == "100000000100" else 0)
        )
        out["warnings"].append("legacy_water_candidates_require_reciprocity_and_geometry")
    if k == "pipe":
        a, c = b.point(modern), b.point(modern)
        require(math.dist(a, c) > 0.001, "degenerate pipe")
        out["geometry"] = dict(START=a, END=c)
        out["inferred"]["LENGTH"] = dict(value=round(math.dist(a, c), 6), basis="endpoint_chord")
        require(len(links) >= 2 and links[0][0] == links[1][0] == 4, "no pipe node references")
        out["ports"] = {str(i + 1): j for i, (_, j) in enumerate(links[:2]) if j != "0"}
        out["other_references"] = [j for code, j in links[2:] if code == 4 and j != "0"]
    else:
        out["geometry"]["PT0"] = b.point(modern)
        if k == "pipe_fitting":
            require(
                1 <= len(links) <= 16 and all(code == 4 and j != "0" for code, j in links),
                "unconfirmed node references",
            )
            out["ports"] = {str(i + 1): j for i, (_, j) in enumerate(links)}
        else:
            require(links and links[0][0] == 4 and links[0][1] != "0", "missing valve reference")
            out["ports"] = {"1": links[0][1]}
    require(h not in out["ports"].values(), "pipe self reference")
    return out


LEGACY = {"TCH_VENTPIPE", "TCH_DUCTNODE", "TCH_AIRLETS"}
DIM = "TCH_HVACDIMENSION"
TYPES = AIR | WATER | LEGACY | {DIM}


def legacy_air(row, version):
    h, cl, layer, n, raw, hn, hr, tn, tr = row
    b = Bits(raw, n, True)
    tag = b.bs()
    links = handles(hr, hn)
    require(
        tag == 16 and version == "AC1015" and b.data[74:86] == "100000000000",
        "unrecognized legacy duct family",
    )
    k = {"TCH_VENTPIPE": "legacy_duct", "TCH_DUCTNODE": "legacy_node", "TCH_AIRLETS": "legacy_outlet"}[
        cl
    ]
    out = base(h, cl, layer, k, tag)
    out["warnings"].append("legacy_air_candidates_require_reciprocity_and_geometry")
    b.pos = {"legacy_duct": 116, "legacy_node": 150, "legacy_outlet": 190}[k]
    if k == "legacy_duct":
        start, end = b.point(), b.point()
        require(math.dist(start, end) > 0.001, "zero duct segment")
        out["geometry"] = dict(START=start, END=end)
        require(len(links) >= 2 and all(code == 4 for code, j in links[:2]), "legacy end reference type")
        out["other_references"] = [j for code, j in links[2:] if code == 4 and j != "0"]
        links = links[:2]
    else:
        links = [t for t in links if t[0] == 4]
        require(len(links) <= 16, "unsupported junction")
        if k == "legacy_node" and links:
            for i in range(len(links)):
                out["geometry"]["PT" + str(i)] = b.point()
                if i < len(links) - 1:
                    for _ in range(3):
                        b.bd()
                    b.take(42)
        else:
            out["geometry"]["PT0"] = b.point()
    out["ports"] = {str(i + 1): j for i, (_, j) in enumerate(links) if j != "0"}
    return out


def dimension(row, version):
    tag, props, _ = map_data(row, version)
    out = base(row[0], row[1], row[2], "hvac_dimension", tag)
    out["geometry"] = {k.upper(): props[k] for k in ("Pt6", "Pt7")}
    out["fields"] = {"S0": props["S0"], "S1": props["S1"]}
    out["warnings"].append("text_is_not_a_binding_or_a_physical_measurement")
    return out


def decode_record(row, version):
    cl = row[1]
    if cl in AIR:
        return air_record(row, version)
    if cl in WATER:
        return water_record(row, version)
    if cl in LEGACY:
        return legacy_air(row, version)
    if cl == DIM:
        return dimension(row, version)
    raise ValueError("unrecognized class")
