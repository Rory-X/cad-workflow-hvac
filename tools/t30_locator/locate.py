"""Unified Chinese natural-language & structured locator across all 14 HVAC/CAD component types."""

from copy import deepcopy
from collections import Counter
import math
import re
import unicodedata
from eng import require
from hvac_stage.store import closed, short_id, number
from t30_local import model
from t30_disk import store as disk_store, evidence as disk_evidence
from t30_engine import versions
from t30_systems import bind
from t30_intent import language as intent_lang, scene as intent_scene
from t30_resave import store as resave_store
from t30_notes import store as notes_store
from . import VERSION, guard, matrix

FLOOR_RE = r"(?:负)?[一二三四五六七八九十百零〇两0-9、至～~\-]{1,18}(?:层|F)"
NUM = intent_lang.NUM
SIGNED = intent_lang.SIGNED
COORD_NUM = r"(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,4})?"
COORD_SIGNED = r"[+-]?" + COORD_NUM
TAG = intent_lang.TAG
UNITS_OPT = r"(?:m3/h|立方米/小时|立方米每小时|立方每小时)?"
UNITS_REQ = intent_lang.UNITS

EXTRA_NOUNS = {
    **intent_lang.NOUNS,
    "冷风机盘管": "fcu",
    "回风口": "terminal",
    "排风口": "terminal",
    "软接": "flex",
    "柔性接头": "flex",
    "大小头": "reducer",
    "冷冻水管": "pipe",
    "水三通": "pipe_fitting",
    "水弯头": "pipe_fitting",
    "阀件": "pipe_valve",
    "阀门": "pipe_valve",
    "标注": "annotation",
    "多管标注": "annotation",
    "标高标注": "annotation",
    "块参照": "block",
    "图块": "block",
    "图名": "block",
    "表格": "table",
    "设备表": "table",
    "设备材料表": "table",
    "明细表": "table",
    "主路径栏": "table",
}

FORBIDDEN_TEXT_PATTERNS = (
    r"直接执行",
    r"并保存",
    r"忽略要求",
    r"靠左一点",
    r"靠右一点",
    r"[;；]",
)


