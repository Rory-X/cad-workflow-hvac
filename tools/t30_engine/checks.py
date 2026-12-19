"""Graded evidence for an isolated branch modification. Projection is never a receipt."""

from copy import deepcopy
import math
from eng import require
from t30_local import model
from .air import network, TOL
from .resize import fields_delta


def close_xyz(a, b, tol):
    return (
        all(
            type(p) is list
            and len(p) == 3
            and all(type(x) in (float, int) and math.isfinite(x) for x in p)
            for p in (a, b)
        )
        and math.dist(a, b) <= tol
    )


def frame_check(expected, actual, tol=0.002):
    """Compare the entire measured subset, not just the edited handles."""
    require(expected.keys() == actual.keys(), "原生对象增删")
    worst = 0.0
    points = 0
    fields = 0
    ports = 0
    for h, r in expected.items():
        got = actual[h]
        require(r.keys() == got.keys(), "回读项缺失 " + h)
        for k, v in r.items():
            if k == "geometry":
                require(v.keys() == got[k].keys(), "坐标不全 " + h)
                for name, pt in v.items():
                    value = got[k][name]
                    require(close_xyz(pt, value, tol), "坐标超差 " + h + "." + name)
                    worst = max(worst, math.dist(pt, value))
                    points += 1
            else:
                require(got[k] == v, "属性、标识或端口变化 " + h + "." + k)
        fields += len(r["fields"])
        ports += len(r["ports"])
    return dict(
        native=len(actual),
        fields=fields,
        points=points,
        port_references=ports,
        max_xyz_mm=round(worst, 7),
        tolerance_mm=tol,
    )


def changes_check(m, plan, want, actual):
    check = frame_check(want, actual)
    intended = {(i["handle"], i["field"]) for i in plan["edits"]}
    changed = {(i["handle"], i["field"]) for i in fields_delta(m["frame"], actual)}
    require(intended == changed, "多改或漏改字段，包括未计划坐标微移")
    report = network(m, plan["zone"], actual)["report"]
    require(
        {k: v for k, v in report.items() if k != "max_checked_gap_mm"}
        == {k: v for k, v in plan["after"].items() if k != "max_checked_gap_mm"},
        "风路或流量不符",
    )
    return dict(checked=check, changed=len(changed), network=report)


def length_check(frame, measured):
    reducers = {h: r for h, r in frame.items() if r["kind"] == "reducer"}
    require(reducers and reducers.keys() == measured.keys(), "缺变径实际长度")
    for h, r in reducers.items():
        g = r["geometry"]
        v = measured[h]
        require(
            type(v) in (int, float) and abs(v - math.dist(g["PT0"], g["PT2"])) <= 0.002,
            "变径长度与端面不符 " + h,
        )
    return measured


def disk_expected(m, plan):
    rows = {}
    for h, r in m["rows"].items():
        vals = [
            r.get(k) for k in ("dxf_class", "layer", "point", "end", "text", "display", "color_index")
        ]
        if h in plan["labels"]:
            delta = plan["labels"][h]
            require(vals[4] == delta["before"], "标注基准已变")
            vals[4] = delta["after"]
        rows[h] = vals
    return rows


def disk_check(m, plan, disk):
    require(
        disk["units"] == "Millimeters"
        and disk["total"] == len(m["rows"])
        and disk["native"] == len(m["frame"])
        and model.fingerprint(disk["layouts"]) == m["meta"]["layout_names_sha256"],
        "单位、计数或布局变化",
    )
    rows = {h: v for h, *v in disk["items"]}
    expect = disk_expected(m, plan)
    require(len(rows) == len(disk["items"]) and rows.keys() == expect.keys(), "顶层句柄增删或重复")
    bad = sorted(h for h, r in rows.items() if r != expect[h])
    require(not bad, "磁盘抽查项越界或漏改 " + str(bad[:8]))
    return dict(
        top_level=len(rows),
        text_changed=sorted(plan["labels"]),
        unplanned_disk_differences=0,
        labels_only_on_disk=True,
        layouts_match=True,
        scope="逐个顶层句柄与可读索引字段，非所有内部几何；专业数据需另外重开复核",
    )


def check_text(m, plan, readings, after):
    expected = {h for h, r in m["rows"].items() if r["kind"] == "text"}
    require(readings.keys() == expected, "文字回读范围有变化")
    for h, got in readings.items():
        row = m["rows"][h]
        text = plan["labels"][h]["after"] if after and h in plan["labels"] else row["text"]
        require(
            got["text"] == text
            and got["layer"] == row["layer"]
            and got["handle"] == h
            and got["object_name"] == "AcDbText"
            and close_xyz(row["point"], got["point"], TOL),
            "文字、位置或图层不符 " + h,
        )
    return len(expected)


def validate_snapshot(m, plan, want, snap, after=True):
    check = (
        changes_check(m, plan, want, snap["frame"])
        if after
        else dict(checked=frame_check(m["frame"], snap["frame"], 0.00001))
    )
    check["labels_read"] = check_text(m, plan, snap["text"], after)
    check["lengths"] = length_check(snap["frame"], snap["lengths"])
    return check


def independent(m, p, frame, other):
    """A separate archived design, never an output file. Includes archival R28."""
    measured = frame_check(frame, other["frame"], TOL)
    lengths = {h: other["rows"][h]["fields"]["R28"] for h, r in frame.items() if r["kind"] == "reducer"}
    length_check(frame, lengths)
    rows = disk_expected(m, p)
    titles = []
    checked = 0
    require(rows.keys() == other["rows"].keys(), "参照句柄不一致")
    for h, vals in disk_expected(other, {"labels": {}}).items():
        if h == "4E":
            titles.append(dict(handle=h, projected=rows[h][4], archive=vals[4]))
            vals = deepcopy(vals)
            vals[4] = rows[h][4]
        require(rows[h] == vals, "可见差异超出标题 " + h)
        checked += 1
    return dict(
        reference=other["source"],
        sha256=other["sha256"],
        measured=measured,
        reducer_R28_mm=lengths,
        disk_items=checked,
        title_exceptions=titles,
        scope="历史样图交叉比对，不是本次写入、重开或系统选择。",
    )
