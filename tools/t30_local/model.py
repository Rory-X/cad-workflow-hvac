"""Fingerprint-coupled DWG indices. Trust no joins by filename, proximity or global IDs."""

import collections
import functools
import hashlib
import json
import math
import re
from pathlib import Path

from eng import BASE, require
from hvac_stage.audit import AIR, READ, native_audit
from hvac_stage.store import case, decode, index, run_locked, sha, trusted
from localcad import SHELL, digest, pick

from .pins import ATTACHMENTS

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[1] / "cases/t30-local"
ALIASES = {
    "demo-a": "H01/H01-A.dwg",
    "demo-b": "H01/H01-B.dwg",
    "s1-a": "H03/S1-A.dwg",
    "s1-b": "H03/S1-B.dwg",
    "air-a": "H04/图纸/Air-A.dwg",
    "air-b": "H05/图纸/Air-B.dwg",
    "hydro": "H07/水路/Hydro-FCU.dwg",
    "water": "H07/水路/Water-SR.dwg",
    "west": "H08/图纸/West-5F.dwg",
    "gz-5f-h09": "H09/H09-5F.dwg",
    "gz-5f-h10": "H10/sample-floor.dwg",
}
KINDS = {1: "duct", 2: "elbow", 4: "reducer", 5: "tee", 6: "flex", 8: "fcu", 9: "flange", 11: "terminal"}
NATIVE = {
    "TCH_DBHVACDUCT": "duct",
    "TCH_DBHFITTING": "air_fitting",
    "TCH_DBHEQUIPMENT": "air_equipment",
    "TCH_PIPE": "pipe",
    "TCH_PIPEFITTING": "pipe_fitting",
}
TYPES = {
    "TextEntity": "text",
    "MText": "mtext",
    "Line": "line",
    "Insert": "block",
    "Circle": "circle",
    "Arc": "arc",
    "LwPolyline": "polyline",
}


def fingerprint(data):
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def handle(h):
    require(
        isinstance(h, str) and re.fullmatch("[0-9a-fA-F]{1,16}", h) and int(h, 16) > 0,
        "句柄为非零十六进制，不含 0x",
    )
    return h.upper()


def valid_hash(v):
    require(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v), "必须传入本次读取的完整小写 SHA256")
    return v


def resolve(source):
    require(
        type(source) is str and len(source) < 500 and not any(ord(c) < 32 for c in source),
        "本地 DWG 标识错误",
    )
    if source in ALIASES:
        return trusted(ALIASES[source])
    p = pick(source, ".dwg")
    require(
        source == "SampleProject"
        or source.startswith("sample:")
        or any(p.is_relative_to(BASE / k) for k in ("inbox", "runs")),
        "仅接受登记别名、样图或授权 inbox/runs 副本",
    )
    if source.startswith("sample:"):
        require(
            digest(p).lower() == decode(BASE / "kb/source/dwg-hashes.json")[source[7:]].lower(),
            "样图指纹已变化",
        )
    return p


def fixture(name):
    p = DATA / (name + ".json")
    require(p.name in ATTACHMENTS and p.resolve() == p and sha(p) == ATTACHMENTS[p.name], "附属证据损坏")
    return decode(p)


def by_sha(key):
    lookup = index_map()
    return next((n for n, f in ALIASES.items() if lookup[f] == key), None)


def index_map():
    return index()["files"]


def add_vec(p, offset):
    return [round(c + b, 6) for c, b in zip(p, offset, strict=True)]


def point_dist(p, start, end):
    delta = [a - b for a, b in zip(end, start)]
    s = sum(x * x for x in delta)
    ratio = max(0, min(1, sum((x - a) * d for x, a, d in zip(p, start, delta)) / s)) if s else 0
    return math.dist(p, [a + t * ratio for a, t in zip(start, delta)])