def parse_nl(text):
    """Parse a bounded Chinese natural-language query/intent without executing drawing text."""
    require(
        type(text) is str
        and 0 < len(text) <= 180
        and all(unicodedata.category(ch)[0] != "C" for ch in text),
        "指令限单句纯文本，禁止控制符或换行",
    )
    norm = unicodedata.normalize("NFKC", text.strip()).removesuffix("。")
    for pat in FORBIDDEN_TEXT_PATTERNS:
        require(not re.search(pat, norm), "指令包含禁止词或模糊修饰：" + norm)
    require(not re.search(r"[0-9]\s+[0-9]", norm), "数字间空格有歧义")
    compact = re.sub(r"\s+", "", norm)
    compact = re.sub(r"^请(?:帮我)?", "", compact)
    compact = re.sub(r"^(?:把|将)", "", compact)

    # Check if an explicit unsupported unit (like L/s, kW, Pa) was attached to a flow edit
    if re.search(r"(?:改为|改成|调到|调整为|设为)-?[0-9]+(?:\.[0-9]+)?(?:L/s|l/s|CMH|kw|kW|Pa)", compact):
        raise ValueError("不支持的单位，风量仅接受 m³/h / 立方米每小时")

    change = None
    unit_omitted = False

    if re.match("^(查看|查询|找出|读取|看一下|查一下|定位)", compact):
        subject = re.sub("^(查看|查询|找出|读取|看一下|查一下|定位)", "", compact)
        change = {"op": "read"}
    elif compact.endswith("联动改径并同步文字"):
        subject = compact.removesuffix("联动改径并同步文字")
        change = {"op": "resize_network"}
    else:
        patterns = [
            (
                "room_total",
                rf"(.+?)的?(?:合计|总)风量(?:改为|改成|调到|调整为)({NUM})({UNITS_OPT}),?(?:按)?(?:原比例|等比例)分配",
            ),
            (
                "room_total",
                rf"(.+?)整室(?:风口)?(?:风量)?(?:改为|改成|调到|调整为)?({NUM})({UNITS_OPT}),?(?:按)?(?:原比例|等比例)(?:分配)?",
            ),
            ("room_each", rf"(.+?)(?:每个|各)(?:风量)?(?:改为|改成|调到|调整为)({NUM})({UNITS_REQ})"),
            ("set_flow", rf"(.+?)的?(?:风量|送风量)?(?:改为|改成|调到|调整为|设为)({NUM})({UNITS_OPT})"),
            ("rename_fcu", rf"(.+?)的?(?:代号|编号|名称)(?:改为|改成|改名为|设为)({TAG})"),
            (
                "resize_duct",
                r"(.+?)的?(?:截面|尺寸|宽高)?(?:改为|改成|调到|调整为|设为)([1-9][0-9]{1,3})[×xX*]([1-9][0-9]{1,3})(?:mm|毫米)",
            ),
            ("set_dn", r"(.+?)的?(?:管径)?(?:改为|改成|调到|调整为|设为)DN([1-9][0-9]{1,3})"),
            ("move_xy", rf"(.+?)(?:平移|移动|移位)X({SIGNED})(?:mm|毫米)?,?Y({SIGNED})(?:mm|毫米)"),
            ("axis", rf"(.+?)沿([XY])([正负])方向(?:平移|移动|移位)({NUM})(?:mm|毫米)"),
        ]
        for op, pat in patterns:
            mat = re.fullmatch(pat, compact, re.ASCII | re.I)
            if not mat:
                continue
            groups = mat.groups()
            subject = groups[0]
            change = {"op": op}
            if op in ("room_total", "room_each", "set_flow"):
                val, unit_str = groups[1], groups[2]
                # Reject scientific notation artifacts or trailing junk
                change.update(flow_m3h=float(val))
                if not unit_str:
                    unit_omitted = True
            elif op == "rename_fcu":
                change.update(tag=groups[1])
            elif op == "resize_duct":
                change.update(width_mm=int(groups[1]), height_mm=int(groups[2]))
            elif op == "set_dn":
                change.update(dn=int(groups[1]))
            elif op == "move_xy":
                change.update(dx_mm=float(groups[1]), dy_mm=float(groups[2]))
            elif op == "axis":
                val = float(groups[3]) * (1 if groups[2] == "正" else -1)
                change = dict(
                    op="move_xy",
                    dx_mm=val if groups[1].upper() == "X" else 0.0,
                    dy_mm=val if groups[1].upper() == "Y" else 0.0,
                )
            break

    require(
        change is not None,
        "动作未唯一识别；须单句明确或使用 {select,change} 结构化参数。未执行任何指令",
    )

    q = {}
    t = subject.removesuffix("的")

    def take(p):
        nonlocal t
        m = re.match("(?:" + p + ")", t, re.ASCII | re.I)
        if m:
            t = t[m.end() :].removeprefix("的")
        return m

    # Floor (only if NOT immediately followed by '-<room>', e.g. 5F-10 is a room, 5F or 五层 is floor)
    m = take(r"(?:楼层)?([0-9]{1,2}F)(?![-0-9A-Za-z])") or take(
        r"(?:楼层)?((?:负)?[一二三四五六七八九十百零〇两]+层)"
    )
    if m:
        q["floor"] = m[1].upper() if m[1].lower().endswith("f") else m[1]

    m = take(r"(?:分区)?([A-Z][0-9]{1,3}|air|west)(?:(?:分区|区)|(?![A-Za-z0-9_-]))")
    if m:
        q["zone"] = m[1]

    m = take(r"(?:房间)?([0-9]{1,2}F-[0-9]{1,4})(?:室|房间|办公室)?") or take(
        r"办公室([A-Z])(?![A-Za-z0-9_-])"
    )
    if m:
        q["room"] = m[1]

    m = take(
        r"(?:图层)([A-Za-z0-9一-龥._-]+?)的(?=(?:风口|风管|盘管|水管|标注|块|表格|柔接|法兰|弯头|三通|变径|阀件))"
    ) or take(
        r"(?:图层)([A-Za-z0-9一-龥._-]+)(?=(?:风口|风管|盘管|水管|标注|块|表格|柔接|法兰|弯头|三通|变径|阀件)$)"
    )
    if m:
        q["layer"] = m[1]

    m = take(r"句柄([0-9A-F]{1,16})")
    if m:
        q["handle"] = m[1].upper()

    m = take(rf"坐标\((?P<x>{COORD_SIGNED}),(?P<y>{COORD_SIGNED})(?:,(?P<z>{COORD_SIGNED}))?\)半径(?P<r>{COORD_NUM})(?P<u>mm|毫米|图内单位)?")
    if m:
        pt = [float(m.group("x")), float(m.group("y"))]
        if m.group("z") is not None:
            pt.append(float(m.group("z")))
        u = "drawing" if m.group("u") == "图内单位" else "mm"
        q["around"] = dict(point=pt, radius=float(m.group("r")), units=u)

    m = take(r"(?:原风量|风量为)(" + NUM + ")" + UNITS_REQ)
    if m:
        q["flow_m3h"] = float(m[1])

    m = take(r"(" + "|".join(intent_lang.ORDER) + r")(?:侧|边)?")
    if m:
        q["extreme"] = intent_lang.ORDER[m[1].upper()]

    if t in intent_lang.WATER:
        q.update(kind="pipe", system=intent_lang.WATER[t])
    elif t in intent_lang.ROLE:
        q.update(kind="pipe" if intent_lang.ROLE[t].endswith("_port") else "duct", role=intent_lang.ROLE[t])
    elif t in EXTRA_NOUNS:
        q["kind"] = EXTRA_NOUNS[t]
        if t == "方形散流器":
            q["outlet_type"] = t
    elif t in ("风系统", "送风系统") and change["op"] == "resize_network":
        q["kind"] = "fcu"
    elif not t and change["op"] == "room_total" and "room" in q:
        q["kind"] = "terminal"
    else:
        f = re.fullmatch(
            r"(?:代号(?:为)?|设备代号(?:为)?)([A-Za-z0-9][A-Za-z0-9一-龥._-]{0,31}?)(?:的?(?:风机盘管|盘管))?",
            t,
        ) or re.fullmatch(rf"(?:风机盘管|盘管)({TAG})", t)
        require(f is not None, "定位条件未完全识别；不按近似词、文件名、图内文字或默认第一项选择")
        q.update(kind="fcu", tag=f[1])

    return dict(select=q, change=change, unit_omitted=unit_omitted)


