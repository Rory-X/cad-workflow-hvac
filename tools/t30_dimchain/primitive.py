"""Observed layouts, not a general TCH dimension API. No heuristic offset search or opaque decoding."""

import math
import struct
from eng import require
from t30_notes import codec as notes
from t30_disk import codec as c

TEXT = notes.TEXT
MTEXT = notes.MTEXT
DIM = notes.DIM
KINDS = (TEXT, MTEXT, DIM)
# Exact prefixes *after* the observed common header. Coordinate order differs after save.
PREFIX = {
    DIM: (("80201",), ("0215",)),
    TEXT: (
        ("80202", "80241541640D0102", "8024149A9999999999E93F41640D0102"),
        ("0415", "41541640D010415", "4149A9999999999E93F41640D010415"),
    ),
    MTEXT: (
        ("80241541640D0102", "8024149A9999999999E93F41640D0102", "802414666666666666E63F41640D0102"),
        ("41541640D010415", "4149A9999999999E93F41640D010415", "414666666666666E63F41640D010415"),
    ),
}
TEXT_TAIL = {
    "000000000000031020700",
    "000000000000051020700",
    "000000000000071020500",
    "000000000000071020700",
    "000000000000041020700",
    "000000000000049020700",
}
MT_TAIL = {
    "000000000000031020A00010000000000001A500676666666666F63F",
    "000000000000051020A00010000000000001A5000000000000000040",
    "000000000000091020A00010000000000001A5000000000000001040",
    "000000000000071020A00010000000000001A5006766666666660640",
    "000000000000051020A00010000000000101B9000000000000000040",
    "0000000000000B1020A00010000000000101B9006766666666661640",
    "000000000000051020A000126A66666665E591000000000000000040",
    "000000000000051020A000100000000000418D000000000000000040",
    "000000000000051020A000119999999999D989000000000000000040",
    "000000000000041020A00010000000000001A5009A9999999999F93F",
}


def header(b, kind, saved):
    factor = None
    if saved:
        require(b.bs() == 22072 and b.pos == 18, "saved marker")
    else:
        # For these three classes the 10-bit prefix is followed by an unaligned binary64.
        # Do not rewrite the release's earlier marker check. This is independent evidence.
        require(b.take(10) == "0000100000", "source prefix")
        factor = struct.unpack("<d", b.bytes(8))[0]
        require(
            math.isfinite(factor)
            and (
                factor == 100.0
                if kind == DIM
                else factor in (50.0, 100.0, 200.0)
                if kind == TEXT
                else factor == 100.0
                or factor.hex()
                in (
                    "0x1.0a4ac9592b2ecp+7",
                    "0x1.d9301d84eae34p+6",
                    "0x1.d8d5712b6fb75p+6",
                    "0x1.d93c5e7ec3662p+6",
                )
            ),
            "header real",
        )
    prefix = PREFIX[kind][saved]
    options = [
        (i, v) for i, v in enumerate(prefix) if b.data.startswith(f"{int(v, 16):0{len(v) * 4}b}", b.pos)
    ]
    require(len(options) == 1, "nonunique or unsupported payload prefix")
    mode, pattern = options[0]
    b.take(4 * len(pattern))
    p = b.point(shifted=saved)
    require(all(abs(x) <= 1e8 for x in p) and all(abs(x) > 1 for x in p[:2]), "anchor range")
    return p, factor, mode


def text(b, kind, saved, z, keyed, mode, links):
    require(
        links
        and links[0][0] == 5
        and links[0][1] != "0"
        and links[1:] == ([(4, "0"), (4, "0")] if saved else []),
        "text references",
    )
    require(keyed == (kind != TEXT or mode != 0), "map envelope")
    values = notes.positions(z, 6 if kind == TEXT else 8, [1]) if saved else notes.positions(z, 1, [0])
    require(bool(values[0]) == keyed, "content slot")
    if saved:
        require(b.data[b.pos :] == ("" if kind == TEXT else "0000001000010101"), "text suffix")
    else:
        count = 84 if kind == TEXT else 224
        require(len(b.data) - b.pos == count, "text bit count")
        require(
            f"{b.num(count):0{count // 4}X}" in (TEXT_TAIL if kind == TEXT else MT_TAIL),
            "unrecognized source text suffix",
        )
    return dict(literals=values)


def xy(b, inverse):
    pair = struct.unpack("<dd", b.bytes(16))
    require(all(math.isfinite(v) and 1 < abs(v) <= 1e8 for v in pair), "nonfinite auxiliary position")
    return [round(v, 6) for v in (pair[::-1] if inverse else pair)]


