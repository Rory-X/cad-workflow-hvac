import os
# ruff: noqa: E402
"""Synthetic changes only; no desktop or real drawing inputs. Fail-closed tests for projections."""

from copy import deepcopy
import base64
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent if HERE.name == "tests" else E / "tools"), str(E / "tools")]
from t30_disk import codec as bits
from t30_notes import store, codec as c, query, reader, bridge
from t30_local.model import fingerprint


def raw(data):
    return base64.b64encode(
        int(data + "0" * (-len(data) % 8), 2).to_bytes((len(data) + 7) // 8, "big")
    ).decode()


def little(n):
    return format(int.from_bytes(n.to_bytes(2, "little"), "big"), "016b")


def stream(v):
    content = "".join(
        "00"
        + little(len(x.encode("utf-16le")) // 2)
        + "".join(format(n, "08b") for n in x.encode("utf-16le"))
        for x in v
    )
    n = len(content)
    return content + (little(n) if n < 32768 else little(n >> 15) + little((n & 32767) | 32768)) + "1"


def row(body="文字", h="11", tag=32):
    z = stream([bits.BEGIN, *c.KEYS, bits.END, "{41414141-7171-7171-7171-070707070707}", body])
    return [
        h,
        c.TEXT,
        "层",
        356,
        raw("00" + little(tag) + "0" * 338),
        16,
        base64.b64encode(b"\x51\x22").decode(),
        len(z),
        raw(z),
        "2",
        False,
        [],
        [],
    ]


def sheet():
    cells = [" ", *c.HEAD]
    links = [(5, "F")] + [(5, "0")] * 389
    for i in range(54):
        cells.extend(
            [
                str(i + 1),
                "^B{BLOCK=A;FLAG=27;}{}",
                "风机盘管",
                "X-01",
                "台",
                "2",
                "风量1000m³/h，冷量12kW",
            ]
        )
        links[13 + i * 7] = (5, "AA")
    return cells, links


def fixture():
    frame = NS(
        native={"11", "12"},
        key="a" * 64,
        units="Unitless",
        top=2,
        model="2",
        summary={"owned_entities": 2},
        location=lambda h: "model",
        hashes={"11": "b" * 64, "12": "c" * 64},
        blocks={},
    )
    w = NS(
        records={"12"}, headers={"11": ("2", c.TEXT, "层", False), "12": ("2", "TCH_PIPE", "水", False)}
    )
    s = NS(
        frame=frame,
        w=w,
        key=frame.key,
        profile="map32",
        rows={"12": dict(fields={"DN_LABEL": "DN40"}, ports={}, kind="pipe", geometry={})},
        book={"heads": {}},
        rejected={},
    )
    d = dict(
        sha256=s.key,
        version="AC1032",
        units="Unitless",
        top=2,
        total=2,
        model="2",
        items=[row()],
        pipes=[["12", "2", "水", False, [], []]],
    )
    return s, d


class Record(unittest.TestCase):
    def bad(self, f, *args):
        with self.assertRaises(ValueError):
            f(*args)

    def test_both_lengths(self):
        for val in ["", "7", "设备\r\n管径 × 42", "字" * 4096, "温度 🌡"]:
            b = stream([val])
            self.assertEqual(c.strings(raw(b), len(b)), [val])

    def test_bad_trailers(self):
        for text in ["A", "双" * 3000]:
            b = stream([text])
            self.bad(c.strings, raw(b[:-1] + "0"), len(b))
            self.bad(c.strings, raw(b[:-4] + ("1" if b[-4] == "0" else "0") + b[-3:]), len(b))
            self.bad(c.strings, raw(b[:-8]), len(b))

    def test_slot_limits(self):
        for vals in [["A\0"], [""] * 2401, ["长" * 4097]]:
            b = stream(vals)
            self.bad(c.strings, raw(b), len(b))
        self.bad(c.strings, "", 524289)
        self.bad(c.strings, "!bad", 9)

    def test_utf16_invalid(self):
        b = "00" + little(1) + little(0xD801) + little(34) + "1"
        self.bad(c.strings, raw(b), len(b))

    def test_profile_rejects_unknown(self):
        for v in (31, 33, 120, 22072, 21816):
            self.bad(c.decode, row(tag=v), "map32")
        self.bad(c.decode, row(), "resaved")
        self.bad(c.decode, row(), "unknown")

    def test_control_and_duplicate_keys(self):
        for text in ["x\u202e", "x\u200d", "x\x07", bits.BEGIN, bits.END, "ÌÍ", ""]:
            self.bad(c.decode, row(text), "map32")
        self.bad(c.positions, ["X", "opaque"], 2, [0])
        self.bad(c.positions, ["X"], 1, [0, 0])

    def test_input_is_data(self):
        value = "=UNTRUSTED()\r\n<script>not code</script>"
        self.assertEqual(c.decode(row(value), "map32")["literals"], [value])

    def test_wrong_family_prefix(self):
        x = row()
        x[4] = raw("00" + little(32) + "1" + "0" * 337)
        self.bad(c.decode, x, "map32")

    def test_bad_map(self):
        for v in [
            [],
            ["junk", bits.BEGIN, bits.END],
            [bits.BEGIN, "wrong", bits.END],
            [bits.BEGIN, bits.END, "abc"],
        ]:
            self.bad(c.envelope, v, c.TEXT, False)

    def test_dimension(self):
        self.assertEqual(c.dimension([], 384, False), [])
        self.assertEqual(c.dimension(["ÌÍ"] * 8 + ["4800", "ÌÍ"], 168, True), ["4800"])
        self.bad(c.dimension, ["X"], 460, False)
        self.bad(c.dimension, ["400"], 448, False)
        self.bad(c.dimension, ["4800"] * 10, 168, True)

    def test_links(self):
        x = [(5, "A"), (5, "B"), (4, "1"), (4, "2")]
        self.assertEqual(c.linked(c.MULTI, [""], x, 646, False), ["1", "2"])
        for z in [x[:2], x + [(4, "2")], x + [(4, "0")], x[::-1], x + [(4, "3"), (4, "4")]]:
            self.bad(c.linked, c.MULTI, [""], z, 646, False)
        self.bad(c.linked, c.MULTI, ["DN500"], x, 646, False)

    def test_sheet_definition(self):
        cells, links = sheet()
        lines = c.sheet(cells, links, 20580, False)
        self.assertEqual(len(lines), 54)
        self.assertNotIn("BLOCK=", str(lines))
        self.assertEqual(lines[0]["legend_name_sha256"], fingerprint("A"))

    def test_sheet_ambiguous(self):
        cells, links = sheet()
        for j, w in [
            (1, "名称"),
            (8, "0"),
            (9, "^B{BLOCK=a;}"),
            (10, ""),
            (11, " "),
            (12, "m"),
            (13, "=1"),
            (15, "1"),
            (16, ""),
        ]:
            trial = cells[:]
            trial[j] = w
            self.bad(c.sheet, trial, links, 20580, False)
        self.bad(c.sheet, cells[:-1], links, 20580, False)
        self.bad(c.sheet, cells, links[:-1], 20580, False)
        links[13] = (5, "0")
        self.bad(c.sheet, cells, links, 20580, False)

    def test_sheet_shift(self):
        cells, links = sheet()
        slots = ["ÌÍ"] * 1831
        slots[27] = " "
        slots[290:1830:4] = cells[1:]
        self.assertEqual(c.sheet(slots, links, 14728, True), c.sheet(cells, links, 20580, False))
        slots[289], slots[290] = slots[290], slots[289]
        self.bad(c.sheet, slots, links, 14728, True)


class Join(unittest.TestCase):
    def setUp(self):
        self.s, self.data = fixture()
        self.obj = store.Index(self.s, self.data)

    def reject(self, f, *args):
        with self.assertRaises(ValueError):
            f(*args)

    def test_no_raw_leak(self):
        self.assertNotIn(self.data["items"][0][8], str(self.obj.notes))
        self.assertEqual(query.issues(self.obj), [])

    def test_swapped_headers(self):
        for key, value in [
            ("model", "4"),
            ("units", "Millimeters"),
            ("version", "AC1015"),
            ("sha256", "c" * 64),
            ("items", []),
            ("pipes", []),
            ("top", 4),
            ("total", 4),
        ]:
            self.reject(store.Index, self.s, self.data | {key: value})

    def test_duplicate_or_bad_owner(self):
        for ix, val in [(0, "0"), (0, "FF"), (9, "A"), (10, 0), (2, "水"), (11, ["12"]), (12, ["12"])]:
            d = deepcopy(self.data)
            d["items"][0][ix] = val
            self.reject(store.Index, self.s, d)
        for k in ("pipes", "items"):
            self.reject(store.Index, self.s, self.data | {k: self.data[k] * 2})

    def test_marker_reject_never_borrows_values(self):
        d = deepcopy(self.data)
        d["items"] = [row(tag=123)]
        other = store.Index(self.s, d)
        self.assertEqual(other.notes["11"]["state"], "rejected")
        self.assertEqual(
            query.difference(self.obj.notes["11"], other.notes["11"])["result"], "unverified"
        )
        self.assertEqual(len(query.issues(other)), 1)

    def test_legend_identity(self):
        x = NS()
        row1 = dict(legend_handle="A", legend_name_sha256=fingerprint("Name"))
        x.val = dict(literals=[], links=[], targets=[], lines=[row1])
        with patch.object(c, "decode", return_value=x.val):
            for key in ("same", "wrong", "missing"):
                self.s.frame.blocks = (
                    {"A": ("Name" if key == "same" else "Other", "definition")}
                    if key != "missing"
                    else {}
                )
                self.assertEqual(
                    store.entry(self.s, row(), {}, [])["state"],
                    "sheet_rows" if key == "same" else "rejected",
                )

    def test_reactor_mismatch(self):
        self.reject(store.reactors, self.s, "11", ["12"], ["12"])
        self.reject(store.reactors, self.s, "11", ["0"], ["0"])
        self.reject(store.reactors, self.s, "11", ["12", "12"], ["12"])

    def test_pipe_types(self):
        def result():
            return store.edge(self.s, "11", "12", [], {"12": []})["status"]

        self.assertEqual(result(), "outgoing_only")
        v = self.s.rows["12"]
        v["ports"]["1"] = "11"
        self.assertEqual(result(), "port_backref")
        v["ports"]["2"] = "11"
        self.assertEqual(result(), "ambiguous_ports")
        v["ports"] = {}
        v["auxiliary"] = ["11"]
        self.assertEqual(result(), "nonport_backref")
        self.s.rows.clear()
        self.assertEqual(result(), "unreadable_pipe")
        self.s.w.headers["12"] = ("3", "TCH_PIPE", "X", False)
        self.assertEqual(result(), "different_owner")
        self.s.w.headers["12"] = ("2", "TEXT", "X", False)
        self.assertEqual(result(), "not_pipe")
        self.s.w.headers.pop("12")
        self.assertEqual(result(), "unknown_target")

    def test_pair_changed_or_absent(self):
        x = self.obj.notes["11"]
        self.assertEqual(
            query.difference(x, x | {"record_sha256": "0" * 64})["result"], "matching_projection"
        )
        self.assertEqual(query.difference(x, x | dict(literals=["A"]))["changed"], ["literals"])
        self.assertEqual(query.difference(x, x | dict(owner="9"))["result"], "identity_change")
        self.assertEqual(query.difference(x, None)["result"], "removed")
        self.assertEqual(query.difference(None, x)["result"], "added")

    def test_unknown_excludes_text(self):
        u = self.obj.notes["11"]
        v = u | dict(state="no_literal_or_target", literals=[])
        self.assertEqual(query.difference(u, v)["result"], "unverified")

    def test_exact_group_without_conversion(self):
        cells, links = sheet()
        r = c.sheet(cells, links, 20580, False)
        v = self.obj.notes["11"]
        v.update(lines=r, state="sheet_rows")
        self.s.rows["12"].update(
            fields={"S5": "X-01 ", "EquParm_AirCap_Mid": "1000"}, kind="fcu", layer="水"
        )
        self.assertEqual(query.compare_row(self.obj, "11", 1, 0, 5)["matched"], 0)
        self.s.rows["12"]["fields"]["S5"] = "X-01"
        out = query.compare_row(self.obj, "11", 1, 0, 5)
        self.assertFalse(out["quantity_verified"])
        self.assertEqual(
            out["model_raw_groups"][0]["same_flow_token"],
            {"EquParm_AirCap": None, "EquParm_AirCap_Mid": True},
        )

    def test_no_alias_or_escape(self):
        for src in (
            "h13-04",
            "SampleProject",
            "../inbox/file.dwg",
            "CAD_WORKFLOW_ROOT/runs/../inbox/test.dwg",
            "CAD_WORKFLOW_ROOT/validation/a.dwg",
            "sample:x.dwg",
            "CAD_WORKFLOW_ROOT/runsX/file.dwg",
        ):
            self.reject(store.stamp, src, "0" * 64)

    def test_no_continuation(self):
        self.reject(bridge.t30_notes_compare, "x", "a" * 64, "y", "b" * 64, 1)
        self.reject(bridge.t30_notes_compare, "x", "a" * 64, "y", "a" * 64, True)

    def test_limits_and_operators(self):
        self.reject(reader.pairs, [("n", 1), ("n", 2)])
        for q in ["", "A\n", "\u202e", "a" * 97, "  "]:
            self.reject(query.needle, q)
        self.assertEqual(query.find(self.obj, None, "all", ".*", None, 0, 1)["matched"], 0)
        for n in (True, -1, 0, 33):
            self.reject(bridge.t30_notes_inventory, "x", "a" * 64, 0, n)

    def test_payload_drift(self):
        self.reject(reader.check, store.SCRIPT, "0" * 64)
        self.assertEqual(len(bridge.READ), 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