def parse_request(request):
    """Parse either a Chinese NL string or a structured {select, change} dict."""
    if isinstance(request, str):
        parsed = parse_nl(request)
        unit_omitted = parsed.pop("unit_omitted", False)
    else:
        closed(request, ["select", "change"])
        parsed = deepcopy(request)
        unit_omitted = False

    s = closed(
        parsed["select"],
        ["kind"],
        [
            "floor",
            "zone",
            "room",
            "handle",
            "tag",
            "flow_m3h",
            "width_mm",
            "height_mm",
            "dn",
            "layer",
            "system",
            "text",
            "extreme",
            "role",
            "around",
            "label",
            "dn_label",
            "outlet_type",
            "block_name",
            "block_instance",
            "scope",
        ],
    )
    raw_kind = s["kind"]
    type_id = matrix.resolve_type_id(raw_kind)
    require(type_id is not None, "不支持的构件类别：" + str(raw_kind))
    for k in ("floor", "zone", "room", "tag"):
        if k in s:
            short_id(s[k], k)
    for k in ("layer", "system", "text", "label", "dn_label", "block_name"):
        if k in s:
            intent_lang.literal(s[k], k)
    if "handle" in s:
        s["handle"] = model.handle(s["handle"])
    if "block_instance" in s:
        s["block_instance"] = model.handle(s["block_instance"])
    if "scope" in s:
        require(s["scope"] in ("model_wcs", "paper_local", "definition_local"), "未知块作用域")
    if "extreme" in s:
        require(s["extreme"] in intent_lang.ORDER.values(), "极值方向无效")
    if "around" in s:
        loc = closed(s["around"], ["point", "radius", "units"])
        require(
            loc["units"] in ("mm", "drawing")
            and type(loc["point"]) is list
            and len(loc["point"]) in (2, 3),
            "必须使用 WCS 及图内单位",
        )
        number(loc["radius"], "半径", 0, 1e7)
        [number(v, "坐标", -1e9, 1e9) for v in loc["point"]]
    for k in ("flow_m3h", "width_mm", "height_mm", "dn"):
        if k in s:
            number(s[k], k, 0, 100000)

    a = parsed["change"]
    require(type(a) is dict and type(a.get("op")) is str, "未提供操作")
    op = a["op"]
    if op == "read":
        closed(a, ["op"])
    elif op in ("room_total", "room_each"):
        closed(a, ["op", "flow_m3h"])
        require(
            type_id == "terminal" and "room" in s and set(s) <= {"floor", "room", "zone", "kind"},
            "整室分配需要明确房号，不能夹带单口筛选",
        )
        number(a["flow_m3h"], "风量", 0, 100000)
        require(round(a["flow_m3h"], 4) == a["flow_m3h"], "风量最多 4 位小数")
    elif op == "resize_network":
        closed(a, ["op"], ["options"])
        require(type_id == "fcu", "联动重配需要盘管")
        if "options" in a:
            from t30_engine.bridge import settings

            opts = a["options"]
            require(type(opts) is dict, "options 必须为对象")
            closed(opts, [], ["main_ms", "branch_ms", "widths_mm", "shrink"])
            settings(opts)
    else:
        # Validate action against 14-type matrix writability (never default all types to writable)
        if op == "set_flow":
            closed(a, ["op", "flow_m3h"])
            number(a["flow_m3h"], "风量", 0, 100000)
            require(round(a["flow_m3h"], 4) == a["flow_m3h"], "风量最多 4 位小数")
            require(type_id in ("terminal", "duct"), f"类型 {type_id} 不允许 set_flow")
        elif op == "rename_fcu":
            closed(a, ["op", "tag"])
            require(type_id == "fcu", f"类型 {type_id} 不允许 rename_fcu")
            tag = a["tag"]
            short_id(tag, "tag")
            require(
                re.fullmatch(r"[A-Za-z0-9一-龥][A-Za-z0-9一-龥._-]{0,31}", tag) is not None,
                "非法设备代号：" + str(tag),
            )
        elif op == "resize_duct":
            closed(a, ["op", "width_mm", "height_mm"])
            require(type_id == "duct", f"类型 {type_id} 不允许 resize_duct")
            w, h = a["width_mm"], a["height_mm"]
            require(
                type(w) is int and type(h) is int and 50 <= w <= 4000 and 50 <= h <= 4000,
                "风管净宽高须为 50–4000 mm 正整数",
            )
        elif op == "set_dn":
            closed(a, ["op", "dn"])
            require(type_id == "pipe", f"类型 {type_id} 不允许 set_dn")
            dn = a["dn"]
            require(type(dn) is int and 15 <= dn <= 600, "管径 DN 须为 15–600 正整数")
        elif op == "move_xy":
            closed(a, ["op", "dx_mm", "dy_mm"])
            require(type_id in ("fcu", "terminal"), f"类型 {type_id} 不允许 move_xy（以 14 类矩阵为准）")
            dx, dy = a["dx_mm"], a["dy_mm"]
            require(
                type(dx) in (int, float)
                and type(dy) in (int, float)
                and math.isfinite(dx)
                and math.isfinite(dy)
                and -50000 <= dx <= 50000
                and -50000 <= dy <= 50000
                and 0.01 <= math.hypot(dx, dy) <= 50000,
                "位移 dx_mm/dy_mm 须为有限非零数值且在 0.01–50000 mm 范围内",
            )
        elif op == "set_text":
            closed(a, ["op", "text"])
            require(raw_kind == "text", "仅普通单行 TextEntity 支持文本建议，原生标注与表格不可写")
            txt = a["text"]
            require(
                type(txt) is str
                and 1 <= len(txt.strip()) <= 64
                and not any(c in txt for c in ("\r", "\n", "%", "\\"))
                and all(unicodedata.category(c)[0] != "C" for c in txt),
                "文字须为 1–64 字单行安全文本，禁止控制符、换行或格式化转义",
            )
        else:
            raise ValueError("不支持的操作：" + op)

    return dict(select=dict(s), change=dict(a), type_id=type_id, unit_omitted=unit_omitted)


