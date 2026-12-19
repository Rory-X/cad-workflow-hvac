"""G06 3-port FCU axial & non-axial obstacle-avoidance reconnection, coaxial duct merge, and rigid gap repair."""

from __future__ import annotations

from copy import deepcopy
import math
from pathlib import Path
from typing import Any

from .generator import _bbox_for_object, _boxes_conflict, _validate_obstacles
from .guard import CONFIRM_EXECUTE, CONFIRM_PREPARE, ExecutionGate
from .ledger import execute_controlled_transaction
from .model import (
    SimDocument,
    SimHost,
    SimObject,
    T30_CLASSES,
    TOL,
    endpoint_for,
    fingerprint,
    handle,
    load_sim_dwg,
    require,
    section_for,
)


def _vec(a: list[float], b: list[float]) -> list[float]:
    return [b[i] - a[i] for i in range(3)]


def _dot(a: list[float], b: list[float]) -> float:
    return sum(a[i] * b[i] for i in range(3))


def _dir(a: list[float], b: list[float]) -> list[float]:
    d = math.dist(a, b)
    require(d > 0.001, "零长构件无法计算方向")
    return [(b[i] - a[i]) / d for i in range(3)]


def _add(p: list[float], d: list[float], scale: float = 1.0) -> list[float]:
    return [round(p[i] + d[i] * scale, 4) for i in range(3)]


def _next_free_handle(objects: dict[str, Any]) -> str:
    cur = max((int(h, 16) for h in objects), default=0x5000) + 1
    while f"{cur:X}" in objects:
        cur += 1
    return f"{cur:X}"


def _verify_bidirectional_air_water(objects: dict[str, dict[str, Any]], fcu_h: str) -> dict[str, Any]:
    """Verify all ports are reciprocal (except FCU->pipe water refs), elevations valid, and no dangling links."""
    for h, obj in objects.items():
        if obj["kind"] == "terminal":
            continue
        for slot, peer_h in obj["ports"].items():
            require(peer_h in objects and peer_h != h, f"悬空或自环引用: {h}.{slot} -> {peer_h}")
            peer = objects[peer_h]
            if obj["kind"] == "fcu" and slot in ("2", "3"):
                require(peer["kind"] == "pipe", f"盘管水口 {slot} 必须指向水管")
                continue
            require(h in peer["ports"].values(), f"单向引用（非互指）: {h} -> {peer_h}")
            if "fcu" not in (obj["kind"], peer["kind"]) and "flex" not in (obj["kind"], peer["kind"]):
                p_slot = next(s for s, v in peer["ports"].items() if v == h)
                pa = endpoint_for(obj, slot)
                pb = endpoint_for(peer, p_slot)
                require(pa is not None and pb is not None and math.dist(pa, pb) <= TOL, f"端面未闭合 {h}<->{peer_h}")
                if obj["kind"] != "pipe" and peer["kind"] != "pipe":
                    require(section_for(obj, slot) == section_for(peer, p_slot), f"端面截面不符 {h}<->{peer_h}")
    return {"bidirectional_verified": True, "fcu": fcu_h}


def _trace_water_chain(objects: dict[str, dict[str, Any]], fcu_h: str, slot: str) -> dict[str, Any]:
    """Trace 3-leg orthogonal water chain [cap, leg1, elbow1, leg2, elbow2, leg3, fixed_anchor]."""
    fcu = objects[fcu_h]
    require(slot in fcu["ports"], f"盘管 {fcu_h} 缺少水口 {slot}")
    leg1_h = fcu["ports"][slot]
    service = {"2": "空冷供水", "3": "空冷回水"}[slot]
    require(objects[leg1_h]["kind"] == "pipe" and objects[leg1_h]["fields"]["SYSTYPE"] == service, f"盘管水口 {slot} 服务类型不符")

    # Find cap (堵头) at leg1 end closest to fcu water_port_mm
    leg1 = objects[leg1_h]
    hint_pt = fcu.get("extra", {}).get("water_port_mm", {}).get(slot)
    ends = [leg1["ports"]["1"], leg1["ports"]["2"]]
    if hint_pt is not None:
        caps = [e for e in ends if math.dist(objects[e]["geometry"]["lo"], hint_pt) <= TOL]
    else:
        caps = [e for e in ends if objects[e]["fields"].get("FITTINGTYPE") == "堵头"]
    require(len(caps) == 1, f"水路 {leg1_h} 设备侧堵头不唯一")
    cap_h = caps[0]

    chain_nodes = [cap_h]
    legs = []
    cur_pipe_h = leg1_h
    cur_start_h = cap_h
    for step in range(3):
        p_obj = objects[cur_pipe_h]
        end_h = next(v for v in p_obj["ports"].values() if v != cur_start_h)
        a_pt = objects[cur_start_h]["geometry"]["lo"]
        b_pt = objects[end_h]["geometry"]["lo"]
        active = [i for i in range(3) if abs(b_pt[i] - a_pt[i]) > TOL]
        require(len(active) == 1, f"水管 {cur_pipe_h} 非正交轴向直段")
        legs.append((cur_pipe_h, cur_start_h, end_h, active[0]))
        chain_nodes.extend([cur_pipe_h, end_h])
        if step == 2:
            break
        cur_start_h = end_h
        nxt_pipes = [v for v in objects[end_h]["ports"].values() if v != cur_pipe_h]
        require(len(nxt_pipes) == 1, f"水节点 {end_h} 非单向弯头")
        cur_pipe_h = nxt_pipes[0]

    require({legs[0][3], legs[2][3]} == {0, 1} and legs[1][3] == 2, "仅支持水平-竖向-水平三段水支")
    return {"slot": slot, "service": service, "legs": legs, "fixed_anchor": legs[2][2], "nodes": chain_nodes}


def _check_obstacles_clear(objects: dict[str, dict[str, Any]], handles: list[str], obstacles: list[dict[str, Any]], clearance: float) -> str | None:
    for h in handles:
        obj = objects[h]
        lo, hi = _bbox_for_object(obj)
        for obs in obstacles:
            hit = _boxes_conflict(lo, hi, obs["min_mm"], obs["max_mm"], clearance)
            if hit is not None:
                return f"{h} 与障碍 {obs['id']} 净距不足 ({hit} mm < {clearance} mm)"
    return None


