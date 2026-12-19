"""Derive the cut set from network topology. Coordinate deltas, never handle arithmetic."""

from copy import deepcopy
import math
from eng import require
from t30_engine.air import add, slot_for, coord, section, direction, dot, vec
from t30_disk import store
from t30_systems import bind
from t30_local.model import fingerprint

ZERO = [0.0, 0.0, 0.0]


def axis(a, b):
    diff = [i for i in range(3) if abs(a[i] - b[i]) > 0.0001]
    require(len(diff) == 1, "只支持非退化正交段")
    return diff[0]


def other(k):
    return "START" if k == "END" else "END"


def translate(row, d):
    row["geometry"] = {k: add(p, d) for k, p in row["geometry"].items()}


def route_model(source, expected_sha256, zone, master=None):
    ctx = bind.build(source, expected_sha256, master)
    idx = store.load(source, expected_sha256)
    return model(ctx, idx, zone)


def model(ctx, idx, z):
    require(z in ctx["zones"] and idx["summary"]["sha256"] == ctx["sha256"], "分区或版本不符")
    r = idx["rows"]
    unit = ctx["zones"][z]
    fcu = unit["handle"]
    require(set(r[fcu]["ports"]) == {"2", "3", "4"}, "缺三端")
    routes = [ctx["outlets"][h]["route"] for h in unit["terminals"]]
    parent = {fcu: None}
    children = {}
    for path in routes:
        require(path[0] == fcu and r[path[-1]]["kind"] == "terminal", "分区风路起止不对")
        for a, b in zip(path[:-2], path[1:-1]):
            require(parent.setdefault(b, a) == a, "多源")
            children.setdefault(a, set()).add(b)
    require(len(parent) <= 240, "分区过大")
    common = []
    for t in zip(*routes):
        if len(set(t)) != 1 or r[t[0]]["kind"] == "terminal":
            break
        common.append(t[0])
    ducts = [h for h in common if r[h]["kind"] == "duct"]
    require(ducts and ducts[0] == unit["first_duct"], "首直段未确定")
    kinds = [r[h]["kind"] for h in common[: common.index(ducts[0])]]
    require(
        kinds in (["fcu", "flange", "flex"], ["fcu", "flange", "flex", "flange"]), "非已知盘管柔接族"
    )
    for h in parent:
        if r[h]["kind"] == "duct":
            require(axis(*[r[h]["geometry"][k] for k in ("START", "END")]) != 2, "不支持竖向送风")
    chains = {}
    for s in ("2", "3"):
        branch = ctx["water_paths"][z][s]
        path = branch["path"]
        p = (path[::-1] if s == "2" else path)[:7]
        require(
            len(p) == 7 and p[0] == branch["cap"] and p[1] == unit["water_pair"][s], "供回前三段不确定"
        )
        nodes = p[::2]
        pipes = p[1::2]
        xyz = [r[h]["geometry"]["PT0"] for h in nodes]
        axes = [axis(a, b) for a, b in zip(xyz, xyz[1:])]
        require(
            axes[1] == 2
            and set(axes) == {0, 1, 2}
            and [len(r[h]["ports"]) for h in nodes[:3]] == [1, 2, 2]
            and len(r[nodes[3]]["ports"]) in (1, 3),
            "水侧非水平—立管—水平至固定点族",
        )
        require(
            all(
                ctx["pipes"][h]["zones"] == [z]
                and ctx["pipes"][h]["slot"] == s
                and all(j in ctx["pipes"] for j in r[h]["other_references"])
                for h in pipes
            ),
            "涉及共管、附件或非本区",
        )
        chains[s] = dict(
            nodes=nodes,
            pipes=pipes,
            xyz=xyz,
            axes=axes,
            service=branch["system"],
            anchor=nodes[-1],
            flow_order=p if s == "3" else p[::-1],
            flowdir_review=[h for h in pipes if ctx["pipes"][h].get("requires_direction_review")],
        )
    require(set(chains["2"]["flow_order"]).isdisjoint(chains["3"]["flow_order"]), "供回混接")
    projected_crossings(r, {h for a in chains.values() for h in a["pipes"]})
    return dict(
        ctx=ctx,
        idx=idx,
        z=z,
        fcu=fcu,
        parent=parent,
        children={k: sorted(v) for k, v in children.items()},
        common=common,
        ducts=ducts,
        chains=chains,
    )


