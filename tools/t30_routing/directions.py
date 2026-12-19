"""Keep endpoint order, prior FLOWDIR, and flow inferred from service separate."""

import math
from eng import BASE, require
from hvac_stage.store import regular, sha, decode, case, closed, short_id, number
from t30_disk import store
from t30_local.model import fingerprint
from t30_systems import bind

PINS = {
    "fine-total.json": "b9c08cb6b9d05a68648b8c58a91768e6604c5d2cb2fc97f811a43071d273724a",
    "isolated.json": "985e82bd5470639b7337f57588569d5cdbe03884239005e686337fdad05b0a93",
    "check7.json": "23d9878abce5ec5948c37942a57874289a07cf96eacb6449f96a19cf4c008d2a",
    "Adjust.dwg": "0a9585f7338ebc36a5c0b37ec75c955fdcaef53258e46ec5f68c87c1e3add166",
    "Seven.dwg": "1f88c46327be7db6d456e34de2f2b5c5bd4b51221ffc55aba5130a110e0859dd",
}
FWD = "起点->终点"
REV = "终点->起点"


def archive(name):
    p = regular(BASE / "runs/H10-d52e1cbc88" / name)
    require(sha(p) == PINS[name], "历史阶段版次已变 " + name)
    if p.suffix == ".dwg":
        return store.load(str(p), PINS[name])["rows"]
    v = decode(p)
    require(sha(p) == PINS[name], "历史回读在读取期间变化")
    return v


def observe(row, v):
    closed(v, ["evidence_id", "native_start", "native_end", "flowdir", "arrow_from", "arrow_to"])
    short_id(v["evidence_id"])
    for k in ("native_start", "native_end", "arrow_from", "arrow_to"):
        require(type(v[k]) is list and len(v[k]) == 3, "需 WCS 三坐标")
        [number(x, k, -1e9, 1e9) for x in v[k]]
    require(v["flowdir"] in (FWD, REV), "无效流向字段")
    a, b = row["disk_order"]
    u, w = v["native_start"], v["native_end"]
    f, g = v["arrow_from"], v["arrow_to"]

    def sense(x, y):
        direct = max(math.dist(x, a), math.dist(y, b)) <= 0.15
        inverse = max(math.dist(x, b), math.dist(y, a)) <= 0.15
        require(direct != inverse, "两端无法唯一对上同版管件，请给完整端点而非局部箭头坐标")
        return direct

    nat = sense(u, w)
    arrow = sense(f, g)
    field = nat == (v["flowdir"] == FWD)
    need = row["required_flag_if_first_is_start"] == FWD
    flags = []
    if v["flowdir"] != row["final_flag"]:
        flags.append("与同版重开字段不同")
    if field != arrow:
        flags.append("字段与所报箭头不同")
    if arrow != need:
        flags.append("所报箭头与供回拓扑相反")
    return dict(
        evidence_id=v["evidence_id"],
        native_start_is_first=nat,
        field_matches_arrow=field == arrow,
        arrow_matches_service=arrow == need,
        conflicts=flags,
        independently_verified=False,
    )


