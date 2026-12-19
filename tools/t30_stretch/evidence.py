"""Fixed three-office trials: independent disk projection, terminal- and port-level scope and evidence checks."""

from dataclasses import dataclass
from copy import deepcopy
import math
from eng import require, BASE
from hvac_stage.store import regular, sha, decode
from t30_local import model
from t30_engine import jobs as branch, versions, move, resize, checks, air
from t30_project import records, evidence as project
from t30_disk import store, evidence as disk
from . import VERSION

SEED = "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c"
PLAN = "54ecc110ec707bcc70eb3b599fdc4ba2f33164e3e85de11cab8e7ed2f9a80a3b"
JOB = "stretch-" + PLAN[:32]
MOVING = "137 1B0 1B1 1C4 1C5 1FE 202 20E 210 212 214 216 217 218 219 21A 21B".split()
LONG = ["1C5", "1FE", "202"]
FIXED = ["1D5", "200", "204"]
BOUNDS = [750.0, 6050.0, 1975.0, 8950.0]
AIR_ONLY = "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482"
INDEX = {
    "h14": "d723d9a8cb999d787b3ac84561582309f2c69bef72d79b58c5a859824e4fe9e1",
    "h15": "406ebcf0430c5325195b23e8cec9a4d773497c7052e006108eb0626cb492c509",
}
REF = BASE / "projects/SampleProject/stage-v1/H07/核验/hydro-final.json"
REF_HASH = "727a782db9aff25260f1edb8b6347a7aca090d7164213fd0aa00f27951bd02b0"
fp = model.fingerprint


@dataclass(frozen=True)
class Trial:
    case: str
    m: dict
    plan: dict
    target: dict
    raw: dict
    disk: dict
    projected: dict
    review: dict


def selections(frame):
    return dict(
        air=sorted(k for k, v in frame.items() if v["kind"] in air.AIR),
        water=sorted(k for k, v in frame.items() if v["kind"] in ("pipe", "fcu")),
    )


def verify_frame(m, plan, want, actual, after):
    original = m["frame"]
    ref = want if after else original
    summary = checks.frame_check(ref, actual, 0.00001)
    expected = {v["handle"] for v in plan["edits"]} if after else set()
    require(set(h for h in original if actual[h] != original[h]) == expected, "原生对象改变范围不同")
    require(
        {(x["handle"], x["field"]) for x in resize.fields_delta(original, actual)}
        == ({(x["handle"], x["field"]) for x in plan["edits"]} if after else set()),
        "字段改变范围不同",
    )
    require(all(actual[h] == original[h] for h in FIXED), "固定锚点改变")
    sides = [move.water_chain(m, "137", slot) for slot in ("2", "3")]
    move.verify_water(m, actual, sides)
    key = air.network(m, "air", actual)["report"]
    require(
        key["total_m3h"] == 1800
        and key["members"] == 36
        and key["root"] == "137"
        and key["reciprocal_edges"] == 32
        and key["terminals"] == air.network(m, "air")["report"]["terminals"],
        "送风树或流量变化",
    )
    for k, r in original.items():
        require(
            all(
                type(actual[k]["fields"][field]) in (float, int)
                and math.isfinite(actual[k]["fields"][field])
                if type(n) in (int, float)
                else type(actual[k]["fields"][field]) is type(n)
                for field, n in r["fields"].items()
            ),
            "专业字段类型异常",
        )
    return dict(checked=summary, air=key, arms=[c["chain"] for c in sides], frame_sha256=fp(actual))


def geometry(index, policy):
    """Determine the moved end by the original ordered disk geometry. Do not write BBox values to T30."""
    rows = index["rows"]
    moved = []
    through = []
    pt = deepcopy(index)
    for h, r in rows.items():
        flags = []
        for field, p in r["geometry"].items():
            x, y, z = p
            inside = BOUNDS[0] < x < BOUNDS[2] and BOUNDS[1] < y < BOUNDS[3]
            flags.append(inside)
            if inside:
                pt["rows"][h]["geometry"][field] = [round(x - 50, 6), y, z]
        if any(flags):
            moved.append(h)
        if any(flags) and not all(flags):
            through.append(h)
    require(
        sorted(moved) == MOVING and sorted(through) == LONG and policy["native_handles"] == MOVING,
        "三端选区或跨界件不符",
    )
    cross = pt["rows"]["20E"]
    a, b = cross["geometry"]["START"], cross["geometry"]["END"]
    main = pt["rows"]["1FE"]
    u, v = main["geometry"]["START"], main["geometry"]["END"]
    require(
        cross["other_references"] == ["1FE"]
        and not (set(cross["ports"].values()) & set(main["ports"].values()))
        and u[0] < a[0] == b[0] < v[0]
        and a[1] < u[1] == v[1] < b[1]
        and abs(u[2] - a[2] - 45.32) < 1e-6,
        "异高交叉被错接或改变",
    )
    return pt