def plan_fcu_reconnect(
    doc_payload: dict[str, Any],
    fcu_handle: str,
    dx_mm: float,
    dy_mm: float,
    *,
    fixed_handles: list[str] | None = None,
    obstacles: list[dict[str, Any]] | None = None,
    min_straight_mm: float = 100.0,
    clearance_mm: float = 50.0,
) -> dict[str, Any]:
    """Plan axial or non-axial obstacle-avoidance 3-port FCU reconnection."""
    fcu_h = handle(fcu_handle)
    require(
        all(isinstance(v, (int, float)) and math.isfinite(v) and abs(v) <= 10000 for v in (dx_mm, dy_mm))
        and math.hypot(dx_mm, dy_mm) > 0.15,
        "位移必须非零且单轴不超过 10000 mm",
    )
    obs_list = _validate_obstacles(obstacles)
    fixed_set = {handle(h) for h in (fixed_handles or [])}
    base_objs = deepcopy(doc_payload["objects"])
    require(fcu_h in base_objs and base_objs[fcu_h]["kind"] == "fcu", f"未找到盘管 {fcu_h}")
    require(set(base_objs[fcu_h]["ports"]) == {"2", "3", "4"}, f"盘管 {fcu_h} 必须具备 2/3/4 三端接口")

    # Trace rigid air neck from FCU slot 4 up to receiving straight duct
    air_neck = []
    cur = fcu_h
    prev = None
    while base_objs[cur]["kind"] != "duct":
        air_neck.append(cur)
        nxts = [v for s, v in base_objs[cur]["ports"].items() if not (cur == fcu_h and s in ("2", "3")) and v != prev]
        require(len(nxts) == 1, f"盘管风侧短接不唯一: {cur}")
        prev = cur
        cur = nxts[0]
    first_duct_h = cur
    require(first_duct_h not in fixed_set, f"首段直管 {first_duct_h} 被锁定，无法直接重接")

    delta = [float(dx_mm), float(dy_mm), 0.0]
    first_duct = base_objs[first_duct_h]
    in_slot = next(s for s, v in first_duct["ports"].items() if v == prev)
    out_slot = "2" if in_slot == "1" else "1"
    a_pt = endpoint_for(first_duct, in_slot)
    b_pt = endpoint_for(first_duct, out_slot)
    u = _dir(a_pt, b_pt)
    transverse = math.dist(delta, [u[i] * _dot(u, delta) for i in range(3)])

    # Trace water chains before mutation
    water_chains = [_trace_water_chain(base_objs, fcu_h, s) for s in ("2", "3")]
    for wc in water_chains:
        require(wc["fixed_anchor"] in base_objs, f"水路固定锚点缺失: {wc['fixed_anchor']}")

    # Try air strategies: axial slide if transverse <= TOL, else dogleg double-elbow offset!
    air_modes: list[tuple[str, float]] = []
    if transverse <= TOL:
        air_modes.append(("axial_slide", 0.0))
    # Also support dogleg (non-axial OR axial obstacle bypass)
    # To make a clean dogleg we need a straight duct after a reducer or on first_duct if long enough
    air_modes.extend([("dogleg", r) for r in (0.5, 0.25, 0.75)])

    rejected_reasons: list[str] = []

    for mode, ratio in air_modes:
        objs = deepcopy(base_objs)
        created_handles: list[str] = []
        moved_handles = list(air_neck)

        # Shift FCU + neck
        for mh in air_neck:
            for k, pt in list(objs[mh]["geometry"].items()):
                objs[mh]["geometry"][k] = _add(pt, delta)
            if mh == fcu_h and "water_port_mm" in objs[mh].get("extra", {}):
                objs[mh]["extra"]["water_port_mm"] = {
                    s: _add(pt, delta) for s, pt in objs[mh]["extra"]["water_port_mm"].items()
                }

        try:
            if mode == "axial_slide":
                d_obj = objs[first_duct_h]
                end_key = "START" if in_slot == "1" else "END"
                new_a = _add(a_pt, delta)
                signed_len = _dot(u, _vec(new_a, b_pt))
                if signed_len < min_straight_mm:
                    raise ValueError(f"风管 {first_duct_h} 轴向伸缩后余长 {signed_len:.1f} mm 小于 {min_straight_mm} mm")
                d_obj["geometry"][end_key] = new_a
                moved_handles.append(first_duct_h)
            else:
                # Dogleg: split first_duct (or duct after reducer) with two 90-degree elbows
                # Find the receiving straight duct (if first_duct is short collar <= 300 mm, step past reducer to main duct!)
                target_duct_h = first_duct_h
                if math.dist(a_pt, b_pt) < 400.0 and out_slot in objs[first_duct_h]["ports"]:
                    # Shift collar + flange + reducer + flange + start of next duct
                    nxt_h = objs[first_duct_h]["ports"][out_slot]
                    chain_ext = [first_duct_h]
                    while objs[nxt_h]["kind"] != "duct":
                        chain_ext.append(nxt_h)
                        n2 = [v for v in objs[nxt_h]["ports"].values() if v not in chain_ext]
                        require(len(n2) == 1, "风侧过渡件链异常")
                        nxt_h = n2[0]
                    for eh in chain_ext:
                        for k, pt in list(objs[eh]["geometry"].items()):
                            objs[eh]["geometry"][k] = _add(pt, delta)
                        moved_handles.append(eh)
                    target_duct_h = nxt_h

                td = objs[target_duct_h]
                require(target_duct_h not in fixed_set, f"目标直段 {target_duct_h} 被锁定")
                t_in = next(s for s, v in td["ports"].items() if v in moved_handles)
                t_out = "2" if t_in == "1" else "1"
                p_start = endpoint_for(td, t_in)
                p_end = endpoint_for(td, t_out)
                u_t = _dir(p_start, p_end)
                p_start_new = _add(p_start, delta)
                axial_span = _dot(u_t, _vec(p_start_new, p_end))
                w_d, h_d = section_for(td, "1")
                elbow_off = w_d + 50.2
                # Compute lateral offset vector
                axial_delta = [u_t[i] * _dot(u_t, delta) for i in range(3)]
                lat_vec = [delta[i] - axial_delta[i] for i in range(3)]
                lat_dist = math.hypot(*lat_vec)
                if lat_dist <= TOL:
                    # Pure axial obstacle bypass dogleg: offset laterally by (2*elbow_off + 200)
                    lat_dir = [-u_t[1], u_t[0], 0.0]
                    lat_dist = 2 * elbow_off + 250.0
                    lat_vec = [lat_dir[i] * lat_dist for i in range(3)]
                else:
                    lat_dir = [lat_vec[i] / lat_dist for i in range(3)]

                # Need enough axial span for two elbows and two straight stubs
                min_needed = 2 * elbow_off + 2 * min_straight_mm + 1.0
                if axial_span < min_needed:
                    raise ValueError(f"直段 {target_duct_h} 轴向空间 {axial_span:.1f} mm 不足双弯绕避 ({min_needed:.1f} mm)")
                if lat_dist < 2 * elbow_off + min_straight_mm + 0.4:
                    raise ValueError(f"横向偏移 {lat_dist:.1f} mm 不足以容纳双弯管件与短直段")

                usable = axial_span - 2 * elbow_off - 0.8
                len1 = round(min_straight_mm + (usable - 2 * min_straight_mm) * ratio, 4)
                len2 = round(usable - len1, 4)

                # Modify target_duct to be first leg from p_start_new along u_t of length len1
                d1_end = _add(p_start_new, u_t, len1)
                td["geometry"]["START" if t_in == "1" else "END"] = p_start_new
                td["geometry"]["END" if t_in == "1" else "START"] = d1_end
                old_out_peer = td["ports"][t_out]

                def add_new(o: SimObject) -> str:
                    objs[o.handle] = o.to_dict()
                    created_handles.append(o.handle)
                    return o.handle

                def alloc_h() -> str:
                    return _next_free_handle(objs)

                # Flange 1
                fl1_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHFITTING", object_name=T30_CLASSES["TCH_DBHFITTING"],
                    layer="DUCT-送风法兰", kind="flange", fields={"RUNTIME": 9, "R2": w_d, "R3": h_d, "S3": "送风"},
                    geometry={"PT0": d1_end, "PT2": _add(d1_end, u_t, 0.2)}, extra={"zone": td["extra"].get("zone")},
                ))
                # Elbow 1 (turns from u_t toward -lat_dir back to original trunk axis!)
                turn_dir = [-lat_dir[i] for i in range(3)]
                e1_p0 = _add(d1_end, u_t, 0.2)
                e1_p1 = _add(e1_p0, u_t, elbow_off)
                e1_p2 = _add(e1_p1, turn_dir, elbow_off)
                el1_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHFITTING", object_name=T30_CLASSES["TCH_DBHFITTING"],
                    layer="DUCT-送风管件", kind="elbow", fields={"RUNTIME": 2, "R3": h_d, "R5": w_d, "R7": w_d, "R8": h_d, "S3": "送风"},
                    geometry={"PT0": e1_p0, "PT1": e1_p1, "PT2": e1_p2}, extra={"zone": td["extra"].get("zone")},
                ))
                fl2_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHFITTING", object_name=T30_CLASSES["TCH_DBHFITTING"],
                    layer="DUCT-送风法兰", kind="flange", fields={"RUNTIME": 9, "R2": w_d, "R3": h_d, "S3": "送风"},
                    geometry={"PT0": e1_p2, "PT2": _add(e1_p2, turn_dir, 0.2)}, extra={"zone": td["extra"].get("zone")},
                ))
                cross_len = round(lat_dist - 2 * elbow_off - 0.4, 4)
                cross_start = _add(e1_p2, turn_dir, 0.2)
                cross_end = _add(cross_start, turn_dir, cross_len)
                cross_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHVACDUCT", object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                    layer="DUCT-送风管", kind="duct", fields={"RUNTIME": 1, "R2": w_d, "R3": h_d, "R27": td["fields"]["R27"], "S3": "送风", "S18": "SF"},
                    geometry={"START": cross_start, "END": cross_end}, extra={"zone": td["extra"].get("zone")},
                ))
                fl3_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHFITTING", object_name=T30_CLASSES["TCH_DBHFITTING"],
                    layer="DUCT-送风法兰", kind="flange", fields={"RUNTIME": 9, "R2": w_d, "R3": h_d, "S3": "送风"},
                    geometry={"PT0": cross_end, "PT2": _add(cross_end, turn_dir, 0.2)}, extra={"zone": td["extra"].get("zone")},
                ))
                e2_p0 = _add(cross_end, turn_dir, 0.2)
                e2_p1 = _add(e2_p0, turn_dir, elbow_off)
                e2_p2 = _add(e2_p1, u_t, elbow_off)
                el2_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHFITTING", object_name=T30_CLASSES["TCH_DBHFITTING"],
                    layer="DUCT-送风管件", kind="elbow", fields={"RUNTIME": 2, "R3": h_d, "R5": w_d, "R7": w_d, "R8": h_d, "S3": "送风"},
                    geometry={"PT0": e2_p0, "PT1": e2_p1, "PT2": e2_p2}, extra={"zone": td["extra"].get("zone")},
                ))
                fl4_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHFITTING", object_name=T30_CLASSES["TCH_DBHFITTING"],
                    layer="DUCT-送风法兰", kind="flange", fields={"RUNTIME": 9, "R2": w_d, "R3": h_d, "S3": "送风"},
                    geometry={"PT0": e2_p2, "PT2": _add(e2_p2, u_t, 0.2)}, extra={"zone": td["extra"].get("zone")},
                ))
                d2_start = _add(e2_p2, u_t, 0.2)
                d2_h = add_new(SimObject(
                    handle=alloc_h(), dxf_class="TCH_DBHVACDUCT", object_name=T30_CLASSES["TCH_DBHVACDUCT"],
                    layer="DUCT-送风管", kind="duct", fields={"RUNTIME": 1, "R2": w_d, "R3": h_d, "R27": td["fields"]["R27"], "S3": "送风", "S18": "SF"},
                    geometry={"START": d2_start, "END": p_end}, extra={"zone": td["extra"].get("zone")},
                ))
                # Wire reciprocal ports
                td["ports"][t_out] = fl1_h
                objs[fl1_h]["ports"] = {"1": target_duct_h, "2": el1_h}
                objs[el1_h]["ports"] = {"1": fl1_h, "2": fl2_h}
                objs[fl2_h]["ports"] = {"1": el1_h, "2": cross_h}
                objs[cross_h]["ports"] = {"1": fl2_h, "2": fl3_h}
                objs[fl3_h]["ports"] = {"1": cross_h, "2": el2_h}
                objs[el2_h]["ports"] = {"1": fl3_h, "2": fl4_h}
                objs[fl4_h]["ports"] = {"1": el2_h, "2": d2_h}
                objs[d2_h]["ports"] = {"1": fl4_h, "2": old_out_peer}
                peer_slot = next(s for s, v in objs[old_out_peer]["ports"].items() if v == target_duct_h)
                objs[old_out_peer]["ports"][peer_slot] = d2_h
                moved_handles.append(target_duct_h)

            # Now route both water chains (slot 2 & slot 3) keeping fixed_anchor untouched
            water_summary = []
            for wc in water_chains:
                rem = list(delta)
                for p_h, s_h, e_h, ax in wc["legs"]:
                    a0 = base_objs[s_h]["geometry"]["lo"]
                    b0 = base_objs[e_h]["geometry"]["lo"]
                    move_s = list(rem)
                    rem[ax] = 0.0
                    new_a = _add(a0, move_s)
                    new_b = _add(b0, rem)
                    objs[s_h]["geometry"] = {"lo": new_a, "hi": new_a}
                    signed_l = round((new_b[ax] - new_a[ax]) * (1 if b0[ax] > a0[ax] else -1), 4)
                    if signed_l < min_straight_mm:
                        raise ValueError(f"水管 {p_h} 重接后长度 {signed_l:.1f} mm 小于 {min_straight_mm} mm")
                    objs[p_h]["geometry"] = {
                        "lo": [min(new_a[i], new_b[i]) for i in range(3)],
                        "hi": [max(new_a[i], new_b[i]) for i in range(3)],
                        "start": new_a,
                        "end": new_b,
                    }
                    objs[p_h]["fields"]["Length"] = signed_l
                    objs[p_h]["fields"]["LENGTH"] = signed_l
                    moved_handles.extend([s_h, p_h])
                require(objs[wc["fixed_anchor"]] == base_objs[wc["fixed_anchor"]], "水管固定锚点意外变动")
                water_summary.append(
                    {
                        "slot": wc["slot"],
                        "service": wc["service"],
                        "fixed_anchor": wc["fixed_anchor"],
                        "total_length_mm": round(sum(objs[ph]["fields"]["LENGTH"] for ph, _, _, _ in wc["legs"]), 4),
                    }
                )

            # Check fixed handles unchanged
            for fh in fixed_set:
                require(objs[fh] == base_objs[fh], f"锁定锚点 {fh} 发生变化")

            # Check obstacle clearance on all moved & created components
            if obs_list:
                hit = _check_obstacles_clear(objs, sorted(set(moved_handles) | set(created_handles)), obs_list, clearance_mm)
                if hit:
                    raise ValueError(hit)

            # Verify bidirectional integrity and XTXZ dual-system selection on a SimDocument!
            _verify_bidirectional_air_water(objs, fcu_h)
            test_payload = deepcopy(doc_payload)
            test_payload["objects"] = objs
            test_doc = SimDocument(Path("CAD_WORKFLOW_ROOT/runs/sim_reconnect.dwg"), test_payload, read_only=False)
            air_sel = test_doc.xtxz_select("air", fcu_h)
            water_sel = test_doc.xtxz_select("water", fcu_h)
            overlap = sorted(set(air_sel["selected"]) & set(water_sel["selected"]))
            require(overlap == [fcu_h], f"重接后风水选集交集异常: {overlap}")

            plan = {
                "feasible": True,
                "mode": mode,
                "bend_ratio": ratio if mode == "dogleg" else None,
                "fcu_handle": fcu_h,
                "delta_mm": delta,
                "fixed_anchors": sorted(fixed_set | {wc["fixed_anchor"] for wc in water_chains}),
                "created_handles": created_handles,
                "moved_handles": sorted(set(moved_handles)),
                "water_paths": water_summary,
                "air_selection": air_sel["selected"],
                "water_selection": water_sel["selected"],
                "selection_overlap": overlap,
                "projected_objects": objs,
            }
            plan["plan_sha256"] = fingerprint({k: v for k, v in plan.items() if k != "projected_objects"})
            return plan
        except ValueError as exc:
            rejected_reasons.append(f"{mode}({ratio}): {exc}")
            continue

    raise ValueError("所有重接避障路径均不可行: " + "; ".join(rejected_reasons))