def compare(ctx, prior, middle, final, pre, post, reopened, last, observations=None):
    require(ctx.get("crosscheck") and ctx["sha256"] == bind.H10_SHA, "仅限 H10 登记同版")
    obs = {} if observations is None else observations
    require(type(obs) is dict and set(obs) <= ctx["pipes"].keys(), "观测必须按本版水管句柄给出")
    changes = []
    alerts = []
    details = {}
    vert = []
    stable = []
    pre_alarm = []
    matches = []
    for h, r in sorted(ctx["pipes"].items()):
        x, y, z = prior[h], middle[h], final[h]
        u, v, w, t = pre[h], post[h], reopened[h], last[h]
        require(
            x["kind"] == y["kind"] == z["kind"] == "pipe"
            and y == z
            and all(q["SYSTYPE"] == r["service"] for q in (u, v, w, t)),
            "阶段管段身份、口序或字段变化 " + h,
        )
        for k in ("FLOWDIR", "SELEVATION", "EELEVATION", "LENGTH", "DNDIAMETER"):
            require(v[k] == w[k] == t[k], "重开字段不一致 " + h + " " + k)
        a, b = [z["geometry"][k] for k in ("START", "END")]
        p, q = z["ports"]["1"], z["ports"]["2"]
        require(
            set((p, q)) == set((r["inlet"], r["outlet"]))
            and all(math.dist(pt, final[n]["geometry"]["PT0"]) <= 0.15 for n, pt in ((p, a), (q, b))),
            "端口与节点错配",
        )
        require(u["FLOWDIR"] in (FWD, REV) and v["FLOWDIR"] in (FWD, REV), "无有效方向记录")
        require(max(abs(a[2] - t["SELEVATION"]), abs(b[2] - t["EELEVATION"])) <= 0.15, "标高与点序冲突")
        if abs(a[2] - b[2]) > 0.15:
            vert.append(h)
        unchanged = all(x[k] == y[k] for k in ("geometry", "ports", "fields", "layer"))
        if unchanged:
            stable.append(h)
        desired = FWD if p == r["inlet"] else REV
        changed = u["FLOWDIR"] != t["FLOWDIR"]
        alarm = desired != t["FLOWDIR"]
        if changed:
            require(
                unchanged and {k for k in u if u[k] != v[k]} == {"FLOWDIR"},
                "改方向还涉及其他字段，单独比较 " + h,
            )
            changes.append(h)
        if alarm:
            alerts.append(h)
        if unchanged and u["FLOWDIR"] != desired:
            pre_alarm.append(h)
        if (a < b) == (t["FLOWDIR"] == desired):
            matches.append(h)
        row = dict(
            zone=r["zones"],
            service=r["service"],
            disk_order=[a, b],
            disk_nodes=[p, q],
            required_nodes=[r["inlet"], r["outlet"]],
            required_flag_if_first_is_start=desired,
            prior_flag=u["FLOWDIR"],
            final_flag=t["FLOWDIR"],
            comparable_geometry=unchanged,
            flag_changed=changed,
            review=alarm,
        )
        if h in obs:
            row["reported_check"] = observe(row, obs[h])
        if changed or alarm or h in obs:
            details[h] = row
    require(
        set(alerts) == {x["handle"] for x in ctx["crosscheck"]["flowdir_ambiguities"]},
        "同版二次回算不一致",
    )
    out = dict(
        source_sha256=ctx["sha256"],
        pinned=PINS,
        pipes=len(ctx["pipes"]),
        geometry_and_refs_stable=len(stable),
        changed_geometry_or_dn=sorted(set(ctx["pipes"]) - set(stable)),
        vertical_elevation_order_matches=len(vert),
        sorted_bbox_matches=len(matches),
        pre_review_on_stable=pre_alarm,
        flag_changes=changes,
        review=alerts,
        changed_and_review=sorted(set(changes) & set(alerts)),
        changed_not_review=sorted(set(changes) - set(alerts)),
        review_without_change=sorted(set(alerts) - set(changes)),
        details=details,
        reported_count=len(obs),
        can_write=False,
        verified_arrow_count=0,
        scope="独立比较两次历史工作副本、保存前后字段及 H10 登记版。竖管起终标高有区分，水平管同标高不能据此命名起点。输入观测只做一致性校验，不认证来源、不消除历史待查、不翻转。",
    )
    return {**out, "trace_sha256": fingerprint(out)}


def trace(expected_sha256, observations=None):
    ctx = bind.build(bind.H10, expected_sha256)
    final = store.load(bind.H10, expected_sha256)["rows"]
    last = case("H10/核验/天正重开回读.json")
    require(last["sha256"] == expected_sha256, "不同登记版")
    return compare(
        ctx,
        archive("Adjust.dwg"),
        archive("Seven.dwg"),
        final,
        archive("fine-total.json")["water"],
        archive("isolated.json"),
        archive("check7.json")["st"]["water"],
        last["st"]["water"],
        observations,
    )
