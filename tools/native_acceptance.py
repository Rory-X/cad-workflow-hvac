"""Controlled air-system acceptance. No caller-provided snapshots, commands, or COM objects."""
from __future__ import annotations

from copy import deepcopy
import math
from pathlib import Path
import re
import secrets
import time

import cad_interfaces
import cad_runtime
import dwg_delivery as delivery
import workspace_auth as auth
from t30_native import live_bridge as live
from t30_native.guard import CONFIRM_EXECUTE, ExecutionGate, ZeroDocLock
from t30_native.intent_registry import IntentRegistry, resolve_registry_path
from t30_native.model import fingerprint, once_json, read_json

DXF = {"TDbHvacDuct": "TCH_DBHVACDUCT", "TDbHvacFitting": "TCH_DBHFITTING",
       "TDbHvacEquipment": "TCH_DBHEQUIPMENT", "TDbHvacDimension": "TCH_HVACDIMENSION"}
GEOMETRY = {
    "AcDbLine": ("StartPoint", "EndPoint"),
    "AcDbCircle": ("Center", "Radius"),
    "AcDbArc": ("Center", "Radius", "StartAngle", "EndAngle"),
    "AcDbPolyline": ("Coordinates", "Elevation", "Closed"),
    "AcDbText": ("TextString", "InsertionPoint", "Height", "Rotation"),
    "AcDbMText": ("TextString", "InsertionPoint", "Height", "Rotation"),
    "AcDbBlockReference": ("Name", "InsertionPoint", "Rotation", "XScaleFactor", "YScaleFactor", "ZScaleFactor"),
    "AcDbViewport": ("Center", "Height", "Width"),
}


def _value(value):
    if type(value) in (list, tuple):
        return [_value(v) for v in value]
    auth.check(type(value) in (str, int, bool) or type(value) is float and math.isfinite(value),
               "无法完整读取原生属性。")
    return value


def _fields(obj, cls, members):
    info = obj._oleobj_.GetTypeInfo()
    iid = str(info.GetTypeAttr().iid).strip("{}").lower()
    name, expected = cad_interfaces.INTERFACES[cls]
    auth.check(iid == expected, "运行时对象接口不匹配。")
    values = {}
    for field, number in members[name].items():
        auth.check(obj._oleobj_.GetIDsOfNames(0, field) == number, "运行时属性编号不匹配。")
        values[field] = _value(getattr(obj, field))
    return values


