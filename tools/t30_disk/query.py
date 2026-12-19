"""Trace and compare positive evidence; do not convert unknowns to zero or unknown X/Y crossings to nodes."""

from collections import Counter, deque
from copy import deepcopy
import math
from eng import require
from t30_local.model import handle, point_dist, fingerprint
from t30_engine import resize
from .evidence import projection_basis
from .codec import MODERN


GOOD = {"reciprocal_xyz", "reciprocal_ids_only", "inline_xyz", "inline_xy_only"}


def object_for(data, h):
    h = handle(h)
    if h in data["unsupported"]:
        raise ValueError("读取受限：" + h + " " + data["unsupported"][h]["reason"])
    require(h in data["rows"], "没有同版且支持的顶层句柄 " + h)
    return data["rows"][h]


def distance(geo, pt):
    dims = len(pt)
    if "START" in geo and "END" in geo:
        return point_dist(pt, geo["START"][:dims], geo["END"][:dims])
    return min((math.dist(pt, v[:dims]) for v in geo.values()), default=math.inf)


def search(data, kind="", system="", contains="", layer="", point=None, radius=None, offset=0, limit=12):
    require(
        type(limit) is int and 1 <= limit <= 40 and type(offset) is int and 0 <= offset <= 10000,
        "分页范围无效",
    )
    require(
        all(
            type(s) is str and len(s) <= 90 and not any(ord(c) < 32 for c in s)
            for s in (kind, system, contains, layer)
        ),
        "条件需简短文本",
    )
    require((point is None) == (radius is None), "必须同时提供点和半径")
    if point is not None:
        require(
            type(point) is list
            and len(point) in (2, 3)
            and all(type(x) in (int, float) and abs(x) <= 1e10 for x in point)
            and type(radius) in (int, float)
            and 0 <= radius <= 1e6,
            "坐标或半径越界",
        )
    out = []
    skipped = 0
    for h, r in data["rows"].items():
        f = r["fields"]
        service = f.get("S3", f.get("SYSTYPE"))
        if (
            (kind and kind not in (r["kind"], r["dxf_class"]))
            or (system and system != service)
            or (layer and layer.casefold() != r["layer"].casefold())
        ):
            continue
        if contains and not any(
            contains.casefold() in v.casefold() for v in [r["layer"], *f.values()] if isinstance(v, str)
        ):
            continue
        gap = distance(r["geometry"], point) if point is not None else 0
        if not math.isfinite(gap):
            skipped += 1
            continue
        if radius is not None and gap > radius:
            continue
        hint = {
            k: f[k] for k in ("RUNTIME", "S3", "S4", "S5", "SYSTYPE", "R27", "DN_LABEL", "S1") if k in f
        }
        out.append(
            (
                gap,
                int(h, 16),
                dict(
                    handle=h,
                    kind=r["kind"],
                    layer=r["layer"],
                    fields=hint,
                    geometry=r["geometry"],
                    references=len(r["links"]),
                    distance=round(gap, 6) if point is not None else None,
                ),
            )
        )
    out.sort()
    items = [e[2] for e in out[offset : offset + limit]]
    return dict(
        sha256=data["summary"]["sha256"],
        units=data["summary"]["units"],
        matches=len(out),
        items=items,
        unlocated_excluded=skipped,
        next_offset=offset + len(items) if offset + len(items) < len(out) else None,
        not_decoded=len(data["unsupported"]),
        scope="以图内单位查找：直段按轴线，其余按已读点。system 只按直接字段，不猜图层。非工程数量清单。",
    )


