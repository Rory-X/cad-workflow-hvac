# ruff: noqa: E402
"""Independent finite-width oracle and fault injection. Mutants are in-memory data only."""

import sys
from copy import deepcopy
from pathlib import Path
from itertools import product
from unittest.mock import patch
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from evidence import (
    G,
    TRIAL,
    SOURCES,
    c2,
    pressures,
    query,
    fp,
    core,
    dependent,
    reader,
    air,
    bridge,
    request,
)
from test_multizone import synthetic, fan
from t30_splice import compare, geometry, solve
from t30_engine import identify
from t30_disk import evidence as disk
from t30_multizone import handoff


def oracle():
    # Enumerate every physical width tuple rather than replaying the propagation algorithm.
    checks = 0
    states = {}
    for ab, bc, lock in product((False, True), repeat=3):
        cat = {
            "a": [320] if lock else [200, 250, 320],
            "b": [160, 200, 250, 320],
            "c": [160, 200, 320],
            "d": [160, 250, 320],
        }
        links = {"u": ("a", "b"), "v": ("b", "c")}
        allowed = {
            k: dict(chain=[k], upstream_duct=p, retained_duct=q)
            for (k, (p, q)), flag in zip(links.items(), (ab, bc), strict=True)
            if flag
        }
        for floors in product((160, 210, 315, 321), repeat=3):
            limits = dict(zip("abcd", (*floors, 160), strict=True))
            all_sets = []
            for a, b, c, d in product(*cat.values()):
                if (
                    not a >= b >= c
                    or d > b
                    or any(v < limits[k] for k, v in zip("abcd", (a, b, c, d), strict=True))
                ):
                    continue
                removed = tuple(k for k, eq in [("u", a == b), ("v", b == c)] if eq)
                if set(removed) <= allowed.keys():
                    all_sets.append((len(removed), a + b + c + d, removed, (a, b, c, d)))
            exact = min((s for s in all_sets if s[0] == 0), default=None)

            def vector(x):
                return dict(zip("abcd", x[-1], strict=True)) if x else None

            data = dict(
                catalog=cat,
                minimum=limits,
                locked={"a": 320} if lock else {},
                edges=[("d", "b", False, "side", "t")],
                reducers=links,
                frozen=dict(valid_section_screen=bool(exact), solution=vector(exact), blocked=[]),
            )
            for policy in ("required", "compact"):
                answer = solve.choose(data, allowed, policy)
                want = min(
                    all_sets,
                    key=(lambda x: x) if policy == "required" else (lambda x: x[1]),
                    default=None,
                )
                if answer["solution"] != vector(want) or answer["selected"] != (
                    list(want[2]) if want else []
                ):
                    raise AssertionError((policy, data, allowed, want, answer))
                name = answer["state"]
                states[name] = states.get(name, 0) + 1
                checks += 1
    return checks, states