def snapshot(doc, stable, disk, members):
    """Traverse block definitions once, including layouts. Reject any uncovered native class."""
    stable()
    layers = {l.Name: [l.Handle, bool(l.Lock), bool(l.LayerOn), bool(l.Freeze), l.Color, l.Linetype]
              for l in doc.Layers}
    layouts = {l.Handle: [l.Name, l.Block.Handle, l.TabOrder] for l in doc.Layouts}
    auth.check(set(layers) == set(disk["layers"]) and len(layouts) == doc.Layouts.Count and layouts)
    blocks, objects, ids, native, refs = {}, {}, {}, {}, []
    for block in doc.Blocks:
        stable()
        bh = block.Handle
        auth.check(bh not in blocks)
        blocks[bh] = [block.Name, bool(block.IsLayout), bool(block.IsXRef), block.Count]
        auth.check(block.Name == disk["blocks"][bh][0], "块名称与磁盘不符。")
        if block.IsXRef:
            auth.check(block.XRefDatabase is not None, "外参未实际加载。")
            refs.append(block.Path)
            continue
        count = 0
        for obj in block:
            count += 1
            if len(objects) % 100 == 0:
                stable()
            h, cls = obj.Handle, obj.ObjectName
            oid = int(obj.ObjectID) & 0xFFFFFFFF
            auth.check(oid and oid not in ids and h not in objects and obj.Layer in layers)
            ids[oid] = h
            row = objects[h] = dict(cls=cls, layer=obj.Layer, owner=bh, visible=bool(obj.Visible))
            if cls in DXF:
                native[h] = DXF[cls]
                row["fields"] = _fields(obj, cls, members)
            elif cls in GEOMETRY:
                row["geometry"] = {k: _value(getattr(obj, k)) for k in GEOMETRY[cls]}
                if cls == "AcDbBlockReference" and obj.HasAttributes:
                    row["attributes"] = [[a.Handle, a.TagString, a.TextString] for a in obj.GetAttributes()]
            elif cls.startswith("AcDb") and cls.endswith("Dimension"):
                row["dimension"] = [obj.Measurement, obj.TextOverride, _value(obj.TextPosition), obj.StyleName]
            else:
                raise ValueError(f"代理或尚未覆盖的对象 {cls}，无法认证整图。")
        auth.check(count == block.Count == disk["blocks"][bh][2], "块内对象计数不符。")
    auth.check(native == disk["native"] and native, "源文件已缺语义、代理替代或专业对象清单不符。")
    auth.check(set(blocks) == set(disk["blocks"]) and sorted(refs) == sorted(disk["xrefs"]),
               "块或外参清单与磁盘不符。")
    for h, cls in native.items():
        row = objects[h]
        fields = row["fields"]
        links = row["links"] = {}
        for field in list(fields):
            if re.fullmatch(r"Hvac_Id(?:CNT)?\d+", field):
                oid = int(fields.pop(field)) & 0xFFFFFFFF
                if oid:
                    auth.check(oid in ids, "存在无法解析的专业关联。")
                    links[field] = ids[oid]
        if cls == "TCH_DBHEQUIPMENT":
            auth.check(isinstance(fields["Hvac_S5"], str) and fields["Hvac_S5"].strip(),
                       "源图设备型号缺失，无法认证设备数据。")
    stable()
    return dict(layers=layers, layouts=layouts, blocks=blocks, xrefs=sorted(refs), objects=objects,
                reactors=disk["reactors"])


def trial_target(before, duct):
    target = before["objects"][duct]
    auth.check(target["cls"] == "TDbHvacDuct" and target["fields"]["Hvac_Runtime"] == 1
               and not before["layers"][target["layer"]][1], "目标非可写风管或图层锁定。")
    fields = target["fields"]
    tag = delivery.dimension(before["reactors"], duct)
    label = before["objects"].get(tag, {})
    if label.get("cls") != "TDbHvacDimension":
        old = fields["Hvac_R27"]
        auth.check(type(old) in (int, float) and 0 < old <= 99999, "风量不在可验证范围。")
        return "Hvac_R27", old, old + 1.0, None, None

    from t30_labels.links import render
    width, height = fields["Hvac_R2"], fields["Hvac_R3"]
    auth.check(fields["Hvac_I0"] == 0 and all(type(x) in (int, float) and 1 < x < 99999 and int(x) == x
                                               for x in (width, height)), "仅支持已确认的矩形整数尺寸。")
    template = label["fields"]["Hvac_S0"]
    display = label["fields"]["Hvac_S1"]
    auth.check(isinstance(display, str) and display and
               render(template, display, [int(width), int(height)]) == display, "专业标注模板或原值不符。")
    expected = render(template, display, [int(width)+1, int(height)])
    auth.check(expected and expected != display)
    return "Hvac_R2", width, width + 1.0, tag, expected


def compare(before, main, changed, reopened, duct):
    """Require an exact delta on the test copy. Identical counts cannot mask replacement."""
    auth.check(fingerprint(main) == fingerprint(before), "主图内容与基准不符。")
    field, old, goal, tag, display = trial_target(before, duct)
    expected = deepcopy(before)
    rows = expected["objects"]
    target = rows[duct]
    target["fields"][field] = goal
    if tag:
        rows[tag]["fields"]["Hvac_S1"] = display
    auth.check(fingerprint(expected) == fingerprint(changed) == fingerprint(reopened),
               "试改、重开、标注联动或非目标属性不符。")
    reciprocal = [h for field, h in target["links"].items() if field.startswith("Hvac_IdCNT") and
                  h != duct and rows[h]["cls"] in ("TDbHvacEquipment", "TDbHvacFitting", "TDbHvacDuct")
                  and any(k.startswith("Hvac_IdCNT") and v == duct for k, v in rows[h]["links"].items())]
    return dict(duct=duct, field=field, before=old, after=goal, linked_dimension=tag, reciprocal_neighbors=reciprocal,
                native_edit_verified=True, linked_edit_verified=bool(tag and reciprocal))


