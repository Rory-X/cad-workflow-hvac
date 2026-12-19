"""Bidirectional disk-reference evidence. No operation or COM access in this module."""

from collections import Counter
import math
from eng import require
from t30_local import model
from t30_engine import air, identify
from .codec import TYPES, decode_record, AIR, WATER, MODERN
from . import VERSION


def endpoint(r, slot):
    k = r["kind"]
    g = r["geometry"]
    if k in ("duct", "pipe", "legacy_duct"):
        return g.get({"1": "START", "2": "END"}.get(slot))
    if k in ("pipe_fitting", "legacy_outlet"):
        return g.get("PT0")
    if k == "legacy_node":
        return g.get("PT" + str(int(slot) - 1))
    if k in ("reducer", "tee", "flange", "elbow"):
        return g.get({"1": "PT0", "2": "PT2", "3": "PT3"}.get(slot))
    return None


def checked_ref(a, b, slot):
    h = a["handle"]
    j = b["handle"]
    back = [s for s, v in b["ports"].items() if v == h]
    edge = dict(handle=j, slot=slot, reciprocal=False)
    if a["kind"] == "fcu" and slot in ("2", "3") and b["kind"] == "pipe":
        edge["basis"] = "fcu_to_pipe_only"
        return edge
    if h == j or len(back) != 1 or list(a["ports"].values()).count(j) != 1:
        edge["basis"] = "ambiguous_or_one_way"
        return edge
    if (a["kind"] == "pipe_valve" and b["kind"] in ("pipe", "legacy_duct")) or (
        a["kind"] == "legacy_outlet" and b["kind"] == "legacy_duct" and h not in b["ports"].values()
    ):
        edge["basis"] = "inline_check_required"
        return edge
    edge.update(reciprocal=True, peer_slot=back[0])
    p = endpoint(a, slot)
    q = endpoint(b, back[0])
    if p is not None and q is not None:
        error = math.dist(p, q)
        edge.update(
            gap_drawing_units=round(error, 6),
            basis="reciprocal_xyz" if error <= 0.15 else "reciprocal_gap",
        )
    else:
        edge["basis"] = "reciprocal_ids_only"
    return edge


def connect(rows):
    for h, r in rows.items():
        r["links"] = []
    for h, r in rows.items():
        for slot, j in r["ports"].items():
            peer = rows.get(j)
            if (
                r["kind"] in ("legacy_outlet", "pipe_valve")
                and peer
                and peer["kind"] in ("legacy_duct", "pipe")
                and h in peer.get("other_references", [])
            ):
                continue
            edge = (
                checked_ref(r, peer, slot)
                if peer
                else dict(handle=j, slot=slot, reciprocal=False, basis="outside_read_set")
            )
            r["links"].append(edge)
            if edge["basis"] == "fcu_to_pipe_only":
                peer["links"].append(
                    dict(handle=h, basis="reverse_fcu_to_pipe_only", peer_slot=slot, reciprocal=False)
                )
        if r["kind"] not in ("pipe", "legacy_duct"):
            continue
        for j in r["other_references"]:
            t = rows.get(j)
            if not t or t["kind"] not in ("pipe_valve", "legacy_outlet") or h not in t["ports"].values():
                continue
            p = t["geometry"]["PT0"]
            g = r["geometry"]
            dims = 2 if t["kind"] == "legacy_outlet" else 3
            gap = model.point_dist(p[:dims], g["START"][:dims], g["END"][:dims])
            basis = ("inline_xy_only" if dims == 2 else "inline_xyz") if gap <= 0.15 else "inline_offset"
            r["links"].append(
                dict(handle=j, basis=basis, gap_drawing_units=round(gap, 6), reciprocal=True)
            )
            t["links"].append(
                dict(handle=h, basis=basis, gap_drawing_units=round(gap, 6), reciprocal=True)
            )
    for r in rows.values():
        r["links"].sort(key=lambda q: (q.get("slot", ""), q["handle"]))


def infer_sections(rows):
    # For the AC1032 family only. Do not assume a short valve's serialized R2 is in mm.
    for h, r in rows.items():
        if r["layout_tag"] != 22072 or r["kind"] not in ("duct", "flex"):
            continue
        evidence = []
        for e in r["links"]:
            if e["basis"] not in ("reciprocal_xyz", "reciprocal_ids_only"):
                continue
            j = e["handle"]
            neighbor = rows[j]
            peer = neighbor["kind"]
            if peer not in ("flange", "tee", "elbow", "reducer") or neighbor["layout_tag"] != 22072:
                continue
            if r["kind"] == "duct" and e["basis"] != "reciprocal_xyz":
                continue
            try:
                w, ht = air.section(neighbor, e["peer_slot"])
            except (ValueError, KeyError):
                continue
            if min(w, ht) <= 0:
                continue
            evidence.append((j, w, ht))
        if not evidence:
            r["warnings"].append("no_section_reference")
            continue
        if len({(w, ht) for j, w, ht in evidence}) != 1:
            r["warnings"].append("different_peer_sections")
            continue
        r["inferred"]["section"] = dict(
            value=list(evidence[0][1:]),
            peers=sorted(j for j, _, _ in evidence),
            basis="matching_rigid_ports" if r["kind"] == "duct" else "matching_flex_peer_ids",
        )


