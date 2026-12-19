"""Independent contract between disk evidence, measured T30 fields, and expected patch. No COM dependency at import."""

from copy import deepcopy
import math
from eng import require
from t30_engine import identify, air, resize
from t30_local import model, live
from t30_disk import query, evidence
from t30_intent import audit, planner
from . import records


def covered(index):
    s = index["summary"]
    rows = index["rows"]
    require(
        s["version"] == "AC1032"
        and s["units"] == "Millimeters"
        and not s["unmapped_selected"]
        and not s["other_classes"]
        and 1 <= len(rows) == s["tch"] <= 2400,
        "仅完整 AC1032 毫米、已支持专业类，1–2400 件",
    )
    m, trees, _ = evidence.projection_basis(index)
    water = set()
    arms = {}
    for h in trees:
        require(
            rows[h]["kind"] == "fcu" and rows[h]["fields"]["S4"] == "风机盘管",
            "必须能追到唯一盘管的完整分区，不补造入口",
        )
        if "2" in rows[h]["ports"]:
            pair = query.water(index, h)["water"]
            arms[h] = {slot: side["path"] for slot, side in pair.items()}
            for side in pair.values():
                water.update(side["path"])
    for h, v in rows.items():
        if v["kind"] in ("pipe", "pipe_fitting"):
            require(
                h in water
                and all(
                    edge["basis"] in ("reciprocal_xyz", "reverse_fcu_to_pipe_only")
                    for edge in v["links"]
                ),
                "未接水路或断口 " + h,
            )
            if v["kind"] == "pipe":
                a, b = v["geometry"]["START"], v["geometry"]["END"]
                require(
                    sum(abs(u - t) > 1e-5 for u, t in zip(a, b, strict=True)) == 1
                    and "DNDIAMETER" in v["inferred"]
                    and all(n in rows and rows[n]["kind"] == "pipe" for n in v["other_references"]),
                    "非已读正交水管或未核附件 " + h,
                )
        else:
            require(v["layout_tag"] == 22072 and v["fields"].get("I0", 0) == 0, "非矩形送风构件族 " + h)
    return m, trees, arms


def near(v, w, tol=0.002):
    if type(w) in (int, float):
        return type(v) in (float, int) and math.isfinite(v) and abs(v - w) <= tol
    if type(w) is list:
        return (
            type(v) is list
            and len(v) == len(w) == 3
            and all(type(n) in (int, float) and math.isfinite(n) for n in v)
            and math.dist(v, w) <= tol
        )
    return type(v) is type(w) and v == w


def canonical(view):
    return {
        h: dict(
            flow=t["total_m3h"],
            members=t["members"],
            edges=t["reciprocal_edges"],
            outlets={j: (a["flow_m3h"], a["ducts"]) for j, a in t["terminals"].items()},
            tees=t["tees"],
        )
        for h, t in view.items()
    }


