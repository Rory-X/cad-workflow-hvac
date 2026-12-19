"""Typed, replayable intent. Never derive CAD commands from a property name or a drawing label."""

import math
from typing import Annotated, Literal, Union

from eng import require
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from . import VERSION
from .model import ALIASES, coords, fingerprint, get, handle, load, point_dist


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Airflow(Strict):
    op: Literal["set_flow"]
    flow_m3h: float = Field(gt=0, le=100000)


class Duct(Strict):
    op: Literal["resize_duct"]
    width_mm: int = Field(ge=80, le=4000)
    height_mm: int = Field(ge=80, le=3000)


class Tag(Strict):
    op: Literal["rename_fcu"]
    tag: str = Field(pattern=r"^[a-zA-Z0-9一-龥][a-zA-Z0-9一-龥_.-]{0,31}$")


class Pipe(Strict):
    op: Literal["set_dn"]
    dn: int = Field(ge=10, le=1200)


class Move(Strict):
    op: Literal["move_xy"]
    dx_mm: float = Field(ge=-50000, le=50000)
    dy_mm: float = Field(ge=-50000, le=50000)


class Label(Strict):
    op: Literal["set_text"]
    text: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9一-龥 _./×+：、，（）-]+$")


Action = Annotated[Union[Airflow, Duct, Tag, Pipe, Move, Label], Field(discriminator="op")]
validate = TypeAdapter(Action)


def action(value):
    return validate.validate_python(value).model_dump()


def delta(old, new):
    a, b = old["rows"], new["rows"]
    common = a.keys() & b.keys()
    groups = {}
    partial = []
    for h in sorted(common, key=lambda x: int(x, 16)):
        x, y = a[h], b[h]
        changed = [
            k
            for k in ("dxf_class", "layer", "point", "end", "text", "display", "color_index")
            if x.get(k) != y.get(k)
        ]
        if x["native_record"] or y["native_record"]:
            if all("fields" in row for row in (x, y)):
                for name in ["fields", "geometry", "ports"]:
                    v, u = x.get(name, {}), y.get(name, {})
                    changed += [
                        name + "." + f for f in sorted(v.keys() | u.keys()) if v.get(f) != u.get(f)
                    ]
            else:
                partial.append(h)
        if changed:
            groups[h] = changed
    return dict(
        added=sorted(b.keys() - a.keys()),
        removed=sorted(a.keys() - b.keys()),
        changed=groups,
        no_native_fields=partial,
        layouts_match=old["meta"]["layout_names_sha256"] == new["meta"]["layout_names_sha256"],
        units_match=old["meta"]["units"] == new["meta"]["units"],
    )


def compare(source, candidate, allowed_handles, source_sha256, candidate_sha256):
    require(type(allowed_handles) is list and len(allowed_handles) <= 128, "最多 128 个允许变化的句柄")
    allow = set(handle(h) for h in allowed_handles)
    require(len(allow) == len(allowed_handles), "白名单重复")
    a = load(source, source_sha256)
    b = load(candidate, candidate_sha256)
    require(allow <= a["rows"].keys(), "允许集须属于原图")
    d = delta(a, b)
    actual = set(d["changed"])
    unexpected = sorted(actual - allow)
    missing = sorted(allow - actual)
    return dict(
        source_sha256=source_sha256,
        candidate_sha256=candidate_sha256,
        changed_count=len(actual),
        changes={h: d["changed"][h] for h in list(d["changed"])[:48]},
        unexpected_count=len(unexpected),
        unexpected=unexpected[:48],
        unchanged_requested=missing,
        added_count=len(d["added"]),
        removed_count=len(d["removed"]),
        added=d["added"][:48],
        removed=d["removed"][:48],
        layout_names_match=d["layouts_match"],
        units_match=d["units_match"],
        native_unchecked=len(d["no_native_fields"]),
        observed_scope_matches=not (
            d["no_native_fields"]
            or unexpected
            or missing
            or d["added"]
            or d["removed"]
            or not d["layouts_match"]
            or not d["units_match"]
        ),
        scope="须是同源副本。按句柄比较顶层类、层、颜色索引、可见文本及已提取几何；仅双方有同指纹证据时比较专业字段，未覆盖块内、布局内容或全部属性。示例最多 48 项。",
    )