def overlays(alias, revision):
    """Normalize readbacks; explicit terminal routes are not claimed as reciprocal port references."""
    water_ports = {}
    models = {}
    zones = {}
    paths = {}
    links = {}
    water = {}
    pts = (0, 0, 0)
    d = {}
    proof = []
    if alias in (None, "demo-a", "demo-b"):
        return {}, {}, [], {}
    if alias in ("s1-a", "s1-b", "air-a", "air-b"):
        name = ("S1-" if alias.startswith("s1") else "Air-") + alias[-1].upper()
        d = fixture(name)
        models = d["raw"]
        proof = [name + ".json"]
        zones = {h: "S1" if alias.startswith("s1") else "air" for h in models}
        for room, z in d["routes"].items():
            paths[z["outlet"]] = (room, [h for h in z["handles"] if models[h]["RUNTIME"] == 1])
    elif alias == "hydro":
        d = case("H07/核验/hydro-final.json")
        a = fixture("Air-A")
        proof = ["hydro-final.json", "Air-A.json (air_match)"]
        require(
            d["reopen_equal"]
            and d["network"]["air_match"]
            and d["network"]["base_air_sha256"] == a["sha256"],
            "H07 风路基准不符",
        )
        models = a["raw"]
        water = d["network"]["water"]
        (h,) = d["selection_overlap"]
        links[h] = d["ports"]
        zones = {k: "air" for k in models}
        for room, z in a["routes"].items():
            paths[z["outlet"]] = (room, [h for h in z["handles"] if models[h]["RUNTIME"] == 1])
    elif alias == "water":
        d = case("H07/核验/water-final.json")
        proof = ["water-final.json"]
        water = d["graph"]
        require(d["same_after_reopen"], "水路重开未确认")
    elif alias == "west":
        d = case("H08/核验/west-final.json")
        proof = ["west-final.json"]
        models = d["graph"]
        zones = {k: "west" for k in models}
        for h, t in models.items():
            if t["RUNTIME"] == 11:
                (seq,) = [
                    route
                    for k, route in d["routes"].items()
                    if point_dist(t["PT0"][:2], models[k]["START"][:2], models[k]["END"][:2]) < 0.5
                ]
                paths[h] = (None, seq)
    elif alias == "gz-5f-h09":
        d = case("H09/核验/原生重开检查.json")
        proof = ["原生重开检查.json"]
        models = d["raw"]
        require(d["all_passed"], "H09 未经实测")
        for g, v in d["selection"].items():
            zones.update({h: g for h in v["selected"]})
            for seg in d["paths"][g]["routes"]:
                (h,) = [
                    x
                    for x in v["selected"]
                    if models[x]["RUNTIME"] == 11 and math.dist(models[x]["PT0"], seg["point"]) < 0.5
                ]
                paths[h] = (seg["room"], seg["ducts"])
    elif alias == "gz-5f-h10":
        native_audit({"case": alias})
        a = case(AIR)
        d = case(READ)
        proof = [AIR, READ]
        pts = a["origin_for_local_coordinates_mm"]
        models = a["raw"]
        water = d["st"]["water"]
        for g, v in a["groups"].items():
            zones.update({h: g for h in v["all"]})
            ports = d["st"]["ports"][g]
            water_ports[v["fcu"]] = {
                "2": add_vec(d["hyd"]["S"]["ends"][g]["port"], pts),
                "3": add_vec(d["hyd"]["R"]["ends"][g]["port"], pts),
            }
            links[v["fcu"]] = {"2": ports["s"], "3": ports["r"]}
            for t in v["segments"]:
                paths[t["terminal"]] = (t["room"], t["ducts"])
    require(d["sha256"] == revision, "回读与图纸版本不同")
    records = {}
    edges = collections.defaultdict(list)

    def link(h, k, typ, port=None):
        row = dict(handle=k, basis=typ)
        if port:
            row["port"] = port
        if row not in edges[h]:
            edges[h].append(row)

    for h, t in models.items():
        k = KINDS[t["RUNTIME"]]
        ports = {**t["links"], **links.get(h, {})}
        geometry = {
            key: add_vec(t[key], pts) for key in ["START", "END", "PT0", "PT1", "PT2", "PT3"] if key in t
        }
        row = dict(
            kind=k,
            zone=zones.get(h),
            geometry=geometry,
            ports=ports,
            fields={
                key: t[key]
                for key in (
                    "RUNTIME",
                    "S3",
                    "S4",
                    "S5",
                    "S18",
                    "R2",
                    "R3",
                    "R5",
                    "R6",
                    "R7",
                    "R8",
                    "R9",
                    "R10",
                    "R27",
                    "R28",
                )
                if key in t
            },
        )
        if k == "terminal" and h in paths and alias in ("gz-5f-h09", "gz-5f-h10"):
            row["room_id"] = "5F-" + str(paths[h][0]).zfill(2)
        if k in ("duct", "terminal"):
            row.update(flow_m3h=t["R27"], width_mm=t["R2"], height_mm=t["R3"])
        if k in ("fcu", "terminal", "flex"):
            row["name"] = t.get("S5")
        if h in water_ports:
            row["water_port_mm"] = water_ports[h]
        if h in paths:
            room, route = paths[h]
            row.update(room=str(room) if room is not None else None, duct_path=route)
            leaf = route[-1]
            require(
                point_dist(t["PT0"][:2], models[leaf]["START"][:2], models[leaf]["END"][:2]) < 0.5,
                "末端超出支路位置",
            )
            link(h, leaf, "terminal_route_xy")
            link(leaf, h, "terminal_route_xy")
        for port, k2 in ports.items():
            if k2 in water:
                require(water[k2]["SYSTYPE"] == {"2": "空冷供水", "3": "空冷回水"}[port], "水口错接")
                link(h, k2, "fcu_reference", port)
                link(k2, h, "reverse_fcu_reference")
            else:
                require(k2 in models and h in models[k2]["links"].values(), "风路未互指")
                link(h, k2, "reciprocal_air", port)
        records[h] = (t["class"], t["layer"], row)
    fitting = {}
    for h, t in water.items():
        kind = NATIVE[t["kind"]]
        geo = {i: add_vec(t[i], pts) for i in ("lo", "hi")}
        service = t["layer"].split("-", 1)[-1]
        r = dict(
            kind=kind, service=service, geometry=geo, fields={k: v for k, v in t.items() if k.isupper()}
        )
        if kind == "pipe_fitting":
            key = (service, tuple(geo["lo"]))
            require(key not in fitting and geo["lo"] == geo["hi"], "水管件节点不唯一")
            fitting[key] = h
            r.update(name=t["FITTINGTYPE"], degree=t["INUMBER"])
        else:
            require(service == t["SYSTYPE"], "介质不符")
            r.update(dn=t["DNDIAMETER"], length_mm=t["LENGTH"], flow_dir=t["FLOWDIR"])
        records[h] = (t["kind"], t["layer"], r)
    for h, t in water.items():
        if t["kind"] != "TCH_PIPE":
            continue
        r = records[h][2]
        for term, pt in r["geometry"].items():
            k = fitting.get((r["service"], tuple(pt)))
            require(k is not None, "水路缺同系统 XYZ 节点")
            link(h, k, "water_node_xyz", term)
            link(k, h, "water_node_xyz")
    for h in fitting.values():
        require(len(edges[h]) == records[h][2]["degree"], "水节点口数不一致")
    totals = collections.Counter()
    for outlet, (_, seq) in paths.items():
        require(
            len(set(seq)) == len(seq)
            and all(
                x in models and models[x]["RUNTIME"] == 1 and zones[x] == zones[outlet] for x in seq
            ),
            "支路顺序错或跨区",
        )
        for x in seq:
            totals[x] += models[outlet]["R27"]
    if paths:
        require(
            set(totals) == {h for h, t in models.items() if t["RUNTIME"] == 1}
            and all(q == models[h]["R27"] for h, q in totals.items()),
            "路径风量与读回冲突",
        )
    return records, dict(edges), proof, paths