class Discrete(unittest.TestCase):
    def test_exhaustive(self):
        n, states = oracle()
        self.assertEqual(n, 1024)
        self.assertEqual(set(states), {"blocked", "projection_candidate", "keep_original_topology"})

    def test_limit_not_infeasibility(self):
        pairs = {str(i): (str(i) + "a", str(i) + "b") for i in range(9)}
        cat = {h: [200] for k in pairs.values() for h in k}
        data = dict(
            reducers=pairs,
            edges=[],
            locked={},
            catalog=cat,
            minimum=dict.fromkeys(cat, 200),
            frozen=dict(valid_section_screen=False, blocked=[]),
        )
        e = {k: dict(upstream_duct=a, retained_duct=b, chain=[a, b]) for k, (a, b) in pairs.items()}
        r = solve.choose(data, e, "required")
        self.assertEqual(r["state"], "search_limit")
        self.assertFalse(r["exhaustive"])
        self.assertEqual(len(solve.choose(data, e, "compact")["selected"]), 9)

    def test_no_fabricated_equality(self):
        data = dict(
            reducers={"r": ("a", "b")},
            edges=[],
            locked={},
            catalog={"a": [200], "b": [160, 200]},
            minimum=dict(a=200, b=160),
            frozen=dict(valid_section_screen=True, solution={"a": 200, "b": 160}, blocked=[]),
        )
        e = dict(r=dict(upstream_duct="a", retained_duct="b", chain=["a", "b"]))
        self.assertEqual(solve.choose(data, e, "compact")["selected"], [])
        self.assertRaises(ValueError, solve.solve, data, ["r"], ["r"])
        self.assertRaises(ValueError, solve.solve, data, ["q"])

    def test_unsupported_policy(self):
        self.assertRaises(ValueError, solve.choose, {}, {}, "auto")

    def test_different_original(self):
        data = dict(
            reducers={},
            edges=[],
            locked={},
            catalog={"a": [200]},
            minimum=dict(a=200),
            frozen=dict(valid_section_screen=True, solution={"a": 160}, blocked=[]),
        )
        self.assertRaises(ValueError, solve.choose, data, {}, "required")

    def test_table_tie(self):
        a = dict(
            a=dict(width_mm=400, height_mm=200, length_m=10),
            b=dict(width_mm=320, height_mm=200, length_m=10),
        )
        p = dict(A=dict(ducts=["a"]), B=dict(ducts=["b"]))
        self.assertIsNone(dependent.longest(p, a, "root")["caption"])
        a["b"]["width_mm"] = 400
        self.assertEqual(dependent.longest(p, a, "root")["caption"], "400  x 200")
        self.assertIsNone(dependent.longest(p, a, "a"))

    def test_boxes(self):
        inp = dict(
            basis_id="T",
            clearance_mm=5,
            insulation_mm=1,
            boxes=[dict(id="A", min_mm=[0, 0, 0], max_mm=[10, 10, 10])],
        )
        opts = geometry.limits(dict(obstacles=inp))
        row = dict(
            kind="duct", geometry=dict(START=[0, 66, 5], END=[100, 66, 5]), fields=dict(R2=100, R3=100)
        )

        def check():
            return geometry.clearance({"A": row}, [dict(handle="A", field="fields.R2")], opts)

        self.assertEqual(check()["nearest"]["gap_mm"], 5)
        self.assertFalse(check()["blocked"])
        opts["insulation_mm"] = 1.01
        self.assertEqual(check()["blocked"], 1)
        self.assertFalse(
            geometry.clearance({"A": row}, [dict(handle="A", field="fields.R27")], opts)["checked"]
        )

    def test_input_limits(self):
        b = dict(id="A", min_mm=[1, 1, 1], max_mm=[2, 2, 2])
        cfg = dict(basis_id="SIM", clearance_mm=0, insulation_mm=0)
        for bad in [
            dict(min_run_mm=99.99),
            dict(min_run_mm=True),
            dict(fixed_handles=["a", "A"]),
            dict(can_write=False),
            dict(fixed_handles=["0"]),
        ] + [
            dict(obstacles=cfg | dict(boxes=values))
            for values in [[], [b, b], [b | dict(min_mm=[1, 1, 2])], [b | dict(hidden=True)]]
        ]:
            self.assertRaises(ValueError, geometry.limits, bad)

    def test_criteria(self):
        for c in (
            None,
            {},
            TRIAL | dict(widths_mm=[160, 150]),
            TRIAL | dict(main_ms=False),
            TRIAL | dict(air={}),
            TRIAL | dict(approve=False),
        ):
            self.assertRaises(ValueError, core.requirements, None, c, "A")
        self.assertRaises(ValueError, core.requirements, {}, TRIAL, "A")

    def test_dependency_change(self):
        reader.require_parent()
        with (
            patch.object(reader, "PIN", "c" * 64),
            patch.object(reader, "check", side_effect=AssertionError("bad path")),
        ):
            self.assertRaises(ValueError, reader.require_parent)
        with patch.dict(reader.PINS, {"core.py": "a" * 64}):
            self.assertRaises(ValueError, reader.require_parent)
        self.assertRaises(ValueError, reader.pairs, [("a", True), ("a", True)])

    def test_guard(self):
        with patch.object(handoff, "guard", side_effect=AssertionError("file read")):
            for s in [
                "CAD_WORKFLOW_ROOT/runs/BRANCH-X/a.dwg",
                "CAD_WORKFLOW_ROOT/inbox/nested/project-X/b.dwg",
                "CAD_WORKFLOW_ROOT/runs/stretch-new/z.dwg",
            ]:
                self.assertRaises(ValueError, core.guard, s, "a" * 64)

    def test_handover(self):
        for bad in [
            dict(execute=True),
            dict(observed={}),
            dict(authorization=True),
            dict(policy="replace"),
            dict(limits=None),
        ]:
            self.assertRaises(
                ValueError, core.context, G, SOURCES[G], dict(requests=[], review_sha256="e" * 64) | bad
            )
        self.assertRaises(ValueError, compare.compare, G, SOURCES[G], {}, "a" * 64, G, SOURCES[G], 1)
        self.assertRaises(ValueError, bridge.reply, G, SOURCES[G], dict(data="宽" * 200000))

    def test_no_outside_path(self):
        for src in ("sample:空调水路.dwg", "SampleProject", "CAD_WORKFLOW_ROOT/inbox/../other/x.dwg"):
            with patch.object(core.store, "disk_source", side_effect=AssertionError("outside")):
                self.assertRaises(ValueError, core.guard, src, "a" * 64)