def normalized(idx):
    rows = idx["rows"]
    for r in rows.values():
        if r["kind"] in ("duct", "flex"):
            r["inferred"].pop("section", None)
        if r["kind"] == "pipe":
            g = r["geometry"]
            r["inferred"]["LENGTH"]["value"] = round(math.dist(g["START"], g["END"]), 6)
    disk.connect(rows)
    disk.infer_sections(rows)
    return idx


def project_h14(index, p):
    out = deepcopy(index)
    rows = out["rows"]
    for c in p["edits"]:
        key, name = c["field"].split(".")
        v = rows[c["handle"]]
        # This family does not store a directly readable straight-duct width. Confirm independently via every existing rigid peer and host.
        if name == "R2" and v["kind"] == "duct":
            require(
                name not in v[key] and v["inferred"]["section"]["value"][0] == c["before"],
                "原始断面矛盾",
            )
            continue
        require(v[key][name] == c["before"], "盘与预案原值不符 " + c["handle"])
        v[key][name] = deepcopy(c["after"])
    for r in p["derived_lengths"]:
        o = rows[r["handle"]]
        require(o["fields"]["R28"] == r["before_mm"], "变径长度原值不符")
        o["fields"]["R28"] = r["after_mm"]
    normalized(out)
    for c in p["edits"]:
        if c["kind"] == "duct" and c["field"] == "fields.R2":
            v = rows[c["handle"]]["inferred"]["section"]
            require(
                v["value"][0] == c["after"]
                and v["peers"]
                == {"1D8": ["1D6", "1E7"], "1E5": ["1E9"], "1E6": ["1D9", "1E8"]}[c["handle"]],
                "断面或原有相邻管件不符",
            )
    return out


def core(name, model0, plan, want, raw, index):
    require(name in INDEX, "未知试件")
    water = name == "h15"
    key = SEED if water else AIR_ONLY
    anchor = "h13-03" if water else "h13-04"
    require(
        model0["source"] == anchor == plan["source"]
        and model0["sha256"]
        == key
        == plan["source_sha256"]
        == raw["sha256"]
        == index["summary"]["sha256"]
        and fp({k: v for k, v in plan.items() if k != "plan_sha256"})
        == plan["plan_sha256"]
        == (PLAN if water else branch.PLAN)
        and not plan["blocking"],
        "试件或计划变化",
    )
    require(
        raw["records_sha256"] == fp(raw["signatures"]) == INDEX[name]
        and not records.describe(raw)["outside_supported"]
        and raw["top"] == len(model0["rows"]) == (89 if water else 69)
        and raw["total_scanned"] == len(raw["signatures"]) == raw["top"] + 225,
        "基准记录覆盖不完整",
    )
    require(
        set(model0["rows"]) <= raw["signatures"].keys()
        and all(
            not (flags & 5) and on
            for layer, flags, on in raw["layers"]
            if any(
                model0["rows"][h]["layer"] == layer
                for h in plan["native_handles"] + list(plan.get("labels", {}))
            )
        ),
        "目标图层被锁、冻结或关闭",
    )
    before = project.compare_frame(index, model0["frame"])
    bound = None
    notes = []
    if water:
        require(
            len(plan["edits"]) == 32
            and plan["delta_mm"] == [-50.0, 0.0, 0.0]
            and plan["native_handles"] == MOVING,
            "不是三端同轴试件",
        )
        want = deepcopy(model0["frame"])
        for e in plan["edits"]:
            k, q = e["field"].split(".")
            r = want[e["handle"]]
            require(r[k][q] == e["before"], "字段原值异常")
            r[k][q] = deepcopy(e["after"])
        verify_frame(model0, plan, want, want, True)
        projected = normalized(geometry(index, plan))
        sel = selections(want)
        require(sha(regular(REF)) == REF_HASH, "既有双选集试件不符")
        record = decode(REF)
        require(
            record["reopen_equal"]
            and record["ports"] == want["137"]["ports"]
            and all(record["selected_" + k]["selected"] == v for k, v in sel.items())
            and set(sel["water"]) & set(sel["air"]) == {"137"},
            "历史双选集参照不符",
        )
        legend = model0["rows"]["4D"]["text"]
        tag = want["137"]["fields"]["S5"]
        require(legend == "FCU-01   /   FP-204" and tag == "FP-204-H13", "既有标记不同")
        notes.append(
            dict(
                handle="4D",
                display=legend,
                equipment=tag,
                replace=False,
                note="上版普通标牌未同步，严格保护，不在试移内",
            )
        )
        bound = dict(
            wcs_window=BOUNDS,
            rigid=sorted(set(MOVING) - set(LONG)),
            stretch=LONG,
            fixed=FIXED,
            protected_grade_crossing=dict(
                supply="20E", return_pipe="1FE", z_gap_mm=45.32, connected=False
            ),
            flowdir_scope="原实测文字与文件端点顺序都须保留；不证明箭头方向正确",
        )
    else:
        require(plan["projected_frame_sha256"] == fp(want), "投影指纹变化")
        checks.changes_check(model0, plan, want, want)
        projected = project_h14(index, plan)
        sel = dict(air=sorted(want))
    projected_proof = project.compare_frame(projected, want)
    require(
        projected_proof["tree_sha256"] == before["tree_sha256"]
        and projected_proof["water_paths_sha256"] == before["water_paths_sha256"],
        "端口路径或风量被改动",
    )
    ids = sorted(set(plan["native_handles"]) | set(plan.get("labels", {})))
    require(len(ids) == (17 if water else 15), "受控目标集有变")
    review = dict(
        version=VERSION,
        case=name,
        source=anchor,
        source_sha256=key,
        plan_sha256=plan["plan_sha256"],
        job_id=JOB if water else branch.JOB,
        targets=ids,
        protected_top=raw["top"] - len(ids),
        protected_entity_records=len(raw["signatures"]) - len(ids),
        profile=records.describe(raw),
        before=before,
        projected=projected_proof,
        duct_width_evidence={
            h: projected["rows"][h]["inferred"]["section"]
            for h in (LONG[:1] if water else ["1D8", "1E5", "1E6"])
        },
        expected_selection=sel,
        window=bound,
        notes=notes,
        changes=plan["edits"],
        derived=plan.get("derived_lengths", []),
        ordinary_labels=plan.get("labels", {}),
        air=plan.get("air"),
        water=plan.get("water"),
        can_write=False,
        executed=False,
        scope="仅审查冻结试验基准与预测，不代表已改、已获准或已在宿主重开。水口来自设备引用及管件，不写连接 ID。H15 须先通过 H14 后单独授权。",
    )
    return Trial(
        name, model0, plan, want, raw, index, projected, review | dict(review_sha256=fp(review))
    )