def disk_index(p, key):
    data = run_locked(
        [
            str(SHELL),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(HERE / "index.ps1"),
            "-Drawing",
            str(p),
        ],
        seconds=115,
    )
    require(data["sha256"] == key == digest(p), "读取时 DWG 有变化")
    return data


@functools.lru_cache(maxsize=3)
def _load(p, key):
    alias = by_sha(key)
    data = disk_index(p, key)
    extra, edges, proof, paths = overlays(alias, key)
    rows = {}
    layer_diffs = []
    for h, cl, layer_name, pt, end, text, attr, color in data["items"]:
        require(h not in rows, "重复句柄")
        is_native = cl.startswith("TCH_")
        kind = NATIVE.get(cl, "other_native") if is_native else TYPES.get(cl, "other")
        row = dict(
            handle=h,
            dxf_class=cl,
            layer=layer_name,
            kind=kind,
            native_record=is_native,
            color_index=color,
            evidence="disk_index",
        )
        if pt is not None:
            row["point"] = pt
        if end is not None:
            row["end"] = end
        if text is not None:
            row["text"] = text
        if attr is not None:
            row["display"] = attr
        if h in extra:
            expected_cl, expected_layer, props = extra[h]
            require(cl == expected_cl, "原生类与回读不符：" + h)
            if layer_name != expected_layer:
                require(
                    cl == "TCH_PIPEFITTING"
                    and layer_name.removeprefix("V") == expected_layer.removeprefix("V"),
                    "图层与回读证据不符：" + h,
                )
                row["readback_layer"] = expected_layer
                layer_diffs.append(h)
            row.update(**props, evidence="disk_index+registered_readback")
            row["neighbors"] = sorted(edges.get(h, []), key=lambda v: v["handle"])
        rows[h] = row
    require(
        len(rows) == data["total"]
        and (not proof or {h for h, r in rows.items() if r["native_record"]} == set(extra)),
        "登记版存在未覆盖原生对象",
    )
    return dict(
        path=p,
        sha256=key,
        alias=alias,
        rows=rows,
        paths=paths,
        meta=dict(
            sha256=key,
            reference=alias,
            total=len(rows),
            native_count=data["native"],
            readback_objects=len(extra),
            units=data["units"],
            layouts=data["layouts"][:30],
            layout_names_sha256=fingerprint(data["layouts"]),
            evidence=proof,
            layer_discrepancy_count=len(layer_diffs),
            layer_examples=sorted(layer_diffs)[:10],
            basis="DWG 顶层；专业属性只来自同指纹历史回读，非当前内存。water_node_xyz=同系统端点；terminal_route_xy=定位证据，均非双向原生端口。",
        ),
    )


