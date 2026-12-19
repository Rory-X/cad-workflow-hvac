"""H16 project intake. Bind the closed intent API to an independent, fully measured source."""

from pathlib import Path
import json
import re
from eng import BASE, require
from hvac_stage.store import regular, sha
from t30_engine import versions
from t30_local import model
from t30_disk import store
from t30_intent import scene, planner
from . import evidence, records, VERSION

INBOX = BASE / "inbox"
PROTECTED = {
    "0a9585f7338ebc36a5c0b37ec75c955fdcaef53258e46ec5f68c87c1e3add166",
    "1f88c46327be7db6d456e34de2f2b5c5bd4b51221ffc55aba5130a110e0859dd",
    "3b646087045b15451311b8083a5050cf3da1bbda50cd906f0f639e36e246ad67",
    "721f35a99a7a817ce65d45c90e1bc4cd41a54e82a1f8c9a9bb80f04e1a59c53f",
    "4243caabc0e4cdbfb864fbf4f794a4b0718d33164ea8aa517a1c3325c7d49969",
    "27561fb17346e4c63c4d94cfcb8c956fdf05efa263d4bc8ad3b5455ed566065f",
    "d0ce752b9252915eea25c3922131e3360cafd1ebc391b4446dbf7d2c04541081",
}
ACCEPT = "H16_PREPARE_TRUSTED_PROJECT_COPY"
EXEC = "H16_AUTHORIZED_EMPTY_T30_PROPERTY_COPY"


def cap(obj, limit):
    require(len(json.dumps(obj, allow_nan=False, ensure_ascii=False).encode()) <= limit, "交接数据过大")


def eligible_source(source, key):
    require(
        type(source) is str
        and 0 < len(source) < 228
        and Path(source).is_absolute() and '..' not in Path(source).parts
        and Path(source).suffix.lower() == '.dwg'
        and all(re.fullmatch(r'[^\\/:*?"<>|]+', part) for part in Path(source).parts[-2:]),
        "执行只接收 inbox 下单独子目录中的新工程副本，不使用别名、旧 runs 或用户图",
    )
    p = Path(source)
    require(
        p.parent.parent == INBOX
        and p.parent.name.lower() not in ("h03-3e399", "h04-05b6d")
        and not p.is_reserved()
        and all(not k.endswith((" ", ".")) for k in p.parts[-2:]),
        "需独立项目子目录",
    )
    require(
        p == regular(p) == model.resolve(source)
        and p.stat().st_nlink == 1
        and len(list(p.parent.iterdir())) == 1,
        "输入须独立、无硬链接、旁挂文件或锁文件",
    )
    require(sha(p) == model.valid_hash(key), "副本变化")
    require(
        key not in PROTECTED
        and key not in set(model.index_map().values())
        and key not in {k for _, k in store.H13_FILES.values()},
        "已登记图、历史试件或用户工作图不通过此入口",
    )
    return p


def safe_observations(s, plan, raw):
    require(
        plan["status"] == "projection"
        and plan["family"] == "fields"
        and plan["action"]["op"] in ("rename_fcu", "set_flow", "room_total", "room_each")
        and not plan["blocking"]
        and not plan["can_write"],
        "只接受无阻塞的盘管改名或已绑定末端改量意图",
    )
    require(
        s.sha == raw["sha256"] == plan["source_sha256"]
        and s.disk["summary"]["top"] == raw["top"] == s.top["meta"]["total"]
        and s.disk["summary"]["tch"] == raw["native"] == s.top["meta"]["native_count"],
        "三通道版本或对象计数不符",
    )
    require(
        s.top["rows"].keys() <= raw["signatures"].keys()
        and s.disk["rows"].keys() <= (s.top["rows"].keys()),
        "不完整的顶层覆盖",
    )
    require(
        not any(raw[k] for k in records.EXTERNAL),
        "有外部参照、嵌套专业对象、未知代理或外部资源，拒绝进入改图试验",
    )
    for h, o in s.disk["rows"].items():
        t = s.top["rows"][h]
        require(
            t["native_record"] and o["dxf_class"] == t["dxf_class"] and o["layer"] == t["layer"],
            "磁盘类或层冲突 " + h,
        )
    layer = {n: (flags, on) for n, flags, on in raw["layers"]}
    targets = {s.disk["rows"][h]["layer"] for h in plan["expected_top_existing"]}
    require(
        all(n in layer and layer[n][1] and not (layer[n][0] & 21) for n in targets),
        "目标层锁定、冻结、关闭或依赖外参",
    )
    require(
        len(plan["expected_top_existing"]) == len(plan["changes"])
        and sorted(e["handle"] for e in plan["changes"]) == plan["expected_top_existing"],
        "修改对象白名单不符",
    )
    check = evidence.intent_check(s.disk, plan)
    require(check["affected"] == plan["expected_top_existing"], "顺流清单不符")
    return dict(**check, layers=sorted(targets), guard=records.describe(raw))


def physical_job(source_sha, changes):
    # Rephrasing, new request IDs, alternate paths, sessions and case differences may not replay a consumed job.
    canonical = planner.order(changes)
    for c in canonical:
        if c["field"] == "fields.R27":
            c["before"] = float(c["before"])
            c["after"] = float(c["after"])
    return "project-" + model.fingerprint([model.valid_hash(source_sha), canonical])[:40]


def bind(ticket, plan_sha256, master=None, strict=False):
    cap([ticket, master], 800000)
    require(
        type(ticket) is dict
        and type(ticket.get("source")) is str
        and type(ticket.get("source_sha256")) is str,
        "需要同版意图交接单",
    )
    if strict:
        eligible_source(ticket["source"], ticket["source_sha256"])
    s, p = planner.rebuild(ticket, plan_sha256, master)
    require(s.source not in versions.ALIAS or not strict, "禁止重新包装归档成果")
    if s.top is None:
        s.top = model.load(s.source, s.sha)
    raw = records.scan(s.source, s.sha)
    cross = safe_observations(s, p, raw)
    reasons = []
    try:
        eligible_source(s.source, s.sha)
    except ValueError as err:
        reasons.append(str(err))
    if p["action"]["op"] in ("room_total", "room_each"):
        require(master is not None or s.source in model.ALIASES, "整室改量必须有同版房间台账")
    if strict:
        require(not reasons, "入口不符合要求")
    scene.current(s)
    payload = dict(
        engine=VERSION,
        source=s.source,
        source_sha256=s.sha,
        ticket_sha256=ticket["ticket_sha256"],
        plan_sha256=plan_sha256,
        master_sha256=p["master_sha256"],
        changes=p["changes"],
        expected_top_existing=p["expected_top_existing"],
        operation=p["action"]["op"],
        independent_recalculation=cross,
        can_prepare=not reasons,
        blocking=reasons,
        can_write=False,
        auth_required=True,
        new_project_live_verified=False,
        scope="仅可信独立毫米副本。盘管 S5 或送风末端及上游 R27；不联改截面、水、任何图签或标注。读盘与复算不是原生实写证明，也不是许可。",
    )
    report = dict(**payload, review_sha256=model.fingerprint(payload))
    return s, p, raw, report


def review(ticket, plan_sha256, master=None):
    return bind(ticket, plan_sha256, master)[3]
