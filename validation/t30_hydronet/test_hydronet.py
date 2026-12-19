# ruff: noqa: E402
"""Detached fixtures, finite-coordinate boundary cases and offline branch-control checks."""

from pathlib import Path
from types import SimpleNamespace as Box
from itertools import permutations
from copy import deepcopy
from unittest.mock import patch
import unittest
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from evidence import reader, views, bridge, SMALL, fp
from t30_hydronet import registration as align, pair
from t30_hydronet.piping import Piping, axis
from t30_hydronet.ends import Survey

SUP = "空冷供水"
RET = "空冷回水"
DRAIN = "空冷凝水"
A = [0, 0, 0]
B = [200, 0, 0]
C = [400, 0, 0]
D = [200, 300, 0]


def base(h, cl, k, f, g, ports):
    return dict(
        handle=h, dxf_class=cl, kind=k, layer="test", fields=f, geometry=deepcopy(g), ports=ports
    )


def fitting(h, pt, *links):
    return base(
        h,
        "TCH_PIPEFITTING",
        "pipe_fitting",
        {},
        dict(PT0=pt),
        {str(i + 1): x for i, x in enumerate(links)},
    )


def pipe(h, p, q, a, b, service=SUP):
    return base(
        h,
        "TCH_PIPE",
        "pipe",
        dict(SYSTYPE=service, DN_LABEL="DN32"),
        dict(START=p, END=q),
        {"1": a, "2": b},
    ) | dict(auxiliary=[], other_references=[])


def valve(h, q, j):
    return base(h, "TCH_PIPEVALVE", "pipe_valve", {}, dict(PT0=q), {}) | dict(
        auxiliary=[j] if j else []
    )


def fcu(h="F", pt=A, reference="1"):
    return base(
        h,
        "TCH_DBHEQUIPMENT",
        "fcu",
        dict(RUNTIME=8, S5="FP-SIM", R2=100, R3=50, R28=200),
        dict(PT0=pt),
        {"2": reference} if reference else {},
    ) | dict(
        auxiliary=[],
        interface_hints={"2": dict(name="冷水供水口", xyz=list(pt), width_raw="25", height_raw="-1")},
    )


def model(branch=False):
    d = {
        "A": fitting("A", A, "1"),
        "B": fitting("B", B, "1", "2"),
        "C": fitting("C", C, "2"),
        "1": pipe("1", A, B, "A", "B"),
        "2": pipe("2", B, C, "B", "C"),
        "F": fcu(),
    }
    if branch:
        d.update(
            {
                "D": fitting("D", D, "3"),
                "3": pipe("3", B, D, "B", "D"),
                "B": fitting("B", B, "1", "2", "3"),
            }
        )
    return d


def graph(d, **opt):
    return Piping(d, {h: x["dxf_class"] for h, x in d.items()} | opt.pop("more", {}), **opt)


def report(d, k="F", **opt):
    return Survey(graph(d, **opt)).report(k)["slots"]["2"]