def load(source, expected=None):
    p = resolve(source)
    key = digest(p)
    if expected is not None:
        require(key == valid_hash(expected), "版本已变化，先重读再预览")
    # Validate the external evidence again even on a warmed DWG cache. Never serve stale attributes.
    name = by_sha(key)
    if name:
        for extra in {
            "s1-a": ["S1-A"],
            "s1-b": ["S1-B"],
            "air-a": ["Air-A"],
            "air-b": ["Air-B"],
            "hydro": ["Air-A"],
        }.get(name, []):
            fixture(extra)
        for evidence in {
            "hydro": ["H07/核验/hydro-final.json"],
            "water": ["H07/核验/water-final.json"],
            "west": ["H08/核验/west-final.json"],
            "gz-5f-h09": ["H09/核验/原生重开检查.json"],
            "gz-5f-h10": [AIR, READ, "master.json"],
        }.get(name, []):
            trusted(evidence)
    m = _load(p, key)
    require(digest(p) == key, "输入图发生变化")
    return m


def coords(r):
    if "point" in r:
        return [r["point"]] + ([r["end"]] if "end" in r else [])
    return list(r.get("geometry", {}).values())


def brief(r):
    obj = {
        k: r[k]
        for k in (
            "handle",
            "dxf_class",
            "kind",
            "layer",
            "zone",
            "room",
            "room_id",
            "name",
            "flow_m3h",
            "dn",
            "evidence",
        )
        if k in r
    }
    if "text" in r:
        obj["text_sample"] = r["text"][:100]
    pts = coords(r)
    if pts:
        obj["anchor"] = pts[0]
    return obj


