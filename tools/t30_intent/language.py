"""A deliberately closed Chinese command grammar, plus equivalent strict semantic slots for other AIs."""

import re
import unicodedata
from eng import require
from hvac_stage.store import closed, short_id, number
from t30_local import model, plan
from t30_engine.bridge import settings

NOUNS = {
    "盘管": "fcu",
    "风机盘管": "fcu",
    "风口": "terminal",
    "送风口": "terminal",
    "散流器": "terminal",
    "方形散流器": "terminal",
    "直管": "duct",
    "风管": "duct",
    "直风管": "duct",
    "送风直管": "duct",
    "送风管": "duct",
    "水管": "pipe",
    "水管件": "pipe_fitting",
    "水阀": "pipe_valve",
    "三通": "tee",
    "变径": "reducer",
    "弯头": "elbow",
    "法兰": "flange",
    "柔接": "flex",
    "专业标注": "hvac_dimension",
    "文字": "text",
    "多行文字": "mtext",
    "直线": "line",
    "块": "block",
    "圆": "circle",
    "圆弧": "arc",
    "多段线": "polyline",
    "风管件": "air_fitting",
    "风设备": "air_equipment",
    "旧风管": "legacy_duct",
    "旧风口": "legacy_outlet",
    "旧风节点": "legacy_node",
}
ORDER = {
    "最左": "x_min",
    "最右": "x_max",
    "最上": "y_max",
    "最下": "y_min",
    "X最小": "x_min",
    "X最大": "x_max",
    "Y最小": "y_min",
    "Y最大": "y_max",
}
WATER = {
    "供水管": "空冷供水",
    "冷冻水供水管": "空冷供水",
    "回水管": "空冷回水",
    "冷冻水回水管": "空冷回水",
}
ROLE = {
    "首段风管": "first_duct",
    "首段直管": "first_duct",
    "末支风管": "last_duct",
    "设备侧供水管": "supply_port",
    "设备侧回水管": "return_port",
}
NUM = r"(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,4})?"
SIGNED = r"[+-]?" + NUM
TAG = r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}"
UNITS = r"(?:m3/h|立方米/小时|立方米每小时|立方每小时)"


def literal(s, label):
    require(
        type(s) is str
        and s.strip() == s
        and 0 < len(s) <= 125
        and all(unicodedata.category(c)[0] != "C" for c in s),
        "无效" + label,
    )
    return s


