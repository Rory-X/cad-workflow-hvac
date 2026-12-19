# ruff: noqa: E402
"""Data-only tests. No command, COM registration, AutoCAD or user document access."""

import sys
import unittest
import copy
import ast
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), "CAD_WORKFLOW_ROOT/tools"]
from pydantic import validate_call
from t30_spot import plan as p, assess as a, desktop as t, history, bridge
from t30_local import live
from hvac_stage import resident
from t30_engine import jobs

KEY = "a" * 64
DIGEST = "b" * 64
FILE = Path("CAD_WORKFLOW_ROOT/runs/OnlyExample/Check.dwg")
INFO = dict(pid=123, documents=1, profile="THvac30V1", elevated=False)
HDR = dict(
    TDUCREATE=2451000.0, TDUUPDATE=2452000.0, EXTMIN=[0, 0, 0], EXTMAX=[200, 300, 100], INSBASE=[0, 0, 0]
)
VARS = dict(
    HDR,
    DWGTITLED=1,
    DWGPREFIX=str(FILE.parent),
    DWGNAME=FILE.name,
    TILEMODE=1,
    WORLDUCS=1,
    UCSORG=(0, 0, 0),
    UCSXDIR=(1, 0, 0),
    UCSYDIR=(0, 1, 0),
    DBMOD=0,
    CPROFILE="THvac30V1",
    CMDNAMES="",
    CMDACTIVE=0,
    INSUNITS=0,
    FULLOPEN=1,
    WRITESTAT=0,
)


def row(h="A", kind="duct", x=5):
    if kind == "duct":
        f = dict(RUNTIME=1, R2=500.0, R3=200.0, R27=95.0, S3="送风")
        g = dict(START=[0, 0, 3], END=[10, 0, 3])
        taps = ["B", "C"]
    else:
        f = dict(RUNTIME=11, R2=100.0, R3=75.0, R27=50.0, S3="送风", S4="风口", S5="方形散流器")
        g = {"PT0": [x, 0, 0]}
        taps = []
    return dict(
        handle=h,
        dxf_class=p.TYPES[kind],
        kind=kind,
        layer="TEST",
        fields=f,
        geometry=g,
        ports={},
        other_references=taps,
    )


def batch():
    return p.Batch(
        str(FILE),
        FILE,
        KEY,
        4,
        "Unitless",
        {"A": row(), "B": row("B", "terminal", 2), "C": row("C", "terminal", 8)},
        dict(batch_sha256=DIGEST),
    )


def obj(r):
    h = r["handle"]
    atts = dict(
        Handle=h,
        OwnerID=12,
        ObjectName=live.CLASSES[r["dxf_class"]],
        Layer="TEST",
        Hvac_Runtime=r["fields"]["RUNTIME"],
    )
    atts.update({"Hvac_" + k: v for k, v in {**r["fields"], **r["geometry"]}.items() if k != "RUNTIME"})
    atts.update({"Hvac_IdCNT" + str(i): 0 for i in range(1, 5)})
    return Obj(**atts)


def doc():
    v = copy.deepcopy(VARS)
    o = {h: obj(r) for h, r in batch().rows.items()}
    return Obj(
        GetVariable=v.__getitem__,
        Saved=True,
        ReadOnly=True,
        FullName=str(FILE),
        ModelSpace=Obj(Count=4, Handle="2", ObjectID=12),
        HandleToObject=o.__getitem__,
        v=v,
        o=o,
    )


def seen():
    return t.twice(batch(), doc(), lambda: 12)