def source_chain(b, anchor, literals):
    angle = b.bd()
    offset = b.bd()
    n = b.bs()
    require(
        angle in (0.0, -math.pi / 2, 1.5 * math.pi)
        and 0 < abs(offset) < 1000
        and n in (1, 2, 3, 4, 5, 7),
        "chain header",
    )
    lengths = [b.bd() for _ in range(n)]
    require(all(1 < v < 1e6 for v in lengths), "intervals")
    flag = b.bs()
    require(flag in (128, 130, 132), "chain flags")
    count = b.bs() if flag != 128 else 0
    require(
        (flag == 128 and count == 0)
        or (flag == 130 and 1 <= count <= min(2, n))
        or (flag == 132 and 1 <= count <= n),
        "detail count",
    )
    require(len(literals) == (count if flag == 132 else 0), "literal count")
    indexes = []
    aux = []
    mapped = {}
    for i in range(count):
        idx = b.bs()
        require(0 <= idx < n and idx not in indexes, "ambiguous index")
        indexes.append(idx)
        if flag == 130:
            aux.append(xy(b, False))
        else:
            mapped[idx] = literals[i]
    require(b.take(2) == "10" and b.pos == len(b.data), "chain tail")
    pts = [anchor[:2]]
    segments = []
    x, y = anchor[:2]
    for i, d in enumerate(lengths):
        if angle == 0:
            x += d
        else:
            y -= d
        pt = [round(x, 6), round(y, 6)]
        pts.append(pt)
        txt = mapped.get(i)
        segments.append(
            dict(
                index0=i,
                stored_interval=round(d, 6),
                literal=txt,
                interval_minus_literal=round(d - int(txt), 6) if txt is not None else None,
            )
        )
    return dict(
        angle_rad=angle,
        offset_raw=offset,
        segments=segments,
        points_xy=pts,
        attachment_indices=indexes,
        aux_xy=aux,
        flags=flag,
    )


def saved_shape(b, z, literals):
    # Only one actual anchor and explicit auxiliary points. Opaque scalars do not yield lengths.
    require(b.pos == 168 and len(b.data) in (168, 296, 424), "saved coordinate frame")
    aux = [xy(b, True) for _ in range((len(b.data) - b.pos) // 128)]
    require(b.pos == len(b.data) and not (aux and literals), "mixed suffix")
    sizes = [len(v) for v in z]
    require(
        sizes[0] == 6 and sizes[1] in (40, 42) and sizes[2] in (40, 42, 44) and sizes[3] == 6,
        "opaque prefix",
    )
    shape = []
    for n in (1, 2, 3, 4, 5, 7):
        expected = [46] * n + [10]
        if literals:
            expected += [6] + [w for txt in literals for w in (6, len(txt))]
        if aux:
            expected += [6] + [6] * len(aux)
        expected += [6]
        if sizes[4:] == expected and n >= max(len(aux), len(literals)):
            shape.append(n)
    require(len(shape) == 1, "opaque structure mismatch")
    return dict(
        angle_rad=None,
        offset_raw=None,
        segments=None,
        points_xy=None,
        attachment_indices=None,
        aux_xy=aux,
        flags=None,
        shape_count_hint=shape[0],
    )


def decode(r, profile):
    h, kind, _, size, body, hn, hr, tn, tr = r[:9]
    require(kind in KINDS and profile in ("resaved", "map32"), "class/profile")
    saved = profile == "resaved"
    b = c.Bits(body, size, True)
    keyed, z = notes.envelope(notes.strings(tr, tn), kind, saved)
    lk = c.handles(hr, hn)
    anchor, factor, mode = header(b, kind, saved)
    require(lk and lk[0][1] != h, "self or missing style slot")
    common = dict(
        anchor=anchor, reference_handle=lk[0][1], header_real=factor, segment_measurement_verified=False
    )
    if kind != DIM:
        require(
            size
            in (
                ((168, 212, 276, 340) if kind == TEXT else (228, 292))
                if saved
                else ((312, 356, 420, 484) if kind == TEXT else (496, 560))
            ),
            "text frame length",
        )
        return common | text(b, kind, saved, z, keyed, mode, lk)
    require(
        not keyed and len(lk) == 1 and lk[0][0] == 5 and lk[0][1] != "0" and anchor[2] == 0,
        "dimension reference",
    )
    vals = notes.dimension(z, size, saved)
    return (
        common
        | dict(literals=vals)
        | (saved_shape(b, z, vals) if saved else source_chain(b, anchor, vals))
    )