def index(data):
    rows = {}
    unsupported = {}
    seen = set()
    counts = Counter()
    version = data["version"]
    require(
        0 <= data["native"] <= data["top"] <= 150000
        and data["native"] == len(data["items"]) + sum(data["other"].values()),
        "class coverage mismatch",
    )
    require(len(data["items"]) <= 10000, "object budget exceeded")
    for record in data["items"]:
        h, cl, layer = record[:3]
        require(
            len(record) == 9
            and model.handle(h) == h
            and h not in seen
            and cl in TYPES
            and type(layer) is str
            and len(layer) <= 512,
            "malformed identity",
        )
        seen.add(h)
        try:
            r = decode_record(record, version)
            rows[h] = r
            counts[r["kind"]] += 1
        except (ValueError, IndexError, KeyError, OverflowError, TypeError) as exc:
            issue = str(exc)[:90] if type(exc) is ValueError else type(exc).__name__
            unsupported[h] = dict(handle=h, dxf_class=cl, layer=layer, reason=issue)
    connect(rows)
    infer_sections(rows)
    edges = Counter()
    seen_edges = set()
    for h, r in rows.items():
        for e in r["links"]:
            if e["basis"] == "reverse_fcu_to_pipe_only":
                continue
            if e["reciprocal"]:
                key = tuple(sorted((h, e["handle"])))
                if key in seen_edges:
                    continue
                seen_edges.add(key)
            edges[e["basis"]] += 1
    warnings = []
    if data["units"] != "Millimeters":
        warnings.append("单位未证实为毫米，仅采用图内数值；不能跨图套用距离或直接选径")
    if unsupported:
        warnings.append("存在未支持或不一致记录，不据此推断完整图纸")
    if data["other"]:
        warnings.append("另有本接口不解析的 TCH 类")
    if edges["reciprocal_gap"] or edges["outside_read_set"] or edges["ambiguous_or_one_way"]:
        warnings.append("部分引用未核成；未自动接通")
    summary = dict(
        engine_version=VERSION,
        sha256=model.valid_hash(data["sha256"]),
        version=version,
        units=data["units"],
        top=data["top"],
        tch=data["native"],
        selected_records=len(seen),
        parsed=len(rows),
        unmapped_selected=len(unsupported),
        other_classes=data["other"],
        kinds=dict(counts),
        edges=dict(edges),
        rejections=dict(Counter(e["reason"] for e in unsupported.values())),
        unsupported_examples=list(unsupported.values())[:6],
        inferred_sections=sum("section" in o["inferred"] for o in rows.values()),
        alternate_points=sum("historic_points_not_wcs" in o for o in rows.values()),
        warnings=warnings,
        write_allowed=False,
        scope="磁盘指定顶层记录。旧图字段为原值或候选，非 COM 实值；互指不等于经过系统选择。阈值 0.15 图内单位。",
    )
    return dict(summary=summary, rows=rows, unsupported=unsupported)


def projection_basis(idx):
    s = idx["summary"]
    require(
        s["version"] == MODERN
        and s["units"] == "Millimeters"
        and not s["unmapped_selected"]
        and not s["other_classes"],
        "仅限完整覆盖的 AC1032 毫米对象",
    )
    frame = {}
    evidence = {}
    for h, r in idx["rows"].items():
        cls = r["dxf_class"]
        raw = r["fields"]
        k = r["kind"]
        g = r["geometry"]
        require(
            cls in AIR | WATER and k in air.AIR | {"pipe", "pipe_fitting"}, "未支持的运行时类型 " + h
        )
        if k == "pipe":
            require(raw.get("SYSTYPE"), "缺少管种")
        f = raw.copy()
        proof = r["inferred"].get("section")
        if k in ("duct", "flex"):
            require(proof, "未实测截面且没有相邻关联证据 " + h)
            evidence[h] = proof
            # Only ever use the derived pair in this explicitly labelled scratch projection.
            f["R2"], f["R3"] = proof["value"]
        if k in air.AIR:
            require(
                all(
                    e["basis"] in ("reciprocal_xyz", "reciprocal_ids_only", "fcu_to_pipe_only")
                    for e in r["links"]
                ),
                "未核成风路 " + h,
            )
            if k != "fcu":
                require(f.get("S3") == "送风", "非已验证送风系统 " + h)
        from t30_local.live import CLASSES

        frame[h] = dict(
            handle=h,
            kind=k,
            dxf_class=cls,
            object_name=CLASSES[cls],
            layer=r["layer"],
            fields=f,
            geometry=g,
            ports=r["ports"] if k in air.AIR else {},
        )
    derived, trees = identify.infer(frame)
    derived.update(
        sha256=s["sha256"],
        source="disk:" + s["sha256"][:12],
        proof="independent_disk_with_section_estimates",
    )
    return derived, trees, evidence