class Pipes(unittest.TestCase):
    def test_direction(self):
        g = graph(model())
        a = g.walk("A", "C")
        b = g.walk("C", "A")
        self.assertEqual(a["handles"], ["A", "1", "B", "2", "C"])
        self.assertEqual(a["axis_sum"], 400)
        self.assertFalse(a["flow_direction_verified"])
        self.assertTrue(all(x["start_to_end"] for x in a["segments"]))
        self.assertTrue(not any(x["start_to_end"] for x in b["segments"]))

    def test_fcu_to_cap(self):
        v = report(model())
        self.assertEqual(v["cap"], "A")
        self.assertEqual(v["root_candidate"], "C")
        self.assertEqual(v["local_span"]["handles"], v["route_to_boundary"]["handles"][::-1])
        self.assertFalse(v["stop"]["source_proved"])

    def test_no_orientation_if_two_ends(self):
        v = report(model(True))
        self.assertIsNone(v["root_candidate"])
        self.assertEqual(v["local_span"]["branches"][0]["off_path"], ["2", "3"])
        self.assertEqual(v["stop"]["kind"], "branch")

    def test_unique_boundary(self):
        d = model(True)
        d["E"] = fcu("E", D, "3")
        v = report(d)
        self.assertEqual(v["root_candidate"], "C")
        self.assertEqual(v["assigned_fcus"], ["E", "F"])
        self.assertEqual(v["route_to_boundary"]["branches"][0]["off_path"], ["3"])

    def test_four_way_no_root(self):
        d = model(True)
        z = [200, -300, 0]
        d["B"]["ports"]["4"] = "4"
        d["4"] = pipe("4", B, z, "B", "E")
        d["E"] = fitting("E", z, "4")
        d["C1"] = fcu("C1", D, "3")
        d["C2"] = fcu("C2", C, "2")
        v = report(d)
        self.assertEqual(v["stop"]["arity"], 4)
        self.assertIsNone(v["root_candidate"])

    def test_same_xy_other_z(self):
        d = model()
        d["B"]["geometry"]["PT0"][2] = 0.151
        g = graph(d)
        self.assertEqual(len(g.groups), 3)
        self.assertRaises(ValueError, g.walk, "A", "C")
        self.assertTrue(all(x["basis"] == "xyz_gap" for x in g.boundary))
        self.assertIsNone(report(d)["local_span"])

    def test_closed_tolerance(self):
        d = model()
        d["B"]["geometry"]["PT0"][2] = 0.15
        self.assertEqual(len(graph(d).links), 4)
        d["B"]["geometry"]["PT0"][2] = 0.150001
        self.assertEqual(len(graph(d).links), 2)

    def test_repeat_points(self):
        d = model()
        d["B"]["repeat_points"] = [B, [200, 0, 0.2]]
        g = graph(d)
        self.assertRaises(ValueError, g.walk, "A", "C")
        d["B"]["repeat_points"].pop()
        self.assertRaises(ValueError, graph, d)

    def test_counterpart_points_somewhere_else(self):
        d = model()
        d["C"]["ports"] = {"1": "1"}
        g = graph(d)
        self.assertTrue(any(x["basis"] == "incoming_unanswered" for x in g.issues["1"]))
        self.assertRaises(ValueError, g.walk, "A", "B")

    def test_duplicate_slot(self):
        d = model()
        d["B"]["ports"]["2"] = "1"
        self.assertFalse(report(d)["local_span"])
        self.assertEqual(len(graph(d).groups), 3)

    def test_mixed_service(self):
        d = model(True)
        d["3"]["fields"]["SYSTYPE"] = RET
        g = graph(d)
        self.assertEqual(g.mixed[0]["handle"], "B")
        self.assertRaises(ValueError, g.walk, "A", "C")
        self.assertFalse(report(d)["local_span"])

    def test_circuit_block(self):
        d = model()
        d["3"] = pipe("3", C, A, "C", "A")
        d["C"]["ports"]["2"] = "3"
        d["A"]["ports"]["2"] = "3"
        g = graph(d)
        self.assertIn("cyclic", g.summaries[g.group["A"]]["blocking"])
        self.assertRaises(ValueError, g.walk, "A", "C")

    def test_no_midpoint_route(self):
        g = graph(model())
        self.assertRaises(ValueError, g.walk, "A", "1")
        self.assertRaises(ValueError, g.walk, "B", "B")
        self.assertRaises(ValueError, g.route, ["A", "1", "C"])
        self.assertRaises(ValueError, g.route, ["A", "1", "A"])

    def test_no_unknown_end(self):
        d = model()
        d["1"]["ports"]["2"] = "EE"
        g = graph(d)
        self.assertIn("outside_water_graph", {v["basis"] for v in g.boundary})
        self.assertIsNone(report(d)["local_span"])

    def test_missing_slot(self):
        d = model()
        d["2"]["ports"].pop("1")
        self.assertTrue(any(x["basis"] == "open_slot" for x in graph(d).boundary))
        self.assertFalse(report(d)["local_span"])

    def test_signatures(self):
        d = model()
        self.assertRaises(ValueError, graph, d, more={"1": "TCH_PIPEFITTING"})
        d["B"]["handle"] = "D"
        self.assertRaises(ValueError, graph, d)

    def test_layer_gap(self):
        self.assertFalse(report(model(), hidden=["1"])["local_span"])
        self.assertFalse(report(model(), layer_issues=["B"])["root_candidate"])
        self.assertFalse(report(model(), hidden=["F"])["root_candidate"])

    def test_bad_coordinate(self):
        for value in ([1, 2], [1, 2, False], [0, float("nan"), 0], [0, 1e11, 0], A):
            d = model()
            d["1"]["geometry"]["END"] = value
            self.assertRaises(ValueError, graph, d)

    def test_auxiliary_does_not_connect(self):
        d = model()
        d.update(
            {
                "D": fitting("D", [100, -200, 0], "3"),
                "E": fitting("E", [100, 200, 0], "3"),
                "3": pipe("3", [100, -200, 0], [100, 200, 0], "D", "E", RET),
            }
        )
        d["1"]["other_references"] = ["3"]
        d["3"]["other_references"] = ["1"]
        g = graph(d)
        self.assertEqual(len(g.groups), 2)
        self.assertEqual(len(g.others), 2)
        self.assertRaises(ValueError, g.walk, "A", "D")

    def test_finite_axis(self):
        self.assertEqual(axis([0, 0, 1], [0, 0, 0], [0, 0, 5], 2), (0, None))
        self.assertEqual(axis([0, 0, 1], [0, 0, 0], [0, 0, 5], 3), (0, 0.2))
        self.assertEqual(axis([-2, 0, 0], A, B, 3), (2, -0.01))

    def test_valve_order(self):
        d = model()
        d["4"] = valve("4", [170, 0, 0], "1")
        d["5"] = valve("5", [30, 0, 0], "1")
        d["1"]["other_references"] = ["4", "5"]
        g = graph(d)
        self.assertEqual(g.walk("A", "B")["segments"][0]["valve_candidates"], ["5", "4"])
        self.assertEqual(g.walk("B", "A")["segments"][0]["valve_candidates"], ["4", "5"])
        self.assertNotIn("4", g.adj)

    def test_valve_no_false_accept(self):
        d = model()
        d["4"] = valve("4", [100, 0, 12], "1")
        d["5"] = valve("5", [100, 0, 0], "2")
        d["6"] = valve("6", [100, 0, 0], None)
        d["1"]["other_references"] = ["4"]
        g = graph(d)
        self.assertEqual(
            [x["basis"] for x in g.valve_evidence],
            ["axis_miss", "one_way_or_ambiguous", "no_reference"],
        )
        self.assertIsNone(report(d)["root_candidate"])

    def test_equipment_boundary(self):
        d = model()
        d.pop("C")
        d["2"]["ports"]["2"] = "E"
        p = d["2"]
        n = {
            "E": dict(
                scope="model",
                dxf_class="TCH_EQUIPMENT",
                hidden=False,
                links=[
                    dict(
                        status="port_backref",
                        target="2",
                        dn_text="DN32",
                        system=SUP,
                        pipe_port_slots=["2"],
                        pipe_points=p["geometry"],
                    )
                ],
            )
        }
        g = graph(d, notes=n, more={"E": "TCH_EQUIPMENT"})
        self.assertEqual(g.external[0]["basis"], "equipment_id_only")
        self.assertNotIn("E", g.adj)
        self.assertRaises(ValueError, g.walk, "A", "B")
        n["E"]["links"][0]["system"] = RET
        self.assertRaises(ValueError, graph, d, notes=n, more={"E": "TCH_EQUIPMENT"})

    def test_other_fcu_terminal(self):
        d = model()
        d["E"] = fcu("E", C, "2")
        q = report(d)
        self.assertEqual(q["stop"]["kind"], "other_fcu_hint")
        self.assertIsNone(q["root_candidate"])

    def test_double_claim(self):
        d = model()
        d["E"] = fcu("E")
        q = report(d)
        self.assertIn("competing_cap_candidates", q["blocking"])
        self.assertIsNone(q["local_span"])

    def test_xyz_only(self):
        d = model()
        d["F"]["ports"].clear()
        v = report(d)
        self.assertEqual(v["evidence"], "xyz_only")
        self.assertIsNone(v["route_to_boundary"])
        self.assertIsNotNone(v["local_span"])

    def test_auxiliary_vs_explicit(self):
        d = model()
        d["F"]["ports"].clear()
        d["F"]["auxiliary"] = ["1"]
        self.assertEqual(report(d)["evidence"], "one_aux_plus_xyz")
        d["1"]["auxiliary"] = ["F"]
        v = report(d)
        self.assertEqual(v["evidence"], "both_aux_plus_xyz")
        self.assertIsNone(v["root_candidate"])
        d["F"]["ports"]["2"] = "1"
        self.assertEqual(report(d)["root_candidate"], "C")

    def test_service_conflict(self):
        d = model()
        d["F"]["ports"]["2"] = "2"
        self.assertIn("device_evidence_conflict", report(d)["blocking"])
        d["F"]["ports"]["2"] = "D"
        self.assertIn("declared_service_or_class", report(d)["contradictions"])

    def test_nearest_not_repair(self):
        d = model()
        d["F"]["interface_hints"]["2"]["xyz"] = [0, 200, 0]
        v = report(d)
        self.assertEqual(v["state"], "far")
        self.assertIsNone(v["local_span"])

    def test_near_noncap(self):
        d = model()
        d["F"]["interface_hints"]["2"]["xyz"] = B
        self.assertEqual(report(d)["state"], "ambiguous")

    def test_ambiguous_end_same_short_pipe(self):
        d = model()
        d.pop("2")
        d.pop("C")
        d["1"]["geometry"]["END"] = [0, 0.1, 0]
        d["B"] = fitting("B", [0, 0.1, 0], "1")
        v = report(d)
        self.assertEqual(v["close_endpoints"], 2)
        self.assertIsNone(v["cap"])

    def test_other_group_xy(self):
        d = model()
        d.update(
            {
                "D": fitting("D", [400, -100, 300], "3"),
                "E": fitting("E", [400, 100, 300], "3"),
                "3": pipe("3", [400, -100, 300], [400, 100, 300], "D", "E"),
            }
        )
        v = report(d)
        q = v["stop"]["other_group_xy"][0]
        self.assertEqual(q["gap_xy"], 0)
        self.assertEqual(q["delta_z_at_projection"], 300)
        self.assertFalse(q["connected_by_this_test"])
        self.assertNotIn("3", v["local_span"]["handles"])
        d["3"]["fields"]["SYSTYPE"] = RET
        self.assertEqual(report(d)["stop"]["other_group_xy"], [])

    def test_order_invariant(self):
        d = model(True)
        answer = report(d)
        keys = ["A", "B", "1", "2", "3"]
        for seq in permutations(keys):
            other = {k: d[k] for k in list(seq) + ["F", "C", "D"]}
            self.assertEqual(report(other), answer)