def neighborhood(data, seed, depth=1, limit=32):
    require(
        type(depth) is int and 0 <= depth <= 12 and type(limit) is int and 1 <= limit <= 64, "范围超出"
    )
    seed = object_for(data, seed)["handle"]
    seen = {seed}
    q = deque([(seed, 0)])
    found = []
    omitted = 0
    reasons = Counter()
    while q and len(found) < limit:
        h, level = q.popleft()
        r = data["rows"][h]
        found.append(dict(depth=level, object=deepcopy(r)))
        if level == depth:
            continue
        for e in r["links"]:
            if e["basis"] not in GOOD:
                reasons[e["basis"]] += 1
                continue
            if e["handle"] not in seen:
                seen.add(e["handle"])
                q.append((e["handle"], level + 1))
    omitted = len(q)
    return dict(
        sha256=data["summary"]["sha256"],
        units=data["summary"]["units"],
        seed=seed,
        entries=found,
        truncated=bool(omitted),
        queued_unread=omitted,
        non_traversed=dict(reasons),
        scope="只沿确认的双向引用展开。设备单向指水管、缺失、间隙和偏离只展示，不扩展。互指不等于天正系统选集。",
    )


def network(data, root=None, options=None):
    m, trees, proof = projection_basis(data)
    plan = None
    if root is not None:
        key = handle(root)
        require(key in trees, "不是识别出的供风根")
        p, frame = resize.draft(m, key, **(options or {}))
        plan = dict(
            inputs=p["inputs"],
            sizing=p["sizing"],
            after=p["after"],
            edits=p["edits"],
            derived_lengths=p["derived_lengths"],
            blocking=p["blocking"],
            can_stage=False,
            projection_only=True,
        )
    else:
        require(not options, "只有指定供风根才可试算")
    out = dict(
        sha256=data["summary"]["sha256"],
        networks=trees,
        derived_section_count=len(proof),
        section_evidence=proof,
        plan=plan,
        can_write=False,
        scope="从文件端口构建；不读取已登记风口路径。直管与柔接截面由相邻管件推得，风口按末支唯一平面匹配；不含房号和文字。不作现场或写入基准。",
    )
    return {**out, "analysis_sha256": fingerprint(out)}


