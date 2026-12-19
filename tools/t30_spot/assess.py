"""One bounded comparison. No fabricated references, physical units or inferred object identities."""

from collections import Counter
import math
import re
from eng import require
from t30_local import live, model
from t30_placements import geometry as geom
from . import plan, VERSION

WATER = {
    "pipe": ("SysType", "DNDiameter", "Length", "FlowDir", "SElevation", "EElevation"),
    "pipe_fitting": ("INumber", "FittingType"),
}


def value(v, name):
    if name in ("S3", "S4", "S5", "FLOWDIR", "SYSTYPE", "FITTINGTYPE"):
        require(
            type(v) is str and len(v) <= 512 and not any(ord(x) < 32 for x in v), "非短文字字段 " + name
        )
        return v
    if name in ("lo", "hi", "START", "END") or name.startswith("PT"):
        require(geom.vector(v), "坐标无效：" + name)
        return [round(float(k), 6) for k in v]
    require(geom.num(v), "数值无效：" + name)
    if name in ("RUNTIME", "INUMBER"):
        require(type(v) is int or float(v).is_integer(), "整数类型异常")
        return int(v)
    return round(float(v), 6)


def properties(kind, rt=None):
    if kind in WATER:
        return tuple(k.upper() for k in WATER[kind]), ("lo", "hi")
    require(type(rt) is int and model.KINDS.get(rt) == kind and rt in live.AIR_KEYS, "运行类别不符")
    geo = plan.KEYS[kind]
    return ("RUNTIME",) + tuple(
        k for k in live.AIR_KEYS[rt] if k not in geo and not k.startswith("PT")
    ), geo


def validate(row, observed):
    k = row["kind"]
    h = row["handle"]
    cl = row["dxf_class"]
    require(
        plan.support(row) is None
        and observed["handle"] == h
        and observed["dxf_class"] == cl
        and observed["object_name"] == live.CLASSES[cl]
        and observed["kind"] == k
        and observed["layer"] == row["layer"],
        "句柄、类别、图层或代理不符合：" + h,
    )
    attr, geo = properties(k, row["fields"].get("RUNTIME"))
    f = observed["fields"]
    g = observed["geometry"]
    require(set(attr) == set(f) and set(geo) == set(g), "必需实值缺失或超范围：" + h)
    for n, v in {**f, **g}.items():
        value(v, n)
    if k in WATER:
        require(
            all(a <= b for a, b in zip(g["lo"], g["hi"], strict=True))
            and observed["port_slots"] is None,
            "水侧为包围盒，不含命名点及端口槽位",
        )
        if k == "pipe":
            require(f["LENGTH"] > 0 and f["DNDIAMETER"] > 0, "水管参数无效")
    else:
        require(
            f["RUNTIME"] == row["fields"]["RUNTIME"] and model.KINDS.get(f["RUNTIME"]) == k, "类别不符"
        )
        require(
            type(observed["port_slots"]) is list
            and observed["port_slots"] == sorted(set(observed["port_slots"]))
            and set(observed["port_slots"]) <= set("1234"),
            "引用槽位异常",
        )
        if k in ("flex", "terminal", "fcu"):
            require(f["S4"] == row["fields"]["S4"], "设备类别不同，不能按运行码猜测")
            if k == "flex":
                require(f["S5"] in ("柔性风管", "软接头"), "不是已识别的柔接")
    return observed


def read_object(o, row, owner_id):
    h = row["handle"]
    cl = row["dxf_class"]
    kind = row["kind"]
    require(plan.support(row) is None, "不支持的专业类别")
    require(
        o.Handle == h
        and o.ObjectName == live.CLASSES[cl]
        and o.Layer == row["layer"]
        and type(o.OwnerID) is int
        and o.OwnerID == owner_id,
        "对象不是该模型的直接成员或身份变化：" + h,
    )
    f = {}
    g = {}
    slots = None
    if kind in WATER:
        for name in WATER[kind]:
            f[name.upper()] = value(getattr(o, name), name.upper())
        lo, hi = o.GetBoundingBox()
        g = {"lo": value(lo, "lo"), "hi": value(hi, "hi")}
    else:
        rt = value(o.Hvac_Runtime, "RUNTIME")
        keys, points = properties(kind, rt)
        f["RUNTIME"] = rt
        for name in keys[1:]:
            f[name] = value(getattr(o, "Hvac_" + name), name)
        for name in points:
            g[name] = value(getattr(o, "Hvac_" + name), name)
        slots = []
        for i in range(1, 5):
            n = getattr(o, "Hvac_IdCNT" + str(i))
            require(type(n) is int, "无效的端口引用类型")
            if n:
                slots.append(str(i))
    return validate(
        row,
        dict(
            handle=h,
            dxf_class=cl,
            object_name=live.CLASSES[cl],
            layer=row["layer"],
            kind=kind,
            fields=f,
            geometry=g,
            port_slots=slots,
        ),
    )