def apply_fcu_reconnect(
    source_dwg: Path,
    job_dir: Path,
    fcu_handle: str,
    dx_mm: float,
    dy_mm: float,
    *,
    fixed_handles: list[str] | None = None,
    obstacles: list[dict[str, Any]] | None = None,
    min_straight_mm: float = 100.0,
    clearance_mm: float = 50.0,
    request_id: str = "reconn-0001",
    host: SimHost | None = None,
) -> dict[str, Any]:
    """Execute authorized FCU 3-port reconnection on simulated host, save, reopen, and verify XTXZ."""
    payload, _ = load_sim_dwg(source_dwg)
    plan = plan_fcu_reconnect(
        payload,
        fcu_handle,
        dx_mm,
        dy_mm,
        fixed_handles=fixed_handles,
        obstacles=obstacles,
        min_straight_mm=min_straight_mm,
        clearance_mm=clearance_mm,
    )
    h_obj = host if host is not None else SimHost(pid=99400)
    st = ExecutionGate.stage_plan(
        job_dir,
        source_dwg,
        {"topology_plan_sha256": plan["plan_sha256"]},
        confirmation=CONFIRM_PREPARE,
        user_prepare_confirm=True,
    )
    ch = ExecutionGate.issue_challenge(
        job_dir,
        st["review_sha256"],
        h_obj.pid,
        h_obj,
        provider=h_obj.snapshot_provider(),
        expected_plan_sha256=st["plan_sha256"],
    )

    def _apply(doc: SimDocument) -> list[dict[str, Any]]:
        proj = plan["projected_objects"]
        edits = []
        for ch_h in plan["created_handles"]:
            doc.add_object(SimObject.from_dict(proj[ch_h]))
            edits.append({"handle": ch_h, "op": "create"})
        for h_k, new_dict in proj.items():
            if h_k in plan["created_handles"]:
                continue
            old_obj = doc.get_object(h_k).to_dict()
            if old_obj != new_dict:
                doc.objects[h_k] = SimObject.from_dict(new_dict)
                doc.mark_dirty()
                edits.append({"handle": h_k, "op": "update"})
        return edits

    receipt = execute_controlled_transaction(
        job_dir,
        request_id,
        st["review_sha256"],
        h_obj.pid,
        ch["fresh_challenge"],
        ch["challenge_sha256"],
        CONFIRM_EXECUTE,
        h_obj,
        _apply,
        expected_plan_sha256=st["plan_sha256"],
    )
    reopened_payload, _ = load_sim_dwg(job_dir / "result.dwg")
    re_doc = SimDocument(job_dir / "result.dwg", reopened_payload, read_only=True)
    _verify_bidirectional_air_water(reopened_payload["objects"], handle(fcu_handle))
    air_sel = re_doc.xtxz_select("air", handle(fcu_handle))
    water_sel = re_doc.xtxz_select("water", handle(fcu_handle))
    overlap = sorted(set(air_sel["selected"]) & set(water_sel["selected"]))
    require(overlap == [handle(fcu_handle)], "重开后风水选集交集异常")
    return {
        "receipt": receipt,
        "air_selection": air_sel,
        "water_selection": water_sel,
        "overlap": overlap,
    }


