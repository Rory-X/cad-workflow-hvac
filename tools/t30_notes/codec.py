"""Bounded projections of ten observed AC1032 families. No string scanning or private value recovery."""

import re
import unicodedata
from eng import require
from t30_disk import codec as c
from t30_local.model import fingerprint
from t30_resave.codec import GUID

TEXT, MTEXT, DIM, MULTI, EQUIP, LEVEL, LEAD, ARROW, SHEET, SECTION = CLASSES = tuple(
    "TCH_" + a
    for a in (
        "TEXT",
        "MTEXT",
        "DIMENSION2",
        "PIPEMULTDIM",
        "EQUIPMENT",
        "ELEVATION",
        "MULTILEADER",
        "ARROW",
        "SHEET",
        "SYMB_SECTION",
    )
)
KEYS = ["T20d1", "T20d2", "T20d4"]
PRE = {
    LEVEL: ["标高注释在右侧"],
    LEAD: ["线下文字页宽"],
    MULTI: ["SerialNumberDimType", "多管标注基线距离", "多管标注对齐方式", "多管标注样式"],
}
SUB = {
    TEXT: 65,
    MTEXT: 65,
    DIM: 2,
    MULTI: 4,
    EQUIP: 1,
    LEVEL: 1,
    LEAD: 1,
    ARROW: 4,
    SHEET: 5,
    SECTION: 4,
}
HEAD = ["序号", "图例", "名称", "规格", "单位", "数量", "备注"]
OPAQUE = re.compile(r"(?:[ÌÍ][ËÌÍÎÏÐÞßáâãä])+")


def strings(encoded, size):
    """Verify both short and extended bit counts before reading complete UTF16 slots."""
    b = c.Bits(encoded, size, True)
    require(size >= 17 and b.data[-1] == "1", "string flag")

    def u16(i):
        return int.from_bytes(int(b.data[i : i + 16], 2).to_bytes(2, "big"), "little")

    lo = u16(size - 17)
    if lo >= 32768:
        require(size >= 33 and u16(size - 33) > 0, "extended length")
        size0 = (u16(size - 33) << 15) | (lo & 32767)
        require(size0 + 33 == size, "extended boundary")
    else:
        size0 = lo
        require(size0 + 17 == size, "short boundary")
    b.data = b.data[:size0]
    out = []
    while b.pos < size0:
        require(len(out) < 2400, "slot budget")
        n = b.bs()
        require(0 <= n <= 4096, "UTF16 size")
        raw = b.bytes(2 * n)
        try:
            v = raw.decode("utf-16le", errors="strict")
        except UnicodeError:
            raise ValueError("UTF16 encoding") from None
        require("\0" not in v, "NUL slot")
        out.append(v)
    require(b.pos == size0, "slot tail")
    return out


def visible(v, length=4096):
    require(
        type(v) is str
        and len(v) <= length
        and not OPAQUE.fullmatch(v)
        and all(ch in "\r\n\t" or unicodedata.category(ch) not in {"Cc", "Cf", "Cs"} for ch in v),
        "unsupported literal",
    )
    return v


def envelope(ss, kind, new):
    off = 5 if new else 0
    if new:
        require(
            len(ss) >= 5
            and re.fullmatch(r"[?@A-Z]{72}", ss[0])
            and len(ss[1]) in (6, 8, 10)
            and (len(ss[2]), len(ss[3])) in ((44, 40), (42, 40), (44, 42))
            and len(ss[4]) == 6
            and all(OPAQUE.fullmatch(v) for v in ss[1:5]),
            "unrecognized leading slots",
        )
    expected = PRE.get(kind, []) + [c.BEGIN]
    require(ss[off : off + len(expected)] == expected, "map prefix")
    off += len(expected)
    keyed = kind in (TEXT, MTEXT) and ss[off : off + len(KEYS)] == KEYS
    if keyed:
        off += len(KEYS)
    require(
        len(ss) >= off + 2
        and ss[off] == c.END
        and re.fullmatch(GUID, ss[off + 1])
        and ss.count(c.BEGIN) == ss.count(c.END) == 1,
        "map closure",
    )
    return keyed, ss[off + 2 :]