class Selection(unittest.TestCase):
    def setUp(self):
        rows = batch().rows
        self.w = Obj(
            groups={"2": ["A", "B", "C", "D", "F"]},
            headers={h: ("2", r["dxf_class"], "TEST", False) for h, r in rows.items()}
            | {
                "D": ("2", "TCH_OTHER", "TEST", False),
                "E": ("1", "TCH_DBHVACDUCT", "TEST", False),
                "F": ("2", "Line", "TEST", False),
            },
            model="2",
            objects=rows,
        )

    def pick(self, **kw):
        return p.pick(
            self.w,
            **(
                dict(handles=None, point=None, radius=None, area=None, offset=0, limit=32, filters=None)
                | kw
            ),
        )

    def test_non_top(self):
        for h in ["E", "F", "12"]:
            self.assertRaises(ValueError, self.pick, handles=[h])

    def test_no_default(self):
        self.assertRaises(ValueError, self.pick)

    def test_inputs(self):
        for h in ([], [None], ["0"], ["02"], ["A", "a"], ["G"], [4], ["A"] * 33):
            self.assertRaises(ValueError, p.explicit, h)

    def test_radius(self):
        for q in [
            dict(radius=1),
            dict(point=[0, 1]),
            dict(point=[True, 2], radius=1),
            dict(point=[0, 2], radius=-1),
            dict(point=[0, 2], radius=float("nan")),
            dict(point=[0], radius=1),
            dict(point=[0, 0], radius=1, filters={"command": "x"}),
        ]:
            self.assertRaises(ValueError, self.pick, **q)

    def test_exact(self):
        self.assertEqual(self.pick(handles=["C", "B", "A"])[0], ["C", "B", "A"])

    def test_point(self):
        self.assertEqual(self.pick(point=[2.0, 0.0], radius=0.1)[0], ["A", "B"])
        self.assertEqual(self.pick(point=[2.0, 0.0, 3.0], radius=0.1)[0], ["A"])
        self.assertEqual(self.pick(point=[-2, 0], radius=1)[0], [])

    def test_window(self):
        self.assertEqual(self.pick(area={"bounds": [4, -1, 5, 1]})[0], ["A"])

    def test_layers(self):
        self.assertEqual(
            self.pick(
                point=[2, 0],
                radius=1,
                filters={"kind": "terminal", "layer": "TEST", "system": "送风", "tag": "方形散流器"},
            )[0],
            ["B"],
        )

    def test_pages(self):
        kw = dict(limit=1, point=[0, 0], radius=10)
        x = self.pick(**kw)
        y = self.pick(**kw, offset=1)
        self.assertEqual(x[1]["next_offset"], 1)
        self.assertEqual(x[1]["ordered_set_sha256"], y[1]["ordered_set_sha256"])
        self.assertNotEqual(x[0], y[0])
        self.assertEqual(y[1]["counts"]["undecoded_before_window"], 1)

    def test_noclip(self):
        for x in [
            dict(handles=["A", "B"], limit=1),
            dict(handles=["A"], offset=1),
            dict(handles=["A"], limit=33),
            dict(handles=["A"], filters={"layer": "TEST"}),
            dict(handles=["A"], area={"bounds": [0, 0, 5, 5]}),
        ]:
            self.assertRaises(ValueError, self.pick, **x)

    def test_order(self):
        z = batch()
        z.meta["disk_only"] = {}
        with patch.object(p, "prepare", return_value=z):
            self.assertRaises(ValueError, p.resolve, str(FILE), KEY, ["B", "A", "C"], DIGEST)
            self.assertRaises(ValueError, p.resolve, str(FILE), KEY, ["A", "B", "C"], KEY)
            z.meta["disk_only"] = {"F": "blocked"}
            self.assertRaises(ValueError, p.resolve, str(FILE), KEY, ["A", "B", "C"], DIGEST)

    def test_class(self):
        for v in ["air_valve", "air_equipment", "hvac_dimension", "air_part_7", "pipe_valve"]:
            self.assertIsNotNone(p.support(row() | {"kind": v}))

    def test_missing(self):
        for k in ("R27", "RUNTIME"):
            x = row()
            del x["fields"][k]
            self.assertIsNotNone(p.support(x))
        self.assertIsNotNone(p.support(row() | {"geometry": {}}))

    def test_non_fcu(self):
        x = row("B", "terminal")
        x["fields"]["S4"] = "设备"
        self.assertIsNotNone(p.support(x))