def compare_frame(index, frame):
    m, trees, arms = covered(index)
    ref = m["frame"]
    require(set(ref) == set(frame), "实测对象集合不完整")
    fields = coords = ports = 0
    for h, r in ref.items():
        z = frame[h]
        require(
            z.keys() == r.keys()
            and all(
                z[k] == r[k] for k in ("handle", "kind", "dxf_class", "object_name", "layer", "ports")
            ),
            "身份、层或原生引用不符 " + h,
        )
        ports += len(z["ports"])
        f = z["fields"]
        g = z["geometry"]
        k = r["kind"]
        fields += len(f)
        coords += len(g)
        if k in ("pipe", "pipe_fitting"):
            if k == "pipe":
                a, b = r["geometry"]["START"], r["geometry"]["END"]
                d = index["rows"][h]["inferred"]["DNDIAMETER"]["value"]
                require(
                    set(f) == {"SYSTYPE", "LENGTH", "DNDIAMETER", "FLOWDIR", "SELEVATION", "EELEVATION"}
                    and f["SYSTYPE"] == r["fields"]["SYSTYPE"]
                    and near(f["DNDIAMETER"], d, 0)
                    and near(f["LENGTH"], math.dist(a, b), 0.15)
                    and f["FLOWDIR"] in ("起点->终点", "终点->起点")
                    and all(
                        near(x, y, 0.15)
                        for x, y in zip(sorted([f["SELEVATION"], f["EELEVATION"]]), sorted([a[2], b[2]]))
                    ),
                    "供回服务/管径/长度/标高不符合 " + h,
                )
            else:
                a = b = r["geometry"]["PT0"]
                n = len(index["rows"][h]["ports"])
                require(
                    set(f) == {"FITTINGTYPE", "INUMBER"}
                    and near(f["INUMBER"], n, 0)
                    and f["FITTINGTYPE"] == {1: "堵头", 2: "弯头", 3: "三通"}[n],
                    "管件与水口数不符 " + h,
                )
            require(
                set(g) == {"lo", "hi"}
                and near(g["lo"], [min(x, y) for x, y in zip(a, b)], 0.15)
                and near(g["hi"], [max(x, y) for x, y in zip(a, b)], 0.15),
                "水侧坐标异常 " + h,
            )
            continue
        rt = r["fields"]["RUNTIME"]
        required = {"RUNTIME", *live.AIR_KEYS[rt]}
        keys = {x for x in required if x.startswith("PT") or x in ("START", "END")}
        # T30 omits PT1 on the tee family; require every point present in the evidence, never add a fictitious PT1.
        if rt == 5 and "PT1" not in r["geometry"]:
            keys.discard("PT1")
            required.discard("PT1")
        require(
            set(g) == keys and set(f) == required - keys and set(r["geometry"]) == keys,
            "实测项目覆盖不足 " + h,
        )
        for p, v in g.items():
            require(near(v, r["geometry"][p]), "实测坐标不符 " + h + "." + p)
        for p, v in f.items():
            require(
                p in r["fields"] and near(v, r["fields"][p], 0 if p in ("RUNTIME", "R27") else 0.001),
                "实测字段或推导截面不符 " + h + "." + p,
            )
    _, rebuilt = identify.infer(frame)
    require(canonical(trees) == canonical(rebuilt), "磁盘与实测供风树不一致")
    return dict(
        native=len(frame),
        fields=fields,
        coordinates=coords,
        air_and_device_references=ports,
        systems=len(trees),
        outlets=sum(len(t["terminals"]) for t in trees.values()),
        units_with_water=len(arms),
        tree_sha256=model.fingerprint(canonical(trees)),
        water_paths_sha256=model.fingerprint(arms),
        frame_sha256=model.fingerprint(frame),
    )