def anchors(m):
    ctx = m["ctx"]
    z = m["z"]
    r = m["idx"]["rows"]
    unit = ctx["zones"][z]
    h = m["fcu"]
    opts = []
    for k in m["ducts"]:
        v = ctx["ducts"][k]
        opts.append(
            dict(
                handle=k,
                axis="XY"[axis(v["start"], v["end"])],
                length_mm=round(v["length_m"] * 1000, 6),
                section=[v["width_mm"], v["height_mm"]],
                flow_m3h=v["flow_m3h"],
            )
        )
    out = dict(
        source_sha256=ctx["sha256"],
        master_sha256=ctx["master_sha256"],
        zone=z,
        unit=h,
        tag=unit["tag"],
        base_wcs=r[h]["geometry"]["PT0"],
        ports=r[h]["ports"],
        terminals=unit["terminals"],
        rooms=unit["room_ids"],
        common_supply=m["common"],
        stretchable=opts,
        water=m["chains"],
        direction_evidence="reopened_flags_vs_disk_order"
        if ctx.get("crosscheck")
        else "service_only_no_flag",
        can_write=False,
        scope="水链 nodes/pipes 按设备向干管，flow_order 按服务顺流。末端与共用水节点锁定。供回流向不按坐标排序。",
    )
    return {**out, "anchors_sha256": fingerprint(out)}


def propagate(m, rows, delta, skip, minimum):
    # Rigid parts translate intact. A straight absorbs only the component parallel to its axis.
    # Continue down BOTH tee outlets until the remaining displacement is zero or a fixed leaf rejects it.
    pending = [(m["fcu"], delta)]
    for h, d in pending:
        if d == ZERO:
            continue
        row = rows[h]
        out = d.copy()
        kids = m["children"].get(h, [])
        if row["kind"] == "duct":
            g = row["geometry"]
            key = coord(row, slot_for(row, m["parent"][h]))
            far = other(key)
            ax = axis(g[key], g[far])
            sign = 1 if g[far][ax] > g[key][ax] else -1
            if h not in skip:
                out[ax] = 0.0
            g[key] = add(g[key], d)
            g[far] = add(g[far], out)
            require((g[far][ax] - g[key][ax]) * sign >= minimum - 1e-6, h + " 余长不足或越过端面")
        else:
            translate(row, d)
        require(kids or out == ZERO, h + " 将带动固定末支，拒绝")
        pending.extend((j, out) for j in kids)


def scratch(rows, labels, label, source):
    # Internal aliases only, never return them as real handles or write a native IdCNT.
    n = 2**63 + len(labels) + 1
    h = format(n, "X")
    require(h not in rows and "@" + label not in labels.values(), "临时键冲突")
    labels[h] = "@" + label
    out = deepcopy(rows[source])
    out.update(handle=h, geometry={}, ports={}, links=[], inferred={}, warnings=[])
    out.pop("historic_points_not_wcs", None)
    rows[h] = out
    return h


def elbow_template(rows, wh):
    choices = []
    for h, o in sorted(rows.items()):
        if (
            o["kind"] != "elbow"
            or o["fields"].get("I0") != 0
            or not all(section(o, s) == tuple(wh) for s in ("1", "2"))
        ):
            continue
        g = o["geometry"]
        a, c, b = [g[k] for k in ("PT0", "PT1", "PT2")]
        d = math.dist(a, c)
        if (
            set([axis(a, c), axis(c, b)]) != {0, 1}
            or math.dist(g["PT3"], c) > 1e-5
            or abs(d - math.dist(c, b)) > 1e-5
            or d <= wh[0] / 2
        ):
            continue
        fl = [rows[o["ports"][s]] for s in ("1", "2")]
        if any(f["kind"] != "flange" or section(f, "1") != tuple(wh) for f in fl):
            continue
        sizes = [math.dist(f["geometry"]["PT0"], f["geometry"]["PT2"]) for f in fl]
        if min(sizes) <= 0 or abs(sizes[0] - sizes[1]) > 1e-5:
            continue
        if any(
            abs(
                math.dist(c, f["geometry"][coord(f, "2" if slot_for(f, h) == "1" else "1")])
                - d
                - sizes[0]
            )
            > 0.0001
            for f in fl
        ):
            continue
        choices.append((h, fl[0]["handle"], round(d, 6), round(sizes[0], 6)))
    require(choices and len({c[2:] for c in choices}) == 1, "同图没有唯一同截面的直角弯头与法兰尺寸族")
    return choices[0]