def plan_splice_merge(doc_payload: dict[str, Any], reducer_handle: str) -> dict[str, Any]:
    """Plan coaxial equal-section duct merge by removing redundant reducer & its adjacent flange pair."""
    red_h = handle(reducer_handle)
    objs = deepcopy(doc_payload["objects"])
    require(red_h in objs and objs[red_h]["kind"] == "reducer", f"未找到变径 {red_h}")
    red = objs[red_h]
    require(set(red["ports"]) == {"1", "2"}, f"变径 {red_h} 端口不完整")
    fl1_h, fl2_h = red["ports"]["1"], red["ports"]["2"]
    fl1, fl2 = objs.get(fl1_h), objs.get(fl2_h)
    require(
        fl1 is not None and fl2 is not None and fl1["kind"] == "flange" and fl2["kind"] == "flange",
        f"变径 {red_h} 两侧缺少法兰证据",
    )
    up_h = next((v for v in fl1["ports"].values() if v != red_h), None)
    dn_h = next((v for v in fl2["ports"].values() if v != red_h), None)
    require(
        up_h is not None and dn_h is not None and objs[up_h]["kind"] == "duct" and objs[dn_h]["kind"] == "duct",
        "变径两侧必须为已连接的直风管",
    )
    up, dn = objs[up_h], objs[dn_h]

    # Strict rejection rules: equal section, equal elevation, coaxial direction, same layer/service, bidirectional links
    sec_up = section_for(up, "1")
    sec_dn = section_for(dn, "1")
    require(sec_up == sec_dn, f"两侧风管截面不等 {sec_up} != {sec_dn}，禁止删并")
    require(
        abs(up["geometry"]["START"][2] - dn["geometry"]["START"][2]) <= TOL
        and abs(up["geometry"]["END"][2] - dn["geometry"]["END"][2]) <= TOL,
        "两侧风管标高不一致，禁止删并",
    )
    require(up["layer"] == dn["layer"] and up["fields"]["S3"] == dn["fields"]["S3"], "图层或系统服务不一致")

    # Verify reciprocal ports along chain [up, fl1, red, fl2, dn]
    for a_h, b_h in [(up_h, fl1_h), (fl1_h, red_h), (red_h, fl2_h), (fl2_h, dn_h)]:
        require(b_h in objs[a_h]["ports"].values() and a_h in objs[b_h]["ports"].values(), f"缺少双向连接证据 {a_h}<->{b_h}")

    # Determine exact slots connected to fl1 / fl2 (never hardcode START/END!)
    up_fl_slot = next(s for s, v in up["ports"].items() if v == fl1_h)
    up_far_slot = "2" if up_fl_slot == "1" else "1"
    dn_fl_slot = next(s for s, v in dn["ports"].items() if v == fl2_h)
    dn_far_slot = "2" if dn_fl_slot == "1" else "1"

    p_up_far = endpoint_for(up, up_far_slot)
    p_up_near = endpoint_for(up, up_fl_slot)
    p_dn_near = endpoint_for(dn, dn_fl_slot)
    p_dn_far = endpoint_for(dn, dn_far_slot)
    require(all(pt is not None for pt in (p_up_far, p_up_near, p_dn_near, p_dn_far)), "缺少直段端点坐标")

    # Verify both parallel forward direction AND strict 3D collinearity across all points!
    u_up = _dir(p_up_far, p_up_near)
    u_dn = _dir(p_dn_near, p_dn_far)
    require(_dot(u_up, u_dn) > 0.999999, "两直段非同向平行，禁止删并")
    u_span = _dir(p_up_far, p_dn_far)
    require(_dot(u_up, u_span) > 0.999999, "两直段存在横向偏心，非共轴，禁止删并")
    for pt in (p_up_near, p_dn_near, fl1["geometry"]["PT0"], red["geometry"]["PT0"], red["geometry"]["PT2"], fl2["geometry"]["PT2"]):
        v_rel = _vec(p_up_far, pt)
        proj_t = _dot(v_rel, u_span)
        closest = _add(p_up_far, u_span, proj_t)
        require(math.dist(pt, closest) <= TOL, f"两直段或管件偏离公共轴线 ({math.dist(pt, closest):.3f} mm > {TOL} mm)，禁止删并")

    # Merge into survivor upstream duct (extending its fl1-side endpoint to dn's far endpoint)
    dn_out_slot = dn_far_slot if dn_far_slot in dn["ports"] else None
    survivor = up
    removed = [fl1_h, red_h, fl2_h, dn_h]
    up_merge_end_key = "START" if up_fl_slot == "1" else "END"
    survivor["geometry"][up_merge_end_key] = list(p_dn_far)
    if dn_out_slot is not None:
        dn_peer_h = dn["ports"][dn_out_slot]
        survivor["ports"][up_fl_slot] = dn_peer_h
        peer_slot = next(s for s, v in objs[dn_peer_h]["ports"].items() if v == dn_h)
        objs[dn_peer_h]["ports"][peer_slot] = up_h
    else:
        survivor["ports"].pop(up_fl_slot, None)

    for rh in removed:
        del objs[rh]

    # Verify no dangling refs anywhere
    for h, o in objs.items():
        if o["kind"] == "terminal":
            if o.get("extra", {}).get("duct_handle") == dn_h:
                o["extra"]["duct_handle"] = up_h
            continue
        for s, peer_h in o["ports"].items():
            require(peer_h not in removed and peer_h in objs, f"删并后存在悬空引用 {h}.{s} -> {peer_h}")

    return {
        "feasible": True,
        "survivor": up_h,
        "removed": removed,
        "section_mm": list(sec_up),
        "merged_length_mm": round(math.dist(survivor["geometry"]["START"], survivor["geometry"]["END"]), 4),
        "projected_objects": objs,
    }


def plan_gap_repair(
    doc_payload: dict[str, Any],
    duct_handle: str,
    target_handle: str,
    *,
    max_gap_mm: float = 50.0,
    fabricate_id: bool = False,
) -> dict[str, Any]:
    """Repair a rigid gap between a straight duct open end and an unambiguous rigid fitting port."""
    require(not fabricate_id, "严禁臆造连接 ID")
    dh = handle(duct_handle)
    th = handle(target_handle)
    objs = deepcopy(doc_payload["objects"])
    require(dh in objs and th in objs, "缺失修复目标句柄，拒绝猜想连接")
    duct = objs[dh]
    target = objs[th]
    require(duct["kind"] == "duct" and target["kind"] in ("flange", "tee", "elbow", "reducer"), "断口修复仅支持直管与刚性管件")

    # Find unambiguous unique open/unconnected slots on both objects
    open_d_slots = [s for s in ("1", "2") if s not in duct["ports"]]
    expected_t_slots = ("1", "2", "3") if target["kind"] == "tee" else ("1", "2")
    open_t_slots = [s for s in expected_t_slots if s not in target["ports"]]
    require(len(open_d_slots) == 1 and len(open_t_slots) == 1, "端点不唯一（存在多个悬空或已连接端口），拒绝修复")
    d_slot = open_d_slots[0]
    t_slot = open_t_slots[0]

    p_d = endpoint_for(duct, d_slot)
    p_t = endpoint_for(target, t_slot)
    require(p_d is not None and p_t is not None, "缺少端点几何证据")
    require(abs(p_d[2] - p_t[2]) <= TOL, f"断口两端标高不一致: {p_d[2]} != {p_t[2]}")
    sec_d = section_for(duct, d_slot)
    sec_t = section_for(target, t_slot)
    require(sec_d == sec_t, f"断口两端截面不一致: {sec_d} != {sec_t}")

    gap = math.dist(p_d, p_t)
    require(TOL < gap <= max_gap_mm, f"断口间距 {gap:.3f} mm 不在刚性修复允许范围 ({TOL}, {max_gap_mm}]")

    # Check duct remains coaxial and valid after snapping open end to p_t
    other_d_slot = "2" if d_slot == "1" else "1"
    p_other = endpoint_for(duct, other_d_slot)
    u_before = _dir(p_other, p_d)
    u_after = _dir(p_other, p_t)
    require(_dot(u_before, u_after) > 0.99999, "断口偏移非同轴刚性延伸，拒绝强行拉接")

    end_key = "START" if d_slot == "1" else "END"
    duct["geometry"][end_key] = list(p_t)
    duct["ports"][d_slot] = th
    target["ports"][t_slot] = dh

    return {
        "feasible": True,
        "duct_handle": dh,
        "target_handle": th,
        "duct_slot": d_slot,
        "target_slot": t_slot,
        "repaired_gap_mm": round(gap, 4),
        "projected_objects": objs,
    }