def water(data, fcu):
    """Find and orient acyclic pipe components by service, equipment caps and the only unclaimed root cap."""
    s = data["summary"]
    rows = data["rows"]
    unit = object_for(data, fcu)
    h = unit["handle"]
    require(
        s["units"] == "Millimeters"
        and s["version"] == MODERN
        and unit["kind"] == "fcu"
        and {"2", "3"} <= unit["ports"].keys(),
        "仅已核 AC1032 毫米盘管供回端",
    )
    require(not s["unmapped_selected"] and not s["other_classes"], "图有未覆盖的类别")
    services = {}
    visited = set()
    for slot, kind in [("2", "空冷供水"), ("3", "空冷回水")]:
        source = unit["ports"][slot]
        require(object_for(data, source)["kind"] == "pipe", "设备未指向实体水管")
        graph = {}
        ports = {}
        caps = []
        todo = [source]
        marked = {source}
        fittings = {}
        for i in todo:
            r = rows[i]
            k = r["kind"]
            require(k in ("pipe", "pipe_fitting"), "出现未验证阀件或其他类型")
            require(
                len(set(r["ports"].values())) == len(r["ports"])
                and all(
                    e["basis"] in ("reciprocal_xyz", "reverse_fcu_to_pipe_only") for e in r["links"]
                ),
                "端口没有实测双向及同点证据 " + i,
            )
            if k == "pipe":
                require(
                    r["fields"].get("SYSTYPE") == kind and set(r["ports"]) == {"1", "2"},
                    "水管系统或端口异常",
                )
                for e in r["links"]:
                    if e["basis"] == "reverse_fcu_to_pipe_only":
                        require(e["peer_slot"] == slot and i not in ports, "水管关联的设备服务冲突")
                        ports[i] = e["handle"]
            else:
                arity = len(r["ports"])
                require(1 <= arity <= 3, "未知接头数量")
                if arity == 1:
                    caps.append(i)
                fittings[i] = arity
            graph[i] = set(r["ports"].values())
            for j in sorted(graph[i]):
                require(rows[j]["kind"] != k and i in rows[j]["ports"].values(), "管件与直管未交替")
                if j not in marked:
                    todo.append(j)
                    marked.add(j)
        require(
            not visited & marked and sum(len(x) for x in graph.values()) == 2 * (len(graph) - 1),
            "水路交叉或成环",
        )
        visited |= marked
        claimed = {}
        for i, eq in ports.items():
            points = [n for n in graph[i] if n in caps]
            require(len(points) == 1, "设备接管点未唯一定位")
            claimed[points[0]] = eq
        roots = set(caps) - set(claimed)
        require(
            len(roots) == 1 and len(ports) == len(claimed) and h in claimed.values(),
            "无唯一水路源端或有未分配末支",
        )
        root = next(iter(roots))
        parent = {root: None}
        order = [root]
        for i in order:
            for j in sorted(graph[i]):
                if j == parent[i]:
                    continue
                require(j not in parent, "水网成环")
                parent[j] = i
                order.append(j)
        leaf = next(node for node, eq in claimed.items() if eq == h)
        path = [leaf]
        while path[-1] != root:
            path.append(parent[path[-1]])
        if slot == "2":
            path.reverse()
        lengths = []
        segments = []
        for j, i in enumerate(path):
            r = rows[i]
            if r["kind"] != "pipe":
                continue
            length = r["inferred"]["LENGTH"]["value"]
            lengths.append(length)
            require(set((path[j - 1], path[j + 1])) == graph[i], "水路顺序异常")
            segments.append(
                dict(
                    handle=i,
                    from_node=path[j - 1],
                    to_node=path[j + 1],
                    start_to_end=r["ports"]["1"] == path[j - 1],
                    length_mm=length,
                    dn_label=r["fields"]["DN_LABEL"],
                )
            )
        services[slot] = dict(
            system=kind,
            pipe=source,
            cap=leaf,
            root_candidate=root,
            component=len(graph),
            attached_fcus=sorted(claimed.values()),
            equipment_point_candidate=rows[leaf]["geometry"]["PT0"],
            path=path,
            segments=segments,
            length_m=round(math.fsum(lengths) / 1000, 6),
            junctions={i: fittings[i] for i in path if i in fittings},
        )
    return dict(
        sha256=s["sha256"],
        handle=h,
        air_reference=unit["ports"].get("4"),
        water=services,
        can_write=False,
        scope="按盘管引用、唯一设备侧单端件和服务方向推断；一条路径内逐对互指及 XYZ 校验。源端、流向为拓扑推演，非 FLOWDIR 实读，不把 DN 文字当实测内径或水力结论。",
    )