def sentence(text):
    require(
        type(text) is str
        and 0 < len(text) <= 160
        and all(unicodedata.category(ch)[0] != "C" for ch in text),
        "指令限单句纯文本",
    )
    text = unicodedata.normalize("NFKC", text.strip()).removesuffix("。")
    require(not re.search(r"[0-9]\s+[0-9]", text), "数字间的空格有歧义")
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"^请(?:帮我)?", "", text)
    text = re.sub(r"^(?:把|将)", "", text)
    change = None
    if re.match("^(查看|查询|找出|读取|看一下|查一下|定位)", text):
        subject = re.sub("^(查看|查询|找出|读取|看一下|查一下|定位)", "", text)
        change = {"op": "read"}
    elif text.endswith("联动改径并同步文字"):
        subject = text.removesuffix("联动改径并同步文字")
        change = {"op": "resize_network"}
    else:
        patterns = [
            (
                "room_total",
                rf"(.+?)的?(?:合计|总)风量(?:改为|改成|调到|调整为)({NUM}){UNITS},?按原比例分配",
            ),
            ("room_each", rf"(.+?)(?:每个|各)(?:风量)?(?:改为|改成|调到|调整为)({NUM}){UNITS}"),
            ("set_flow", rf"(.+?)的?(?:风量|送风量)(?:改为|改成|调到|调整为|设为)({NUM}){UNITS}"),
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
            mat = re.fullmatch(pat, text, re.ASCII | re.I)
            if not mat:
                continue
            subject, *values = mat.groups()
            value = values[0]
            change = {"op": op}
            if op in ("room_total", "room_each", "set_flow"):
                change.update(flow_m3h=float(value))
            elif op == "rename_fcu":
                change.update(tag=value)
            elif op == "resize_duct":
                change.update(width_mm=int(value), height_mm=int(values[1]))
            elif op == "set_dn":
                change.update(dn=int(value))
            elif op == "move_xy":
                change.update(dx_mm=float(value), dy_mm=float(values[1]))
            elif op == "axis":
                val = float(values[2]) * (1 if values[1] == "正" else -1)
                change = dict(
                    op="move_xy",
                    dx_mm=val if value.upper() == "X" else 0.0,
                    dy_mm=val if value.upper() == "Y" else 0.0,
                )
            break
    require(
        change is not None,
        "动作未唯一识别；须单句明确单位，或使用 select/change 语义参数。未执行任何指令",
    )
    q = {}
    t = subject.removesuffix("的")

    def take(p):
        nonlocal t
        m = re.match("(?:" + p + ")", t, re.ASCII | re.I)
        if m:
            t = t[m.end() :].removeprefix("的")
        return m

    m = take(r"(?:分区)?([A-Z][0-9]{1,3}|air|west)(?:(?:分区|区)|(?![A-Za-z0-9_-]))")
    if m:
        q["zone"] = m[1]
    m = take(r"(?:房间)?([0-9]{1,2}F-[0-9]{1,4})(?:室|房间|办公室)?") or take(
        r"办公室([A-Z])(?![A-Za-z0-9_-])"
    )
    if m:
        q["room"] = m[1]
    m = take(r"句柄([0-9A-F]{1,16})")
    if m:
        q["handle"] = m[1].upper()
    m = take(r"(?:原风量|风量为)(" + NUM + ")" + UNITS)
    if m:
        q["flow_m3h"] = float(m[1])
    m = take(r"(" + "|".join(ORDER) + r")(?:侧|边)?")
    if m:
        q["extreme"] = ORDER[m[1].upper()]
    if t in WATER:
        q.update(kind="pipe", system=WATER[t])
    elif t in ROLE:
        q.update(kind="pipe" if ROLE[t].endswith("_port") else "duct", role=ROLE[t])
    elif t in NOUNS:
        q["kind"] = NOUNS[t]
        if t == "方形散流器":
            q["outlet_type"] = t
    elif t in ("风系统", "送风系统") and change["op"] == "resize_network":
        q["kind"] = "fcu"
    else:
        f = re.fullmatch(
            r"(?:代号为)?([A-Za-z0-9][A-Za-z0-9一-龥._-]{0,31}?)的?(?:风机盘管|盘管)", t
        ) or re.fullmatch(rf"(?:风机盘管|盘管)({TAG})", t)
        require(f is not None, "定位条件未完全识别；不按近似词、文件名、图内文字或默认第一项选择")
        q.update(kind="fcu", tag=f[1])
    return dict(select=q, change=change)


def parse(request):
    req = sentence(request) if isinstance(request, str) else request
    closed(req, ["select", "change"])
    s = closed(
        req["select"],
        ["kind"],
        [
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
        ],
    )
    kind = s["kind"]
    require(kind in NOUNS.values(), "不支持的构件类别")
    for k in ("zone", "room", "tag"):
        if k in s:
            short_id(s[k], k)
    for k in ("layer", "system", "text", "label", "dn_label"):
        if k in s:
            literal(s[k], k)
    if "outlet_type" in s:
        require(kind == "terminal", "风口类型只用于风口")
        literal(s["outlet_type"], "风口型式")
    if "tag" in s:
        require(kind == "fcu", "代号只对盘管")
    if "label" in s:
        require(kind == "hvac_dimension", "专业标注字段")
    if "text" in s:
        require(kind in ("text", "mtext"), "必须明确普通文字种类")
    if "dn_label" in s:
        require(
            kind == "pipe" and re.fullmatch(r"DN[1-9][0-9]{0,3}", s["dn_label"]),
            "无效的图上公称管径标签",
        )
    if "handle" in s:
        model.handle(s["handle"])
    if "extreme" in s:
        require(s["extreme"] in ORDER.values(), "极值方向无效")
    if "role" in s:
        require(
            s["role"] in ROLE.values() and kind == ("pipe" if s["role"].endswith("_port") else "duct"),
            "端口角色不符",
        )
    for k in ("flow_m3h", "width_mm", "height_mm", "dn"):
        if k in s:
            number(s[k], k, 0, 100000)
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
    a = req["change"]
    require(type(a) is dict and type(a.get("op")) is str, "未提供操作")
    op = a["op"]
    if op == "read":
        closed(a, ["op"])
    elif op in ("room_total", "room_each"):
        closed(a, ["op", "flow_m3h"])
        require(
            kind == "terminal" and "room" in s and set(s) <= {"room", "zone", "kind"},
            "整室分配需要明确房号，不能夹带单口筛选",
        )
        number(a["flow_m3h"], "风量", 0, 100000)
        require(round(a["flow_m3h"], 4) == a["flow_m3h"], "风量最多 4 位小数")
    elif op == "resize_network":
        closed(a, ["op"], ["options"])
        require(kind == "fcu", "联动重配需要盘管")
        opts = a.get("options", {})
        closed(opts, [], ["main_ms", "branch_ms", "widths_mm", "shrink"])
        settings(opts)
    else:
        a = plan.action(a)
        allowed = {
            "set_flow": {"terminal", "duct"},
            "rename_fcu": {"fcu"},
            "set_dn": {"pipe"},
            "resize_duct": {"duct"},
            "move_xy": {
                "fcu",
                "line",
                "text",
                "terminal",
                "pipe",
                "duct",
                "flange",
                "tee",
                "reducer",
                "elbow",
                "flex",
                "pipe_fitting",
                "block",
                "circle",
            },
            "set_text": {"text"},
        }
        require(kind in allowed[op], "不能将所请求操作应用到此类对象")
        if op == "set_flow":
            require(round(a["flow_m3h"], 4) == a["flow_m3h"], "风量最多 4 位小数")
        if op == "move_xy":
            require(any(a[k] != 0 for k in ("dx_mm", "dy_mm")), "零位移")
    return {"select": dict(s), "change": dict(a)}