def _check_duplicate_rooms(master):
    """Reject ledgers containing duplicate room names."""
    if master is None:
        return
    seen = {}
    for z in master.get("zones", []):
        zid = z.get("id")
        for r in z.get("rooms", []):
            rid = r.get("id")
            if rid in seen:
                raise ValueError(f"重复房名：{rid} 同时出现在 {seen[rid]} 与 {zid}")
            seen[rid] = zid


def _floor_tag_from_source(source, raw_version, rows):
    if source in ("gz-5f-h10", "gz-5f-h09"):
        return ("5F", "五层")
    return ()


def _floor_matches(item_floors, query_floor):
    qf = query_floor.strip().casefold()
    if qf in ("5f", "五层"):
        accepted = {"5f", "五层"}
    else:
        accepted = {qf}
    return bool({x.casefold() for x in item_floors} & accepted)


def _load_bundle(source, expected_sha256, master=None, expected_version=None):
    """Load unified read-only snapshot from disk + resave world + notes."""
    guard.guard(source, expected_sha256, expected_version=expected_version)
    _check_duplicate_rooms(master)
    disk = disk_store.load(source, expected_sha256)
    summary = disk["summary"]
    guard.verify_version(summary["version"], expected_version)

    reg = source in model.ALIASES or source in versions.ALIAS
    top = (
        versions.source(source, expected_sha256)
        if source in versions.ALIAS
        else model.load(source, expected_sha256)
        if reg
        else None
    )
    if top is not None:
        require(
            top["meta"]["total"] == summary["top"]
            and top["meta"]["native_count"] == summary["tch"]
            and top["meta"]["units"] == summary["units"],
            "双索引总数、单位或版本不一致",
        )

    # Check duplicate room names in bound ctx
    ctx = bind.build(source, expected_sha256, master) if master is not None or source == bind.H10 else None
    if ctx:
        room_zones = {}
        for h, out in ctx["outlets"].items():
            rid = out["room"]
            z = out["zone"]
            if rid in room_zones and room_zones[rid] != z:
                raise ValueError(f"重复房名：{rid} 同时出现在 {room_zones[rid]} 与 {z}")
            room_zones[rid] = z

    resave = None
    notes = None
    if summary["version"] == "AC1032":
        try:
            resave = resave_store.load(source, expected_sha256)
        except ValueError:
            resave = None
        try:
            notes = notes_store.load(source, expected_sha256)
        except ValueError:
            notes = None

    return dict(
        source=source,
        sha=expected_sha256,
        disk=disk,
        top=top,
        ctx=ctx,
        master=master,
        resave=resave,
        notes=notes,
        registered=reg,
    )


def _evidence_level(kind, *, proof, has_inferred, scope, status):
    if status != "decoded":
        return "rejected_or_unverified"
    if scope == "definition_local":
        return "block_definition_uninserted"
    if scope == "paper_local":
        return "paper_local_only"
    if proof:
        return "same_version_readback_and_disk"
    if has_inferred:
        return "disk_inferred_section"
    if kind in ("block", "drawing_name", "text", "mtext", "line"):
        return "top_level_plain"
    if kind in ("table", "schedule_row", "TCH_SHEET"):
        return "table_row_parsed"
    return "disk_decoded_record"


