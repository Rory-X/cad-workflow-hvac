"""Port-graph transaction on detached copies, with native-only safeguards and an inverse replay."""

from copy import deepcopy
from collections import Counter
import math
from eng import require
from hvac_stage.store import closed, number, short_id, xyz
from t30_local.model import fingerprint as fp, handle
from t30_engine import air, resize, identify
from . import solve


def limits(opts):
    v = closed({} if opts is None else opts, [], ["fixed_handles", "min_run_mm", "obstacles"])
    fixed = v.get("fixed_handles", [])
    require(type(fixed) is list and len(fixed) <= 256, "保护对象过多")
    ids = sorted({handle(k) for k in fixed})
    require(len(ids) == len(fixed), "重复保护对象")
    min_run = number(v.get("min_run_mm", 100), "最小余直段", 100, 5000, True)
    walls = []
    margin = 0
    wrap = 0
    basis = None
    if "obstacles" in v:
        box = closed(v["obstacles"], ["basis_id", "clearance_mm", "insulation_mm", "boxes"])
        basis = short_id(box["basis_id"])
        margin = number(box["clearance_mm"], "净距要求", 0, 10000, True)
        wrap = number(box["insulation_mm"], "单侧构造厚度", 0, 1000, True)
        require(type(box["boxes"]) is list and 1 <= len(box["boxes"]) <= 200, "提供1至200个WCS障碍盒")
        for r in box["boxes"]:
            closed(r, ["id", "min_mm", "max_mm"])
            name = short_id(r["id"])
            a = xyz(r["min_mm"])
            b = xyz(r["max_mm"])
            require(all(x < y for x, y in zip(a, b, strict=True)), "WCS盒需三向正尺寸")
            walls.append(dict(id=name, bounds=[list(t) for t in zip(a, b, strict=True)]))
        require(len({x["id"].casefold() for x in walls}) == len(walls), "重复障碍编号")
    return dict(
        fixed=ids,
        min_run_mm=min_run,
        basis_id=basis,
        clearance_mm=margin,
        insulation_mm=wrap,
        boxes=sorted(walls, key=lambda x: x["id"]),
    )


def box(r):
    k = r["kind"]
    g = r["geometry"]
    require(k in air.PARTS | {"duct", "flange"}, "非已覆盖构件")
    if k == "duct":
        coords = [g["START"], g["END"]]
        sections = [air.section(r, "1")]
    else:
        coords = list(g.values())
        sections = [air.section(r, i) for i in r["ports"]]
    require(max(v[2] for v in coords) - min(v[2] for v in coords) <= air.TOL, "不支持非水平包络")
    w = max(s[0] for s in sections)
    height = max(s[1] for s in sections)
    pad = [w / 2, w / 2, height / 2]
    if k in ("duct", "flange", "reducer"):
        u = air.direction(*coords[:2])
        require(min(abs(u[0]), abs(u[1])) < 1e-6 and abs(u[2]) < 1e-6, "非正交包络")
        pad[0 if abs(u[0]) > abs(u[1]) else 1] = 0
    return [[min(q[i] for q in coords) - d, max(q[i] for q in coords) + d] for i, d in enumerate(pad)]


def clearance(fr, edits, controls):
    to_test = sorted(
        {
            e["handle"]
            for e in edits
            if e["field"] != "fields.R27" and fr[e["handle"]]["kind"] in air.PARTS | {"duct", "flange"}
        }
    )
    walls = controls["boxes"]
    worst = None
    hits = []
    t = controls["insulation_mm"]
    for h in to_test:
        bounds = box(fr[h])
        bounds = [[lo - t, hi + t] for lo, hi in bounds]
        for wall in walls:
            gaps = [max(0, a - d, c - b) for (a, b), (c, d) in zip(bounds, wall["bounds"], strict=True)]
            free = math.hypot(*gaps)
            row = dict(handle=h, obstacle=wall["id"], gap_mm=round(free, 6))
            if worst is None or free < worst[0]:
                worst = (free, row)
            if not free or free + 1e-9 < controls["clearance_mm"]:
                hits.append(row)
    return dict(
        checked=bool(walls and to_test),
        handles=to_test,
        total_pairs=len(to_test) * len(walls),
        nearest=worst[1] if worst else None,
        blocked=len(hits),
        hits=hits[:24],
        truncated=len(hits) > 24,
        scope="只比较改动的裸截面包络加所给构造与显式 WCS 障碍盒；弯头三通保守盒，非全专业碰撞或检修面验收。",
    )


