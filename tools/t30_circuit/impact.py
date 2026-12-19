"""R27 arithmetic hypotheses only: no modification or object references usable by a writer."""

from decimal import Decimal
from eng import require
from t30_local.model import fingerprint
from t30_recovery.store import focus_key
from t30_resave.store import order
from .trace import total, diff
from .graph import pos


def bind(meta, circuit):
    return fingerprint([meta, "circuit-R27-v1", circuit["summary"]["evidence_sha256"]])


def amount(x):
    require(
        pos(x) and x <= 1_000_000 and Decimal(str(x)).as_tuple().exponent >= -6,
        "风量字段限正数、至多六位小数、上限 1000000",
    )
    return float(x)


def calculate(meta, circuit, root, digest, policy, changes, include_xy):
    s = circuit["summary"]
    require(
        s["comparable"] and not s["blocking"] and s["fcu"] == [root], "只接受没有拓扑阻塞的唯一盘管根"
    )
    require(bind(meta, circuit) == digest, "引用树指纹不符，按本版重新追踪")
    require(
        type(include_xy) is bool and (include_xy or not s["warnings"].get("plane_only_no_reference")),
        "存在仅平面候选；如确需条件试算须明确 include_xy_only=true",
    )
    require(
        not (
            {
                "hint_section_difference",
                "hint_section_missing",
                "no_equipment_endpoint_check",
                "duct_section_unresolved",
            }
            & s["warnings"].keys()
        ),
        "接口证据或直管截面不足，只列诊断",
    )
    require(policy in ("retain_outlets", "retain_ducts", "change_outlets"), "未知比较策略")
    x0 = {item["terminal"]: amount(item["R27"]) for item in circuit["outlets"]}
    after = x0.copy()
    require(0 < len(after) <= 160 and len(circuit["ducts"]) <= 200, "超出单次局部试算上限")
    for d in circuit["ducts"]:
        amount(d["raw_R27"])
    if policy == "retain_outlets":
        require(changes is None and s["delta_count"] > 0, "保留风口仅用于已有差异的支路，不传目标")
    elif policy == "retain_ducts":
        require(changes is None and s["delta_count"] > 0, "保留直管仅用于已有差异的支路，不传目标")
        # A non-leaf conduit fixes the sum of its descendants. No assumptions about split ratios.
        for d in circuit["ducts"]:
            keys = d["direct_outlets"]
            if not keys:
                continue
            if d["sum_minus_duct"] == 0:
                continue
            require(
                len(keys) == 1 or len({x0[k] for k in keys}) == 1,
                "原末支风口不等量，不能推定分配；另给明确逐口工况",
            )
            q = Decimal(str(d["raw_R27"])) / len(keys)
            require(q == q.quantize(Decimal("0.000001")), "均分不能在六位小数内表示，不分摊尾差")
            for key in keys:
                after[key] = amount(float(q))
    else:
        require(type(changes) is dict and 1 <= len(changes) <= 32, "明确调整 1–32 个风口的 R27")
        require(s["delta_count"] == 0, "基准已有差异；用保留风口或保留直管策略单独处理")
        seen = set()
        for raw, val in changes.items():
            h = focus_key(raw)
            require(h and h in after and h not in seen, "风口不属于本支路或发生重复")
            seen.add(h)
            v = amount(val)
            require(v != after[h], "输入包含未改变的风口")
            after[h] = v

    def rec(k, kind, old, new):
        return dict(handle=k, kind=kind, field="R27", before=old, after=new, delta=diff(new, old))

    edits = [rec(k, "terminal", x0[k], after[k]) for k in order(x0) if after[k] != x0[k]]
    summary = []
    by_terminal = {k: [] for k in x0}
    for d in circuit["ducts"]:
        h = d["duct"]
        members = d["terminal_handles"]
        before = d["raw_R27"]
        value = amount(total(after[j] for j in members))
        if policy == "retain_ducts":
            require(before == value, "保留全部直管时上下游不守恒，不能生成建议")
        if before != value:
            edits.append(rec(h, "duct", before, value))
        summary.append(
            dict(
                duct=h,
                before=before,
                after=value,
                terminal_count=len(members),
                unchanged=before == value,
            )
        )
        for j in members:
            by_terminal[j].append(h)
    for item in circuit["outlets"]:
        require(by_terminal[item["terminal"]] == item["duct_path"], "风口与管段反向核对失败")
    tee = []
    for item in circuit["tees"]:
        q = item["split_candidate"]
        legs = []
        seen = set()
        for b in q["branches"]:
            keys = b["outlets"]
            require(not seen.intersection(keys), "同一末端出现在两条支路")
            seen.update(keys)
            legs.append(
                dict(
                    slot=b["slot"],
                    peer=b["peer"],
                    before=b["terminal_sum"],
                    after=total(after[j] for j in keys),
                )
            )
        combined = total(after[j] for j in seen)
        require(len(legs) == 2 and total(t["after"] for t in legs) == combined, "分风残差非零")
        tee.append(
            dict(
                tee=item["tee"],
                inlet_slot=q["inlet_slot"],
                before=q["terminal_sum"],
                after=combined,
                branches=legs,
            )
        )
    require(0 < len(edits) == len({x["handle"] for x in edits}), "无变化或重复对象")
    value = dict(
        fcu=root,
        policy=policy,
        circuit_sha256=digest,
        projection_only=True,
        conditional_xy=bool(s["warnings"].get("plane_only_no_reference")),
        sum_before=total(x0.values()),
        sum_after=amount(total(after.values())),
        fields=edits,
        checked_ducts=summary,
        tees=tee,
        unchanged_ducts=order(x["duct"] for x in summary if x["unchanged"]),
        affected_paths=[
            dict(terminal=k, duct_path=by_terminal[k]) for k in order(x0) if after[k] != x0[k]
        ],
        limits="只对图内 R27 做算术对照，不调机组选型、静压、尺寸或文字。保留直管只对原等量风口试均分，非设计建议。",
    )
    return value | dict(projection_sha256=fingerprint(value))