def intent_check(index, plan):
    m, trees, arms = covered(index)
    ids = plan["targets"]
    op = plan["action"]["op"]
    rows = index["rows"]
    items = plan["changes"]
    require(
        1 <= len(ids) <= 32
        and set(ids) <= rows.keys()
        and len(set(ids)) == len(ids)
        and 1 <= len(items) <= 128,
        "操作目标无效",
    )
    projected = deepcopy(m["frame"])
    expected = {}
    field = None
    if op == "rename_fcu":
        require(len(ids) == 1 and ids[0] in trees, "只能改一台盘管")
        from t30_local.plan import action

        require(action(plan["action"]) == plan["action"], "盘管代号语义不符")
        key = ids[0]
        old = rows[key]["fields"]["S5"]
        new = plan["action"]["tag"]
        require(
            old
            and all(
                h == key or rows[h]["fields"].get("S5", "").casefold() != new.casefold() for h in trees
            ),
            "代号冲突",
        )
        expected[key] = new
        field = "S5"
        root = key
    else:
        require(
            op in ("set_flow", "room_total", "room_each")
            and all(rows[h]["kind"] == "terminal" for h in ids),
            "只接受送风末端改量或盘管改代号",
        )
        field = "R27"
        roots = [key for key, t in trees.items() if set(ids) <= t["terminals"].keys()]
        require(len(roots) == 1, "不能跨分区同时改量")
        root = roots[0]
        net = air.network(m, root)
        target = plan["details"]["new_per_outlet"]
        require(set(target) == set(ids), "末端清单不一致")
        requested = plan["action"]["flow_m3h"]
        if op == "room_total":
            require(abs(math.fsum(target.values()) - requested) < 0.000001, "整室合计变化")
            baseline = math.fsum(rows[h]["fields"]["R27"] for h in ids)
            require(
                all(
                    abs(target[h] - requested * rows[h]["fields"]["R27"] / baseline) < 0.000101
                    for h in ids
                ),
                "原比例与各风口新值不符",
            )
        else:
            require(
                (op != "set_flow" or len(ids) == 1) and all(v == requested for v in target.values()),
                "单口指定量不一致",
            )
        for h, val in target.items():
            require(
                type(val) in (int, float) and 0 < val <= 100000 and round(val, 4) == val, "风量不合法"
            )
            expected[h] = val
        for h in net["ducts"]:
            vals = [target.get(t, rows[t]["fields"]["R27"]) for t in net["loads"][h]]
            q = round(math.fsum(vals), 4)
            require(0 < q <= 100000, "直段流量越界")
            expected[h] = q
    goal = []
    for h, v in expected.items():
        old = rows[h]["fields"][field]
        projected[h]["fields"][field] = v
        if v != old:
            goal.append(planner.event(h, "fields." + field, old, v))
    require(
        planner.order(goal) == items and all(e["field"] in ("fields.R27", "fields.S5") for e in items),
        "原值、目标、系统或传播范围不一致",
    )
    _, after = identify.infer(projected)
    require(set(trees) == set(after) and all(trees[k] == after[k] for k in trees if k != root), "越区")
    return dict(
        root=root,
        from_m3h=trees[root]["total_m3h"],
        to_m3h=after[root]["total_m3h"],
        affected=sorted(expected.keys() & set(plan["expected_top_existing"])),
        trees_before=model.fingerprint(canonical(trees)),
        trees_after=model.fingerprint(canonical(after)),
        water=model.fingerprint(arms),
    )


def patch(before, plan):
    desired = deepcopy(before)
    for c in plan["changes"]:
        h = c["handle"]
        k = c["field"].split(".")[-1]
        f = desired[h]["fields"]
        require(c["field"] in ("fields.R27", "fields.S5") and f[k] == c["before"], "属性已变化")
        f[k] = c["after"]
    _, trees = identify.infer(desired)
    return desired, model.fingerprint(canonical(trees))


def evidence_check(source, candidate, plan, before, changed, reopened, raw_a, raw_b):
    require(
        source.sha == plan["source_sha256"] != candidate.sha
        and raw_a["sha256"] == source.sha
        and raw_b["sha256"] == candidate.sha,
        "版本混用",
    )
    intended = intent_check(source.disk, plan)
    original = compare_frame(source.disk, before)
    want, to_tree = patch(before, plan)
    require(
        to_tree == intended["trees_after"]
        and want == changed == reopened
        and model.fingerprint(want) == model.fingerprint(changed) == model.fingerprint(reopened),
        "预期与保存前后重开帧不符",
    )
    observed = planner.order(resize.fields_delta(before, reopened))
    require(observed == plan["changes"], "实测字段白名单不符")
    final = compare_frame(candidate.disk, reopened)
    require(
        final["tree_sha256"] == to_tree
        and final["water_paths_sha256"] == original["water_paths_sha256"],
        "风路或水侧引用发生偏移",
    )
    plain = audit.top_changes(source.top, candidate.top)
    require(not plain, "模型顶层或布局意外变化")
    decoded = audit.disk_changes(source.disk, candidate.disk)
    require(planner.order(decoded) == observed, "磁盘专业变化与实测不符")
    raws = records.compare(raw_a, raw_b, plan["expected_top_existing"])
    require(raws["raw_change_set_matches"], "普通图元、块内实体或其他专业记录变化")
    return dict(
        before=original,
        reopened=final,
        observed=observed,
        raw=raws,
        unchanged_top=len(source.top["rows"]) - len(set(plan["expected_top_existing"])),
        decoded_match=True,
        selection_verified=False,
        labels_synchronized=False,
    )
