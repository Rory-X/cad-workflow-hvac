"""Load one version, not a project name: attach native evidence only after integrity + lineage checks."""

from copy import deepcopy
from eng import BASE, require
from hvac_stage.store import sha, regular, decode
from t30_local import model, live, native

H13 = BASE / "validation/t30_h13/20261213-verified"
MANIFEST = "6e6a71705df694b360fb0912c840a749f9a4e906a07e8ab531f4244daefe67b7"
ALIAS = {f"h13-{n:02}": f"{n:02}" for n in range(1, 5)}


def table():
    f = regular(H13 / "SHA256.txt")
    require(sha(f) == MANIFEST, "H13 归档索引发生变化")
    t = {}
    for line in f.read_text("utf-8-sig").splitlines():
        key, n = line.split("  ", 1)
        require(
            n not in t and ".." not in n and ":" not in n and (H13 / n).is_relative_to(H13),
            "H13 归档路径异常",
        )
        t[n] = key
    require(len(t) == 46, "H13 归档数量异常")
    return t


def evidence(n):
    records = table()
    require(n in records, "无登记证据")
    p = regular(H13 / n)
    require(sha(p) == records[n], "H13 证据指纹不符：" + n)
    return p


def read(n):
    return decode(evidence(n))


def proof(code):
    require(code in ALIAS.values(), "未登记 H13 项")
    spec = read("证据/cases.json")[code]
    summary = read("验收结果.json")["results"][code]

    def get(n):
        return read(f"证据/{code}/{n}.json")

    p = get("plan")
    before = get("before")
    state = get("原任务状态")
    key = summary["result_sha256"]
    require(
        sha(evidence(summary["base"])) == spec["source_sha256"] == p["source_sha256"], "H13 原输入未确认"
    )
    require(
        spec["source"] == p["source"]
        and p["changes"] == spec["changes"] == summary["observed"]["actual"]
        and state["job_id"] == spec["job_id"]
        and p["plan_sha256"]
        == spec["plan_sha256"]
        == model.fingerprint({k: v for k, v in p.items() if k != "plan_sha256"}),
        "H13 意图不符",
    )
    target = evidence(summary["result"])
    require(sha(target) == key and key != p["source_sha256"], "H13 文件与证据不同版")
    if code == "01":
        r = get("reopen01")
        a = get("save01")
        b = get("pre-save01")
        after = r["frame"]
        require(
            state["state"] == "stopped_check_files"
            and not state["verified_output"]
            and r["stable"]
            and r["session"]["read_only"]
            and a["saved_session"]["session"]["saved"]
            and b["observed"] == after["B8"]
            and r["sha256"] == key == a["sha256"],
            "第一项仅承认独立恢复版",
        )
    else:
        receipt = get("receipt")
        v = receipt["verification"]
        after = get("reopened")
        require(
            state["state"] == "verified_copy"
            and state["verified_output"]
            and state["receipt"] == receipt
            and receipt["source_unchanged"]
            and receipt["result_sha256"] == key
            and receipt["plan_sha256"] == p["plan_sha256"]
            and v["reopened"]
            and v["unchanged_others"]
            and v["before_fingerprint"] == model.fingerprint(before)
            and v["after_fingerprint"] == model.fingerprint(after),
            "H13 原生回执不符",
        )
    native.equal_measurements(native.predicted(before, p), after)
    return target, spec, before, after, summary


def capture(m):
    """Normalize a historical frame to the subset readable through live.get_live."""
    water = {
        "SYSTYPE",
        "DNDIAMETER",
        "LENGTH",
        "FLOWDIR",
        "SELEVATION",
        "EELEVATION",
        "INUMBER",
        "FITTINGTYPE",
    }
    out = {}
    for h, r in m["rows"].items():
        if not r["native_record"]:
            continue
        cls = r["dxf_class"]
        f = r.get("fields", {})
        rt = f.get("RUNTIME")
        required = water if rt is None else {"RUNTIME", *live.AIR_KEYS[rt]}
        require(cls in live.CLASSES and f and r.get("geometry"), "未取得完整专业证据：" + h)
        out[h] = dict(
            handle=h,
            kind=r["kind"],
            layer=r["layer"],
            dxf_class=cls,
            object_name=live.CLASSES[cls],
            fields={k: v for k, v in f.items() if k in required},
            geometry=deepcopy(r["geometry"]),
            ports=dict(r.get("ports", {})),
        )
    require(
        len(out) == m["meta"]["native_count"] == m["meta"]["readback_objects"] > 0, "原生对象未全覆盖"
    )
    return out