def dogleg(m, rows, delta, minimum, ratio, labels):
    # Translate the equipment assembly up to the straight following the reducer, keep the next fitting still.
    require(len(m["ducts"]) >= 2, "缺第二直段")
    h = m["ducts"][1]
    chain = m["common"][: m["common"].index(h)]
    require(
        "reducer" in [rows[j]["kind"] for j in chain] and all(len(m["children"][j]) == 1 for j in chain),
        "变径前不是单路",
    )
    r = rows[h]
    g = r["geometry"]
    require(r["ports"].get("1") == chain[-1] and "2" in r["ports"], "双弯仅支持第一端进风的直段")
    target = r["ports"]["2"]
    peer = rows[target]
    side = slot_for(peer, h)
    require(peer["kind"] == "flange", "下游非固定法兰")
    wh = r["inferred"]["section"]["value"]
    el, fl, radius, face = elbow_template(rows, wh)
    take = round(radius + face, 6)
    a, b = add(g["START"], delta), g["END"]
    u = direction(g["START"], b)
    run = dot(u, vec(a, b))
    span = run - 2 * (take + minimum)
    require(span >= 0, "双弯纵向空间不足")
    c = add(a, u, take + minimum + ratio * span)
    d = add(b, u, -(take + minimum + (1 - ratio) * span))
    require(math.dist(c, d) >= 2 * take + minimum, "双弯横向净直段不足")
    v = direction(c, d)
    require(abs(dot(u, v)) < 1e-6, "弯头不正交")
    for j in chain:
        translate(rows[j], delta)
    path = [h]
    r["geometry"]["END"] = add(c, u, -take)
    r["geometry"]["START"] = a
    for i, (corner, before, after, end) in enumerate([(c, u, v, add(d, v, -take)), (d, v, u, b)], 1):
        P = add(corner, before, -take)
        Q = add(corner, before, -radius)
        S = add(corner, after, radius)
        T = add(corner, after, take)
        for prefix, proto, geom in [
            ("FL_IN", fl, dict(PT0=P, PT2=Q)),
            ("ELBOW", el, dict(PT0=Q, PT1=corner, PT2=S, PT3=corner)),
            ("FL_OUT", fl, dict(PT0=S, PT2=T)),
            ("DUCT", h, dict(START=T, END=end)),
        ]:
            new = scratch(rows, labels, prefix + str(i), proto)
            rows[new]["geometry"] = geom
            path.append(new)
    for left, right in zip(path, path[1:]):
        rows[left]["ports"]["2"] = right
        rows[right]["ports"]["1"] = left
    rows[path[-1]]["ports"]["2"] = target
    peer["ports"][side] = path[-1]
    return dict(
        template_elbow=el,
        template_flange=fl,
        section_mm=wh,
        takeoff_mm=take,
        corner_wcs=[c, d],
        fixed_flange=target,
        position_fraction=ratio,
        original=h,
    )