def _checked(m, h, a):
    r = get(m, h)
    kind = r["kind"]
    op = a["op"]
    edits = []
    notes = []
    barriers = []
    backend = "plan_only"
    rows = m["rows"]
    alias = m["alias"]
    tracked = alias is not None

    def add(key, field, old, new):
        if old != new:
            edits.append(dict(handle=key, field=field, before=old, after=new))

    def allow_native():
        return (
            "t30_isolated"
            if alias in ("s1-a", "s1-b", "air-a", "air-b", "hydro", "west", "gz-5f-h09", "gz-5f-h10")
            else "plan_only"
        )

    if op == "set_text":
        require(
            kind == "text" and a["text"].strip() and len(r.get("text", "")) <= 256,
            "只支持普通短单行文字，非块属性或原生标签",
        )
        add(h, "text", r["text"], a["text"])
        backend = "core_copy" if alias in ("demo-a", "demo-b") else allow_native()
        notes.append("只改显示文字，非设备或系统参数；检查引线、重叠及图表同步。")
    elif op == "move_xy":
        require(
            kind
            in (
                "fcu",
                "terminal",
                "line",
                "text",
                "circle",
                "block",
                "duct",
                "pipe",
                "flange",
                "reducer",
                "tee",
                "elbow",
                "flex",
                "pipe_fitting",
            )
            and coords(r)
            and m["meta"]["units"] == "Millimeters",
            "未验证对象几何或毫米单位",
        )
        dx, dy = a["dx_mm"], a["dy_mm"]
        require(0.01 <= math.hypot(dx, dy) <= 50000, "位移超界或为零")

        def move(p):
            return [round(p[0] + dx, 6), round(p[1] + dy, 6), p[2]]

        for k in ["point", "end"]:
            if k in r:
                add(h, k, r[k], move(r[k]))
        for k, p in r.get("geometry", {}).items():
            add(h, "geometry." + k, p, move(p))
        if kind in ("text", "line") and alias in ("demo-a", "demo-b"):
            backend = "core_copy"
        elif kind == "terminal" and r.get("duct_path"):
            leaf = rows[r["duct_path"][-1]]["geometry"]
            p = move(r["geometry"]["PT0"])
            dist = point_dist(p[:2], leaf["START"][:2], leaf["END"][:2])
            notes.append(f"末段平面距离 {dist:.3f} mm；必须复查实际末端关系。")
            if dist >= 0.5:
                barriers.append("当前末段不能覆盖新位置，需重新接支管")
        elif kind == "fcu":
            barriers.append("设备位移需分别复接供水、回水和送风；没有自动修复端口")
        elif r["native_record"]:
            barriers.append("管件位移会影响实际连接；未实施伸缩、变径或相邻件重建")
        notes.append("仅 XY 平移，标高不变；不作碰撞、吊顶或检修放行。")
    elif op == "rename_fcu":
        require(kind == "fcu" and r.get("name"), "只支持有实测代号的盘管")
        require(
            not any(
                k != h
                and t["kind"] == "fcu"
                and str(t.get("name", "")).casefold() == a["tag"].casefold()
                for k, t in rows.items()
            ),
            "设备代号冲突",
        )
        add(h, "fields.S5", r["name"], a["tag"])
        backend = allow_native()
        notes.append("只改样件代号，不能当型号选定；图中普通标签和设备表需另同步。")
    elif op == "set_flow":
        require(kind in ("terminal", "duct") and "flow_m3h" in r, "需有风量证据的末端或独立直管")
        require(
            kind == "terminal" or (not r.get("neighbors") and alias in ("s1-a", "s1-b")),
            "已接网的直管不能孤立改量；从分风末端改，自动追溯上游",
        )
        new = a["flow_m3h"]
        require(round(new, 4) == new, "风量最多 4 位小数")
        change = new - r["flow_m3h"]
        add(h, "fields.R27", r["flow_m3h"], new)
        if kind == "terminal":
            route = r.get("duct_path")
            require(route and len(route) <= 64, "没有已核实末端路径")
            for k in route:
                t = rows[k]
                q = t["flow_m3h"]
                q2 = round(q + change, 6)
                require(0 < q2 <= 100000, "关联直管风量超界")
                add(k, "fields.R27", q, q2)
            for k in route:
                after = sum(
                    new if term == h else rows[term]["flow_m3h"]
                    for term, (_, steps) in m["paths"].items()
                    if k in steps
                )
                require(abs(rows[k]["flow_m3h"] + change - after) < 1e-5, "上游复算不守恒")
            notes.append("按已登记末端路径累计，仅改接口风量；尺寸、机组能力、静压、噪声及标注另核。")
        else:
            notes.append("单根隔离管试改，不代表分区平衡。")
        backend = allow_native()
    elif op == "resize_duct":
        require(kind == "duct" and "width_mm" in r, "需有断面证据的直管")
        add(h, "fields.R2", r["width_mm"], a["width_mm"])
        add(h, "fields.R3", r["height_mm"], a["height_mm"])
        if alias in ("s1-a", "s1-b") and a["height_mm"] == r["height_mm"] and not r.get("neighbors"):
            backend = allow_native()
        else:
            barriers.append("连网风管改径需重配相邻法兰、变径及连接；本版仅独立样段支持改宽")
    elif op == "set_dn":
        require(kind == "pipe" and "dn" in r, "需有实测 DN 的水管")
        add(h, "fields.DNDIAMETER", r["dn"], a["dn"])
        barriers.append("需水力复算、供回配对与接头适配；不孤立写水管公称直径")
    require(edits, "输入与原值相同或改动低于分辨率")
    if not tracked:
        barriers.append("未登记项目：仅预览，禁止自动送入 CAD")
    if backend == "plan_only" and not barriers:
        barriers.append("此对象与动作组合尚未开放 DWG 写入")
    if backend == "t30_isolated":
        notes.append(
            "新桌面写入适配器处于受控试验；只在零文档的专用天正会话使用，不能修改现有打开的图。"
        )
    direct = sorted({v["handle"] for v in edits})
    affected = sorted({e["handle"] for k in direct for e in rows[k].get("neighbors", [])} - set(direct))
    vel = []
    for k in direct:
        z = rows[k]
        if z["kind"] != "duct":
            continue
        cfg = dict(z["fields"])
        cfg.update({e["field"].split(".")[-1]: e["after"] for e in edits if e["handle"] == k})
        v = cfg["R27"] * 1e6 / (3600 * cfg["R2"] * cfg["R3"])
        vel.append(dict(handle=k, velocity_ms=round(v, 4), over_trial_5_ms=v > 5))
    reconnect = []
    if kind == "fcu" and op == "move_xy":
        for port, k in sorted(r.get("ports", {}).items()):
            target = rows[k]
            geometry = target.get("geometry", {})
            step = dict(
                port=port,
                neighbor=k,
                service={"2": "supply", "3": "return", "4": "air"}.get(port, "unknown"),
                action="review",
            )
            if port in r.get("water_port_mm", {}):
                old = r["water_port_mm"][port]
                end = move(old)
                pair = [geometry["lo"], geometry["hi"]]
                require(old in pair, "水端坐标不属于对应管段")
                anchor = pair[1 - pair.index(old)]
                u = [a - b for a, b in zip(old, anchor)]
                v = [a - b for a, b in zip(end, anchor)]
                axial = sum(abs(x) > 0.001 for x in v) == 1
                dot = sum(x * y for x, y in zip(u, v))
                action = (
                    "retrace_crossed_anchor"
                    if dot <= 0
                    else ("resize_candidate" if axial else "reroute_offset")
                )
                step.update(
                    before_port_mm=old,
                    projected_port_mm=end,
                    fixed_neighbor_end_mm=anchor,
                    original_span_mm=round(math.dist(old, anchor), 4),
                    straight_distance_mm=round(math.dist(end, anchor), 4),
                    action=action,
                )
                if dot <= 0:
                    barriers.append("平移越过或到达 " + k + " 的另一端，不可直接伸缩原管")
            elif port == "4":
                step.update(
                    action="reconnect_air_chain",
                    adjacent_geometry_mm=geometry,
                    delta_mm=[a["dx_mm"], a["dy_mm"], 0],
                    scope="显示风侧相邻件几何，不把法兰基点当设备端口",
                )
            reconnect.append(step)
    return dict(
        backend=backend,
        reconnection_review=reconnect,
        changes=edits,
        write_handles=direct,
        review_handles=affected,
        protected_top_count=len(rows) - len(direct),
        velocity_screen=vel,
        blocking=barriers,
        notes=notes,
    )


def preview(source, expected_sha256, handle_id, change):
    h = handle(handle_id)
    a = action(change)
    m = load(source, expected_sha256)
    obj = get(m, h)
    result = _checked(m, h, a)
    intent = dict(
        version=VERSION,
        source=source,
        source_sha256=m["sha256"],
        handle=h,
        object_sha256=fingerprint(obj),
        change=a,
    )
    if source not in ALIASES and result["backend"] != "plan_only":
        result.update(backend="plan_only", blocking=["未授权任意路径写入，不能通过相同哈希自动提权"])
    plan = dict(
        **intent,
        **result,
        reviewed_class=obj["dxf_class"],
        layer=obj["layer"],
        engineering_clearance=False,
        executed=False,
    )
    return dict(**plan, plan_sha256=fingerprint(plan))