def build_live_stretch_lisp(
    cross_p: list[float],
    cross_q: list[float],
    dx_mm: float,
    dy_mm: float,
    expected_moving: list[str],
    expected_rigid: list[str],
) -> str:
    """Build guarded _.STRETCH LISP checking crossing/window sets and logging post-stretch S + previous handles."""
    req_lisp = "'(" + " ".join(f'"{handle(h)}"' for h in sorted(expected_moving)) + ")"
    rig_lisp = "'(" + " ".join(f'"{handle(h)}"' for h in sorted(expected_rigid)) + ")"
    return (
        f"(sssetfirst nil nil) (setq groups nil p '({cross_p[0]:.4f} {cross_p[1]:.4f} 0.0) q '({cross_q[0]:.4f} {cross_q[1]:.4f} 0.0)) "
        f"(setq req {req_lisp} rigid {rig_lisp}) "
        '(foreach z (list (ssget "_C" q p) (ssget "_W" p q)) '
        "(setq a nil i 0) (if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) "
        '(prin1 a f) (princ " " f) (setq groups (cons a groups))) '
        "(setq ok T) (foreach z (list (list (car groups) rigid) (list (cadr groups) req)) "
        "(setq a (car z) b (cadr z)) (if (/= (length a) (length b)) (setq ok nil)) "
        "(foreach k a (setq b (vl-remove k b))) (if b (setq ok nil))) "
        '(if (and ok (not (ssget "_X" \'((0 . "ACAD_PROXY_ENTITY")(410 . "Model"))))) (progn '
        f'(command "_.STRETCH" "_C" "_non" q "_non" p "" "_non" \'(0.0 0.0 0.0) "_non" \'({dx_mm:.4f} {dy_mm:.4f} 0.0)) '
        '(princ "S " f) (setq a nil i 0 z (ssget "_P")) '
        "(if z (repeat (sslength z) (setq a (cons (cdr (assoc 5 (entget (ssname z i)))) a) i (1+ i)))) (prin1 a f)))"
    )


def parse_live_stretch_output(
    raw_text: str,
    expected_moving: list[str],
    expected_rigid: list[str],
    *,
    fcu_handle: str | None = None,
) -> dict[str, list[str]]:
    """Verify _.STRETCH actually ran (`S` marker), matched exact crossing/inside sets, and left a valid post-stretch _P subset."""
    import re

    grp = r'\((?:"[A-F0-9]{1,16}"\s*)+\)'
    m = re.fullmatch(rf"({grp})\s+({grp})\s+S\s+({grp})\s+DONE", raw_text.strip())
    require(m is not None, f"未确认单次拉伸执行标记 S（_.STRETCH 被跳过或未完整执行），保留现场且绝不补发: {raw_text[:140]}")

    def _members(block: str, want: list[str]) -> list[str]:
        got = re.findall(r'"([A-F0-9]+)"', block)
        require(len(got) == len(set(got)) and sorted(got) == sorted(handle(h) for h in want), "拉伸选集成员与计划不符")
        return sorted(got)

    prev_got = [handle(h) for h in re.findall(r'"([A-F0-9]+)"', m.group(3))]
    want_moving = {handle(h) for h in expected_moving}
    require(
        bool(prev_got) and len(prev_got) == len(set(prev_got)) and set(prev_got).issubset(want_moving),
        "拉伸后 _P 选集成员超出计划范围",
    )
    if fcu_handle is not None:
        fh = handle(fcu_handle)
        require(fh in prev_got, f"拉伸后 _P 选集缺失目标盘管 {fh}")

    return {
        "cross": _members(m.group(1), expected_moving),
        "inside": _members(m.group(2), expected_rigid),
        "previous": sorted(prev_got),
    }


def stage_live_reconnect(
    source_dwg: Path,
    job_dir: Path,
    fcu_handle: str,
    cross_p: list[float],
    cross_q: list[float],
    dx_mm: float,
    dy_mm: float,
    expected_moving: list[str],
    expected_rigid: list[str],
    *,
    air_seed_xyz: list[float],
    water_supply_xyz: list[float],
    water_return_xyz: list[float],
    reset_handle: str,
    expected_selection: dict[str, Any],
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze axial _.STRETCH 3-port reconnect plan & dual-system expected_selection into job_dir/plan.json."""
    from . import executor

    fcu_h = handle(fcu_handle)
    norm_moving = sorted(handle(h) for h in expected_moving)
    norm_rigid = sorted(handle(h) for h in expected_rigid)
    rh = handle(reset_handle)
    require(isinstance(expected_selection, dict) and expected_selection.get("mode") == "dual_system", "三端重接必须冻结 dual_system 选集契约")
    build_live_stretch_lisp(cross_p, cross_q, dx_mm, dy_mm, norm_moving, norm_rigid)
    payload = {
        "op": "live_axial_reconnect",
        "fcu_handle": fcu_h,
        "cross_p": [float(cross_p[0]), float(cross_p[1])],
        "cross_q": [float(cross_q[0]), float(cross_q[1])],
        "dx_mm": float(dx_mm),
        "dy_mm": float(dy_mm),
        "expected_moving": norm_moving,
        "expected_rigid": norm_rigid,
        "air_seed_xyz": [float(x) for x in air_seed_xyz],
        "water_supply_xyz": [float(x) for x in water_supply_xyz],
        "water_return_xyz": [float(x) for x in water_return_xyz],
        "reset_handle": rh,
        "expected_selection": deepcopy(expected_selection),
    }
    return executor.prepare_execution(
        job_dir, source_dwg, payload, confirmation=confirmation, user_prepare_confirm=user_prepare_confirm, project_binding=project_binding
    )


def execute_staged_reconnect(
    job_dir: Path,
    *,
    request_id: str,
    review_sha256: str,
    plan_sha256: str,
    user_authorized_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    user_explicit_confirm: bool,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    allow_cleared_pid: bool = False,
    superseding_authorization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Execute axial _.STRETCH 3-port FCU reconnect strictly from frozen job_dir/plan.json."""
    from . import executor, live_bridge

    plan, _review, _manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=plan_sha256
    )
    require(plan.get("op") == "live_axial_reconnect", f"工作包类型不匹配: {plan.get('op')!r}")
    fcu_h = handle(plan["fcu_handle"])
    expected_moving = plan["expected_moving"]
    expected_rigid = plan["expected_rigid"]
    body = build_live_stretch_lisp(
        plan["cross_p"], plan["cross_q"], plan["dx_mm"], plan["dy_mm"], expected_moving, expected_rigid
    )

    def _apply(app, doc, work_path, stable, idle, log):
        raw = live_bridge.post_guarded_lisp(app, doc, work_path, "stretch", body, read_only=False, stable=stable)
        stretch_evidence = parse_live_stretch_output(raw, expected_moving, expected_rigid, fcu_handle=fcu_h)
        rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="reconn-rcov", stable=stable)
        doc.Regen(1)
        idle()
        return [
            {
                "op": "STRETCH+RCOV",
                "fcu": fcu_h,
                "dx_mm": plan["dx_mm"],
                "dy_mm": plan["dy_mm"],
                "stretch": stretch_evidence,
                "rcov": rcov_res,
            }
        ]

    def _select(app, ro_doc, work_path, ro_stable):
        air_sel = live_bridge.run_xtxz_air(
            app, ro_doc, work_path, plan["air_seed_xyz"], plan["reset_handle"], read_only=True, tag="xtxz-air", stable=ro_stable
        )
        water_sel = live_bridge.run_xtxz_water(
            app, ro_doc, work_path, plan["water_supply_xyz"], plan["water_return_xyz"], plan["reset_handle"], read_only=True, tag="xtxz-water", stable=ro_stable
        )
        overlap = sorted(set(air_sel["selected"]) & set(water_sel["selected"]))
        return {"air": air_sel, "water": water_sel, "overlap": overlap}

    def _verify_reopen(before, reopened):
        require(fcu_h in reopened.get("air", {}), f"重开后盘管 {fcu_h} 不存在")
        return {
            "op": "live_axial_reconnect",
            "fcu_handle": fcu_h,
            "expected_moving_count": len(expected_moving),
            "reopened_air_count": len(reopened.get("air", {})),
            "reopened_water_count": len(reopened.get("water", {})),
        }

    return executor.execute_authorized(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        _apply,
        expected_plan_sha256=plan_sha256,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        select_fn=_select,
        expected_selection=plan["expected_selection"],
        allowed_changed_handles=set(handle(h) for h in expected_moving),
        verify_reopen_fn=_verify_reopen,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        allow_cleared_pid=allow_cleared_pid,
        superseding_authorization=superseding_authorization,
    )


