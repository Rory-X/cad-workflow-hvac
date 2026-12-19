"""Each directed fitting counted once per path; coefficients use only the specified adjacent face."""

import math
from eng import require
from hvac_stage.store import closed, number, short_id
from t30_local.model import fingerprint, valid_hash
from t30_systems import study
from t30_engine import air


def slot_data(net, route, i, direction):
    # Read only the fully projected frame: never substitute a guessed nearby duct face.
    r = net["rows"][route[i]]
    adjacent = route[i + direction]
    slot = air.slot_for(r, adjacent)
    dims = air.section(r, slot)
    peer = net["rows"][adjacent]
    if peer["kind"] != "fcu":
        require(dims == air.section(peer, air.slot_for(peer, route[i])), "投影参考端面不一致")
    require(all(math.isfinite(x) and x > 0 for x in dims), "投影参考截面无效")
    return slot, list(dims)


def inventory(net, projection, paths, props):
    targets = projection["terminal_flows"]
    for h, width in projection["layout"]["solution"].items():
        require(air.section(net["rows"][h], "1")[0] == width, "未按投影截面核压力")
    require(all(net["rows"][h]["fields"]["R27"] == q for h, q in targets.items()), "投影风口流量不符")
    out = {}
    registry = {}
    state = {}
    require(set(paths) == set(net["paths"]) == set(targets), "压力路径覆盖不全")
    for t, p in sorted(paths.items()):
        route = p["route"]
        ids = []
        require(route == net["paths"][t] + [t] and len(set(route)) == len(route), "路线不一致")
        for i, h in enumerate(route):
            if h not in p["parts"]:
                continue
            require(0 < i < len(route) - 1 and h in net["rows"], "管件边界不明")
            r = net["rows"][h]
            kind = r["kind"]
            a, b = route[i - 1], route[i + 1]
            si, di = slot_data(net, route, i, -1)
            so, do = slot_data(net, route, i, 1)
            key = f"{h}:{si}>{so}"
            ids.append(key)
            flows = []
            for face, origin, dims in [("inlet", h, di), ("outlet", b, do)]:
                flow = round(math.fsum(targets[x] for x in net["loads"][origin]), 4)
                speed = flow * 1e6 / 3600 / math.prod(dims)
                flows.append(
                    dict(
                        face=face,
                        flow_m3h=flow,
                        section_mm=dims,
                        velocity_ms=round(speed, 7),
                        velocity_pressure_pa=round(0.5 * props["density_kg_m3"] * speed**2, 9)
                        if props
                        else None,
                    )
                )
            require(
                flows[0]["flow_m3h"] >= flows[1]["flow_m3h"]
                and (kind == "tee" or flows[0]["flow_m3h"] == flows[1]["flow_m3h"]),
                "管件流量有误",
            )
            spec = dict(handle=h, kind=kind, previous=a, following=b, inlet=flows[0], outlet=flows[1])
            require(registry.setdefault(key, spec) == spec, "共用构件同方向出现不同工况")
            state.setdefault(key, []).append(t)
        require(len(ids) == len(set(ids)) == len(p["parts"]), "路径重计或漏计")
        out[t] = dict(
            room=p["room"],
            flow_m3h=targets[t],
            parts=ids,
            straight_pa=p["straight_pa"],
            length_m=p["length_m"],
        )
    require(
        len(registry) <= 500
        and set(t["handle"] for t in registry.values())
        == {h for h in net["order"] if net["rows"][h]["kind"] not in ("fcu", "duct")},
        "管件覆盖不全或过多",
    )
    # Each tee exit is a different loss basis, even with one common inlet.
    for h in sorted(k for k in net["order"] if net["rows"][k]["kind"] == "tee"):
        vals = [v for v in registry.values() if v["handle"] == h]
        require(
            len(vals) == 2
            and abs(math.fsum(v["outlet"]["flow_m3h"] for v in vals) - vals[0]["inlet"]["flow_m3h"])
            < 1e-6,
            "三通流量复算错误",
        )
    return dict(events={h: registry[h] | dict(paths=state[h]) for h in sorted(registry)}, paths=out)


def measure(spec, entry):
    require(type(entry) is dict, "逐件压力来源须为对象")
    if "pa" in entry:
        closed(entry, ["source_id", "pa"])
        short_id(entry["source_id"])
        return number(entry["pa"], "局部总压损失Pa", 0, 1e6, True)
    closed(entry, ["source_id", "coefficient", "reference"])
    short_id(entry["source_id"])
    k = number(entry["coefficient"], "同工况非负局阻系数", 0, 1000, True)
    ref = entry["reference"]
    require(
        ref in ("inlet", "outlet") and spec[ref]["velocity_pressure_pa"] is not None,
        "系数必须明确有证据的参考端面",
    )
    return k * spec[ref]["velocity_pressure_pa"]