def _session(grant, pid, basis, confirmed):
    auth.check(type(pid) is int and pid > 0 and confirmed is True and len(basis.strip()) >= 8,
               "须有明确的独占空会话与本次外部许可确认。")
    from t30_native.reader import require_runtime
    require_runtime()
    app, info = live.connect_live_t30(user_license_confirmed=confirmed, license_basis=basis)
    auth.check(info["pid"] == pid and info["runtime_id"] == grant.runtime_id and info["documents"] == 0
               and info["window_enabled"] and info["is_quiescent"] and info["essentials_loaded"]
               and info["license_verified"] and info["commercial_deliverable_allowed"]
               and not info["negative_signal_detected"], "许可、专业组合或宿主状态未通过。")
    return app, info


def challenge(job_id, review_sha256, pid, basis, confirmed):
    job, _, grant, _ = delivery.reviewed(job_id, review_sha256)
    with live.acquire_live_com_mutex():
        app, _ = _session(grant, pid, basis, confirmed)
        data = ExecutionGate.issue_challenge(job, review_sha256, pid, app)
    return dict(status="challenge_issued", job_id=job_id, challenge_sha256=data["challenge_sha256"],
                expires_at_s=data["fresh_challenge"]["expires_at_s"], deliverable_eligible=False)


def _trial(app, info, job, plan, grant, bundle, members):
    main = bundle / plan["main"]
    trial = job / "trial"
    trial.mkdir(exist_ok=False)
    for rel, key in plan["files"].items():
        p = delivery._relative(rel)
        dest = auth.safe_path(trial / p)
        dest.parent.mkdir(parents=True, exist_ok=True)
        auth._copy_new(bundle / p, dest, key)
    work = trial / delivery._relative(plan["main"])
    key = plan["source_sha256"]
    disk = delivery.inventory(work, key)
    auth.check(not disk["issues"] and disk["native"].get(plan["duct"]) == "TCH_DBHVACDUCT")
    deadline = time.monotonic() + 300
    pid, started = info["pid"], info["host_started"]

    def scope():
        auth.check(time.monotonic() <= deadline, "验收超时，请查现场，禁止重发。")
        auth.require_project(output=main, source=plan["source_path"], binding=grant.binding, native=True)
        choice = cad_runtime.select(True)
        auth.check(live.ESSENTIAL_ARX <= live._enum_loaded_t30_arx(pid, choice.modules))
        auth.check(str(app.Preferences.Profiles.ActiveProfile) == choice.profile)
        auth.check(not live.check_caption_negative_signals(str(app.Caption))["negative_signal_detected"])

    def read(path, expected):
        scope()
        doc, stable, flags = live.open_isolated_copy(app, path, expected, pid, started, read_only=True)
        state = snapshot(doc, stable, disk, members)
        live.close_verified(app, doc, path, expected, stable, read_only=True, initial_dbmod=flags)
        return state

    # The saved primary is reopened read-only. Only its sacrificial twin is ever editable in CAD.
    main_state = read(main, key)
    scope()
    doc, stable, _ = live.open_isolated_copy(app, work, key, pid, started, read_only=False)
    before = snapshot(doc, stable, disk, members)
    auth.check(fingerprint(before) == fingerprint(main_state), "主图与试改基准不一致。")
    field, old, goal, tag, _ = trial_target(before, plan["duct"])
    auth.check(field == plan["field"] and tag == plan["dimension"], "标注配对与冻结试改计划不符。")
    once_json(job / "before.json", before)
    once_json(job / "main.json", main_state)
    scope()
    stable()
    obj = doc.HandleToObject(plan["duct"])
    auth.check(obj.ObjectName == "TDbHvacDuct" and obj.Handle == plan["duct"] and
               obj.Hvac_Runtime == 1 and getattr(obj, field) == old and not doc.Layers.Item(obj.Layer).Lock
               and not doc.Layers.Item(obj.Layer).Freeze and doc.Layers.Item(obj.Layer).LayerOn and obj.Visible
               and int(obj.OwnerID) == int(doc.ModelSpace.ObjectID))
    stable()
    if tag:
        obj.Hvac_R2 = float(goal)
    else:
        obj.Hvac_R27 = float(goal)
    live.wait_idle(app)
    changed = snapshot(doc, stable, disk, members)
    once_json(job / "changed.json", changed)
    scope()
    written = live.save_and_confirm(app, doc, work, key, stable)
    live.close_verified(app, doc, work, written, stable)
    auth.check(delivery._source(work) == written)
    after_disk = delivery.inventory(work, written)
    auth.check(all(after_disk[k] == disk[k] for k in ("native", "reactors", "xrefs", "blocks", "layers", "issues")),
               "试改落盘后原生对象、公共头关联或结构有变化。")
    reopened = read(work, written)
    once_json(job / "reopened.json", reopened)
    proof = compare(before, main_state, changed, reopened, plan["duct"])
    auth.check(fingerprint(read(main, key)) == fingerprint(main_state))
    delivery.check_files(plan, grant, bundle)
    for rel, refkey in plan["files"].items():
        if rel != plan["main"]:
            auth.check(delivery._source(trial / delivery._relative(rel)) == refkey)
    scope()
    delivery._writable(main)
    return dict(**proof, trial_sha256=written, baseline=fingerprint(before), reopened=fingerprint(reopened),
                snapshots={k: auth.digest(job / (k + ".json")) for k in ("before","main","changed","reopened")})