def hypothetical(plan, data):
    # No files: exercise positive and negative comparisons with a marked synthetic tuple.
    s = data["s"]
    c = deepcopy(s.disk)
    t = deepcopy(s.top)
    b = deepcopy(data["scan"])
    headers = deepcopy(data["heads"])
    drop = plan["removed"]
    n = len(drop)
    for h in drop:
        del c["rows"][h], t["rows"][h], b["signatures"][h]
        headers.pop(h, None)
    for h in plan["changed"]:
        a = c["rows"][h]
        v = data["after"][h]
        a.update(
            geometry=deepcopy(v["geometry"]),
            ports=deepcopy(v["ports"]),
            fields={k: v["fields"][k] for k in a["fields"]},
        )
        sig = b["signatures"][h]
        b["signatures"][h] = sig[:-64] + fp(["sim", h])
    for a in c["rows"].values():
        a.update(inferred={}, warnings=[])
    disk.connect(c["rows"])
    disk.infer_sections(c["rows"])
    for row in b["blocks"]:
        if row[1].casefold() == "*model_space":
            row[3] -= n
    for k in ("native", "top", "total_scanned"):
        b[k] -= n
    t["meta"].update(total=b["top"], native_count=b["native"])
    c["summary"].update(top=b["top"], tch=b["native"])
    c["summary"]["sha256"] = t["sha256"] = b["sha256"] = fp(["sim", plan["plan_sha256"]])
    b["records_sha256"] = fp(b["signatures"])
    b["structure_sha256"] = fp(
        {
            k: x
            for k, x in b.items()
            if k not in ("sha256", "structure_sha256", "records_sha256", "signatures")
        }
    )
    return c, t, b, headers