def layout():
    # Distinct slanted model lines. Multiple common XY anchors are intentionally collinear in the FCU set.
    def point(x, y):
        return [x, y, 0]

    lines = {
        f"{100 + i:X}": (point(7 * i, 3 * i * i), point(7 * i + 10, 3 * i * i + i)) for i in range(10)
    }
    second = {
        f"{200 + i:X}": ([p[0] + 1000, p[1] + 200, p[2]], [q[0] + 1000, q[1] + 200, q[2]])
        for i, (p, q) in enumerate(lines.values())
    }
    return lines, second


def plans():
    a, b = layout()
    ids = ["11", "12", "13", "14"]
    rows = {k: fcu(k, [10 + q, 40, 0], None) for k, q in zip(ids, [0, 15, 25, 60], strict=True)}
    for h, v in list(rows.items()):
        v["ports"] = {"4": "DD"}
        x = v["geometry"]["PT0"]
        v["geometry"]["PT1"] = [x[0] + 1, 40, 0]
        for n in ["1", "3", "4"]:
            v["interface_hints"][n] = dict(name=n, xyz=list(x), width_raw="32", height_raw="0")
        j = "2" + h[-1]
        y = deepcopy(v)
        y["ports"] = {}
        rows[j] = y
        for u in list(y["geometry"].values()) + [d["xyz"] for d in y["interface_hints"].values()]:
            u[0] += 1000
            u[1] += 200
    w = Box(
        model="1",
        layers={"L": (4, True, True)},
        groups={"1": list(a) + list(b)},
        headers={k: ("1", "Line", "L", False) for k in a | b},
        objects={h: dict(geometry=dict(START=p, END=q)) for h, (p, q) in (a | b).items()},
    )
    regions = {}
    titles = {}
    for n, h, t in [(0, "A1", "四层空调风系统平面图"), (1, "A2", "四层空调水系统平面图")]:
        titles[h] = dict(
            kind="drawing_name",
            fields=dict(title=t, scale="1:100"),
            geometry=dict(PT0=[1000 * n, 200 * n, 0]),
        )
        w.headers[h] = ("1", "TCH_DRAWINGNAME", "X", False)
        regions[n] = dict(title=t, relative_box=[-3, -7, 100, 300])

    def wind(_):
        return dict(state="none")

    out = Box(
        s=Box(rows=titles, w=w, frame=Box(issues={})),
        g=Box(rows=rows, hidden=set(), layer_issues=set()),
        survey=Box(fcus=list(rows), brief=lambda h: dict(h=h)),
        token="a",
        wind=wind,
    )
    return out, regions[0], regions[1], "L"