def positions(z, n, at):
    """Read fixed clear slots only. Opaque slots are shape checks, never a way to discover fields."""
    at = list(at)
    selection = set(at)
    require(
        len(z) == n
        and len(selection) == len(at)
        and all(0 <= j < n for j in at)
        and all(i in selection or OPAQUE.fullmatch(v) for i, v in enumerate(z)),
        "slot schema",
    )
    return [visible(z[i]) for i in at]


def sheet(z, links, bits, new):
    # Only the two validated seven-column row families. Do not generalize to other tables.
    rows, rest = divmod(len(links) - 5, 7)
    require(
        not rest and rows in (55, 60) and bits == (648 + 256 * rows if new else 1660 + 344 * rows),
        "table profile",
    )
    length = 7 * rows
    start = 4 * rows + 70
    cells = (
        positions(z, start + 4 * length + 1, [27, *range(start, start + 4 * length, 4)])
        if new
        else positions(z, 1 + length, range(1 + length))
    )
    require(
        cells[:8] == [" ", *HEAD] and all(t == 5 for t, v in links) and links[0][1] != "0",
        "table columns or reference kinds",
    )
    expected = {0}
    out = []
    for j in range(8, len(cells), 7):
        seq, glyph, name, spec, unit, qty, remark = cells[j : j + 7]
        require(
            re.fullmatch("[1-9][0-9]{0,5}", seq)
            and re.fullmatch("[0-9]{1,7}", qty)
            and (not out or int(seq) == 1 + int(out[-1]["serial"]))
            and name.strip()
            and spec.strip()
            and len(name) <= 96
            and len(spec) <= 128
            and len(remark) <= 512
            and unit in ("个", "台"),
            "table row",
        )
        require(
            not glyph or re.fullmatch(r"\^B\{BLOCK=[^;{}]{1,128};FLAG=[0-9]+;\}\{\}", glyph),
            "legend syntax",
        )
        if glyph:
            expected.add(j + 5)
        # Reject an unexpected alignment; the graphic directive itself must never be run or exposed.
        out.append(
            dict(
                serial=seq,
                name=name,
                spec=spec,
                unit=unit,
                quantity=qty,
                remark=remark,
                legend_sha256=fingerprint(glyph) if glyph else None,
                legend_name_sha256=fingerprint(glyph[9:].split(";", 1)[0]) if glyph else None,
                legend_handle=links[j + 5][1] if glyph else None,
            )
        )
    require({i for i, (_, v) in enumerate(links) if v != "0"} == expected, "legend references")
    return out


def linked(kind, z, links, bits, new):
    types = [t for t, h in links]
    values = [h for t, h in links]
    targets = [h for t, h in links if t == 4]
    n = len(targets)
    require("0" not in targets and len(set(targets)) == n, "null or duplicate target")
    if kind == MULTI:
        require(
            n in (1, 2, 3)
            and types == [5, 5] + [4] * n
            and "0" not in values
            and bits in ((440,) if new else (646, 710)),
            "multidim references",
        )
        clear = positions(z, 8, [7]) if new else positions(z, 1, [0])
    else:
        require(
            n in (0, 1, 3)
            and types == [4] * n + [5] * (2 + new)
            and values[n] != "0"
            and values[n + 1 :] == ["0"] * (1 + new),
            "equipment references",
        )
        require(
            bits
            in (
                {0: (332,), 1: (488, 552, 616, 680, 744), 3: (928, 992, 1056)}
                if new
                else {0: (608,), 1: (788, 852, 916, 980, 1044, 1108), 3: (1276, 1340, 1404)}
            )[n],
            "equipment data shape",
        )
        clear = (
            positions(z, 16 + 6 * n, {0: [1, 2], 1: [5, 6, 7, 8], 3: [5, 6, 11, 12, 17, 18, 19, 20]}[n])
            if new
            else positions(z, 2 + 2 * n, range(2 + 2 * n))
        )
    require(not any(clear), "unexpected auxiliary text")
    return targets


