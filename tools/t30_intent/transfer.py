"""Map terminal intent between separately bound revisions by room identity, measured translation and point uniqueness."""

import math
import statistics
from collections import defaultdict
from eng import require
from t30_local.model import fingerprint
from . import scene


def group(s):
    out = defaultdict(list)
    for h, r in s.objects.items():
        if r["kind"] != "terminal":
            continue
        require(
            len(r["rooms"]) == len(r["zones"]) == len(r["points"]) == 1,
            "有未绑定唯一分区、房间和坐标的风口",
        )
        out[(r["zones"][0], r["rooms"][0])].append(h)
    require(1 <= len(out) <= 256, "房间数量越界")
    return out


def point(s, h):
    return s.objects[h]["points"][0]


def noncollinear(pts):
    p = pts[0]
    q = max(pts[1:], key=lambda x: math.dist(x[:2], p[:2]))
    length = math.dist(p[:2], q[:2])
    return length > 1 and any(
        abs((q[0] - p[0]) * (v[1] - p[1]) - (q[1] - p[1]) * (v[0] - p[0])) / length > 1 for v in pts[1:]
    )


def align(src, dst, targets):
    require(
        src.sha != dst.sha
        and all(
            s.disk["summary"]["version"] == "AC1032"
            and s.disk["summary"]["units"] == "Millimeters"
            and not s.disk["summary"]["unmapped_selected"]
            and not s.disk["summary"]["other_classes"]
            for s in (src, dst)
        ),
        "不同版本且完整覆盖的毫米图才可配准",
    )
    a, b = group(src), group(dst)
    require(
        a.keys() == b.keys() and all(len(a[k]) == len(b[k]) for k in a),
        "房号、分区或多口数量变化，不自动套用",
    )
    stable = [k for k in sorted(a) if len(a[k]) == 1 and not set(a[k]) & set(targets)]
    require(len(stable) >= 3, "至少三个非目标单口房作为独立锚点")
    left = [point(src, a[k][0]) for k in stable]
    right = [point(dst, b[k][0]) for k in stable]
    require(noncollinear(left) and noncollinear(right), "配准点共线，不能消歧")
    shift = [
        round(statistics.median([v[i] - u[i] for u, v in zip(left, right, strict=True)]), 6)
        for i in range(3)
    ]
    mapping = {}
    seen = set()
    worst = 0.0
    changed = []
    for k in sorted(a):
        for h in a[k]:
            expected = [v + d for v, d in zip(point(src, h), shift, strict=True)]
            candidates = [j for j in b[k] if math.dist(expected, point(dst, j)) <= 0.15]
            require(
                len(candidates) == 1 and candidates[0] not in seen,
                "平移后无唯一点位；旋转、镜像、变比例或局部移动须重新定位 " + k[1],
            )
            j = candidates[0]
            mapping[h] = j
            seen.add(j)
            worst = max(worst, math.dist(expected, point(dst, j)))
            old, new = src.objects[h], dst.objects[j]
            require(
                old["layer"] == new["layer"]
                and src.disk["rows"][h]["dxf_class"] == dst.disk["rows"][j]["dxf_class"]
                and old["fields"].get("system") == new["fields"].get("system"),
                "图层、类别或服务改变",
            )
            if old["fields"].get("flow_m3h") != new["fields"].get("flow_m3h"):
                changed.append(h)
    require(
        set(targets) <= mapping.keys() and len(mapping) == len(seen) == sum(map(len, b.values())),
        "对应不完整",
    )
    return dict(
        translation_mm=shift,
        independent_anchors=len(stable),
        anchor_rooms=[r for _, r in stable],
        mapped_terminals=len(mapping),
        max_gap_mm=round(worst, 6),
        changed_initial_volumes=sorted(changed),
        pairs=mapping,
        alignment_sha256=fingerprint([src.sha, dst.sha, mapping, shift]),
    )


def map_request(s, ticket, spec, d):
    targets = ticket["targets"]
    change = spec["change"]
    require(
        spec["select"]["kind"] == "terminal"
        and change["op"] in ("read", "set_flow", "room_each", "room_total"),
        "只允许移交风口读取和风量意图",
    )
    proof = align(s, d, targets)
    mapping = proof["pairs"]
    dest = [mapping[h] for h in targets]
    first = d.objects[dest[0]]
    affected = sorted(set(proof["changed_initial_volumes"]) & set(targets))
    warnings = []
    _, ta = scene.tree(s)
    _, tb = scene.tree(d)

    def find(trees, h):
        routes = [(k, v["terminals"][h]["ducts"]) for k, v in trees.items() if h in v["terminals"]]
        require(len(routes) == 1, "无法确认末端所属风路")
        return routes[0]

    legs = []
    for h, j in zip(targets, dest, strict=True):
        aa, old = find(ta, h)
        bb, new = find(tb, j)
        legs.append(
            dict(
                from_terminal=h,
                to_terminal=j,
                original_point=point(s, h),
                point=point(d, j),
                from_root=aa,
                to_root=bb,
                old_ducts=old,
                new_ducts=new,
            )
        )
    req = dict(
        select=dict(kind="terminal", zone=first["zones"][0], room=first["rooms"][0]), change=change
    )
    if change["op"] not in scene.GROUP:
        req["select"]["around"] = dict(point=point(d, dest[0]), radius=0.15, units="mm")
    result = scene.resolve(d, req)
    next_ticket = result["ticket"]
    require(next_ticket and set(next_ticket["targets"]) == set(dest), "目标图重定位失败")
    if affected and change["op"] != "read":
        warnings.append("相关风口原风量已变化，须在该版重新提出要求。")
        next_ticket = None
    return dict(
        source_sha256=s.sha,
        target_sha256=d.sha,
        alignment=proof,
        retraced=legs,
        ticket=next_ticket,
        blocking=warnings,
        can_write=False,
        status="replan_required" if next_ticket else "blocked",
        scope="按同分区同房号建立全层一一平移对应，目标房间不参与锚点拟合。须外部确认项目关系；不复制旧句柄、许可、预案或旧支路。",
    )


def transfer(ticket, target, target_sha256, master=None, target_master=None):
    src, spec = scene.reopen(ticket, master)
    dst = scene.load(target, target_sha256, target_master)
    out = map_request(src, ticket, spec, dst)
    scene.current(src)
    scene.current(dst)
    return out
