"""Run independent offline checks. No CAD, no user files changed; mocks are not native acceptance."""

# ruff: noqa: E402
from copy import deepcopy as clone
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import sys
import unittest
import math

W = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(W), "CAD_WORKFLOW_ROOT/tools"]
from t30_engine import (
    jobs,
    resize,
    air,
    identify,
    checks,
    move,
    rebuild,
    bridge,
    design,
    desktop,
    versions,
)


def setup():
    global m, p, want, plain, hydro, full, independent
    m, p, want = jobs.spec()
    plain = versions.source("air-a")
    hydro = versions.source("h13-03")
    full = versions.source("gz-5f-h10")
    independent = versions.source("air-b")


def synthetic(text=True):
    f = want if text else m["frame"]
    return dict(
        frame=clone(f),
        text={
            h: dict(
                text=(p["labels"][h]["after"] if text and h in p["labels"] else r["text"]),
                handle=h,
                object_name="AcDbText",
                layer=r["layer"],
                point=r["point"],
            )
            for h, r in m["rows"].items()
            if r["kind"] == "text"
        },
        lengths={
            h: round(math.dist(o["geometry"]["PT0"], o["geometry"]["PT2"]), 6)
            for h, o in f.items()
            if o["kind"] == "reducer"
        },
    )


class Spec(unittest.TestCase):
    def test_four_origins(self):
        self.assertEqual([v["native"] for v in versions.catalog().values()], [1, 1, 50, 36])
        self.assertEqual(versions.source("h13-01")["frame"]["B8"]["fields"]["R2"], 630)

    def test_numeric_canonical(self):
        self.assertEqual(resize.draft(m, "air", 5, 3)[0]["plan_sha256"], jobs.PLAN)
        self.assertEqual(
            resize.draft(plain, "air", changes={"142": 800})[0]["plan_sha256"],
            resize.draft(plain, "air", changes={"142": 800.0})[0]["plan_sha256"],
        )

    def test_exact(self):
        self.assertEqual(
            [len(p["native_handles"]), len(p["edits"]), len(p["labels"]), p["protected_top_count"]],
            [11, 29, 4, 54],
        )
        self.assertEqual(len(desktop.write_sequence(p, m)), 34)
        self.assertEqual(set(p["labels"]), {"45", "48", "4B", "4E"})
        self.assertEqual(p["after"]["total_m3h"], 2000)

    def test_ducts(self):
        self.assertEqual(
            {
                s["handle"]: s["width_after"]
                for s in p["sizing"]
                if s["width_after"] != s["width_before"]
            },
            {"1D8": 630, "1E5": 400, "1E6": 630},
        )
        self.assertEqual(want["1EA"]["geometry"]["PT3"], [8000, 6585, 3000])
        self.assertAlmostEqual(p["derived_lengths"][0]["after_mm"], 580.237021, 5)

    def test_compare_history(self):
        result = checks.independent(m, p, want, independent)
        self.assertEqual(result["measured"]["native"], 36)
        self.assertEqual(result["measured"]["port_references"], 64)

    def test_air_a_flow_first(self):
        t, f = resize.draft(plain, "air", changes={"142": 800})
        self.assertFalse(t["blocking"])
        checks.frame_check(want, f, 0.15)
        self.assertEqual(len(t["edits"]), 33)

    def test_unaffected(self):
        self.assertTrue(all(o == want[h] for h, o in m["frame"].items() if h not in p["native_handles"]))
        self.assertTrue(all(o["ports"] == want[h]["ports"] for h, o in m["frame"].items()))

    def test_dead_end(self):
        f = clone(want)
        f["1D8"]["ports"].pop("2")
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_wcs_failure(self):
        f = clone(want)
        f["1D8"]["geometry"]["END"][2] += 0.16
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_degenerate(self):
        f = clone(want)
        f["1D8"]["geometry"]["END"] = f["1D8"]["geometry"]["START"]
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_width_failure(self):
        f = clone(want)
        f["1EA"]["fields"]["R9"] = 320
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_route_failure(self):
        f = clone(want)
        f["142"]["geometry"] = f["143"]["geometry"]
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_balance(self):
        f = clone(want)
        f["1D8"]["fields"]["R27"] = 1900.0
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_coupled_wiring(self):
        f = clone(want)
        f["1EA"]["ports"]["1"] = f["1EA"]["ports"]["3"]
        self.assertRaises(ValueError, air.network, m, "air", f)

    def test_threshold_exact(self):
        self.assertEqual([air.required(x, 5, 200) for x in (1800, 1800.0001)], [500, 501])
        self.assertEqual(air.velocity(2000, 630, 200), 4.4092)

    def test_data_errors(self):
        for options in [
            {"x": 1},
            {"widths_mm": [500, 500]},
            {"widths_mm": [500, 400]},
            {"widths_mm": [True]},
            {"flow_changes": {"1a": 400, "1A": 100}},
            {"flow_changes": {"142": -5}},
            {"flow_changes": {"142": True}},
            {"flow_changes": {"143": 0}},
            {"shrink": 1},
            {"main_ms": None},
            {"main_ms": float("nan")},
            {"main_ms": float("inf")},
            {"branch_ms": 1e9},
        ]:
            self.assertRaises(ValueError, bridge.settings, options)

    def test_unrelated(self):
        self.assertRaises(ValueError, resize.draft, m, "air", changes={"137": 500})
        self.assertRaises(ValueError, resize.draft, m, "W2")
        self.assertRaises(ValueError, versions.source, "h13-04", "0" * 64)
        self.assertRaises(ValueError, versions.source, "another.dwg")

    def test_required_block(self):
        self.assertTrue(
            any("候选不足" in v for v in resize.draft(m, "air", widths=[160, 200])[0]["blocking"])
        )

    def test_cross_check_snap(self):
        checks.validate_snapshot(m, p, want, synthetic())
        checks.validate_snapshot(m, p, want, synthetic(False), False)

    def test_extra_field(self):
        f = synthetic()
        f["frame"]["1E5"]["fields"]["R27"] = 600
        self.assertRaises(ValueError, checks.validate_snapshot, m, p, want, f)

    def test_missing_update(self):
        f = synthetic()
        f["frame"]["1E6"] = m["frame"]["1E6"]
        self.assertRaises(ValueError, checks.validate_snapshot, m, p, want, f)

    def test_length_error(self):
        f = synthetic()
        f["lengths"]["1D7"] = 692.82
        self.assertRaises(ValueError, checks.validate_snapshot, m, p, want, f)

    def test_label_error(self):
        f = synthetic()
        f["text"]["45"]["text"] = "stale"
        self.assertRaises(ValueError, checks.validate_snapshot, m, p, want, f)

    def test_selection_forgery(self):
        def encode(hs):
            return ("9 " + "".join('"' + h + '" ' for h in hs) + "DONE").encode()

        self.assertEqual(jobs.selection_read(encode(want), want), sorted(want))
        self.assertRaises(ValueError, jobs.selection_read, encode(["137"] * 36), want)
        self.assertRaises(ValueError, jobs.selection_read, encode(list(want)[1:]), want)
        self.assertRaises(ValueError, jobs.selection_read, b"9 DONE", want)
        self.assertTrue("XTXZ" in desktop.selection_expression(jobs.directory(jobs.JOB)))

    def test_disk_exception(self):
        d = dict(
            units="Millimeters",
            total=len(m["rows"]),
            native=len(want),
            layouts=m["meta"]["layouts"],
            items=[[h, *v] for h, v in checks.disk_expected(m, p).items()],
        )
        checks.disk_check(m, p, d)
        d["items"][0][2] = "wrong"
        self.assertRaises(ValueError, checks.disk_check, m, p, d)

    def test_already_done(self):
        obj = Fake()
        e = next(x for x in p["edits"] if x["handle"] == "1D8" and x["field"] == "fields.R2")
        obj.val = 630
        self.assertFalse(
            desktop.apply_field(
                obj, e, m["rows"]["1D8"], lambda: None, lambda *a, **kw: None, lambda: None
            )
        )
        self.assertEqual(obj.n, 0)

    def test_partial_put_no_retry(self):
        obj = Fake()
        e = next(x for x in p["edits"] if x["handle"] == "1D8" and x["field"] == "fields.R2")
        self.assertRaises(
            RuntimeError,
            desktop.apply_field,
            obj,
            e,
            m["rows"]["1D8"],
            lambda: None,
            lambda *a, **kw: None,
            lambda: None,
        )
        self.assertEqual((obj.n, obj.val), (1, 630))

    def test_wrong_current_value(self):
        obj = Fake()
        obj.val = 501
        e = next(x for x in p["edits"] if x["handle"] == "1D8" and x["field"] == "fields.R2")
        self.assertRaises(
            ValueError,
            desktop.apply_field,
            obj,
            e,
            m["rows"]["1D8"],
            lambda: None,
            lambda *a, **kw: None,
            lambda: None,
        )
        self.assertEqual(obj.n, 0)

    def test_plan_tamper(self):
        q = clone(p)
        q["edits"][0]["after"] = 888
        self.assertRaises(ValueError, desktop.write_sequence, q, m)
        self.assertRaises(ValueError, jobs.directory, "../jobs")
        self.assertRaises(ValueError, jobs.stage, jobs.SEED, "0" * 64)
        self.assertRaises(ValueError, jobs.apply, jobs.JOB, jobs.PLAN, 123, "wrong")

    def test_once_stop(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            [(root / x).touch() for x in ("manifest.json", "base.dwg", "plan.json", "projection.json")]
            self.assertTrue(jobs.fresh(root))
            for name in ("attempt.json", "failure.json", "work.dwg", "receipt.json"):
                f = root / name
                jobs.once(f, {})
                self.assertFalse(jobs.fresh(root))
                self.assertRaises(FileExistsError, jobs.once, f, {})

    def test_timeout_state(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            [(root / x).touch() for x in ("manifest.json", "base.dwg", "plan.json", "projection.json")]
            with (
                patch.object(jobs, "verified", return_value=(root, m, p, want)),
                patch.object(jobs, "HERE", jobs.BASE / "tools/t30_engine"),
                patch.object(jobs, "validate_installation"),
                patch("t30_stretch.h14.preflight", return_value={}),
                patch.object(jobs, "regular", return_value=Path("fake")),
                patch.object(jobs.subprocess, "run", side_effect=TimeoutError("mock only")) as call,
            ):
                for _ in range(2):
                    self.assertRaises(ValueError, jobs.apply, jobs.JOB, jobs.PLAN, 123, jobs.ALLOWED)
                self.assertTrue((root / "failure.json").exists())
                self.assertEqual(call.call_count, 1)

    def test_move_water(self):
        result = move.move(hydro, "137", -50, 0)
        self.assertTrue(result["geometric_check"])
        self.assertEqual(len(result["native_handles"]), 17)
        self.assertEqual(result["air"]["signed_after_mm"], 2429.6)
        self.assertEqual(result["water"][0]["legs"][-1]["signed_after_mm"], 5289.3289)

    def test_floor_move(self):
        result = move.move(full, "3BE2B", 0, -50)
        self.assertTrue(result["geometric_check"])
        self.assertEqual(result["air"]["signed_after_mm"], 250)
        self.assertEqual([x["fixed_handle"] for x in result["water"]], ["3BF1F", "3BF3F"])

    def test_move_cross(self):
        for xy in ((10, -30), (0, 200), (0, 5000)):
            result = move.move(full, "3BE2B", *xy)
            self.assertFalse(result["geometric_check"])
            self.assertFalse(result["edits"])

    def test_water_link(self):
        mm = {**hydro, "frame": clone(hydro["frame"])}
        mm["frame"]["137"]["ports"]["2"] = "212"
        self.assertRaises(ValueError, move.move, mm, "137", -50, 0)

    def test_rebuild(self):
        c = rebuild.contract(plain, "air", "1DB", dict(changes={"142": 240}, shrink=True))
        self.assertEqual(c["remove"], ["1D9", "1DA", "1DB", "1E6"])
        self.assertEqual(c["after"]["total_m3h"], 1440)
        self.assertEqual(c["after"]["ducts"], 8)
        self.assertFalse(c["can_write"])
        self.assertRaises(ValueError, rebuild.contract, plain, "air", "1DB", {})

    def test_repair(self):
        f = clone(m["frame"])
        del f["1D8"]["ports"]["2"]
        a = rebuild.reconcile(m, "air", f)
        self.assertEqual(a["restore"][0]["peer"], "1E7")
        del f["1E7"]["ports"]["2"]
        self.assertEqual(len(rebuild.reconcile(m, "air", f)["restore"]), 2)
        f["1D8"]["geometry"]["END"][1] += 2
        self.assertRaises(ValueError, rebuild.reconcile, m, "air", f)

    def test_unsupported(self):
        f = clone(m["frame"])
        f["1D8"]["kind"] = "unmapped"
        self.assertRaises(ValueError, identify.infer, f)
        self.assertRaises(ValueError, identify.authorized, "E:/other/unknown.dwg", "0" * 64, 123)

    def test_infer_without_handles(self):
        keys = {h: f"{n + 31000:X}" for n, h in enumerate(sorted(m["frame"]))}
        f = {
            keys[h]: {**v, "handle": keys[h], "ports": {i: keys[j] for i, j in v["ports"].items()}}
            for h, v in m["frame"].items()
        }
        r, reports = identify.infer(f)
        self.assertEqual(reports[keys["137"]]["total_m3h"], 2000)
        self.assertEqual(r["paths"][keys["142"]][1], [keys[x] for x in m["paths"]["142"][1]])

    def test_parallel_network(self):
        new, rep = identify.infer(full["frame"])
        self.assertEqual(len(rep), 7)
        self.assertEqual(len(new["paths"]), 17)
        self.assertEqual(
            {k: v[1] for k, v in new["paths"].items()}, {k: v[1] for k, v in full["paths"].items()}
        )

    def test_floor(self):
        result = design.verify_floor(full)
        self.assertEqual(result["summary"]["supply_m3h"], 15200)
        self.assertEqual(sum(len(x["terminals"]) for x in result["zones"]), 17)
        self.assertEqual([x["zone"] for x in result["zones"] if x["issues"]], ["W1", "W2", "E1"])
        self.assertFalse(any(x["mismatch"] for x in result["zones"]))

    def test_equipment(self):
        args = example()
        result = design.shortlist(**args)
        self.assertEqual(
            [x["state"] for x in result["comparison"]],
            ["candidate", "insufficient", "missing", "different_condition"],
        )
        self.assertEqual(result["shortlist"], [("TEST-A", "M")])
        args["candidates"].append(args["candidates"][0])
        self.assertRaises(ValueError, design.shortlist, **args)


class Fake:
    Handle = "1D8"
    ObjectName = "TDbHvacDuct"
    Hvac_Runtime = 1

    @property
    def Layer(self):
        return m["rows"][self.Handle]["layer"]

    def __init__(self):
        self.n = 0
        self.val = 500.0

    @property
    def Hvac_R2(self):
        return self.val

    @Hvac_R2.setter
    def Hvac_R2(self, v):
        self.n += 1
        self.val = v
        raise RuntimeError("deliberate post-write error")


def example():
    d = dict(
        condition="SYN-01",
        air_m3h=1800,
        static_pa=105,
        total_kw=9,
        sensible_kw=7,
        max_noise_db=45,
        max_water_m3h=2,
        max_water_pa=30000,
        space_mm=[2000, 1500, 800],
    )
    c = dict(
        model="TEST-A",
        speed="M",
        source_id="SIMULATED",
        condition="SYN-01",
        air_m3h=1850,
        static_pa=110,
        total_kw=10,
        sensible_kw=8,
        noise_db=42,
        water_m3h=1.8,
        water_pa=25000,
        envelope_mm=[1700, 900, 600],
        power_w=110,
    )
    return dict(
        zone="TEST",
        duty=d,
        candidates=[
            c,
            dict(c, model="TEST-B", static_pa=90),
            {k: v for k, v in dict(c, model="TEST-C").items() if k != "noise_db"},
            dict(c, model="TEST-D", condition="SYN-02"),
        ],
    )


def setUpModule():
    setup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