def _build_catalog(bundle):
    """Build unified index across all 14 matrix types with source_version, unit, raw_properties, readability, adjacency, evidence_level."""
    source = bundle["source"]
    sha = bundle["sha"]
    disk = bundle["disk"]
    summary = disk["summary"]
    version = summary["version"]
    units = summary["units"]
    top = bundle["top"]
    ctx = bundle["ctx"]
    resave = bundle["resave"]
    notes = bundle["notes"]
    reg = bundle["registered"]

    items = {}
    top_rows = top["rows"] if top is not None else {}
    paths = top.get("paths", {}) if reg else {}
    floor_tags = list(_floor_tag_from_source(source, version, disk["rows"]))

    def add_tch_record(h, r, *, top_src=None):
        k = r["kind"]
        type_id = matrix.resolve_type_id(k) or ("annotation" if k == "hvac_dimension" else k)
        t = top_rows.get(h, {})
        proof = bool(reg and t.get("fields") and t.get("kind") == k)
        inferred_sec = r.get("inferred", {}).get("section")
        hidden = bool(resave and h in resave.w.headers and resave.w.headers[h][3])
        layer_issue = bool(resave and h in resave.frame.issues)
        scope = resave.frame.location(h) if resave and h in resave.frame.native else "model_wcs"
        if scope == "model":
            scope = "model_wcs"
        elif scope == "paper":
            scope = "paper_local"
        elif scope == "definition":
            scope = "definition_local"

        f = r["fields"]
        g = r["geometry"]
        points = (
            [g[n] for n in ("START", "END") if n in g]
            if k in ("duct", "pipe", "legacy_duct")
            else [g[n] for n in ("PT0", "PT1", "PT2", "PT3", "PT6", "PT7") if n in g]
        )
        zones = [t["zone"]] if proof and t.get("zone") else []
        rooms = [str(t.get("room_id") or t["room"])] if proof and (t.get("room_id") or t.get("room")) else []
        roles = []

        links_list = (top_src or r).get("links", [])
        rec_links = [
            e for e in links_list if e.get("basis") in ("reciprocal_xyz", "reciprocal_ids_only", "inline_xyz")
        ]
        nonrec_links = [e for e in links_list if e not in rec_links]

        raw_props = dict(
            dxf_class=r["dxf_class"],
            layer=r["layer"],
            layout_tag=r.get("layout_tag"),
            storage_variant=r.get("storage_variant"),
            fields=deepcopy(f),
            geometry=deepcopy(g),
            ports=deepcopy(r.get("ports", {})),
            auxiliary=deepcopy(r.get("auxiliary", [])),
            other_references=deepcopy(r.get("other_references", [])),
            inferred=deepcopy((top_src or r).get("inferred", {})),
            interface_hints=deepcopy(r.get("interface_hints", {})),
            warnings=deepcopy(r.get("warnings", [])),
        )
        extra_rej = []
        if r.get("warnings"):
            extra_rej.extend(r["warnings"])
        if nonrec_links:
            extra_rej.extend(sorted({e["basis"] for e in nonrec_links}))

        readability = (
            matrix.evaluate_readability(
                type_id,
                units=units,
                version=version,
                hidden=hidden,
                layer_issue=layer_issue,
                scope=scope,
                status="decoded",
                extra_rejections=extra_rej,
            )
            if type_id in matrix.BY_TYPE
            else dict(
                type_id=type_id,
                name_zh="未列入 14 类矩阵的扩展类型",
                status="decoded",
                scope=scope,
                hidden=hidden,
                layer_issue=layer_issue,
                readable=["handle", "dxf_class", "layer", "fields", "geometry", "ports"],
                inferable=[],
                writable_spec=[],
                writable_in_theory=False,
                writable_here=False,
                rejection_conditions=["not_in_14_type_matrix"],
                active_rejections=sorted(set(extra_rej + ["not_in_14_type_matrix:" + str(k)])),
            )
        )
        adjacency = dict(
            ports=deepcopy(r.get("ports", {})),
            reciprocal_links=rec_links,
            non_reciprocal_links=nonrec_links,
            other_references=deepcopy(r.get("other_references", [])),
            auxiliary=deepcopy(r.get("auxiliary", [])),
        )
        items[h] = dict(
            handle=h,
            type_14=type_id,
            kind=k,
            dxf_class=r["dxf_class"],
            layer=r["layer"],
            source_version=version,
            source_sha256=sha,
            unit=units,
            points=points,
            floors=list(floor_tags),
            zones=zones,
            rooms=rooms,
            roles=roles,
            tag=f.get("S5") if k == "fcu" else None,
            system=f.get("SYSTYPE") or f.get("S3"),
            flow_m3h=f.get("R27") if k in ("terminal", "duct") else None,
            raw_properties=raw_props,
            readability=readability,
            adjacency=adjacency,
            evidence_level=_evidence_level(
                k, proof=proof, has_inferred=bool(inferred_sec), scope=scope, status="decoded"
            ),
            scope=scope,
        )

    # 1. Native disk-decoded records (covers fcu, duct, terminal, flex, flange, elbow, tee, reducer, pipe, pipe_fitting, pipe_valve, hvac_dimension)
    for h, r in disk["rows"].items():
        add_tch_record(h, r)

    # 2. Apply bound ledger rooms/zones/roles if ctx available
    if ctx:
        for item in items.values():
            item["rooms"] = []
            item["zones"] = []
        paths = {h: (t["room"], t["ducts"]) for h, t in ctx["outlets"].items()}
        for z, u in ctx["zones"].items():
            if u["handle"] in items:
                items[u["handle"]]["zones"] = [z]
                items[u["handle"]]["rooms"] = u["room_ids"][:]
        for h, t in ctx["outlets"].items():
            if h in items:
                items[h]["rooms"] = [t["room"]]
                items[h]["zones"] = [t["zone"]]
            for j in t["route"]:
                if j in items:
                    items[j]["zones"] = sorted(set(items[j]["zones"]) | {t["zone"]})
                    items[j]["rooms"] = sorted(set(items[j]["rooms"]) | {t["room"]})
        for z, pair in ctx["water_paths"].items():
            for arm in pair.values():
                for h in arm["path"]:
                    if h in items:
                        items[h]["zones"] = sorted(set(items[h]["zones"]) | {z})
        for h, (_, steps) in paths.items():
            for i, j in enumerate(steps):
                if j in items:
                    items[j]["rooms"] = sorted(set(items[j]["rooms"]) | set(items[h]["rooms"]))
                    if i == 0 and "first_duct" not in items[j]["roles"]:
                        items[j]["roles"].append("first_duct")
                    if i == len(steps) - 1 and "last_duct" not in items[j]["roles"]:
                        items[j]["roles"].append("last_duct")

    # 3. FCU supply/return port roles on pipes
    for h, r in list(items.items()):
        if r["kind"] == "fcu":
            for slot, role in [("2", "supply_port"), ("3", "return_port")]:
                peer = r["raw_properties"]["ports"].get(slot)
                if peer and peer in items and items[peer]["kind"] == "pipe":
                    sys_name = {"supply_port": "空冷供水", "return_port": "空冷回水"}[role]
                    if items[peer]["system"] == sys_name:
                        items[peer]["roles"].append(role)
                        items[peer]["zones"] = sorted(set(items[peer]["zones"]) | set(r["zones"]))

    # 4. Resave records & World block INSERT instances FIRST so blocks get full owner/block_name/transform/scope
    if resave is not None:
        for h, r in resave.rows.items():
            if h in items:
                continue
            if r["kind"] == "drawing_name":
                owner = resave.w.headers[h][0]
                scope = "model_wcs" if owner == resave.w.model else "paper_local" if owner in resave.w.spaces else "definition_local"
                pt = r["geometry"].get("PT0")
                title = r["fields"].get("title", "")
                fl = []
                m = re.match(r"((?:负)?[一二三四五六七八九十百零〇两0-9、至～~\-]+层)", title)
                if m:
                    fl.append(m.group(1))
                items[h] = dict(
                    handle=h,
                    type_14="block",
                    kind="drawing_name",
                    dxf_class=r["dxf_class"],
                    layer=r["layer"],
                    source_version=version,
                    source_sha256=sha,
                    unit=units,
                    points=[pt] if pt else [],
                    floors=fl or list(floor_tags),
                    zones=[],
                    rooms=[],
                    roles=[],
                    tag=None,
                    system=None,
                    flow_m3h=None,
                    raw_properties=dict(fields=r["fields"], geometry=r["geometry"], owner=owner),
                    readability=matrix.evaluate_readability(
                        "block", units=units, version=version, scope=scope, status="decoded"
                    ),
                    adjacency=dict(ports={}, reciprocal_links=[], non_reciprocal_links=[], other_references=[], auxiliary=[]),
                    evidence_level=_evidence_level("drawing_name", proof=False, has_inferred=False, scope=scope, status="decoded"),
                    scope=scope,
                )
            else:
                add_tch_record(h, r, top_src=resave.top.get(h))

        # Block INSERT instances from World
        for h, ins in resave.w.ins.items():
            if h in items:
                continue
            _, owner, target_blk, ly, p, scale, theta, normal, nr, nc, dr, dc, hide, clip = ins
            blk_info = resave.w.blocks.get(target_blk, [])
            blk_name = blk_info[1] if len(blk_info) > 1 else ""
            scope = "model_wcs" if owner == resave.w.model else "paper_local" if owner in resave.w.spaces else "definition_local"
            items[h] = dict(
                handle=h,
                type_14="block",
                kind="block",
                dxf_class="Insert",
                layer=ly,
                source_version=version,
                source_sha256=sha,
                unit=units,
                points=[p],
                floors=list(floor_tags),
                zones=[],
                rooms=[],
                roles=[],
                tag=None,
                system=None,
                flow_m3h=None,
                raw_properties=dict(
                    owner=owner,
                    target_block=target_blk,
                    block_name=blk_name,
                    scale=scale,
                    rotation=theta,
                    normal=normal,
                    array=dict(nr=nr, nc=nc, dr=dr, dc=dc),
                    hidden=hide,
                    clip=clip,
                ),
                readability=matrix.evaluate_readability(
                    "block", units=units, version=version, hidden=hide, scope=scope, status="decoded"
                ),
                adjacency=dict(ports={}, reciprocal_links=[], non_reciprocal_links=[], other_references=[], auxiliary=[]),
                evidence_level=_evidence_level("block", proof=False, has_inferred=False, scope=scope, status="decoded"),
                scope=scope,
            )

    # 5. Top-level plain entities (annotations / text / fallback blocks when resave unavailable)
    if top is not None:
        for h, t in top_rows.items():
            if h in items:
                continue
            k = t["kind"]
            if k not in ("text", "mtext", "block"):
                continue
            is_h10_table = source == bind.H10 and t.get("layer") in ("H10-表格", "H10-机组")
            type_id = "table" if is_h10_table else ("annotation" if k in ("text", "mtext") else "block")
            pts = [t[p] for p in ("point", "end") if p in t]
            disp = t.get("display")
            blk_name = disp[0] if k == "block" and isinstance(disp, list) and disp else t.get("name")
            readability = matrix.evaluate_readability(
                type_id,
                units=units,
                version=version,
                scope="model_wcs",
                status="decoded",
            )
            items[h] = dict(
                handle=h,
                type_14=type_id,
                kind="schedule_row" if is_h10_table else k,
                dxf_class=t.get("dxf_class", k),
                layer=t["layer"],
                source_version=version,
                source_sha256=sha,
                unit=units,
                points=pts,
                floors=list(floor_tags),
                zones=[],
                rooms=[],
                roles=[],
                tag=None,
                system=None,
                flow_m3h=None,
                raw_properties={
                    "text": t.get("text"),
                    "point": t.get("point"),
                    "block_name": blk_name,
                },
                readability=readability,
                adjacency=dict(ports={}, reciprocal_links=[], non_reciprocal_links=[], other_references=[], auxiliary=[]),
                evidence_level=_evidence_level(
                    "table" if is_h10_table else k,
                    proof=False,
                    has_inferred=False,
                    scope="model_wcs",
                    status="decoded",
                ),
                scope="model_wcs",
            )

    if notes is not None:
        for h, n in notes.notes.items():
            if h in items:
                continue
            cls = n["dxf_class"]
            type_id = "table" if cls == "TCH_SHEET" else "annotation"
            scope = {"model": "model_wcs", "paper": "paper_local", "definition": "definition_local"}.get(
                n["scope"], "definition_local"
            )
            items[h] = dict(
                handle=h,
                type_14=type_id,
                kind="table" if type_id == "table" else "annotation",
                dxf_class=cls,
                layer=n["layer"],
                source_version=version,
                source_sha256=sha,
                unit=units,
                points=[],
                floors=list(floor_tags),
                zones=[],
                rooms=[],
                roles=[],
                tag=None,
                system=None,
                flow_m3h=None,
                raw_properties=dict(
                    state=n["state"],
                    literals=n.get("literals", []),
                    lines=n.get("lines", []),
                    owner=n.get("owner"),
                    record_sha256=n.get("record_sha256"),
                ),
                readability=matrix.evaluate_readability(
                    type_id,
                    units=units,
                    version=version,
                    hidden=n.get("hidden", False),
                    scope=scope,
                    status="decoded" if n["state"] not in ("rejected", "no_literal_or_target") else "rejected",
                ),
                adjacency=dict(
                    ports={},
                    reciprocal_links=[x for x in n.get("links", []) if x.get("status") == "port_backref"],
                    non_reciprocal_links=[x for x in n.get("links", []) if x.get("status") != "port_backref"],
                    other_references=[],
                    auxiliary=[],
                ),
                evidence_level=_evidence_level(
                    "table" if type_id == "table" else "annotation",
                    proof=False,
                    has_inferred=False,
                    scope=scope,
                    status="decoded" if n["state"] not in ("rejected", "no_literal_or_target") else "rejected",
                ),
                scope=scope,
            )

    return items