def stage_live_non_axial_reconnect(
    source_dwg: Path,
    job_dir: Path,
    fcu_handle: str,
    dx_mm: float,
    dy_mm: float,
    *,
    move_handles: list[str],
    erase_handles: list[str],
    new_duct_segments: list[dict[str, Any]],
    new_water_pipes: list[dict[str, Any]],
    sblg_triple: tuple[str, str, str],
    air_seed_xyz: list[float],
    water_supply_xyz: list[float],
    water_return_xyz: list[float],
    reset_handle: str,
    expected_selection: dict[str, Any],
    relinked_neighbor_handles: list[str] | set[str] | tuple[str, ...] | None = None,
    extended_water_header_handles: list[str] | set[str] | tuple[str, ...] | None = None,
    obstacles: list[dict[str, Any]] | None = None,
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze non-axial obstacle-avoidance 3-port reconnect plan into job_dir/plan.json."""
    from . import executor

    fcu_h = handle(fcu_handle)
    norm_move = sorted(handle(h) for h in move_handles)
    norm_erase = sorted(handle(h) for h in erase_handles)
    require(
        fcu_h in norm_move
        and bool(new_duct_segments)
        and (bool(new_water_pipes) or len(sblg_triple) == 3),
        "非同轴重接参数不完整",
    )
    require(
        isinstance(expected_selection, dict) and expected_selection.get("mode") in ("dual_system", "dual_semantic"),
        "非同轴重接必须冻结 dual_system 或 dual_semantic 选集契约",
    )
    payload: dict[str, Any] = {
        "op": "live_non_axial_reconnect",
        "fcu_handle": fcu_h,
        "dx_mm": float(dx_mm),
        "dy_mm": float(dy_mm),
        "move_handles": norm_move,
        "erase_handles": norm_erase,
        "new_duct_segments": deepcopy(new_duct_segments),
        "new_water_pipes": deepcopy(new_water_pipes),
        "sblg_triple": [handle(x) for x in sblg_triple],
        "air_seed_xyz": [float(x) for x in air_seed_xyz],
        "water_supply_xyz": [float(x) for x in water_supply_xyz],
        "water_return_xyz": [float(x) for x in water_return_xyz],
        "reset_handle": handle(reset_handle),
        "expected_selection": deepcopy(expected_selection),
    }
    if relinked_neighbor_handles:
        norm_rel = sorted({handle(h) for h in relinked_neighbor_handles})
        require(set(norm_rel).isdisjoint(norm_move) and set(norm_rel).isdisjoint(norm_erase), "relinked_neighbor_handles 不得与 move/erase 重叠")
        payload["relinked_neighbor_handles"] = norm_rel
    if extended_water_header_handles:
        norm_ext = sorted({handle(h) for h in extended_water_header_handles})
        require(set(norm_ext).isdisjoint(norm_erase), "extended_water_header_handles 不得出现在 erase_handles 中")
        payload["extended_water_header_handles"] = norm_ext
    if obstacles:
        payload["obstacles"] = _validate_obstacles(obstacles)
    return executor.prepare_execution(
        job_dir, source_dwg, payload, confirmation=confirmation, user_prepare_confirm=user_prepare_confirm, project_binding=project_binding
    )


def execute_staged_non_axial_reconnect(
    job_dir: Path,
    *,
    request_id: str,
    review_sha256: str,
    plan_sha256: str,
    user_authorized_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    user_explicit_confirm: bool,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    allow_cleared_pid: bool = False,
    superseding_authorization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Execute non-axial obstacle-avoidance 3-port FCU reconnect strictly from frozen plan.json."""
    from . import executor, generator, live_bridge

    plan, _review, _manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=plan_sha256
    )
    require(plan.get("op") == "live_non_axial_reconnect", f"工作包类型不匹配: {plan.get('op')!r}")
    fcu_h = handle(plan["fcu_handle"])
    norm_move = plan["move_handles"]
    norm_erase = plan["erase_handles"]
    relink_hs = [handle(h) for h in (plan.get("relinked_neighbor_handles") or [])]
    ext_hdr_hs = [handle(h) for h in (plan.get("extended_water_header_handles") or [])]

    def _apply(app, doc, work_path, stable, idle, log):
        mv_hs = " ".join(f'"{h}"' for h in norm_move)
        move_body = (
            f'(foreach h \'({mv_hs}) (setq e (handent h)) '
            f'(if e (vla-move (vlax-ename->vla-object e) (vlax-3D-point 0.0 0.0 0.0) (vlax-3D-point {plan["dx_mm"]:.4f} {plan["dy_mm"]:.4f} 0.0)))) '
            '(print (list "MOVED" (length \'(' + mv_hs + '))) f)'
        )
        live_bridge.post_guarded_lisp(app, doc, work_path, "nonax-move", move_body, read_only=False, stable=stable)

        if norm_erase:
            for e_off in range(0, len(norm_erase), 22):
                chunk = norm_erase[e_off : e_off + 22]
                er_hs = " ".join(f'"{h}"' for h in chunk)
                er_body = (
                    f'(setq n 0) (foreach h \'({er_hs}) (setq e (handent h)) '
                    '(if e (progn (entdel e) (setq n (1+ n))))) (print (list "ERASED" n) f)'
                )
                live_bridge.post_guarded_lisp(app, doc, work_path, f"nonax-erase-{e_off}", er_body, read_only=False, stable=stable)

        for idx, seg in enumerate(plan["new_duct_segments"], 1):
            if "points" in seg:
                pts = seg["points"]
                z_val = float(pts[0][2]) if len(pts[0]) >= 3 else 3000.0
                elev_m = round(float(seg.get("elev_m", z_val / 1000.0)), 3)
                body = generator._fghz_lisp_for_polyline(
                    pts,
                    seg["width_mm"],
                    seg["height_mm"],
                    elev_m,
                    flow_m3h=seg.get("flow_m3h"),
                    repeat_first_section=bool(seg.get("repeat_first_section", False)),
                )
            else:
                elev_m = round(float(seg["start"][2]) / 1000.0, 3)
                body = generator._fghz_lisp_for_duct(
                    seg["start"], seg["end"], seg["width_mm"], seg["height_mm"], elev_m, flow_m3h=seg.get("flow_m3h")
                )
            live_bridge.post_guarded_lisp(app, doc, work_path, f"nonax-duct-{idx}", body, read_only=False, stable=stable)

        for idx, pipe in enumerate(plan["new_water_pipes"], 1):
            body = generator._sggx_lisp_for_pipe(pipe["lo"], pipe["hi"], pipe["dn"], pipe["systype"])
            live_bridge.post_guarded_lisp(app, doc, work_path, f"nonax-pipe-{idx}", body, read_only=False, stable=stable)

        live_bridge.post_guarded_lisp(app, doc, work_path, "nonax-sblg", generator._sblg_lisp(*plan["sblg_triple"]), read_only=False, stable=stable)
        rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="nonax-rcov", stable=stable)
        doc.Regen(1)
        idle()
        return [
            {
                "op": "NON_AXIAL_RECONNECT",
                "fcu": fcu_h,
                "moved_handles": norm_move,
                "removed_handles": norm_erase,
                "new_ducts": len(plan["new_duct_segments"]),
                "new_pipes": len(plan["new_water_pipes"]),
                "rcov": rcov_res,
            }
        ]

    def _select(app, ro_doc, work_path, ro_stable):
        air_sel = live_bridge.run_xtxz_air(
            app, ro_doc, work_path, plan["air_seed_xyz"], plan["reset_handle"], read_only=True, tag="nonax-xtxz-air", stable=ro_stable
        )
        water_sel = live_bridge.run_xtxz_water(
            app, ro_doc, work_path, plan["water_supply_xyz"], plan["water_return_xyz"], plan["reset_handle"], read_only=True, tag="nonax-xtxz-water", stable=ro_stable
        )
        overlap = sorted(set(air_sel["selected"]) & set(water_sel["selected"]))
        return {"air": air_sel, "water": water_sel, "overlap": overlap}

    def _verify_reopen(before, reopened):
        reop_air = reopened.get("air") or {}
        reop_water = reopened.get("water") or {}
        for rh in norm_erase:
            require(rh not in reop_air and rh not in reop_water, f"被替换旧段 {rh} 仍残留")
        b_fcu = (before.get("air") or {}).get(fcu_h) or {}
        r_fcu = reop_air.get(fcu_h) or {}
        is_real = live_app is None
        shifted_pt0 = r_fcu.get("PT0")
        if is_real or (isinstance(b_fcu.get("PT0"), list) and isinstance(r_fcu.get("PT0"), list)):
            require(isinstance(b_fcu.get("PT0"), list) and isinstance(r_fcu.get("PT0"), list), f"盘管 {fcu_h} 重开后缺失 PT0")
            exp_pt = [float(b_fcu["PT0"][0]) + float(plan["dx_mm"]), float(b_fcu["PT0"][1]) + float(plan["dy_mm"]), float(b_fcu["PT0"][2])]
            require(math.dist(exp_pt, [float(x) for x in r_fcu["PT0"]]) <= 0.5, f"盘管 {fcu_h} 重开坐标偏移: {r_fcu['PT0']} != {exp_pt}")
        fcu_links = r_fcu.get("links") or {}
        if is_real or fcu_links:
            require({"2", "3", "4"} <= set(fcu_links), f"盘管 {fcu_h} 重开后三端端口不完整: {fcu_links}")
            require(reop_water.get(fcu_links["2"], {}).get("SYSTYPE") == "空冷供水", f"盘管 {fcu_h} 供水端类型异常")
            require(reop_water.get(fcu_links["3"], {}).get("SYSTYPE") == "空冷回水", f"盘管 {fcu_h} 回水端类型异常")
            require(fcu_links["4"] in reop_air, f"盘管 {fcu_h} 风口连接对象缺失: {fcu_links['4']}")

        obs_list = plan.get("obstacles") or []
        if obs_list:
            for h, rec in reop_air.items():
                if h == "broken_air_links" or not isinstance(rec, dict):
                    continue
                rt = int(round(float(rec.get("RUNTIME", -1))))
                if rt == 1 and isinstance(rec.get("START"), list) and isinstance(rec.get("END"), list):
                    w_d = float(rec.get("R2", 500.0))
                    h_d = float(rec.get("R3", 200.0))
                    pts = [rec["START"], rec["END"]]
                elif rt == 2 and isinstance(rec.get("PT0"), list) and isinstance(rec.get("PT2"), list):
                    w_d = float(rec.get("R5", 500.0))
                    h_d = float(rec.get("R3", 200.0))
                    pts = [rec["PT0"], rec["PT1"], rec["PT2"]] if isinstance(rec.get("PT1"), list) else [rec["PT0"], rec["PT2"]]
                elif rt == 8 and isinstance(rec.get("PT0"), list):
                    p = rec["PT0"]
                    lo_b = [p[0] - 650.0, p[1] - 250.0, p[2] - 120.0]
                    hi_b = [p[0] + 650.0, p[1] + 250.0, p[2] + 120.0]
                    for obs in obs_list:
                        hit = _boxes_conflict(lo_b, hi_b, obs["min_mm"], obs["max_mm"], 50.0)
                        require(hit is None, f"重开盘管 {h} 与障碍 {obs['id']} 净距不足 ({hit} mm)")
                    continue
                else:
                    continue
                xs, ys, zs = [p[0] for p in pts], [p[1] for p in pts], [p[2] for p in pts]
                pad = max(w_d, 100.0) / 2.0
                lo_b = [min(xs) - pad, min(ys) - pad, min(zs) - h_d / 2.0]
                hi_b = [max(xs) + pad, max(ys) + pad, max(zs) + h_d / 2.0]
                for obs in obs_list:
                    hit = _boxes_conflict(lo_b, hi_b, obs["min_mm"], obs["max_mm"], 50.0)
                    require(hit is None, f"重开风网构件 {h} (RUNTIME={rt}) 与障碍 {obs['id']} 净距不足 ({hit} mm)")

        return {
            "erased_verified": len(norm_erase),
            "fcu_shifted_pt0": shifted_pt0,
            "fcu_links": fcu_links,
            "obstacles_cleared": len(obs_list),
        }

    return executor.execute_authorized(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        _apply,
        expected_plan_sha256=plan_sha256,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        select_fn=_select,
        expected_selection=plan["expected_selection"],
        allowed_changed_handles=set(norm_move) | set(relink_hs) | set(ext_hdr_hs),
        allowed_removed_handles=set(norm_erase),
        verify_reopen_fn=_verify_reopen,
        allow_new_entities=True,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        allow_cleared_pid=allow_cleared_pid,
        superseding_authorization=superseding_authorization,
    )


