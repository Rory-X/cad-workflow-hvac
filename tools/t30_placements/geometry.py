"""Block-local anchors and row/column cells to drawing axes. Never reinterpret distances as mm."""

import math
from eng import require
from t30_local.model import point_dist

IDENTITY = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.0, 0.0))


def num(v, cap=1e12):
    return type(v) in (float, int) and abs(v) < cap and math.isfinite(v)


def vector(v, cap=1e12):
    return type(v) in (tuple, list) and len(v) == 3 and all(num(n, cap) for n in v)


def unit(v):
    mag = math.hypot(*v)
    require(1e-10 < mag < 1e6, "无效法线")
    return tuple(x / mag for x in v)


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def transform(matrix, point, origin=True):
    ans = tuple(
        math.fsum([matrix[3][k] if origin else 0.0, *(point[i] * matrix[i][k] for i in range(3))])
        for k in range(3)
    )
    require(vector(ans), "复合坐标超出范围")
    return ans


def chain(parent, local):
    if parent == IDENTITY:
        return local
    return tuple(transform(parent, v, i == 3) for i, v in enumerate(local))


def placement(ins, base, row, col):
    # Origin belongs to the referenced definition, whereas array spacing is in insertion OCS.
    origin, scales, angle, normal = ins[4:8]
    nr, nc, dr, dc = ins[8:12]
    require(type(row) is int and type(col) is int and 0 <= row < nr and 0 <= col < nc, "无此阵列单元")
    n = unit(normal)
    x = unit(cross(IDENTITY[1] if abs(n[0]) < 1 / 64 and abs(n[1]) < 1 / 64 else IDENTITY[2], n))
    y = unit(cross(n, x))
    co, si = math.cos(angle), math.sin(angle)
    u = tuple(co * a + si * b for a, b in zip(x, y))
    v = tuple(-si * a + co * b for a, b in zip(x, y))
    axes = tuple(tuple(n0 * s for n0 in vec) for vec, s in zip((u, v, n), scales))
    pos = transform((x, y, n, IDENTITY[3]), origin)
    part = transform((*axes, IDENTITY[3]), base)
    tr = tuple(pos[k] + row * dr * v[k] + col * dc * u[k] - part[k] for k in range(3))
    require(vector(tr), "阵列范围过大")
    return (*axes, tr)


def coords(m, g):
    return {k: [round(v, 8) for v in transform(m, p)] for k, p in g.items()}


def gap(g, p):
    if not g:
        return None
    if {"START", "END"} <= g.keys():
        return point_dist(p, g["START"][: len(p)], g["END"][: len(p)])
    return min(math.dist(p, v[: len(p)]) for v in g.values())