def build(name):
    require(name in INDEX, "只允许 H14 或 H15")
    if name == "h14":
        m, p, want = branch.spec()
    else:
        m = versions.source("h13-03", SEED)
        p = move.move(m, "137", -50, 0)
        want = None
    alias = m["source"]
    key = m["sha256"]
    raw = records.scan(alias, key)
    idx = store.load(alias, key)
    result = core(name, m, p, want, raw, idx)
    store.disk_source(alias, key)
    return result


def row_delta(a, b):
    bad = []
    for h in sorted(a.keys() | b.keys()):
        if h not in a or h not in b:
            bad.append([h, "presence"])
            continue
        pre = a[h]
        post = b[h]
        if pre.keys() != post.keys():
            bad.append([h, "coverage"])
            continue
        for key in pre:
            if key == "geometry":
                if pre[key].keys() != post[key].keys() or any(
                    not checks.close_xyz(v, post[key][k], 0.00001) for k, v in pre[key].items()
                ):
                    bad.append([h, key])
            elif fp(pre[key]) != fp(post[key]):
                bad.append([h, key])
    return bad


def compare(trial, dest, new_raw, top):
    """All checks are independent. No allowed diff alone can attest which property changed."""
    want = trial.target
    check = records.compare(trial.raw, new_raw, trial.review["targets"])
    issues = []
    require(check["candidate_sha256"] == dest["summary"]["sha256"] == top["sha256"], "候选读取错版")
    if check["same_file"]:
        issues.append("same_file")
    if not check["raw_change_set_matches"]:
        issues.append("unplanned_or_missing_entity_record")
    try:
        checks.disk_check(trial.m, {"labels": trial.plan.get("labels", {})}, top)
    except ValueError:
        issues.append("visible_index_mismatch")
    delta = row_delta(trial.projected["rows"], dest["rows"])
    if delta:
        issues.append("native_disk_changes")
    measured = None
    try:
        measured = project.compare_frame(dest, want)
    except (ValueError, KeyError, TypeError, IndexError):
        issues.append("disk_topology_or_projected_frame")
    return dict(
        case=trial.case,
        review_sha256=trial.review["review_sha256"],
        records=check,
        decoded_differences=delta[:60],
        difference_count=len(delta),
        projected_coverage=measured,
        issues=issues,
        disk_matches=not issues,
        can_write=False,
        real_reopen=False,
        scope="直管宽度仅由邻件推导；实体记录比较含模型、布局和块内可读实体，未覆盖库内所有字典和属性。盘面通过不替代实测、选集或重开。",
    )


def comparison(trial, candidate, key):
    p, k = store.disk_source(candidate, model.valid_hash(key))
    new = records.scan(candidate, k)
    index = store.load(candidate, k)
    top = model.disk_index(p, k)
    data = compare(trial, index, new, top)
    store.disk_source(candidate, k)
    store.disk_source(trial.m["source"], trial.m["sha256"])
    return data