class Spatial(unittest.TestCase):
    def test_lines(self):
        a, b = layout()
        e, m = align.fit(a, b)
        self.assertEqual(e["translation_xy"], [1000, 200])
        self.assertEqual(len(m), 10)
        self.assertEqual(fp(m), e["links_sha256"])

    def test_reversed_storage(self):
        p = plans()
        records = p[0].s.w.objects
        for h in list(records)[10:]:
            a = records[h]["geometry"]
            a["START"], a["END"] = a["END"], a["START"]
        self.assertEqual(pair.pair(*p)["summary"]["matched_xy"], 4)

    def test_line_tie(self):
        a, b = layout()
        v = next(iter(b.values()))
        b["FFF"] = v
        t, z = align.fit(a, b)
        self.assertEqual(t["matched"], 9)
        self.assertNotIn("FFF", {r["water_line"] for r in z})

    def test_not_enough(self):
        a, b = layout()
        self.assertEqual(align.fit({}, b)[0]["reason"], "line_coverage")
        self.assertEqual(
            align.fit(a, {k: ([x + 22 for x in p], [x + 22 for x in q]) for k, (p, q) in b.items()})[1],
            [],
        )

    def test_periodic_translation(self):
        a, b = layout()
        for p, q in list(a.values()) + list(b.values()):
            p[1] = q[1] = 0
        self.assertEqual(align.fit(a, b)[0]["reason"], "ambiguous_line_sets")

    def test_collinear(self):
        a, b = layout()
        for p, q in list(a.values()) + list(b.values()):
            p[1] = q[1] = 0
        for group in (a, b):
            for n, (_, q) in enumerate(group.values()):
                q[0] += n
        self.assertEqual(align.fit(a, b)[0]["reason"], "collinear_lines")

    def test_corroborating_sheet(self):
        q = pair.pair(*plans())
        self.assertEqual(len(q["pairs"]), 4)
        self.assertFalse(q["summary"]["evidence"]["noncollinear"])
        self.assertFalse(q["pairs"][0]["equipment_identity_proved"])
        self.assertTrue(q["pairs"][0]["hint_alignment"])

    def test_layer_off(self):
        p = plans()
        p[0].s.w.layers["L"] = (0, False, True)
        self.assertRaises(ValueError, pair.pair, *p)

    def test_line_coil_disagree(self):
        p = plans()
        d = p[0].s.w.objects
        for h in list(d)[10:]:
            for pt in d[h]["geometry"].values():
                pt[0] += 3
        z = pair.pair(*p)
        self.assertEqual(z["summary"]["evidence"]["block"], "line_fcu_disagreement")
        self.assertFalse(z["pairs"])

    def test_wrong_level(self):
        p = plans()
        name = "五层空调水系统平面图"
        p[2]["title"] = name
        p[0].s.rows["A2"]["fields"]["title"] = name
        self.assertRaises(ValueError, pair.pair, *p)

    def test_mismatched_scale(self):
        p = plans()
        p[0].s.rows["A2"]["fields"]["scale"] = "1:50"
        self.assertRaises(ValueError, pair.pair, *p)

    def test_overlap(self):
        p = plans()
        p[1]["relative_box"][2] = 2000
        self.assertRaises(ValueError, pair.pair, *p)

    def test_duplicate_title(self):
        p = plans()
        s = p[0].s
        s.rows["F1"] = deepcopy(s.rows["A1"])
        s.w.headers["F1"] = s.w.headers["A1"]
        self.assertRaises(ValueError, pair.pair, *p)
        p[1]["title_handle"] = "A1"
        self.assertEqual(pair.pair(*p)["summary"]["matched_xy"], 4)

    def test_disallowed_override(self):
        for v in [
            dict(dy=9),
            dict(relative_box=[False, 1, 2, 3]),
            dict(relative_box=[0, 1, 2, float("inf")]),
            dict(title_handle=None),
        ]:
            p = plans()
            p[2].update(v)
            self.assertRaises(ValueError, pair.pair, *p)

    def test_z_separate(self):
        p = plans()
        p[0].g.rows["22"]["geometry"]["PT0"][2] = 1
        q = pair.pair(*p)
        self.assertEqual(q["summary"]["matched_xy"], 4)
        self.assertEqual(q["summary"]["same_interface_geometry"], 3)
        self.assertEqual(q["pairs"][1]["review"], ["base_elevation"])

    def test_ignore_pt1(self):
        p = plans()
        p[0].g.rows["22"]["geometry"]["PT1"][0] += 120
        z = pair.pair(*p)["pairs"][1]
        self.assertTrue(z["hint_alignment"])
        self.assertEqual(z["pt1_residual_not_used"][0], 120)

    def test_same_type_only(self):
        p = plans()
        p[0].g.rows["22"]["fields"]["S5"] = "FP-DIFFERENT"
        z = pair.pair(*p)
        self.assertEqual(z["summary"]["matched_xy"], 3)
        self.assertEqual(z["summary"]["unpaired_water"], ["22"])
        self.assertFalse(z["unassigned_candidates"][0]["assigned"])

    def test_no_cherry_pick(self):
        p = plans()
        g = p[0].g
        g.rows["22"]["geometry"]["PT0"][0] += 2
        g.rows["23"]["geometry"]["PT0"][0] += 2
        self.assertFalse(pair.pair(*p)["pairs"])

    def test_duplicate_fcu(self):
        p = plans()
        g = p[0].g
        g.rows["AB"] = deepcopy(g.rows["22"])
        p[0].survey.fcus.append("AB")
        r = pair.pair(*p)
        self.assertIn("12", r["summary"]["unpaired_air"])
        self.assertNotIn("22", [x["water_handle"] for x in r["pairs"]])

    def test_equparm(self):
        def cmp(x, y):
            return pair.differences(dict(EquParm_Refri=x), dict(EquParm_Refri=y))[0]["comparison"]

        self.assertEqual(cmp("32", "32.00"), "numeric_equal_format_only")
        self.assertEqual(cmp("600.00", "10800"), "numeric_difference")
        self.assertEqual(cmp("10m", "10"), "not_numeric_or_missing")
        self.assertEqual(cmp("一", "1"), "not_numeric_or_missing")
        self.assertEqual(cmp("1e3", "1000"), "not_numeric_or_missing")


