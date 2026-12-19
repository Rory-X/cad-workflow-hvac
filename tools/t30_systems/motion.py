"""Combine proven H15 axial movement with H16 disk geometry and H17 path arithmetic."""

import math
from copy import deepcopy
from eng import require
from t30_local.model import fingerprint
from t30_engine import move, versions
from . import study, space
from .bind import H10


def relocate(ctx, zone, dx, dy, options=None, envelopes=None):
    require(
        ctx["source"] == H10 and ctx.get("crosscheck") and zone in ctx["zones"],
        "仅登记 H10 三端族位移试算",
    )
    m = versions.source(H10, ctx["sha256"])
    unit = ctx["zones"][zone]
    plan = move.move(m, unit["handle"], dx, dy)
    result = dict(
        projection=plan,
        study_source=ctx["sha256"],
        scope="仅核已知盘管三个接口至第一锚点的轴向变化。采用历史测量与磁盘端点的位移差，不覆盖历史几何。管件外形、梁柱及设备净距、未证实流向仍需复核。",
        can_write=False,
    )
    if plan["blocking"]:
        return {**result, "comparison": None}
    trial = deepcopy(ctx)
    trial.pop("crosscheck")
    da = plan["air"]
    r = trial["ducts"][da["duct"]]
    require(
        da["duct"] == unit["first_duct"] and abs(r["length_m"] * 1000 - da["original_mm"]) <= 0.15,
        "盘管首段不一致",
    )
    fixed = [i for i in ("start", "end") if math.dist(r[i], da["fixed_end"]) <= 0.15]
    require(len(fixed) == 1, "风侧固定端无法唯一判别")
    moving = "end" if fixed == ["start"] else "start"
    shift = plan["delta_mm"]
    r[moving] = [x + d for x, d in zip(r[moving], shift, strict=True)]
    require(math.dist(r[moving], da["moving_end"]) <= 0.15, "风口投影不一致")
    r["length_m"] = math.dist(r["start"], r["end"]) / 1000
    pipe_changes = []
    moves = {}
    for chain in plan["water"]:
        for leg in chain["legs"]:
            key = leg["handle"]
            part = trial["pipes"][key]
            require(part["zones"] == [zone] and part["slot"] == chain["port"], "动作会连带改变其他分区")
            for field in ("start", "end"):
                node = part["inlet" if field == "start" else "outlet"]
                old = m["frame"][node]["geometry"]["lo"]
                before = part[field]
                require(math.dist(before, old) <= 0.15, "水口历史参考点冲突")
                dest = (
                    leg["from_mm"]
                    if node == leg["start_node"]
                    else leg["to_mm"]
                    if node == leg["end_node"]
                    else None
                )
                require(dest is not None, "端点不在历史段")
                change = tuple(round(x - u, 5) for x, u in zip(dest, old, strict=True))
                require(moves.setdefault(node, change) == change, "相邻段未共同移动")
                part[field] = [x + d for x, d in zip(before, change, strict=True)]
            part["length_m"] = math.dist(part["start"], part["end"]) / 1000
            require(abs(part["length_m"] * 1000 - leg["signed_after_mm"]) <= 0.15, "磁盘与投影长度不符")
            if part != ctx["pipes"][key]:
                pipe_changes.append(
                    dict(
                        handle=key,
                        from_m=ctx["pipes"][key]["length_m"],
                        to_m=part["length_m"],
                        start=part["start"],
                        end=part["end"],
                    )
                )
        require(moves[chain["fixed_handle"]] == (0.0, 0.0, 0.0), "固定水节点被移动")
    before = study.evaluate(ctx, options)
    inputs = {
        k: v
        for k, v in before["assumptions"].items()
        if k in ("coolant", "water", "air", "water_velocity_screen_ms")
    }
    trial["master_sha256"] = fingerprint([ctx["master_sha256"], plan["plan_sha256"]])
    after = study.evaluate(trial, inputs)
    report = {}
    for t in unit["terminals"]:
        x, y = [item["air"]["paths"][t] for item in (before, after)]
        report[t] = dict(
            room=x["room"],
            old_length_m=x["length_m"],
            new_length_m=y["length_m"],
            old_friction_pa=x["straight_pa"],
            new_friction_pa=y["straight_pa"],
        )
    for z in ctx["zones"]:
        if z == zone:
            continue
        for t in ctx["zones"][z]["terminals"]:
            require(
                before["air"]["paths"][t]["length_m"] == after["air"]["paths"][t]["length_m"],
                "连带改动其他送风支路",
            )
        require(
            before["water"]["circuits"][z]["length_m"] == after["water"]["circuits"][z]["length_m"],
            "连带改动共用水路",
        )
    lengths = [item["water"]["circuits"][zone] for item in (before, after)]
    result["comparison"] = dict(
        air=report,
        pipes=pipe_changes,
        old_water_m=lengths[0]["length_m"],
        new_water_m=lengths[1]["length_m"],
        old_water_pa=lengths[0]["straight_pa"],
        new_water_pa=lengths[1]["straight_pa"],
        clash_before=space.screen(ctx, envelopes, 3),
        clash_after=space.screen(trial, envelopes, 3),
        other_route_lengths_unchanged=True,
        direction_review=lengths[0]["direction_review"],
    )
    return result