def delta(left, right, drop, joins):
    require(left.keys() - right.keys() == drop and right.keys() <= left.keys(), "非计划增删")
    paired = {v[k] for v in joins for k in ("anchor", "survivor")}
    edits = []
    seen = set()
    for h, r in sorted(right.items()):
        a = left[h]
        require(a.keys() == r.keys(), "字段结构变更")
        for field in sorted(a):
            if field not in ("fields", "ports", "geometry"):
                require(r[field] == a[field], "对象身份改变")
                continue
            require(a[field].keys() == r[field].keys(), "属性或端口遗漏")
            for k in sorted(a[field]):
                x, y = a[field][k], r[field][k]
                if x == y:
                    continue
                kind = a["kind"]
                require(kind in air.AIR - {"fcu", "flex"}, "设备、柔接或水路改变")
                if field == "ports":
                    require(h in paired and x in drop and y not in drop, "越界重接")
                    seen.add(h)
                elif field == "fields":
                    allowed = {
                        "duct": {"R2", "R27"},
                        "flange": {"R2"},
                        "terminal": {"R27"},
                        "tee": {"R5", "R7", "R9"},
                        "elbow": {"R5", "R7"},
                        "reducer": {"R5", "R7", "R28"},
                    }
                    require(k in allowed[kind], "越界专业字段")
                else:
                    require(
                        k in ("START", "END", "PT0", "PT2", "PT3")
                        and kind != "terminal"
                        and abs(x[2] - y[2]) < 1e-6,
                        "越界几何变化",
                    )
                edits.append(dict(handle=h, kind=kind, field=field + "." + k, before=x, after=y))
    require(
        seen == paired
        and len(paired) == 2 * len(joins)
        and sum(t["field"].startswith("ports.") for t in edits) == len(paired),
        "非唯一重接",
    )
    return edits


def replay(base, final, edits, omitted, rev=False):
    """Replay the normalized difference, rejecting missing, duplicated and out-of-order substitutions."""
    original = final if rev else base
    expected = base if rev else final
    result = deepcopy(original)
    before, after = ("after", "before") if rev else ("before", "after")
    require(
        set(omitted) == base.keys() - final.keys() and not final.keys() - base.keys(), "删并集合变化"
    )
    for h in omitted:
        if rev:
            result[h] = deepcopy(base[h])
        else:
            result.pop(h)
    seen = set()
    require(edits == sorted(edits, key=lambda e: (e["handle"], e["field"])), "字段次序被改变")
    for e in reversed(edits) if rev else edits:
        h = e["handle"]
        f = e["field"]
        field, k = f.split(".")
        require(
            (h, f) not in seen
            and h in final
            and result[h]["kind"] == e["kind"]
            and result[h][field][k] == e[before]
            and e[before] != e[after],
            "重放原值不符",
        )
        seen.add((h, f))
        result[h][field][k] = deepcopy(e[after])
    require(fp(result) == fp(expected), "字段清单重放不完整")
    return fp(result)