def inspect(plan, packet):
    """Only external total loss vs a pressure allowance already normalized to that exact boundary."""
    reg = plan["pressure_inventory"]
    zone = plan["zone"]
    require(reg is not None, "无有效投影路径")
    closed(
        packet,
        ["basis_id", "plan_sha256", "operating_m3h", "pressure_basis", "parts", "ends"],
        ["available"],
    )
    short_id(packet["basis_id"])
    require(valid_hash(packet["plan_sha256"]) == plan["plan_sha256"], "压力资料不对应当前投影")
    flow = plan["throat"]["flow_m3h"]
    require(abs(number(packet["operating_m3h"], "分区工况量") - flow) < 1e-6, "分区工况量不同")
    require(
        packet["pressure_basis"] == "external_total_loss_equivalent",
        "拒绝混用全压、静压、机内外压差；须先换算到同一机外总压损失边界",
    )
    parts = packet["parts"]
    ends = packet["ends"]
    events = reg["events"]
    paths = reg["paths"]
    require(
        type(parts) is dict
        and parts.keys() <= events.keys()
        and type(ends) is dict
        and ends.keys() <= paths.keys(),
        "风路或逐件索引包括未知对象",
    )
    losses = {k: measure(events[k], v) for k, v in parts.items()}
    avail = packet.get("available")
    budget = None
    if "available" in packet:
        closed(avail, ["model", "speed", "source_id", "operating_m3h", "equivalent_pa"])
        for name in ("model", "speed", "source_id"):
            short_id(avail[name])
        require(
            abs(number(avail["operating_m3h"], "设备工况量") - flow) < 1e-6, "拒绝不同风量的机外压力"
        )
        budget = number(avail["equivalent_pa"], "外部同口径可用压差", 0, 1e6)
    rows = {}
    complete_values = []
    known = []
    missing = set()
    export = {}
    for h, p in paths.items():
        tail = ends.get(h, {})
        items = ["outlet_pa", "return_path_pa", "misc_external_pa"]
        if h in ends:
            closed(tail, ["source_id", "operating_m3h"], items)
            short_id(tail["source_id"])
            require(
                abs(number(tail["operating_m3h"], "风口工况量") - p["flow_m3h"]) < 1e-6,
                "风口工况量不同",
            )
        supplied = [number(tail[k], "附加阻力", 0, 1e6, True) for k in items if k in tail]
        missing_parts = [k for k in p["parts"] if k not in losses]
        missing_ends = [k for k in items if k not in tail]
        missing.update(missing_parts)
        extras = (
            math.fsum([losses[k] for k in p["parts"] if k in losses] + supplied)
            if supplied or any(k in losses for k in p["parts"])
            else None
        )
        values = [x for x in (p["straight_pa"], extras) if x is not None]
        subtotal = math.fsum(values) if values else None
        if subtotal is not None:
            known.append(subtotal)
        full = (
            subtotal
            if p["straight_pa"] is not None and not missing_ends and not missing_parts
            else None
        )
        if full is not None:
            complete_values.append(full)
            export[h] = dict(
                basis_id=packet["basis_id"],
                operating_m3h=p["flow_m3h"],
                parts_pa={events[k]["handle"]: losses[k] for k in p["parts"]},
                **{n: tail[n] for n in items},
            )
        rows[h] = dict(
            room=p["room"],
            straight_pa=p["straight_pa"],
            supplied_extra_pa=extras,
            known_pa=subtotal,
            full_pa=full,
            missing_parts=missing_parts,
            missing_ends=missing_ends,
        )
    worst = max(complete_values) if len(complete_values) == len(rows) else None
    for row in rows.values():
        row["balance_difference_pa"] = worst - row["full_pa"] if worst is not None else None
    max_known = max(known) if known else None
    status = (
        "insufficient_even_before_completion"
        if worst is None and budget is not None and max_known is not None and max_known > budget
        else "missing_paths"
        if worst is None
        else "missing_allowance"
        if budget is None
        else "insufficient"
        if worst > budget
        else "within_supplied_allowance"
    )
    return dict(
        zone=zone,
        plan_sha256=plan["plan_sha256"],
        basis_id=packet["basis_id"],
        packet_sha256=fingerprint(packet),
        status=status,
        losses_pa=losses,
        paths=rows,
        missing_events=sorted(missing),
        known_max_pa=max_known,
        full_max_pa=worst,
        critical=[h for h, r in rows.items() if abs(r["full_pa"] - worst) < 1e-7]
        if worst is not None
        else None,
        available_pa=budget,
        margin_pa=budget - worst if worst is not None and budget is not None else None,
        static_conversion_verified=False,
    ), export


def benchmark(alt, plan, params, packet):
    """Re-evaluate all complete paths against the existing independent explicit-Pa route accumulator."""
    result, extras = inspect(plan, packet)
    k = plan["zone"]
    if not extras:
        return result
    compare = study.air_side(alt, dict(air=params.get("air"), fan={}, air_extra=extras))
    z = compare["pressure"][k]
    for t in extras:
        require(
            abs(result["paths"][t]["full_pa"] - compare["paths"][t]["full_pa"]) < 0.00001,
            "逐路复算不一致",
        )
    require(
        (z["full_max_pa"] is None) == (result["full_max_pa"] is None)
        and (z["full_max_pa"] is None or abs(z["full_max_pa"] - result["full_max_pa"]) < 0.00001),
        "完整路径压力复算错误",
    )
    return result | dict(paths_crosschecked=len(extras))