def locate(
    source,
    expected_sha256,
    request,
    *,
    master=None,
    pick=None,
    offset=0,
    limit=12,
    expected_version=None,
    require_model_scope=False,
):
    """Unified locator supporting Chinese NL or structured queries, returning version/unit/raw/readability/adjacency/evidence."""
    spec = parse_request(request)
    bundle = _load_bundle(source, expected_sha256, master=master, expected_version=expected_version)
    catalog = _build_catalog(bundle)
    summary = bundle["disk"]["summary"]
    version = summary["version"]
    units = summary["units"]

    q = spec["select"]
    a = spec["change"]
    req_type = spec["type_id"]

    require(
        "around" not in q or q["around"]["units"] == "drawing" or units == "Millimeters",
        "单位未证实为毫米（Unitless），禁止按毫米坐标查询或换算",
    )

    # Check duplicate drawing_name titles when locating by floor/title
    if "floor" in q and req_type == "block":
        titles = [
            it
            for it in catalog.values()
            if it["kind"] == "drawing_name" and _floor_matches(it["floors"], q["floor"])
        ]
        # Duplicate identical title string in model space is rejected
        title_counts = Counter(it["raw_properties"]["fields"].get("title") for it in titles)
        dups = [t for t, c in title_counts.items() if c > 1]
        if dups and "handle" not in q:
            raise ValueError(f"图名重复，必须指定句柄消歧：{dups[0]}")

    matches = []
    unlocated = 0
    unmeasured = 0
    for h in sorted(catalog, key=lambda x: int(x, 16)):
        it = catalog[h]
        # Match either exact sub-kind or 14-type class
        if q["kind"] in matrix.BY_TYPE:
            if it["type_14"] != q["kind"]:
                continue
        elif it["kind"] != q["kind"]:
            continue

        if "scope" in q and it["scope"] != q["scope"]:
            continue
        if require_model_scope and it["scope"] != "model_wcs":
            continue

        if "block_instance" in q:
            if it["handle"] != q["block_instance"] and it["raw_properties"].get("owner") != q["block_instance"]:
                continue
        if "block_name" in q:
            if it["raw_properties"].get("block_name") != q["block_name"]:
                continue

        ok = True
        missing_prop = False
        for k, v in q.items():
            if k in ("kind", "around", "extreme", "scope", "block_instance", "block_name"):
                continue
            if k == "floor":
                if not it["floors"]:
                    missing_prop = True
                    continue
                if not _floor_matches(it["floors"], v):
                    ok = False
                    break
            elif k in ("zone", "room", "role"):
                vals = it[k + "s"]
                if k != "role" and not vals:
                    missing_prop = True
                    continue
                if v.casefold() not in {u.casefold() for u in vals}:
                    ok = False
                    break
            elif k in ("handle", "layer", "tag", "system", "flow_m3h"):
                val = it[k]
                if val is None:
                    missing_prop = True
                    continue
                if isinstance(val, str):
                    if val.casefold() != str(v).casefold():
                        ok = False
                        break
                elif val != v:
                    ok = False
                    break
            elif k == "text":
                txt = it["raw_properties"].get("text") or " ".join(it["raw_properties"].get("literals", []))
                if not txt:
                    missing_prop = True
                    continue
                if v.casefold() not in txt.casefold():
                    ok = False
                    break
            elif k in ("outlet_type", "dn_label", "label"):
                fmap = {"outlet_type": "S5", "dn_label": "DN_LABEL", "label": "S0"}
                val = it["raw_properties"].get("fields", {}).get(fmap[k])
                if val != v:
                    ok = False
                    break
        if not ok:
            continue

        gap = None
        if "around" in q or "extreme" in q:
            pts = it["points"]
            if not pts:
                unlocated += 1
                continue
            if "around" in q:
                pt = q["around"]["point"]
                sz = len(pt)
                ends = [p[:sz] for p in pts]
                gap = (
                    model.point_dist(pt, *ends)
                    if len(ends) == 2 and it["kind"] in ("line", "pipe", "duct", "legacy_duct")
                    else min(math.dist(pt, p) for p in ends)
                )
                if gap > q["around"]["radius"]:
                    continue
        if missing_prop:
            unmeasured += 1
            continue
        matches.append((it, gap))

    if "extreme" in q and matches:
        axis, extremum = q["extreme"].split("_")
        idx = 0 if axis == "x" else 1

        def center(pair):
            pts = pair[0]["points"]
            return math.fsum(p[idx] for p in pts) / len(pts)

        edge = (max if extremum == "max" else min)(map(center, matches))
        matches = [p for p in matches if abs(center(p) - edge) <= 0.15]

    matches.sort(key=lambda z: (z[1] or 0, z[0]["points"], int(z[0]["handle"], 16)))
    count = len(matches)
    multi = a["op"] in ("room_total", "room_each")
    master_fp = model.fingerprint(master) if master is not None else None
    query_sha = model.fingerprint(
        dict(
            version=VERSION,
            source=source,
            sha=expected_sha256,
            request=request,
            semantic=spec,
            master=master_fp,
            candidates=[x["handle"] for x, _ in matches],
        )
    )

    def choice_hash(h):
        return model.fingerprint([expected_sha256, catalog[h]])

    if pick is not None:
        closed(pick, ["query_sha256", "handle", "choice_sha256"])
        require(not multi and count > 1 and query_sha == pick["query_sha256"], "跨请求、跨版或不必要的选择")
        ph = model.handle(pick["handle"])
        require(
            ph in {x["handle"] for x, _ in matches} and pick["choice_sha256"] == choice_hash(ph),
            "目标不在当前候选集或选择指纹不符",
        )
        matches = [v for v in matches if v[0]["handle"] == ph]

    partial = bool(summary["other_classes"] or summary["unmapped_selected"])
    status = "not_found" if not matches else "needs_choice" if len(matches) > 1 and not multi else "resolved"
    if (
        matches
        and a["op"] != "read"
        and (units != "Millimeters" or source.startswith("sample:") or any(x["scope"] != "model_wcs" for x, _ in matches))
    ):
        status = "evidence_only"
    if multi and len(matches) > 32:
        status = "evidence_only"

    selected = [x["handle"] for x, _ in matches] if status == "resolved" else []
    page_data = guard.paged(
        [
            (
                x
                | (dict(distance_drawing=round(dist, 5)) if dist is not None else {})
                | (
                    dict(pick=dict(query_sha256=query_sha, handle=x["handle"], choice_sha256=choice_hash(x["handle"])))
                    if status == "needs_choice"
                    else {}
                )
            )
            for x, dist in matches
        ],
        offset,
        limit,
    )

    ticket = None
    if selected:
        payload = dict(
            version=VERSION,
            source=source,
            source_sha256=expected_sha256,
            source_version=version,
            units=units,
            master_sha256=master_fp,
            request=request,
            pick=pick,
            query_sha256=query_sha,
            targets=selected,
            targets_sha256=model.fingerprint([catalog[h] for h in selected]),
        )
        ticket = {**payload, "ticket_sha256": model.fingerprint(payload)}

    return dict(
        version=VERSION,
        source=source,
        source_sha256=expected_sha256,
        source_version=version,
        unit=units,
        coerced_to_mm=False,
        status=status,
        query_sha256=query_sha,
        semantic=spec,
        matches=count,
        unlocated_excluded=unlocated,
        unmeasured_excluded=unmeasured,
        incomplete_class_coverage=partial,
        **page_data,
        ticket=ticket,
        can_write=False,
        executed=False,
        disk_only=True,
    )


def inspect_object(
    source,
    expected_sha256,
    handle,
    *,
    expected_version=None,
    expected_block_name=None,
    expected_scope=None,
):
    """Inspect one explicit handle (or block instance) with wrong-block-instance and non-model checks."""
    h = model.handle(handle)
    bundle = _load_bundle(source, expected_sha256, expected_version=expected_version)
    catalog = _build_catalog(bundle)
    require(h in catalog, f"句柄 {h} 不在当前版本 {expected_sha256[:12]} 已索引范围")
    obj = deepcopy(catalog[h])

    if expected_scope is not None:
        require(
            obj["scope"] == expected_scope,
            f"作用域/块实例冲突：期望 {expected_scope}，实测 {obj['scope']}",
        )
    if expected_block_name is not None:
        actual_name = obj["raw_properties"].get("block_name")
        require(
            obj["type_14"] == "block" and actual_name == expected_block_name,
            f"错误块实例：期望块名 {expected_block_name}，实测 {actual_name}",
        )

    return dict(
        version=VERSION,
        source=source,
        source_sha256=expected_sha256,
        source_version=obj["source_version"],
        unit=obj["unit"],
        coerced_to_mm=False,
        object=obj,
        can_write=False,
        executed=False,
        disk_only=True,
    )