def reconstruct(m, net, targets, book, data, choice, eligible, controls):
    original = m["frame"]
    prior = fp(original)
    root = net["report"]["root"]
    solution = choice["solution"]
    selected = choice["selected"]
    require(
        solution
        and selected
        and len(selected) == len(set(selected))
        and set(selected) <= eligible.keys(),
        "没有明确可删并集合",
    )
    recomputed, block = solve.solve(data, relax=selected)
    require(solution == recomputed and not block, "删并目标宽度不能通过独立约束复算")
    pre = deepcopy(original)
    drop = set()
    joins = []
    for tag in sorted(selected):
        spec = solve.inspect_one(net, tag, book, controls["fixed"])
        require(spec == eligible[tag], "构造证据发生变化")
        a, b, anchor = spec["upstream_duct"], spec["retained_duct"], spec["upstream_anchor"]
        require(not set(spec["chain"]) & drop and solution[a] == solution[b], "等宽或范围不符")
        i = air.slot_for(pre[b], spec["chain"][-2])
        j = air.slot_for(pre[anchor], a)
        pre[b]["geometry"][air.coord(pre[b], i)] = list(spec["start"])
        pre[b]["ports"][i] = anchor
        pre[anchor]["ports"][j] = b
        joins.append(
            dict(
                reducer=tag,
                anchor=anchor,
                survivor=b,
                entry_slot=spec["inlet_slot"],
                upstream=a,
                from_kind=spec["from_kind"],
                to_kind=spec["to_kind"],
                old_widths=spec["old_widths"],
                new_width_mm=solution[b],
                height_mm=spec["height_mm"],
                served=spec["served"],
                omitted=spec["omit"],
                collinear_mm=spec["span_mm"],
            )
        )
        drop.update(spec["omit"])
    require(len(drop) == 4 * len(joins) and not set(net["paths"]) & drop, "删并范围异常")
    pre = {h: r for h, r in pre.items() if h not in drop}
    require(not any(drop.intersection(r["ports"].values()) for r in pre.values()), "有未处理引用")
    local = dict(rows={k: pre[k] for k in sorted(net["rows"].keys() - drop)}, ducts=net["ducts"] - drop)
    frame = deepcopy(pre)
    for t, q in targets.items():
        frame[t]["fields"]["R27"] = float(q)
    for h in local["ducts"]:
        frame[h]["fields"].update(
            R2=float(solution[h]), R27=float(data["frozen"]["sections"][h]["flow_m3h"])
        )
    warnings = []
    resize.project(local, frame, warnings)
    require(not warnings, "；".join(warnings[:5]))
    for h in local["rows"]:
        a = original[h]  # Original storage types are part of the frame fingerprint.
        b = frame[h]
        g = b["geometry"]
        for bucket in ("fields", "geometry"):
            for k, v in b[bucket].items():
                if v == a[bucket][k]:
                    b[bucket][k] = deepcopy(a[bucket][k])
        if a == b:
            continue
        if b["kind"] == "duct":
            require(
                math.dist(g["START"], g["END"]) + 1e-6 >= controls["min_run_mm"], "变更段余长不足：" + h
            )
        if b["kind"] == "reducer":
            old = a["geometry"]
            length = b["fields"].get("R28")
            require(
                length and abs(math.dist(old["PT0"], old["PT2"]) - length) <= air.TOL,
                "保留变径原长不符：" + h,
            )
            if old != g:
                b["fields"]["R28"] = round(math.dist(g["PT0"], g["PT2"]), 6)
    changed = {k for k, v in frame.items() if v != original[k]}
    require(changed <= net["rows"].keys(), "越出原供风树")
    solve.check_protection(changed | drop, net["rows"], book, controls["fixed"])
    derived, trees = identify.infer(frame)
    after = air.network(derived, root)
    roots = {r["zone"] for r in m["rows"].values() if r["kind"] in air.AIR}
    require(
        roots == trees.keys() and derived["paths"].keys() == m["paths"].keys(), "送风源或风口集合改变"
    )
    for v in roots - {root}:
        require(air.network(m, v)["report"] == trees[v], "其他风区发生变化")
    require(
        after["report"]["members"] == net["report"]["members"] - len(drop)
        and after["ducts"] == local["ducts"]
        and set(after["paths"]) == set(targets),
        "重建范围不符",
    )
    for t, route in net["paths"].items():
        require(
            after["paths"][t] == [k for k in route if k not in drop]
            and frame[t]["fields"]["R27"] == targets[t],
            "重建路径、风口或顺序错误",
        )
    for h in after["order"]:
        require(after["loads"][h] == net["loads"][h], "服务对象改变")
        if h in after["ducts"]:
            dim = data["frozen"]["sections"][h]
            w, ht = air.section(frame[h], "1")
            require(
                w == solution[h] and ht == dim["height_mm"] and w >= dim["min_width_mm"], "重建宽高不符"
            )
    edits = delta(original, frame, drop, joins)
    require(len(edits) <= 1000 and set(e["handle"] for e in edits) == changed, "变化清单不一致或超限")
    forward = replay(original, frame, edits, drop)
    back = replay(original, frame, edits, drop, True)
    require(fp(original) == prior == back, "基准被改动")
    for x in joins:
        g = frame[x["survivor"]]["geometry"]
        x["final_span_mm"] = round(math.dist(g["START"], g["END"]), 6)
    clear = clearance(frame, edits, controls)
    return (
        after,
        frame,
        dict(
            merges=joins,
            removed=sorted(drop),
            changed=sorted(changed),
            changes=edits,
            changes_by_family=dict(Counter(e["field"].split(".")[0] for e in edits)),
            source_frame_sha256=prior,
            projected_frame_sha256=forward,
            reversed_frame_sha256=back,
            before=net["report"],
            after=after["report"],
            other_trees_unchanged=len(roots) - 1,
            water_unchanged=True,
            obstacles=clear,
            actual_rollback=False,
        ),
    )