def water(m, rows, delta, minimum, slot, extra, labels):
    arm = m["chains"][slot]
    nodes = arm["nodes"]
    pipes = arm["pipes"]
    old = arm["xyz"]
    p = [add(old[0], delta)]
    rem = delta.copy()
    for i, ax in enumerate(arm["axes"]):
        if not (extra and i == 0):
            rem[ax] = 0.0
        p.append(add(old[i + 1], rem))
    # For a displaced vertical drop keep its original short leg and add two bends in the upper horizontal run.
    if extra:
        ax = arm["axes"][0]
        off = delta[ax]
        require(abs(off) >= minimum, "绕移水管横向空间不足")
        p[3] = old[3]
        j = p[2].copy()
        k = p[3].copy()
        last = arm["axes"][2]
        mid = round((p[2][last] + p[3][last]) / 2, 6)
        j[last] = k[last] = mid
        require(
            len({rows[t]["fields"]["DN_LABEL"] for t in pipes}) == 1
            and rows[pipes[2]]["layer"].startswith("PIPE-"),
            "管径不一或无同层模板",
        )
        require(not rows[pipes[2]]["other_references"], "持有附加引用的水管不可拆段")
        newnodes = [scratch(rows, labels, "NODE" + slot + "_" + str(i), nodes[1]) for i in (1, 2)]
        newpipes = [scratch(rows, labels, "WATER" + slot + "_" + str(i), pipes[2]) for i in (1, 2)]
        for a in newnodes:
            rows[a]["layer"] = rows[pipes[2]]["layer"]
        cut = nodes[-1]
        q = pipes[-1]
        end_slot = slot_for(rows[q], cut)
        rows[q]["ports"][end_slot] = newnodes[0]
        rows[cut]["ports"][slot_for(rows[cut], q)] = newpipes[-1]
        for i in range(2):
            prev = q if not i else newpipes[0]
            nxt = cut if i else newnodes[1]
            rows[newnodes[i]]["ports"] = {"1": prev, "2": newpipes[i]}
            rows[newpipes[i]]["ports"] = {"1": newnodes[i], "2": nxt}
        nodes = nodes[:3] + newnodes + [cut]
        pipes = pipes + newpipes
        p = p[:3] + [j, k, p[3]]
    require(p[-1] == old[-1], "水干管锚点不能移动")
    require(len(set(map(tuple, p))) == len(p), "水节点重叠")
    for t, pt in zip(nodes, p, strict=True):
        rows[t]["geometry"]["PT0"] = pt
    for i, h in enumerate(pipes):
        r = rows[h]
        a, b = p[i : i + 2]
        ax = axis(a, b)
        require(math.dist(a, b) >= minimum - 1e-6, h + " 水管余长不足")
        orig = min(i, 2)
        if not extra or i != 3:
            require(
                ax == arm["axes"][orig] and (b[ax] - a[ax]) * (old[orig + 1][ax] - old[orig][ax]) > 0,
                h + " 水管逆折或越锚",
            )
        r["geometry"] = {
            k: rows[r["ports"][s]]["geometry"]["PT0"] for k, s in (("START", "1"), ("END", "2"))
        }
        r["inferred"]["LENGTH"] = dict(value=round(math.dist(a, b), 6), basis="endpoint_chord")
    return dict(nodes=nodes, pipes=pipes, xyz=p, anchor=nodes[-1], detour=extra, service=arm["service"])


def core(row):
    return {
        k: row[k]
        for k in (
            "kind",
            "layer",
            "dxf_class",
            "layout_tag",
            "fields",
            "geometry",
            "ports",
            "other_references",
        )
        if k in row
    }


def state(rows):
    return fingerprint({k: core(r) for k, r in rows.items()})


def projected_crossings(rows, affected):
    """Extra references between horizontal pipes are *not* asserted to be ports.
    Preserve every observed orthogonal crossing and keep both endpoints off it.
    """
    out = {}
    bounds_by_pipe = {}
    for h, r in rows.items():
        if r["kind"] != "pipe":
            continue
        a, b = r["geometry"]["START"], r["geometry"]["END"]
        bounds_by_pipe[h] = (a, b)
    for h, (a, b) in bounds_by_pipe.items():
        for j in rows[h]["other_references"]:
            if h not in affected and j not in affected:
                continue
            require(j in bounds_by_pipe and h != j, "未核实的附加引用 " + h)
            c, d = bounds_by_pipe[j]
            i = axis(a, b)
            k = axis(c, d)
            require(
                {i, k} == {0, 1}
                and abs(a[2] - c[2]) > 0.15
                and min(a[i], b[i]) + 0.15 < c[i] < max(a[i], b[i]) - 0.15
                and min(c[k], d[k]) + 0.15 < a[k] < max(c[k], d[k]) - 0.15,
                "附加水管引用无法保持异高平面交叉 " + h + " / " + j,
            )
            key = h + ">" + j
            out[key] = dict(
                xy=[a[0], c[1]] if k == 0 else [c[0], a[1]],
                signed_z_gap=round(a[2] - c[2], 6),
                connection=False,
            )
    return out