def compare(a, b, handles=None):
    # A same-handle result is a candidate, not evidence of lineage or equivalence.
    A = a["rows"]
    B = b["rows"]
    require(
        a["summary"]["units"] == b["summary"]["units"]
        and a["summary"]["version"] == b["summary"]["version"],
        "跨单位或跨版存储，需重新配准",
    )
    keys = set(A) | set(B)
    if handles is not None:
        normalized = [handle(h) for h in handles]
        require(
            1 <= len(normalized) <= 100
            and len(set(normalized)) == len(normalized)
            and set(normalized) <= keys,
            "句柄重复、缺失或超量",
        )
        keys = set(normalized)
    events = []
    unchecked = []
    unread = []
    types = Counter()
    matched = 0
    for h in sorted(keys):
        if h in a["unsupported"] or h in b["unsupported"]:
            unchecked.append(h)
            continue
        x, y = A.get(h), B.get(h)
        if x is None or y is None:
            events.append(dict(handle=h, field="presence", before=x is not None, after=y is not None))
            continue
        if (
            x["dxf_class"] != y["dxf_class"]
            or x["layout_tag"] != y["layout_tag"]
            or x["kind"] != y["kind"]
        ):
            unchecked.append(h)
            continue
        matched += 1
        if x["layer"] != y["layer"]:
            events.append(dict(handle=h, field="layer", before=x["layer"], after=y["layer"]))
        for section in ("fields", "geometry", "ports", "inferred", "historic_points_not_wcs"):
            left = x.get(section, {})
            right = y.get(section, {})
            for k in sorted(set(left) | set(right)):
                one, two = left.get(k), right.get(k)
                if one != two:
                    events.append(dict(handle=h, field=section + "." + k, before=one, after=two))
        if x["kind"] == "duct" and any(
            "R2" not in t["fields"] or "R3" not in t["fields"] for t in (x, y)
        ):
            unread.append(h)
    types.update(t["field"] for t in events)
    return dict(
        source_sha256=a["summary"]["sha256"],
        candidate_sha256=b["summary"]["sha256"],
        matched_handles=matched,
        readout_events=len(events),
        events=events[:100],
        by_field=dict(types),
        truncated=len(events) > 100,
        identity_unchecked=unchecked[:60],
        identity_unchecked_count=len(unchecked),
        unread_direct_duct_sizes=unread[:60],
        unread_direct_duct_size_count=len(unread),
        unsupported_counts=[len(t["unsupported"]) for t in (a, b)],
        can_certify=False,
        scope="仅同源同版候选的已读部分。未验证血缘、普通图元、未读字段或天正重开；零差异不是相同。截面推断变化不是直管实测。",
    )


def repair(data, focus):
    """Propose exactly one missing reverse endpoint, never join unreferenced crossings."""
    from t30_engine.air import section
    from .evidence import endpoint

    s = data["summary"]
    rows = data["rows"]
    target = object_for(data, focus)["handle"]
    require(
        s["version"] == MODERN
        and s["units"] == "Millimeters"
        and not s["unmapped_selected"]
        and not s["other_classes"],
        "仅对完整 AC1032 毫米副本作单向缺口建议",
    )
    rigid = {"duct", "flange", "elbow", "tee", "reducer"}
    require(rows[target]["kind"] in rigid, "需已解码的刚性风构件")
    issues = []
    offers = []
    blocked = []

    def profile(r, slot):
        if r["kind"] == "duct":
            return tuple(r["inferred"].get("section", {}).get("value", ()))
        return section(r, slot)

    def slots(r):
        return ("1", "2", "3") if r["kind"] == "tee" else ("1", "2")

    for h, r in rows.items():
        if r["kind"] not in rigid:
            continue
        for edge in r["links"]:
            j = edge["handle"]
            k = edge.get("slot")
            if target not in (h, j) or edge["basis"] in GOOD or not k:
                continue
            issues.append([h, k, j, edge["basis"]])
            other = rows.get(j)
            if (
                not other
                or other["kind"] not in rigid
                or h in other["ports"].values()
                or edge["basis"] != "ambiguous_or_one_way"
            ):
                blocked.append("不是可确定的缺失反向引用")
                continue
            if (r["kind"] == "flange") == (other["kind"] == "flange") or list(r["ports"].values()).count(
                j
            ) != 1:
                blocked.append("非已核验法兰接口或重复引用")
                continue
            service = r["fields"].get("S3")
            p = endpoint(r, k)
            wh = profile(r, k)
            if not p or not wh or not service or service != other["fields"].get("S3"):
                blocked.append("服务、截面或端面未核成")
                continue
            close = []
            for x, peer in rows.items():
                if x == h or peer["kind"] not in rigid:
                    continue
                for slot in slots(peer):
                    pt = endpoint(peer, slot)
                    if pt is not None and math.dist(pt, p) <= 0.15:
                        close.append((x, slot))
            if len(close) != 1 or close[0][0] != j:
                blocked.append("未找到唯一同点的被指对象")
                continue
            slot = close[0][1]
            if slot in other["ports"] or profile(other, slot) != wh:
                blocked.append("对应端口被占用或截面不一致")
                continue
            # Ensure that no other element points to the candidate face.
            competing = [
                x
                for x, peer in rows.items()
                if x != h
                and peer["kind"] in rigid
                and any(
                    v == j and endpoint(peer, u) and math.dist(endpoint(peer, u), p) <= 0.15
                    for u, v in peer["ports"].items()
                )
            ]
            if competing:
                blocked.append("其他对象也在引用同一端面")
                continue
            offers.append(
                dict(
                    existing=[h, k, j],
                    missing_reverse=[j, slot, h],
                    gap_mm=round(math.dist(endpoint(other, slot), p), 6),
                    section_candidate_mm=list(wh),
                )
            )
    if len(issues) != 1 or len(offers) != 1:
        blocked.append("未发现一处满足全部证据的单向刚性断口")
    return dict(
        sha256=s["sha256"],
        focus=target,
        issues=issues,
        proposal=offers[0] if not blocked else None,
        blocking=sorted(set(blocked)),
        can_write=False,
        scope="仅建议核实反向引用，既不填写 ID 也不调用修复。双侧无引用、交叉、柔接及未知终端不猜接。",
    )