def agrees(a, b):
    if type(a) in (tuple, list) and type(b) in (tuple, list):
        return len(a) == len(b) == 3 and all(abs(x - y) <= 0.15 for x, y in zip(a, b, strict=True))
    if geom.num(a) and geom.num(b):
        return abs(a - b) <= 0.001
    return type(a) is type(b) and a == b


def detail(r, obs):
    validate(r, obs)
    compared = []
    deltas = {}
    not_compared = {}
    disk_only = []
    host_only = []
    notes = []
    k = r["kind"]
    for group in ("fields", "geometry"):
        a, b = r[group], obs[group]
        disk_only.extend(group + "." + key for key in a.keys() - b.keys())
        host_only.extend(group + "." + key for key in b.keys() - a.keys())
        for key in sorted(a.keys() & b.keys()):
            tag = group + "." + key
            if k == "flex" and key in ("R2", "R3"):
                not_compared[tag] = dict(
                    disk=a[key],
                    observed=b[key],
                    reason="flex_parameters_not_established_as_same_quantity",
                )
                continue
            compared.append(tag)
            if not agrees(a[key], b[key]):
                deltas[tag] = dict(disk=a[key], observed=b[key])
    if obs["port_slots"] is not None:
        disk = sorted(r.get("ports", {}))
        compared.append("occupied_slots")
        if disk != obs["port_slots"]:
            deltas["occupied_slots"] = dict(disk=disk, observed=obs["port_slots"])
        notes.append("only_occupancy_not_identity")
    else:
        notes.append("bounds_not_named_ends_or_flow_arrow")
    if k == "pipe":
        label = r["fields"].get("DN_LABEL")
        m = re.fullmatch(r"DN([1-9][0-9]{0,5})", label or "")
        if m:
            notes.append(
                "nominal_label_matches_value_only"
                if agrees(int(m[1]), obs["fields"]["DNDIAMETER"])
                else "review_nominal_label"
            )
        notes.append("flowdir_text_not_verified_direction")
    return dict(
        handle=r["handle"],
        observed=obs,
        compared=sorted(compared),
        differences=deltas,
        not_equated=not_compared,
        only_on_disk=sorted(disk_only),
        only_in_observation=sorted(host_only),
        notes=notes,
        comparison="differences" if deltas else "partial_match" if compared else "identity_only",
    )


def branch(rows, obs):
    out = []
    seen = Counter(
        t for r in rows.values() if r["kind"] == "duct" for t in r.get("other_references", [])
    )
    for h, row in rows.items():
        if row["kind"] != "duct" or not row.get("other_references"):
            continue
        taps = row["other_references"]
        require(len(taps) <= 32, "附加引用超限")
        problems = []
        q = []
        for t in taps:
            if t not in obs:
                problems.append([t, "outside_batch"])
                continue
            o = obs[t]
            f = o["fields"]
            g = obs[h]["geometry"]
            a = g["START"]
            b = g["END"]
            p = o["geometry"].get("PT0")
            if seen[t] != 1:
                problems.append([t, "duplicate_in_batch"])
            elif o["kind"] != "terminal":
                problems.append([t, "not_terminal"])
            elif not f["S3"] or f["S3"] != obs[h]["fields"]["S3"]:
                problems.append([t, "different_service"])
            elif math.dist(a[:2], b[:2]) <= 1e-8 or model.point_dist(p[:2], a[:2], b[:2]) > 0.15:
                problems.append([t, "not_on_axis_xy"])
            elif f["R27"] < 0:
                problems.append([t, "negative_flow"])
            else:
                q.append(f["R27"])
        duct = obs[h]["fields"]["R27"]
        total = None if problems or duct < 0 else round(math.fsum(q), 6)
        if duct < 0:
            problems.append([h, "negative_flow"])
        out.append(
            dict(
                duct=h,
                disk_references=taps,
                duct_R27=duct,
                sum_R27=total,
                delta=None if total is None else round(total - duct, 6),
                skipped=problems,
                relationship="disk_additional_references_and_observed_xy_only",
            )
        )
    return out


def report(batch, observed, evidence):
    require(
        evidence in ("archived_reopen", "live_saved_copy", "simulation")
        and set(observed) == set(batch.rows)
        and 0 < len(observed) <= 32,
        "样本数量或证据等级不符",
    )
    items = [detail(r, observed[h]) for h, r in batch.rows.items()]
    totals = Counter(q["comparison"] for q in items)
    return dict(
        version=VERSION,
        sha256=batch.sha,
        batch_sha256=batch.meta["batch_sha256"],
        evidence=evidence,
        live_read=evidence == "live_saved_copy",
        units=batch.units,
        coordinate_scope="raw_drawing_units_only",
        count=len(items),
        checks=sum(len(q["compared"]) for q in items),
        comparison=dict(totals),
        observed_sha256=model.fingerprint(observed),
        items=items,
        branch_checks=branch(batch.rows, observed),
        ports_confirmed=False,
        complete_network=False,
        can_write=False,
        can_stage=False,
        scope_note="按文件内坐标筛查，容差点 0.15、普通数值 0.001。风口关系用磁盘附加引用和本批点位；未测端口身份、箭头、外参或跨批拓扑；未执行选择、重连、修改或工程验收。",
    )