def stage_live_splice_merge(
    source_dwg: Path,
    job_dir: Path,
    survivor_duct_handle: str,
    end_field: str,
    before_pt: list[float],
    after_pt: list[float],
    remove_handles: list[str],
    before_objects: dict[str, dict[str, Any]],
    *,
    air_seed_xyz: list[float],
    reset_handle: str,
    expected_selection: dict[str, Any],
    relinked_neighbor_handles: list[str] | set[str] | tuple[str, ...] | None = None,
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze coaxial splice-merge plan into job_dir/plan.json."""
    from . import executor

    surv_h = handle(survivor_duct_handle)
    norm_rem = sorted(handle(h) for h in remove_handles)
    require(end_field in ("geometry.START", "geometry.END") and len(norm_rem) >= 3, "删并参数不完整")
    require(surv_h not in norm_rem, "保留直风管不得出现在待删除句柄列表中")
    require(isinstance(expected_selection, dict) and expected_selection.get("mode") == "exact_handles", "删并必须冻结 exact_handles 选集契约")
    exp_sel = deepcopy(expected_selection)
    exp_sel["forbidden_handles"] = sorted(set(exp_sel.get("forbidden_handles") or []) | set(norm_rem))
    edits = [{"handle": surv_h, "field": end_field, "before": list(before_pt), "after": list(after_pt)}]
    payload: dict[str, Any] = {
        "op": "live_splice_merge",
        "survivor": surv_h,
        "remove_handles": norm_rem,
        "edits": edits,
        "before_objects": {handle(k): deepcopy(v) for k, v in before_objects.items()},
        "air_seed_xyz": [float(x) for x in air_seed_xyz],
        "reset_handle": handle(reset_handle),
        "expected_selection": exp_sel,
    }
    if relinked_neighbor_handles:
        norm_relink = sorted({handle(h) for h in relinked_neighbor_handles})
        require(
            set(norm_relink).isdisjoint(set(norm_rem)) and surv_h not in norm_relink,
            "relinked_neighbor_handles 不得与删除列表或保留直管重叠",
        )
        payload["relinked_neighbor_handles"] = norm_relink
    return executor.prepare_execution(
        job_dir, source_dwg, payload, confirmation=confirmation, user_prepare_confirm=user_prepare_confirm, project_binding=project_binding
    )


def execute_staged_splice_merge(
    job_dir: Path,
    *,
    request_id: str,
    review_sha256: str,
    plan_sha256: str,
    user_authorized_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    user_explicit_confirm: bool,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    use_win32_variant: bool = True,
    allow_cleared_pid: bool = False,
    superseding_authorization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Execute coaxial splice merge strictly from frozen job_dir/plan.json."""
    from . import executor, live_bridge

    plan, _review, _manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=plan_sha256
    )
    require(plan.get("op") == "live_splice_merge", f"工作包类型不匹配: {plan.get('op')!r}")
    surv_h = handle(plan["survivor"])
    norm_rem = plan["remove_handles"]
    relink_hs = {handle(h) for h in (plan.get("relinked_neighbor_handles") or [])}
    edits = plan["edits"]

    def _apply(app, doc, work_path, stable, idle, log):
        rem_hs = " ".join(f'"{h}"' for h in norm_rem)
        er_body = (
            f'(setq n 0) (foreach h \'({rem_hs}) (setq e (handent h)) '
            '(if e (progn (entdel e) (setq n (1+ n))))) (print (list "ERASED" n) f)'
        )
        live_bridge.post_guarded_lisp(app, doc, work_path, "splice-erase", er_body, read_only=False, stable=stable)
        trace = live_bridge.apply_com_property_queue(
            doc, edits, plan["before_objects"], stable, idle, log=log, use_win32_variant=use_win32_variant
        )
        rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="splice-rcov", stable=stable)
        doc.Regen(1)
        idle()
        return trace + [{"op": "SPLICE_ERASE+RCOV", "removed_handles": norm_rem, "rcov": rcov_res}]

    def _verify_reopen(before, reopened):
        for rh in norm_rem:
            require(rh not in reopened.get("air", {}), f"删并目标 {rh} 在重开后仍残留")
        return {"removed_verified": norm_rem}

    def _select(app, ro_doc, work_path, ro_stable):
        return live_bridge.run_xtxz_air(
            app, ro_doc, work_path, plan["air_seed_xyz"], plan["reset_handle"], read_only=True, tag="splice-xtxz", stable=ro_stable
        )

    return executor.execute_authorized(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        _apply,
        expected_plan_sha256=plan_sha256,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        select_fn=_select,
        expected_selection=plan["expected_selection"],
        expected_changes=edits,
        allowed_changed_handles={surv_h} | relink_hs,
        allowed_removed_handles=set(norm_rem),
        verify_reopen_fn=_verify_reopen,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        allow_cleared_pid=allow_cleared_pid,
        superseding_authorization=superseding_authorization,
    )