def dimension(z, bits, new):
    if not new:
        expected = {
            852: 7,
            842: 6,
            820: 3,
            460: 1,
            448: 0,
            384: 0,
            514: 0,
            450: 0,
            590: 0,
            588: 0,
            582: 0,
            648: 0,
            792: 0,
            580: 0,
        }
        require(bits in expected, "dimension data shape")
        vals = positions(z, expected[bits], range(expected[bits]))
    else:
        require(
            (bits, len(z))
            in {(168, n) for n in (7, 8, 9, 10, 11, 20, 26, 28)} | {(296, 9), (296, 10), (424, 11)},
            "dimension data shape",
        )
        where = (
            range(14, len(z), 2)
            if len(z) >= 20
            else [8]
            if bits == 168 and len(z) == 10 and not OPAQUE.fullmatch(z[8])
            else []
        )
        vals = positions(z, len(z), where)
    require(all(re.fullmatch(r"[0-9]{1,9}", v) for v in vals), "dimension literal")
    return vals


def decode(row, profile):
    h, kind, _, bits, body, hn, hr, tn, tr = row[:9]
    require(kind in CLASSES and profile in ("map32", "resaved"), "unsupported profile")
    new = profile == "resaved"
    b = c.Bits(body, bits, True)
    tag = b.bs()
    expected = (21816 if kind in PRE else 22072) if new else 32
    require(tag == expected and b.pos == 18, "unconfirmed data marker")
    keyed, z = envelope(strings(tr, tn), kind, new)
    require(
        b.num(8) == ((4 if kind == TEXT and not keyed else SUB[kind]) if new else 0), "family prefix"
    )
    links = c.handles(hr, hn)
    require(links and not any(t == 4 and v == h for t, v in links), "missing or self reference")
    vals = []
    targets = []
    lines = []
    if kind in (TEXT, MTEXT):
        require(
            links[0][0] == 5
            and links[0][1] != "0"
            and links[1:] == ([(4, "0"), (4, "0")] if new else []),
            "text references",
        )
        shapes = (
            ((228, 292) if new else (496, 560))
            if kind == MTEXT
            else ((212, 276, 340) if new else (356, 420, 484))
            if keyed
            else ((168,) if new else (312,))
        )
        require(bits in shapes and (keyed or kind == TEXT), "text data shape")
        vals = positions(z, 6 if kind == TEXT else 8, [1]) if new else positions(z, 1, [0])
        require(bool(vals[0]) == keyed, "text key shape")
    elif kind in (EQUIP, MULTI):
        targets = linked(kind, z, links, bits, new)
    elif kind == SHEET:
        lines = sheet(z, links, bits, new)
    elif kind == DIM:
        require(len(links) == 1 and links[0][0] == 5 and links[0][1] != "0", "dimension references")
        vals = dimension(z, bits, new)
    else:
        types, nonzero, after, before, n, slots = {
            LEVEL: (2, 2, (462,), (748,), 11, [5, 9]),
            LEAD: (2, 2, (722, 850), (1092, 1220, 1284), 15, [7, 8]),
            ARROW: (2, 1, (340, 404, 468), (619, 683, 747), 11, [5, 10]),
            SECTION: (3, 3, (818,), (1166,), 19, [7, 8]),
        }[kind]
        require(
            [t for t, v in links] == [5] * types
            and [v != "0" for t, v in links] == [True] * nonzero + [False] * (types - nonzero)
            and bits in (after if new else before),
            "symbol shape",
        )
        vals = positions(z, n, slots) if new else positions(z, 2, [0, 1])
        if kind in (LEVEL, ARROW):
            require(not vals[1], "extra symbol text")
    return dict(literals=vals, targets=targets, lines=lines)
