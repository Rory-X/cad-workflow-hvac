# ruff: noqa: E402
"""Exercise the standalone CLI. Static H10. Explicit alternative steps; no fictitious losses or machines."""

from pathlib import Path
import sys
import math
import subprocess
import json

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_multizone import bind, reader, E, fingerprint, bridge
from eng import require


def call(name, args):
    require(name in ("floor", "plan", "control"), "unknown read")
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", reader.__file__, "t30_multizone_" + name]
    result = subprocess.run(
        cmd,
        cwd=E,
        creationflags=subprocess.CREATE_NO_WINDOW,
        input=json.dumps(
            dict(source=bind.H10, expected_sha256=bind.H10_SHA, **args), allow_nan=False
        ).encode(),
        capture_output=True,
        timeout=135,
    )
    require(result.returncode == 0 and not result.stderr, "CLI failed")
    v = json.loads(result.stdout)
    key = v.pop("page_sha256")
    require(
        fingerprint(v) == key
        and v["source_sha256"] == bind.H10_SHA
        and not (
            v["can_write"]
            or v["can_stage"]
            or v["live_read"]
            or v["engineering_clearance"]
            or v["selection_verified"]
        ),
        "reply drift",
    )
    return v["result"], key


def run():
    reader.require_parent()
    bridge.guard(bind.H10, bind.H10_SHA)
    base, key = call("floor", {})
    flips = []
    pairs = {}
    for z, r in base["zones"].items():
        v = r["volume_sensitivity"]
        q = r["registered_m3h"]
        a = r["throat"]
        speed = v["if_room_basis_supply_m3h"] * 1e6 / (3600 * a["height_mm"] * a["width_mm"])
        require(
            abs(
                q / v["room_specific_m3_kgda"]
                - speed * 3600 * a["height_mm"] * a["width_mm"] / 1e6 / v["supply_specific_m3_kgda"]
            )
            < 1e-6,
            "dry mass disagreement",
        )
        if (q > a["capacity_m3h"]) != (speed > a["limit_ms"]):
            flips.append(z)
    require(flips == ["E1"], "volume cases")
    for z in ("C1", "C3"):
        ctrl, control_key = call("control", dict(zone=z, step_m3h=25))
        p, page = call("plan", dict(zone=z, policy="same_total", step_m3h=25, shrink=True))
        require(
            p["control_sha256"] == ctrl["control_sha256"]
            and not p["screen_blocking"]
            and len(p["changes"]) == 4
            and not p["water_change"]
            and all(r["field"] == "fields.R27" for r in p["changes"]),
            "candidate scope",
        )
        i, j = sorted(ctrl["rooms"])
        vals = ctrl["bands"]
        q = ctrl["registered_total_m3h"]
        low = ctrl["rooms"][i]["point_target_m3h"]
        high = q - ctrl["rooms"][j]["point_target_m3h"]
        binding = {}
        for h, ((a, b), (c, d)) in enumerate(zip(vals[i], vals[j], strict=True)):
            low = max(low, a / ctrl["cap_kw_per_m3h"])
            high = min(high, q - c / ctrl["cap_kw_per_m3h"])
            if a + d > 0 and low < q * a / (a + d):
                low = q * a / (a + d)
                binding["lower_hour"] = h
            if c + b > 0 and high > q * b / (c + b):
                high = q * b / (c + b)
                binding["upper_hour"] = h
        require(
            low < high
            and 372 < low < 373
            and min(range(math.ceil(low / 25) * 25, math.floor(high / 25) * 25 + 1, 25)) == 375
            and p["room_flows"] == {i: 375, j: 825},
            "interval vs grid",
        )
        require(
            not p["trial_thermal"]["hourly_screen"]["share_conflict_hours"]
            and p["trial_air"]["pressure"]["full_max_pa"] is None
            and not p["trial_thermal"]["hourly_screen"]["comfort_verified"],
            "unearned clearance",
        )
        pairs[z] = dict(
            control_page_sha256=control_key,
            plan_page_sha256=page,
            plan_sha256=p["plan_sha256"],
            first_room=i,
            second_room=j,
            total_m3h=q,
            first_room_necessary_interval_m3h=[low, high],
            binding=binding,
            flows=p["room_flows"],
            changes=p["changes"],
            point_spread_k=p["trial_thermal"]["point_comparison"]["spread_k"],
            straight_max_pa=p["trial_air"]["pressure"]["straight_only_max_pa"],
            full_max_pa=None,
        )
    bridge.guard(bind.H10, bind.H10_SHA)
    reader.require_parent()
    return dict(
        passed=True,
        calls=5,
        source_sha256=bind.H10_SHA,
        study_is_trial=True,
        actual_basis_confirmed=False,
        floor_page_sha256=key,
        changes_classification=flips,
        alternative_step_m3h=25,
        two_room_comparison=pairs,
        desktop_used=False,
        can_write=False,
        screening_only=True,
    )


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True))