def stage_live_gap_repair(
    source_dwg: Path,
    job_dir: Path,
    duct_handle: str,
    target_handle: str,
    end_field: str,
    before_pt: list[float],
    target_pt: list[float],
    before_objects: dict[str, dict[str, Any]],
    *,
    air_seed_xyz: list[float],
    reset_handle: str,
    expected_selection: dict[str, Any],
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Freeze rigid gap-repair plan into job_dir/plan.json."""
    from . import executor

    dh = handle(duct_handle)
    th = handle(target_handle)
    require(end_field in ("geometry.START", "geometry.END"), f"非法断口端点字段: {end_field}")
    require(isinstance(expected_selection, dict) and expected_selection.get("mode") == "exact_handles", "断口修复必须冻结 exact_handles 选集契约")
    edits = [{"handle": dh, "field": end_field, "before": list(before_pt), "after": list(target_pt)}]
    payload = {
        "op": "live_gap_repair",
        "duct": dh,
        "target": th,
        "edits": edits,
        "before_objects": {handle(k): deepcopy(v) for k, v in before_objects.items()},
        "air_seed_xyz": [float(x) for x in air_seed_xyz],
        "reset_handle": handle(reset_handle),
        "expected_selection": deepcopy(expected_selection),
    }
    return executor.prepare_execution(
        job_dir, source_dwg, payload, confirmation=confirmation, user_prepare_confirm=user_prepare_confirm, project_binding=project_binding
    )


def execute_staged_gap_repair(
    job_dir: Path,
    *,
    request_id: str,
    review_sha256: str,
    plan_sha256: str,
    user_authorized_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    user_explicit_confirm: bool,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    use_win32_variant: bool = True,
    allow_cleared_pid: bool = False,
    superseding_authorization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Execute rigid gap repair strictly from frozen job_dir/plan.json."""
    from . import executor, live_bridge

    plan, _review, _manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=plan_sha256
    )
    require(plan.get("op") == "live_gap_repair", f"工作包类型不匹配: {plan.get('op')!r}")
    dh = handle(plan["duct"])
    th = handle(plan["target"])
    edits = plan["edits"]

    def _apply(app, doc, work_path, stable, idle, log):
        trace = live_bridge.apply_com_property_queue(
            doc, edits, plan["before_objects"], stable, idle, log=log, use_win32_variant=use_win32_variant
        )
        rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="gap-rcov", stable=stable)
        doc.Regen(1)
        idle()
        return trace + [{"op": "GAP_REPAIR+RCOV", "duct": dh, "target": th, "rcov": rcov_res}]

    def _select(app, ro_doc, work_path, ro_stable):
        return live_bridge.run_xtxz_air(
            app, ro_doc, work_path, plan["air_seed_xyz"], plan["reset_handle"], read_only=True, tag="gap-xtxz", stable=ro_stable
        )

    def _verify_reopen(before, reopened):
        require(dh in reopened.get("air", {}) and th in reopened.get("air", {}), f"重开后断口修复对象 {dh}/{th} 缺失")
        return {
            "op": "live_gap_repair",
            "duct": dh,
            "target": th,
            "edits_count": len(edits),
        }

    return executor.execute_authorized(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        _apply,
        expected_plan_sha256=plan_sha256,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        select_fn=_select,
        expected_selection=plan["expected_selection"],
        expected_changes=edits,
        allowed_changed_handles={dh, th},
        verify_reopen_fn=_verify_reopen,
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        allow_cleared_pid=allow_cleared_pid,
        superseding_authorization=superseding_authorization,
    )


def execute_live_reconnect(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Retired single-call wrapper: fails closed to enforce strict 2-phase separation."""
    raise PermissionError("禁止单次调用串联准备、授权与执行；请分阶段调用 stage_live_reconnect -> authorize_zero_doc_session -> execute_staged_reconnect")


def execute_live_non_axial_reconnect(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Retired single-call wrapper: fails closed to enforce strict 2-phase separation."""
    raise PermissionError("禁止单次调用串联准备、授权与执行；请分阶段调用 stage_live_non_axial_reconnect -> authorize_zero_doc_session -> execute_staged_non_axial_reconnect")


def execute_live_splice_merge(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Retired single-call wrapper: fails closed to enforce strict 2-phase separation."""
    raise PermissionError("禁止单次调用串联准备、授权与执行；请分阶段调用 stage_live_splice_merge -> authorize_zero_doc_session -> execute_staged_splice_merge")


def execute_live_gap_repair(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Retired single-call wrapper: fails closed to enforce strict 2-phase separation."""
    raise PermissionError("禁止单次调用串联准备、授权与执行；请分阶段调用 stage_live_gap_repair -> authorize_zero_doc_session -> execute_staged_gap_repair")


def apply_projected_topology(
    source_dwg: Path,
    job_dir: Path,
    plan: dict[str, Any],
    request_id: str = "topo-0001",
    host: SimHost | None = None,
) -> dict[str, Any]:
    """Apply a splice-merge or gap-repair projection on SimHost (test-only: deliverable_eligible=False)."""
    h_obj = host if host is not None else SimHost(pid=99500)
    plan_sha = fingerprint({k: v for k, v in plan.items() if k != "projected_objects"})
    st = ExecutionGate.stage_plan(
        job_dir,
        source_dwg,
        {"topology_plan_sha256": plan_sha},
        confirmation=CONFIRM_PREPARE,
        user_prepare_confirm=True,
    )
    ch = ExecutionGate.issue_challenge(
        job_dir,
        st["review_sha256"],
        h_obj.pid,
        h_obj,
        provider=h_obj.snapshot_provider(),
        expected_plan_sha256=st["plan_sha256"],
    )

    def _apply(doc: SimDocument) -> list[dict[str, Any]]:
        proj = plan["projected_objects"]
        edits = []
        for rem_h in sorted(set(doc.objects) - set(proj)):
            doc.remove_object(rem_h)
            edits.append({"handle": rem_h, "op": "remove"})
        for h_k, new_d in proj.items():
            if h_k not in doc.objects or doc.objects[h_k].to_dict() != new_d:
                doc.objects[h_k] = SimObject.from_dict(new_d)
                doc.mark_dirty()
                edits.append({"handle": h_k, "op": "update"})
        return edits

    receipt = execute_controlled_transaction(
        job_dir,
        request_id,
        st["review_sha256"],
        h_obj.pid,
        ch["fresh_challenge"],
        ch["challenge_sha256"],
        CONFIRM_EXECUTE,
        h_obj,
        _apply,
        expected_plan_sha256=st["plan_sha256"],
    )
    reopened, _ = load_sim_dwg(job_dir / "result.dwg")
    for h_k, o in reopened["objects"].items():
        if o["kind"] == "terminal":
            continue
        for s, peer_h in o["ports"].items():
            require(peer_h in reopened["objects"], f"重开后存在悬空引用 {h_k}.{s} -> {peer_h}")
            if not (o["kind"] == "fcu" and s in ("2", "3")):
                require(h_k in reopened["objects"][peer_h]["ports"].values(), f"重开后缺少双向引用 {h_k}<->{peer_h}")
    return {"receipt": receipt, "reopened_count": len(reopened["objects"])}