def labels(data, focus=None):
    """A geometric candidate is not an associative dimension binding."""
    import re

    summary = data["summary"]
    rows = data["rows"]
    ducts = [r for r in rows.values() if r["kind"] == "duct" and r["layout_tag"] == 20]
    tags = [r for r in rows.values() if r["kind"] == "hvac_dimension"]
    if focus is not None:
        target = object_for(data, focus)
        require(target["kind"] == "hvac_dimension", "只接受原生风管标注句柄")
        tags = [target]
    require(len(tags) * len(ducts) <= 1500000, "标注与管段过多，先限定一个标注句柄")
    result = []
    stats = Counter()
    for t in tags:
        txt = t["fields"]["S1"].replace("\\U+00D7", "×").strip().rstrip("|").strip()
        rect = re.fullmatch(r"(\d{1,5})\s*×\s*(\d{1,5})(?:mm)?", txt)
        circle = re.fullmatch(r"(?:%%[cC]|φ|Φ|Ø)(\d{1,5})(?:mm)?", txt)
        reported = list(map(int, rect.groups())) if rect else [int(circle[1])] if circle else None
        candidates = {}
        for r in ducts:
            for pt, v in t["geometry"].items():
                if distance(r["geometry"], v[:2]) <= 0.15:
                    candidates.setdefault(r["handle"], []).append(pt)
        section = None
        if len(candidates) != 1:
            status = "ambiguous" if candidates else "no_axis_match"
        elif reported is None:
            status = "unsupported_text"
        else:
            f = rows[next(iter(candidates))]["fields"]
            a = f.get("R2")
            b = f.get("R3")
            if a is not None and a > 0 and b is not None:
                if f.get("I0") == 1:
                    section = [a]
                elif f.get("I0") == 0 and b > 1:
                    section = [a, b]
            status = (
                "unconfirmed_section"
                if not section
                else ("values_agree" if section == reported else "review_mismatch")
            )
        stats[status] += 1
        result.append(
            dict(
                handle=t["handle"],
                text=txt,
                listed=reported,
                axis_count=len(candidates),
                candidates=dict(list(candidates.items())[:10]),
                map_section=section,
                state=status,
            )
        )
    return dict(
        sha256=summary["sha256"],
        units=summary["units"],
        summary=dict(stats),
        count=len(tags),
        items=result[:60],
        truncated=len(result) > 60,
        can_write=False,
        scope="仅比较本次支持记录：标注 PT6 或 PT7 与直管平面轴线相距不超过 0.15 图内单位。I0=1 暂按直径 R2，I0=0 暂按 R2×R3 比对，限已测旧图族。无关联 ID 证据；不按文本挑选候选。重叠、漏读、跨层与未知单位需人工复核，不自动改字。",
    )