def find(
    source,
    kind="",
    zone="",
    layer="",
    contains="",
    near_mm=None,
    radius_mm=None,
    limit=12,
    offset=0,
    expected_sha256=None,
):
    require(
        all(type(t) is str and len(t) <= 100 for t in (kind, zone, layer, contains))
        and type(limit) is int
        and 1 <= limit <= 50
        and type(offset) is int
        and 0 <= offset <= 150000,
        "过滤参数错误",
    )
    require((near_mm is None) == (radius_mm is None), "坐标和半径成对提供")
    if near_mm is not None:
        require(
            type(near_mm) is list
            and len(near_mm) in (2, 3)
            and all(type(x) in (float, int) and abs(x) <= 1e9 for x in near_mm)
            and type(radius_mm) in (float, int)
            and 0 < radius_mm <= 100000,
            "坐标应为 XY/XYZ 毫米，半径 0–100000",
        )
    if offset:
        require(expected_sha256 is not None, "翻页需给第一页 SHA256")
    m = load(source, expected_sha256)
    out = []
    counts = collections.Counter()
    unlocated = 0
    if near_mm is not None:
        require(m["meta"]["units"] == "Millimeters", "未知单位不能按毫米定位")
    for h, t in m["rows"].items():
        if (
            (kind and not (kind == t["kind"] or (kind == "native" and t["native_record"])))
            or (zone and zone != t.get("zone"))
            or (layer and layer != t["layer"])
        ):
            continue
        if (
            contains
            and contains.casefold()
            not in " ".join(
                str(t.get(n) or "")
                for n in (
                    "handle",
                    "dxf_class",
                    "name",
                    "text",
                    "layer",
                    "service",
                    "room",
                    "room_id",
                    "zone",
                )
            ).casefold()
        ):
            continue
        dist = 0
        if near_mm is not None:
            ps = [p[: len(near_mm)] for p in coords(t)]
            if not ps:
                unlocated += 1
                continue
            dist = (
                point_dist(near_mm, *ps)
                if len(ps) == 2 and t["kind"] in ("line", "duct", "pipe")
                else min(math.dist(near_mm, x) for x in ps)
            )
            if dist > radius_mm:
                continue
        counts[t["kind"]] += 1
        out.append((dist, int(h, 16), h))
    out.sort()
    items = []
    for dist, _, h in out[offset : offset + limit]:
        b = brief(m["rows"][h])
        items.append(b)
        if near_mm is not None:
            b["distance_mm"] = round(dist, 4)
    return dict(
        **m["meta"],
        matches=len(out),
        counts=dict(counts),
        unlocated_excluded=unlocated,
        offset=offset,
        next_offset=offset + limit if offset + limit < len(out) else None,
        items=items,
    )


def get(m, h):
    h = handle(h)
    require(h in m["rows"], "未找到该图顶层句柄")
    return m["rows"][h]


def inspect(source, expected_sha256, handle, depth=1):
    require(type(depth) is int and 0 <= depth <= 3, "深度为 0–3")
    m = load(source, expected_sha256)
    r = get(m, handle)
    seen = {r["handle"]}
    front = set(seen)
    context = []
    for level in range(depth):
        front = {e["handle"] for h in front for e in m["rows"][h].get("neighbors", [])} - seen
        seen.update(front)
        for h in sorted(front):
            context.append(dict(hops=level + 1, **brief(m["rows"][h])))
    record = dict(r)
    if len(r.get("text", "")) > 600:
        record.update(text=r["text"][:600], text_truncated=True)
    return dict(
        **m["meta"],
        object=record,
        object_sha256=fingerprint(r),
        context=context[:64],
        truncated=len(context) > 64,
        live_read=False,
    )