class Values(unittest.TestCase):
    def test_fields(self):
        for v, k in [
            (None, "S3"),
            (False, "R27"),
            ([0, 1], "START"),
            (float("inf"), "R2"),
            (float("nan"), "R3"),
            ("a\x00", "S4"),
            (1.5, "RUNTIME"),
        ]:
            self.assertRaises(ValueError, a.value, v, k)

    def test_totals(self):
        q = a.report(batch(), seen(), "simulation")
        self.assertEqual(q["branch_checks"][0]["delta"], 5)
        self.assertFalse(q["live_read"] or q["ports_confirmed"] or q["can_stage"] or q["can_write"])

    def test_split(self):
        r = batch().rows
        s = seen()
        del s["B"]
        self.assertIsNone(a.branch(r, s)[0]["delta"])
        self.assertRaises(ValueError, a.report, batch(), s, "simulation")

    def test_ambiguous(self):
        for x in [["B", "B"], ["C", "A"], ["F"]]:
            r = batch().rows
            r["A"]["other_references"] = x
            self.assertIsNone(a.branch(r, seen())[0]["sum_R27"])

    def test_xy(self):
        for pt in [[12, 0, 3], [2, 0.5, 0]]:
            s = seen()
            s["B"]["geometry"]["PT0"] = pt
            self.assertIsNone(a.branch(batch().rows, s)[0]["delta"])

    def test_service(self):
        for k, v in [("S3", "回风"), ("R27", -1.0)]:
            s = seen()
            s["C"]["fields"][k] = v
            self.assertIsNone(a.branch(batch().rows, s)[0]["sum_R27"])

    def test_drift(self):
        r = seen()
        r["A"]["fields"]["R27"] = 92
        self.assertEqual(list(a.detail(row(), r["A"])["differences"]), ["fields.R27"])

    def test_not_lowid(self):
        z = doc()
        z.o["A"].Hvac_IdCNT1 = 4294967298
        s = t.twice(batch(), z, lambda: 12)
        self.assertEqual(s["A"]["port_slots"], ["1"])
        self.assertNotIn("4294967298", str(s))
        self.assertIn("occupied_slots", a.detail(row(), s["A"])["differences"])

    def test_tee(self):
        self.assertEqual(set(a.properties("tee", 5)[1]), {"PT0", "PT2", "PT3"})
        self.assertNotIn("PT1", a.properties("tee", 5)[0])

    def test_proxy(self):
        for k, v in [
            ("OwnerID", 1),
            ("Layer", "other"),
            ("ObjectName", "AcDbProxyEntity"),
            ("Handle", "B"),
            ("Hvac_Runtime", 8),
            ("Hvac_R2", None),
            ("Hvac_START", None),
            ("Hvac_IdCNT1", True),
        ]:
            z = doc()
            setattr(z.o["A"], k, v)
            self.assertRaises(ValueError, t.twice, batch(), z, lambda: 12)

    def test_mutation(self):
        doc0 = doc()
        v = [0]

        def check():
            v[0] += 1
            if v[0] == 7:
                doc0.o["A"].Hvac_R27 = 200
            return 12

        self.assertRaises(ValueError, t.twice, batch(), doc0, check)

    def test_identity(self):
        self.assertRaises(ValueError, t.twice, batch(), doc(), iter([12, 13]).__next__)

    def test_archive(self):
        self.assertRaises(ValueError, history.load, "h13-01", KEY)
        self.assertRaises(ValueError, history.load, "h13-03", KEY)