class Safety(unittest.TestCase):
    def test_sealed(self):
        reader.require_parent()
        self.assertRaises(ValueError, reader.pairs, [("x", 1), ("x", 2)])
        with patch.dict(reader.PINS, {"pair.py": "a" * 64}):
            self.assertRaises(ValueError, reader.require_parent)
        with patch.object(reader, "PIN", "0" * 64):
            self.assertRaises(ValueError, reader.require_parent)

    def test_foreign_path(self):
        for src in (
            "sample:空调水路.dwg",
            "SampleProject",
            "CAD_WORKFLOW_ROOT/inbox/z/../data.dwg",
            "CAD_WORKFLOW_ROOT/runs/branch-x/a.dwg",
            "CAD_WORKFLOW_ROOT/runs/s/STRETCH-X/a.dwg",
            "CAD_WORKFLOW_ROOT/runs/project-x/a.dwg",
        ):
            with patch.object(views.store, "stamp", side_effect=AssertionError("outside read")):
                self.assertRaises(ValueError, views.guard, src, "f" * 64)

    def test_lock(self):
        with (
            patch.object(views.store, "stamp", return_value=Path("CAD_WORKFLOW_ROOT/inbox/sample.dwg")),
            patch.object(views.os.path, "lexists", return_value=True),
        ):
            self.assertRaises(ValueError, views.guard, "CAD_WORKFLOW_ROOT/inbox/sample.dwg", "1" * 64)

    def test_unconfirmed_lineage(self):
        with patch.object(views, "read", side_effect=AssertionError("unexpected file")):
            for bad in (None, 1, False, "true"):
                self.assertRaises(
                    ValueError, bridge.t30_hydro_compare, "hydro", "0" * 64, "h13-03", "c" * 64, bad
                )

    def test_paging(self):
        for off, limit in [(0, 33), (True, 5), (-1, 1), (0, False), (1, 2)]:
            self.assertRaises(ValueError, views.page, [1], off, limit)
        self.assertEqual(views.page([], 0, 1)["matched"], 0)

    def test_empty_result_not_proved(self):
        self.assertRaises(ValueError, views.page, [], 1, 12)

    def test_fixture(self):
        source = "hydro"
        key = SMALL[source]
        opts = dict(source=source, expected_sha256=key)
        q = bridge.t30_hydro_fcu(**opts, fcu="137")
        self.assertFalse(q["can_write"])
        self.assertEqual(q["result"]["slots"]["2"]["nearest"][0]["pipe"], "20E")
        self.assertFalse(q["complete_network"])
        first = bridge.t30_hydro_trace(**opts, handle="20E", view="ends")["result"]
        sig = first["summary"]["component_sha256"]
        self.assertEqual(first["matched"], 2)
        first["items"][0]["point"][0] = 12345678
        after = bridge.t30_hydro_trace(**opts, handle="20E", view="ends")["result"]
        self.assertNotEqual(first, after)
        a, b = [x["handle"] for x in after["items"]]
        route = bridge.t30_hydro_path(**opts, component_sha256=sig, from_fitting=a, to_fitting=b)
        self.assertEqual(len(route["result"]["segments"]), 3)
        self.assertRaises(
            ValueError,
            bridge.t30_hydro_path,
            **opts,
            component_sha256="f" * 64,
            from_fitting=a,
            to_fitting=b,
        )

    def test_size(self):
        x = Box(s=Box(path=None, key="a" * 64), meta={})
        with patch.object(views, "guard", return_value=None):
            self.assertRaises(ValueError, bridge.reply, dict(x="管" * 200000), ("test", x))


if __name__ == "__main__":
    unittest.main(verbosity=2)