class Real(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kw = query(G, c2(750))
        cls.k = SOURCES[G]
        cls.p, cls.d = core.context(G, cls.k, cls.kw["query"])
        cls.m, _, cls.book, _ = core.load(G, cls.k)
        cls.net = air.network(cls.m, cls.p["root"])
        cls.items = cls.p["discovery"]["eligible"]
        cls.frame = cls.m["frame"]
        cls.after = cls.d["after"]
        cls.targets = cls.p["terminal_flows"]
        cls.task = solve.widths(cls.net, cls.p["criteria"], cls.targets, False)
        cls.inputs = fp([cls.frame, cls.after, cls.p, cls.d["s"].disk, cls.d["scan"]])
        cls.mock = hypothetical(cls.p, cls.d)

    @classmethod
    def tearDownClass(cls):
        if fp([cls.frame, cls.after, cls.p, cls.d["s"].disk, cls.d["scan"]]) != cls.inputs:
            raise AssertionError("mutated baseline")
        core.guard(G, cls.k)

    def generate(self, opts, choice=None):
        return geometry.reconstruct(
            self.m,
            self.net,
            self.targets,
            self.book,
            self.task,
            choice or self.p["sizing"],
            self.items,
            geometry.limits(opts),
        )

    def test_back_projection(self):
        p = self.p
        self.assertEqual(len(p["removed"]), 4)
        self.assertEqual(p["before"]["members"], 33)
        self.assertEqual(p["after"]["members"], 29)
        self.assertEqual(
            p["projected_frame_sha256"],
            "85b6ec68bced0f2f73788387be03c2d07c0a47ce54d7b2546a23e42e66492016",
        )
        self.assertEqual(p["changes_by_family"]["ports"], 2)
        self.assertEqual(p["flow_reconciliation"]["absorbed_r27"], ["3BEB7"])
        self.assertEqual(p["labels"]["main_schedule"]["possible_revision"], "400  x 200")
        self.assertEqual(p["labels"]["ordinary_size_candidates"]["checked"], 21)
        self.assertFalse(p["labels"]["verified"])
        self.assertFalse(p["executed"])
        self.assertFalse(p["can_stage"])
        self.assertFalse(p["actual_rollback"])
        self.assertFalse(p["engineering_clearance"])

    def test_reverse_order(self):
        edits = self.p["changes"]
        drop = self.p["removed"]
        for rev in [False, True]:
            for bad in [
                edits[:-1],
                edits[:1] + edits,
                edits[::-1],
                edits[:-1] + [edits[-1] | dict(kind="pipe")],
            ]:
                self.assertRaises(ValueError, geometry.replay, self.frame, self.after, bad, drop, rev)
            self.assertRaises(
                ValueError, geometry.replay, self.frame, self.after, edits, drop[:-1], rev
            )

    def test_role(self):
        self.assertEqual(self.p["registered_readback"]["duct_sections_and_ends"], 52)
        self.assertEqual(self.p["trial_air"]["pressure"]["straight_max_at"], ["3BE7B"])
        self.assertEqual(self.p["labels"]["main_schedule"]["after"]["terminals"], ["3BE7C"])
        self.assertIsNone(self.p["trial_air"]["pressure"]["full_max_pa"])
        self.assertEqual(len(self.p["pressure_inventory"]["events"]), 20)

    def test_changed_side(self):
        self.assertEqual(self.items["3BEB8"]["inlet_slot"], "2")
        self.assertEqual(self.items["3BEB4"]["inlet_slot"], "1")
        self.assertEqual(self.p["discovery"]["excluded"], {"3BE15": "异高过渡保留"})
        self.assertEqual(self.p["merges"][0]["final_span_mm"], 1949.4)
        self.assertEqual(self.after["3BEAC"]["ports"]["2"], "3BEBB")
        self.assertEqual(self.after["3BEBB"]["ports"]["2"], "3BEAC")

    def test_lock_around_chain(self):
        for h in self.items["3BEB8"]["chain"] + ["3BEAC"]:
            ok, no = solve.discover(self.net, self.book, [h])
            self.assertIn("3BEB8", no)
            self.assertNotIn("3BEB8", ok)
            self.assertFalse(solve.choose(self.task, ok, "required")["selected"])

    def test_applied_lock(self):
        for h in ("3BE7C", "3BEBC", "3BEBF"):
            self.assertRaises(ValueError, self.generate, dict(fixed_handles=[h]))
        self.assertRaises(ValueError, self.generate, dict(min_run_mm=2100))

    def test_layers(self):
        for flags, on in [(1, True), (4, True), (16, True), (32, True), (0, False)]:
            b = deepcopy(self.book)
            b["layers"][self.frame["3BEBB"]["layer"]] = [flags, on]
            self.assertRaises(ValueError, solve.inspect_one, self.net, "3BEB8", b, ())

    def test_reactor(self):
        b = deepcopy(self.book)
        b["heads"]["3BEBB"]["incoming"] = ["A"]
        self.assertRaises(ValueError, solve.inspect_one, self.net, "3BEB8", b, ())
        for h in ("3BEB9", "3BEB7", "3BEB8"):
            b = deepcopy(self.book)
            b["other_incoming"].add(h)
            self.assertRaises(ValueError, solve.inspect_one, self.net, "3BEB8", b, ())

    def test_incoming(self):
        b = core.book_for({"A": {"other_references": ["C"]}}, {"X": {"outgoing": ["Y"]}}, {})
        self.assertEqual(b["other_incoming"], {"C", "Y"})

    def test_not_reciprocal(self):
        for change in [
            dict(reciprocal=False),
            dict(basis="reciprocal_ids_only"),
            dict(peer_slot="5"),
            dict(gap_drawing_units=0.151),
        ]:
            b = deepcopy(self.book)
            b["disk"]["3BEB8"]["links"][0].update(change)
            self.assertRaises(ValueError, solve.inspect_one, self.net, "3BEB8", b, ())

    def test_altered_length(self):
        n = deepcopy(self.net)
        n["rows"]["3BEB8"]["fields"]["R28"] += 1
        self.assertRaises(ValueError, solve.inspect_one, n, "3BEB8", self.book, ())

    def test_off_axis(self):
        for i in range(3):
            n = deepcopy(self.net)
            n["rows"]["3BEBB"]["geometry"]["START"][i] += 5000
            self.assertRaises(ValueError, solve.inspect_one, n, "3BEB8", self.book, ())

    def test_bad_service(self):
        n = deepcopy(self.net)
        n["rows"]["3BEB9"]["fields"]["S3"] = "排风"
        self.assertRaises(ValueError, solve.inspect_one, n, "3BEB8", self.book, ())
        n = deepcopy(self.net)
        n["loads"]["3BEBB"] = []
        self.assertRaises(ValueError, solve.inspect_one, n, "3BEB8", self.book, ())

    def test_failed_replay(self):
        q = deepcopy(self.p["sizing"])
        q["solution"]["3BEBB"] = 500
        self.assertRaises(ValueError, self.generate, {}, q)
        self.assertRaises(
            ValueError, core.balance_ledger, self.p["flow_only"] | dict(changes=[]), self.p
        )

    def test_not_an_assignment(self):
        v = deepcopy(self.after)
        v["3BE1B"]["fields"]["S5"] = "wrong"
        self.assertRaises(
            ValueError, geometry.delta, self.frame, v, set(self.p["removed"]), self.p["merges"]
        )
        v = deepcopy(self.after)
        v["3BE7C"]["geometry"]["PT0"][0] += 1
        self.assertRaises(
            ValueError, geometry.delta, self.frame, v, set(self.p["removed"]), self.p["merges"]
        )

    def test_water_protected(self):
        water = {
            k: r for k, r in self.frame.items() if r["kind"] in ("pipe", "pipe_fitting", "fcu", "flex")
        }
        self.assertTrue(water)
        self.assertTrue(all(self.after[h] == v for h, v in water.items()))
        self.assertEqual(self.d["alt"]["pipes"], self.d["s"].floor["pipes"])

    def test_obstacle(self):
        cfg = dict(
            basis_id="SIM",
            clearance_mm=100,
            insulation_mm=25,
            boxes=[dict(id="Z", min_mm=[6105000, -100460, 2950], max_mm=[6105010, -100450, 3050])],
        )
        x = self.generate(dict(obstacles=cfg))[2]["obstacles"]
        self.assertIn("3BEBB", {r["handle"] for r in x["hits"]})
        self.assertEqual(x["nearest"]["gap_mm"], 0)
        cfg["boxes"][0].update(min_mm=[0, 0, 0], max_mm=[5000, 5000, 5000])
        x = self.generate(dict(obstacles=cfg))[2]["obstacles"]
        self.assertTrue(x["checked"])
        self.assertFalse(x["blocked"])

    def test_same_intent_and_limits(self):
        q = self.kw["query"]
        self.assertRaises(ValueError, core.context, G, self.k, q | dict(review_sha256="0" * 64))
        self.assertRaises(
            ValueError, core.context, G, self.k, q | dict(limits=dict(fixed_handles=["FEED"]))
        )
        v, _ = core.context(G, self.k, q | dict(limits=dict(fixed_handles=["3BE7C"])))
        self.assertEqual(v["state"], "geometry_blocked")
        self.assertIsNone(v["plan_sha256"])

    def test_incomplete_pressure(self):
        x = core.hydraulic(self.p, self.d, pressures(self.p))
        self.assertIsNone(x["full_max_pa"])
        self.assertIsNone(x["margin_pa"])
        self.assertFalse(x["equipment_selected"])
        self.assertFalse(x["actual_return_verified"])

    def test_synthetic_pressure(self):
        pack = synthetic(self.p)
        v = core.hydraulic(self.p, self.d, pack)
        self.assertEqual(v["paths_crosschecked"], 2)
        self.assertEqual(v["status"], "missing_allowance")
        low = core.hydraulic(self.p, self.d, pack | dict(available=fan(1425, 15)))
        self.assertEqual(low["status"], "insufficient")
        self.assertIn("pressure_deficit", low["blocking"])
        self.assertLess(low["margin_pa"], 0)
        del pack["ends"]["3BE7B"]
        self.assertIsNone(core.hydraulic(self.p, self.d, pack)["full_max_pa"])

    def test_cant_reuse_pressure(self):
        pack = synthetic(self.p)
        for k in ("original_topology_plan_sha256", "review_sha256", "source_sha256"):
            self.assertRaises(
                ValueError, core.hydraulic, self.p, self.d, pack | dict(plan_sha256=self.p[k])
            )
        pack["parts"]["3BEB8:2>1"] = dict(source_id="test", pa=1)
        self.assertRaises(ValueError, core.hydraulic, self.p, self.d, pack)
        self.assertRaises(
            ValueError, core.hydraulic, self.p | dict(zone="W2"), self.d, synthetic(self.p)
        )

    def test_permutation(self):
        order = {k: f"{0xAF000 + i:X}" for i, k in enumerate(sorted(self.frame, reverse=True))}

        def replace(x):
            if type(x) is dict:
                return {order.get(k, k): replace(v) for k, v in reversed(list(x.items()))}
            if type(x) is list:
                return [replace(v) for v in x]
            return order.get(x, x)

        m, _ = identify.infer(replace(self.frame))
        net = air.network(m, order["3BE1B"])
        book = core.book_for(
            replace(self.book["disk"]), replace(self.book["heads"]), self.book["layers"]
        )
        items, bad = solve.discover(net, book)
        self.assertEqual(set(items), {order[k] for k in self.items})
        self.assertEqual(set(bad), {order["3BE15"]})
        targets = replace(self.targets)
        task = solve.widths(net, self.p["criteria"], targets, False)
        choice = solve.choose(task, items, "required")
        _, frame, _ = geometry.reconstruct(
            m, net, targets, book, task, choice, items, geometry.limits(None)
        )
        self.assertEqual(frame, replace(self.after))

    def test_synthetic_matched(self):
        r = compare.check(self.p, self.d, *self.mock)
        self.assertEqual(r["status"], "visible_match_inference_required")
        self.assertTrue(r["supply"]["matches"])
        self.assertFalse(r["confirmed_output"])
        self.assertFalse(r["actual_reopen_verified"])
        self.assertEqual(r["native"]["unseen_count"], 2)
        self.assertTrue(r["raw"]["raw_change_set_matches"])

    def test_synthetic_signature(self):
        _, _, x, _ = deepcopy(self.mock)
        key = next(k for k in x["signatures"] if k not in self.d["s"].top["rows"])
        x["signatures"][key] += "0"
        r = compare.raw_changes(self.d["scan"], x, self.p["removed"], self.p["changed"])
        self.assertIn("unexpected_change", r["issues"])
        self.assertFalse(r["raw_change_set_matches"])

    def test_synthetic_count(self):
        _, _, x, _ = deepcopy(self.mock)
        x["blocks"][0][3] += 1
        self.assertFalse(
            compare.raw_changes(self.d["scan"], x, self.p["removed"], self.p["changed"])[
                "structure_matches"
            ]
        )

    def test_synthetic_extra(self):
        c, t, b, h = deepcopy(self.mock)
        t["rows"]["3C091"]["text"] = "400  x 200"
        r = compare.check(self.p, self.d, c, t, b, h)
        self.assertEqual(r["status"], "mismatch")
        self.assertEqual(r["protected_top"]["mismatch_count"], 1)

    def test_synthetic_reactor(self):
        c, t, b, h = deepcopy(self.mock)
        h["3BEBB"]["incoming"].append("B")
        self.assertEqual(compare.check(self.p, self.d, c, t, b, h)["status"], "mismatch")

    def test_synthetic_hydronics(self):
        c, t, b, h = deepcopy(self.mock)
        pipe = next(v for v in c["rows"].values() if v["kind"] == "pipe")
        pipe["fields"]["SYSTYPE"] = "wrong"
        r = compare.check(self.p, self.d, c, t, b, h)
        self.assertFalse(r["supply"]["matches"])
        self.assertTrue(r["native"]["mismatch_count"])

    def test_synthetic_port_loss(self):
        c, t, b, h = deepcopy(self.mock)
        c["rows"]["3BEBB"]["ports"].pop("2")
        r = compare.check(self.p, self.d, c, t, b, h)
        self.assertFalse(r["supply"]["matches"])
        self.assertEqual(r["status"], "mismatch")

    def test_synthetic_ownership(self):
        x = deepcopy(self.mock[2])
        s = x["signatures"]
        s["3BEBB"] = "F:" + s["3BEBB"].split(":", 1)[1]
        r = compare.raw_changes(self.d["scan"], x, self.p["removed"], self.p["changed"])
        self.assertIn("owner_or_class", r["issues"])

    def test_unbound_air(self):
        kw = query("air-a", [request("142", 400), request("143", 900)])
        q = kw["query"]
        s = "air-a"
        self.assertRaises(
            ValueError, core.context, s, SOURCES[s], {k: v for k, v in q.items() if k != "criteria"}
        )
        air = dict(temperature_c=18, pressure_pa=101325, roughness_mm=0.1, basis_id="SIM")
        p, d = core.context(s, SOURCES[s], q | dict(criteria=TRIAL | dict(air=air)))
        self.assertEqual(core.hydraulic(p, d, synthetic(p))["paths_crosschecked"], 3)
        self.assertRaises(ValueError, core.hydraulic, p, d, synthetic(p) | dict(basis_id="OTHER"))
        self.assertRaises(ValueError, core.hydraulic, p, d, synthetic(p), {})
        self.assertRaises(
            ValueError, core.requirements, None, TRIAL | dict(air=air | dict(basis_id="OTHER")), "air"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