class Protection(unittest.TestCase):
    def test_names(self):
        for path in [
            "x",
            "E:/Windows/test.dwg",
            "CAD_WORKFLOW_ROOT/inbox/User.dwg",
            "CAD_WORKFLOW_ROOT/runs/local-X/f.dwg",
            "CAD_WORKFLOW_ROOT/runs/branch-a/b.dwg",
            "CAD_WORKFLOW_ROOT/runs/name/base.dwg",
            "CAD_WORKFLOW_ROOT/runs/user/../f.dwg",
            "CAD_WORKFLOW_ROOT/runs/h10-data/Specific.dwg",
            "CAD_WORKFLOW_ROOT/runs/t/name.dwg:test",
        ]:
            with patch.object(t.rec, "guard", side_effect=AssertionError):
                self.assertRaises(ValueError, t.independent, path, KEY)

    def test_pid(self):
        for pid, conf in [(True, t.LABEL), (1, "x"), (0, t.LABEL)]:
            self.assertRaises(ValueError, t.request, str(FILE), KEY, ["A"], DIGEST, pid, conf)

    def test_schema(self):
        for a0 in [
            dict(change={}),
            dict(confirmation="different"),
            dict(expected_pid=False),
            dict(handles=["1"] * 33),
        ]:
            with patch.object(t, "submit", side_effect=AssertionError):
                self.assertRaises(
                    ValueError,
                    validate_call(bridge.t30_spot_live),
                    **(
                        dict(
                            path=str(FILE),
                            expected_sha256=KEY,
                            handles=["A"],
                            batch_sha256=DIGEST,
                            expected_pid=123,
                            confirmation=t.LABEL,
                        )
                        | a0
                    ),
                )

    def test_metadata(self):
        d = doc()
        self.assertEqual(t.metadata(d, batch(), HDR, "2", True), 12)
        for k, v in [
            ("WRITESTAT", 1),
            ("TILEMODE", 0),
            ("CMDNAMES", "x"),
            ("DBMOD", 1),
            ("CMDACTIVE", 1),
            ("CPROFILE", "other"),
            ("WORLDUCS", 0),
            ("UCSORG", [0, 0, 1]),
            ("INSUNITS", 4),
            ("FULLOPEN", 0),
            ("TDUUPDATE", 2452001.0),
            ("TDUCREATE", None),
            ("EXTMIN", [0, 0, 1]),
            ("INSBASE", [1, 0, 0]),
            ("DWGNAME", "Other.dwg"),
        ]:
            d = doc()
            d.v[k] = v
            self.assertRaises(ValueError, t.metadata, d, batch(), HDR, "2", True)

    def test_doc(self):
        for k, v in [
            ("ReadOnly", False),
            ("Saved", False),
            ("FullName", "CAD_WORKFLOW_ROOT/inbox/U/Other.dwg"),
        ]:
            d = doc()
            setattr(d, k, v)
            self.assertRaises(ValueError, t.metadata, d, batch(), HDR, "2", True)

    def test_owner(self):
        for k, v in [("Handle", "3"), ("Count", 3), ("ObjectID", 0)]:
            d = doc()
            setattr(d.ModelSpace, k, v)
            self.assertRaises(ValueError, t.metadata, d, batch(), HDR, "2", True)

    def test_session(self):
        for x in [
            dict(documents=2),
            dict(pid=999),
            dict(elevated=True),
            dict(session_verified=False),
            dict(registered_h10=True),
            dict(profile="other"),
        ]:
            with (
                patch.object(t, "process_stamp", return_value=123),
                patch.object(
                    resident,
                    "call_live",
                    return_value=(INFO | {"session_verified": True, "registered_h10": False} | x),
                ),
            ):
                self.assertRaises(ValueError, t.session, {"pid": 123}, 123)

    def test_dirty_layer(self):
        with (
            patch.object(t, "independent", return_value=FILE),
            patch.object(t.rec, "load", return_value=Obj(family="x", issues={"A": "null_reference"})),
            patch.object(t.plan, "resolve", side_effect=AssertionError),
        ):
            self.assertRaises(ValueError, t.precheck, dict(path=str(FILE), key=KEY))

    def test_origin_change(self):
        self.assertRaises(ValueError, t.header_matches, dict(HDR, EXTMAX=[1, 2, 3]).get, HDR)

    def test_no_edits(self):
        for file in Path(t.__file__).parent.glob("*.py"):
            for n in ast.walk(ast.parse(file.read_text("utf8"))):
                if isinstance(n, ast.Attribute):
                    self.assertNotIn(
                        n.attr,
                        (
                            "SendCommand",
                            "PostCommand",
                            "Activate",
                            "Open",
                            "Save",
                            "SaveAs",
                            "Close",
                            "Quit",
                            "SetVariable",
                            "Select",
                            "Execute",
                            "Delete",
                            "Update",
                            "Regen",
                            "Dispatch",
                            "StartUndoMark",
                        ),
                    )
                    if isinstance(n.ctx, ast.Store):
                        self.assertEqual((file.name, ast.unparse(n)), ("bridge.py", "t.parameters"))
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                    self.assertNotIn(n.func.id, ("setattr", "exec", "eval", "open", "compile"))

    def test_no_runtime(self):
        with (
            patch.object(t, "request", side_effect=ValueError),
            patch.object(t.subprocess, "run", side_effect=AssertionError),
        ):
            self.assertRaises(ValueError, t.submit, str(FILE), KEY, ["A"], DIGEST, 123, t.LABEL)

    def test_reject_nonserver(self):
        self.assertRaises(ValueError, t.issuer)

    def test_reject_stale_handoff(self):
        with patch.object(t, "process_stamp", side_effect=AssertionError):
            self.assertRaises(ValueError, t.run, {}, dict(parent=7, started=1.0, sent_ns=0))

    def test_reject_missing_handoff(self):
        with patch.object(t, "process_stamp", side_effect=AssertionError):
            self.assertRaises(ValueError, t.run, {}, dict())

    def test_run_mock_only(self):
        z = doc()
        fake = Obj(ActiveDocument=z, Documents=Obj(Count=1), HWND=1234)
        events = []

        @contextmanager
        def fake_host(pid):
            events.append("enter")
            yield fake, INFO, Obj(connect=lambda: (fake, INFO))
            events.append("leave")

        with (
            patch.object(t, "request", return_value={"pid": 123, "path": str(FILE), "key": KEY}),
            patch.object(t, "process_stamp", return_value=120),
            patch.object(t, "precheck", return_value=(batch(), HDR, "2")),
            patch.object(t, "session"),
            patch.object(t, "validate_parent"),
            patch.object(t.live, "host", fake_host),
            patch.object(t.live, "guard"),
            patch.object(t, "independent", return_value=FILE),
            patch.object(jobs, "validate_installation"),
            patch.object(t.assess, "report", return_value={"mock": True}),
        ):
            q = t.run({"pid": 123, "path": str(FILE), "key": KEY}, {})
            self.assertTrue(q["mock"] and q["stable_two_reads"])
            self.assertEqual(events, ["enter", "leave"])


if __name__ == "__main__":
    unittest.main()