def verify(job_id, review_sha256, pid, basis, confirmed, challenge_sha256, approve_trial):
    auth.check(approve_trial is True, "缺少本次独立试改确认。")
    job, plan, grant, bundle = delivery.reviewed(job_id, review_sha256)
    issued = read_json(auth.safe_path(job / "issued_challenge.json", existing=True))
    auth.check(issued.pop("challenge_sha256") == challenge_sha256)
    request = secrets.token_hex(16)
    registry = IntentRegistry(resolve_registry_path(job, is_live_real=True))
    with live.acquire_live_com_mutex():
        app, info = _session(grant, pid, basis, confirmed)
        members = cad_interfaces.inspect(cad_runtime.select(True), include_properties=True)["properties"]
        attempt = ExecutionGate.consume_single_shot(job, request, review_sha256, pid, issued, challenge_sha256,
                                                    CONFIRM_EXECUTE, app, is_live_real=True)
        identity = dict(request_id=request, semantic_intent_sha256=attempt["semantic_intent_sha256"])
        try:
            with ZeroDocLock(job / "host.lock", app, pid, attempt["host_started"]):
                registry.transition_state(**identity, new_state="consumed_with_side_effects", side_effects_started=True)
                proof = _trial(app, info, job, plan, grant, bundle, members)
            eligible = proof["linked_edit_verified"]
            delivery.check_files(plan, grant, bundle)
            receipt = dict(status="verified_native_air" if eligible else "linkage_unverified",
                           deliverable_eligible=eligible, verified_scope="duct_width_and_dimension" if eligible else "single_duct_field",
                           runtime_id=grant.runtime_id, generation=plan["generation"], pid=pid, started=attempt["host_started"], job_id=job_id,
                           review_sha256=review_sha256, sha256=plan["source_sha256"], files=plan["files"],
                           main=str(bundle / plan["main"]), source_unchanged=True, engineering_approved=False,
                           active_document_write=False, can_retry=False, **proof)
            once_json(job / "receipt.json", receipt)
            registry.transition_state(**identity, new_state="consumed_terminal", verified=eligible)
            auth.delivery_key(grant, job_id, fingerprint_file=auth.digest(job / "receipt.json"))
            return receipt
        except Exception as exc:
            once_json(job / "failure.json", dict(error=type(exc).__name__, can_retry=False))
            registry.transition_state(**identity, new_state="unknown_interrupted", verified=False)
            raise RuntimeError("验收未完成，保留现场，请查状态，禁止自动重试。") from exc