def source(name, expected=None):
    require(type(name) is str and 0 < len(name) < 64, "需要已登记别名")
    if name not in ALIAS:
        require(name in model.ALIASES, "此入口只读取有证据的登记版：请用其他入口检查授权新项目")
        m = model.load(name, expected)
        frame = capture(m)
        return dict(
            source=name,
            sha256=m["sha256"],
            path=m["path"],
            rows=m["rows"],
            paths=m["paths"],
            frame=frame,
            meta=m["meta"],
            lineage=name,
            proof="registered_readback",
        )
    code = ALIAS[name]
    target, spec, before, after, summary = proof(code)
    key = summary["result_sha256"]
    require(expected is None or model.valid_hash(expected) == key, "图纸版本已变")
    orig = model.load(spec["source"], spec["source_sha256"])
    native.check_baseline(orig, before)
    disk = model.disk_index(target, key)
    native_set = set(before)
    require(
        {h for h, r in orig["rows"].items() if r["native_record"]} == native_set
        and len(native_set) == disk["native"]
        and disk["units"] == "Millimeters"
        and model.fingerprint(disk["layouts"]) == orig["meta"]["layout_names_sha256"],
        "模型或布局版本冲突",
    )
    rows = {}
    for h, cls, layer, pt, end, text, display, col in disk["items"]:
        require(h in orig["rows"] and h not in rows, "同源句柄不匹配")
        r = deepcopy(orig["rows"][h])
        rows[h] = r
        for field, value in zip(
            ("dxf_class", "layer", "point", "end", "text", "display", "color_index"),
            (cls, layer, pt, end, text, display, col),
        ):
            require(r.get(field) == value, "基准和成果的可见字段有非预期差异：" + h + "/" + field)
        if h not in native_set:
            continue
        obj = after[h]
        require(
            obj["handle"] == h
            and obj["kind"] == r["kind"]
            and obj["layer"] == layer
            and obj["dxf_class"] == cls
            and obj["object_name"] == live.CLASSES[cls]
            and obj["ports"] == r.get("ports", {}),
            "原生身份或连接改变：" + h,
        )
        r.update(
            fields=deepcopy(obj["fields"]),
            geometry=deepcopy(obj["geometry"]),
            ports=dict(obj["ports"]),
            evidence="h13_verified_readback",
        )
        for label, tag in [("name", "S5"), ("width_mm", "R2"), ("height_mm", "R3"), ("flow_m3h", "R27")]:
            if label in r and tag in obj["fields"]:
                r[label] = obj["fields"][tag]
    require(len(rows) == disk["total"] == len(orig["rows"]) and sha(target) == key, "索引不一致")
    meta = {
        **orig["meta"],
        "sha256": key,
        "reference": name,
        "evidence": [summary["route"], model.fingerprint(after)],
        "basis": "H13 同版重开回读，非当前内存。登记支路来自同源未变端口和位置。",
    }
    return dict(
        source=name,
        sha256=key,
        path=target,
        rows=rows,
        paths=orig["paths"],
        frame=after,
        meta=meta,
        lineage=spec["source"],
        proof=summary["route"],
    )


def catalog():
    output = {}
    for name, code in ALIAS.items():
        target, spec, before, after, s = proof(code)
        output[name] = dict(
            sha256=s["result_sha256"],
            from_alias=spec["source"],
            changes=spec["changes"],
            method=s["route"],
            native=len(after),
            file=target.name,
        )
    return output
