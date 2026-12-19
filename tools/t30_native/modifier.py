"""G05 Read-only H13 4-archive re-auditor & new native modifier (flow/section/tag/combo + bound annotations/tables)."""

from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import math
from pathlib import Path
from typing import Any

from .generator import reopen_and_verify
from .guard import CONFIRM_EXECUTE, CONFIRM_PREPARE, ExecutionGate
from .ledger import execute_controlled_transaction
from .model import (
    BASE,
    SimDocument,
    SimHost,
    fingerprint,
    handle,
    read_json,
    require,
    save_sim_dwg,
    section_for,
    sha256_file,
)

H13_ROOT = BASE / "validation/t30_h13/20261213-verified"


def reaudit_h13(h13_dir: Path = H13_ROOT) -> dict[str, Any]:
    """Read-only re-audit of the 4 archived H13 deliverables (3 auto + 1 UI recovery; h13-04 4 flows vs 3 plain texts)."""
    sha_manifest = h13_dir / "SHA256.txt"
    require(sha_manifest.is_file(), f"H13 索引缺失: {sha_manifest}")
    manifest_entries: dict[str, str] = {}
    for line in sha_manifest.read_text(encoding="utf-8-sig").splitlines():
        expected_sha, rel = line.split("  ", 1)
        target = h13_dir / rel
        require(target.is_file() and sha256_file(target) == expected_sha, f"H13 归档文件校验失败: {rel}")
        manifest_entries[rel] = expected_sha

    summary = read_json(h13_dir / "验收结果.json")
    cases = read_json(h13_dir / "证据/cases.json")

    auto_count = 0
    ui_recovery_count = 0
    case_reports: dict[str, Any] = {}

    for code in ("01", "02", "03", "04"):
        row = summary["results"][code]
        state = read_json(h13_dir / f"证据/{code}/原任务状态.json")
        plan = read_json(h13_dir / f"证据/{code}/plan.json")
        before = read_json(h13_dir / f"证据/{code}/before.json")
        if code == "01":
            require(
                row["route"] == "ui_saveas_recovery_after_mcp_stop"
                and state["state"] == "stopped_check_files"
                and not state["verified_output"],
                "h13-01 应为界面另存恢复且原任务仍为 stopped_check_files",
            )
            reopen01 = read_json(h13_dir / "证据/01/reopen01.json")
            require(
                reopen01["frame"]["B8"]["fields"]["R2"] == 630.0
                and before["B8"]["fields"]["R2"] == 500.0,
                "h13-01 改宽实测值不符",
            )
            ui_recovery_count += 1
        else:
            require(
                row["route"] == "mcp_verified_copy"
                and state["state"] == "verified_copy"
                and state["verified_output"] is True,
                f"h13-{code} 应为 MCP 自动验证副本",
            )
            reopened = read_json(h13_dir / f"证据/{code}/reopened.json")
            for ch in plan["changes"]:
                h = ch["handle"]
                sub = ch["field"].split(".")[1]
                require(before[h]["fields"][sub] == ch["before"], f"h13-{code} 改前值不符")
                require(reopened[h]["fields"][sub] == ch["after"], f"h13-{code} 重开值不符")
            auto_count += 1

        detail: dict[str, Any] = {
            "route": row["route"],
            "changes": len(plan["changes"]),
            "result_sha256": row["result_sha256"],
        }

        if code == "04":
            reopened04 = read_json(h13_dir / "证据/04/reopened.json")
            flow_updates = [
                (ch["handle"], ch["before"], ch["after"])
                for ch in plan["changes"]
                if ch["field"] == "fields.R27"
            ]
            require(
                sorted(h for h, _, _ in flow_updates) == ["142", "1C5", "1D8", "1E5"]
                and len(flow_updates) == 4,
                "h13-04 应恰好有 4 个 R27 风量更新",
            )
            require(
                reopened04["143"]["fields"]["R27"] == 700.0
                and reopened04["1F1"]["fields"]["R27"] == 500.0,
                "h13-04 未指明风口 143/1F1 应保持不变",
            )
            # Verify 3 ordinary texts stayed unchanged old values via Air-A baseline + disk diff!
            disk_diff = read_json(h13_dir / "证据/04/磁盘图面差异.json")
            require(
                disk_diff["changed_count"] == 0
                and disk_diff["added_count"] == 0
                and disk_diff["removed_count"] == 0
                and disk_diff["native_unchecked"] == 36
                and disk_diff["source_sha256"] == row["source_sha256"]
                and disk_diff["candidate_sha256"] == row["result_sha256"],
                "h13-04 磁盘图面差异异常，普通文字可能被修改",
            )
            from t30_local import model as local_model

            air_a = local_model.load("air-a", row["source_sha256"])
            stale_texts = {}
            for th in ("45", "48", "4E"):
                require(th in air_a["rows"] and air_a["rows"][th]["kind"] == "text", f"缺少普通文字 {th}")
                stale_texts[th] = air_a["rows"][th]["text"]
            detail["updated_flow_handles"] = sorted(h for h, _, _ in flow_updates)
            detail["unchanged_plain_texts"] = stale_texts

        case_reports[f"h13-{code}"] = detail

    require(auto_count == 3 and ui_recovery_count == 1, "H13 应为 3 份自动 + 1 份界面恢复")
    return {
        "verified": True,
        "archive_files_checked": len(manifest_entries),
        "auto_count": auto_count,
        "ui_recovery_count": ui_recovery_count,
        "cases": case_reports,
        "original_archives_modified": False,
    }


def classify_modification_audit(
    expected_changes: list[dict[str, Any]],
    before_fields: dict[str, dict[str, Any]],
    after_fields: dict[str, dict[str, Any]],
    *,
    expected_version: str = "AC1032",
    actual_version: str = "AC1032",
    plain_texts_before: dict[str, str] | None = None,
    plain_texts_after: dict[str, str] | None = None,
    expected_texts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Detect same-total-different-distribution, missing/extra edits, wrong version, and stale plain texts."""
    issues: list[str] = []
    if expected_version != actual_version:
        issues.append("version_mismatch")

    exp_map = {(c["handle"], c["field"]): c for c in expected_changes}
    actual_deltas: dict[tuple[str, str], tuple[Any, Any]] = {}
    for h in sorted(before_fields.keys() | after_fields.keys()):
        bf = before_fields.get(h, {})
        af = after_fields.get(h, {})
        for k in sorted(bf.keys() | af.keys()):
            if bf.get(k) != af.get(k):
                actual_deltas[(h, f"fields.{k}")] = (bf.get(k), af.get(k))

    missing = sorted(k for k in exp_map if k not in actual_deltas)
    extra = sorted(k for k in actual_deltas if k not in exp_map)
    wrong = sorted(
        k
        for k in exp_map.keys() & actual_deltas.keys()
        if actual_deltas[k][1] != exp_map[k]["after"]
    )
    if missing:
        issues.append("missing_changes")
    if extra:
        issues.append("unexpected_changes")
    if wrong:
        issues.append("value_mismatch")

    # Detect same-total-different-distribution on R27 flows across the checked scope
    if wrong or missing or extra:
        exp_after_map = {h: before_fields[h]["R27"] for h in before_fields if "R27" in before_fields[h]}
        for (h, f), c in exp_map.items():
            if f == "fields.R27":
                exp_after_map[h] = c["after"]
        act_after_map = {h: after_fields[h]["R27"] for h in after_fields if "R27" in after_fields[h]}
        if exp_after_map and set(exp_after_map) == set(act_after_map):
            exp_sum = sum(exp_after_map.values())
            act_sum = sum(act_after_map.values())
            if abs(exp_sum - act_sum) < 1e-6 and exp_sum > 0:
                issues.append("same_total_different_distribution")

    stale_texts: list[str] = []
    if plain_texts_after is not None and expected_texts is not None:
        for th, want_txt in expected_texts.items():
            if plain_texts_after.get(th) != want_txt:
                stale_texts.append(th)
        if stale_texts:
            issues.append("stale_ordinary_text")

    return {
        "match": len(issues) == 0,
        "issues": issues,
        "missing": [f"{h}.{f}" for h, f in missing],
        "extra": [f"{h}.{f}" for h, f in extra],
        "wrong": [f"{h}.{f}" for h, f in wrong],
        "stale_texts": stale_texts,
    }


def _recompute_air_flows(doc: SimDocument, terminal_flows: dict[str, float]) -> dict[str, float]:
    """Traverse from each terminal to its FCU root and sum flows per duct."""
    objs = {h: o.to_dict() for h, o in doc.objects.items()}
    zones = sorted({o["extra"].get("zone") for o in objs.values() if o["extra"].get("zone")})
    duct_flows: dict[str, float] = {}
    for z in zones:
        z_objs = {h: o for h, o in objs.items() if o["extra"].get("zone") == z}
        fcus = [h for h, o in z_objs.items() if o["kind"] == "fcu"]
        if not fcus:
            continue
        fcu_h = fcus[0]
        parent: dict[str, str | None] = {fcu_h: None}
        order = [fcu_h]
        for cur in order:
            for slot, peer in z_objs[cur]["ports"].items():
                if z_objs[cur]["kind"] == "fcu" and slot in ("2", "3"):
                    continue
                if peer == parent[cur] or peer in parent:
                    continue
                parent[peer] = cur
                order.append(peer)
        for h, o in z_objs.items():
            if o["kind"] == "duct":
                duct_flows[h] = 0.0
        for h, o in z_objs.items():
            if o["kind"] == "terminal":
                q = terminal_flows.get(h, float(o["fields"]["R27"]))
                cur = o["extra"].get("duct_handle")
                while cur is not None:
                    if cur in duct_flow_keys(z_objs):
                        duct_flows[cur] = round(duct_flows[cur] + q, 4)
                    cur = parent.get(cur)
    return duct_flows


def duct_flow_keys(z_objs: dict[str, dict[str, Any]]) -> set[str]:
    return {h for h, o in z_objs.items() if o["kind"] == "duct"}


def _sync_fitting_and_neighbors(doc: SimDocument, duct_h: str, new_w: float, new_h: float, edits: list[dict[str, Any]]) -> None:
    """Propagate duct width/height change to coupled ducts, flanges, tees, reducers, and elbows."""
    # Find coupled duct group across tees (straight run) and elbows
    visited_ducts: set[str] = set()
    stack = [duct_h]
    while stack:
        cur = stack.pop()
        if cur in visited_ducts:
            continue
        visited_ducts.add(cur)
        d_obj = doc.get_object(cur)
        for slot, peer_h in d_obj.ports.items():
            peer = doc.get_object(peer_h)
            if peer.kind == "flange":
                other_slot = "2" if peer.ports.get("1") == cur else "1"
                fit_h = peer.ports.get(other_slot)
                if fit_h:
                    fit = doc.get_object(fit_h)
                    if fit.kind in ("tee", "elbow"):
                        # Couple straight ports (1, 2) of tee/elbow
                        f_slot = next(s for s, v in fit.ports.items() if v == peer_h)
                        if f_slot in ("1", "2"):
                            opp = "2" if f_slot == "1" else "1"
                            opp_peer = doc.get_object(fit.ports[opp])
                            if opp_peer.kind == "flange":
                                nxt_duct = next(v for v in opp_peer.ports.values() if v != fit_h)
                                if doc.get_object(nxt_duct).kind == "duct" and nxt_duct not in visited_ducts:
                                    stack.append(nxt_duct)

    for dh in sorted(visited_ducts):
        d = doc.get_object(dh)
        if d.extra.get("locked_collar"):
            continue
        if float(d.fields["R2"]) != new_w:
            edits.append({"handle": dh, "field": "fields.R2", "before": float(d.fields["R2"]), "after": float(new_w)})
            doc.set_field(dh, "fields.R2", float(new_w))
        if float(d.fields["R3"]) != new_h:
            edits.append({"handle": dh, "field": "fields.R3", "before": float(d.fields["R3"]), "after": float(new_h)})
            doc.set_field(dh, "fields.R3", float(new_h))

    # Update adjacent flanges & fittings (reducer, tee, elbow)
    touched_fittings: set[str] = set()
    for dh in sorted(visited_ducts):
        d = doc.get_object(dh)
        for slot, peer_h in d.ports.items():
            peer = doc.get_object(peer_h)
            if peer.kind == "flange":
                if float(peer.fields["R2"]) != new_w:
                    edits.append({"handle": peer_h, "field": "fields.R2", "before": float(peer.fields["R2"]), "after": float(new_w)})
                    doc.set_field(peer_h, "fields.R2", float(new_w))
                if float(peer.fields["R3"]) != new_h:
                    edits.append({"handle": peer_h, "field": "fields.R3", "before": float(peer.fields["R3"]), "after": float(new_h)})
                    doc.set_field(peer_h, "fields.R3", float(new_h))
                for f_v in peer.ports.values():
                    if f_v != dh and doc.get_object(f_v).kind in ("reducer", "tee", "elbow"):
                        touched_fittings.add(f_v)

    for fh in sorted(touched_fittings):
        fit = doc.get_object(fh)
        if fit.kind == "reducer":
            # Check slot 1 & slot 2 connected duct widths
            for s, r_w, r_h in [("1", "R5", "R6"), ("2", "R7", "R8")]:
                fl = doc.get_object(fit.ports[s])
                adj_duct_h = next(v for v in fl.ports.values() if v != fh)
                adj_duct = doc.get_object(adj_duct_h)
                if adj_duct.kind == "duct":
                    w_val = float(adj_duct.fields["R2"])
                    h_val = float(adj_duct.fields["R3"])
                    if float(fit.fields[r_w]) != w_val:
                        edits.append({"handle": fh, "field": f"fields.{r_w}", "before": float(fit.fields[r_w]), "after": w_val})
                        doc.set_field(fh, f"fields.{r_w}", w_val)
                    if float(fit.fields[r_h]) != h_val:
                        edits.append({"handle": fh, "field": f"fields.{r_h}", "before": float(fit.fields[r_h]), "after": h_val})
                        doc.set_field(fh, f"fields.{r_h}", h_val)
            # Recompute R28 and PT2 if length changed
            new_len = round(max(200.0, abs(float(fit.fields["R5"]) - float(fit.fields["R7"])) * math.sqrt(3) / 2.0), 4)
            old_len = float(fit.fields["R28"])
            if abs(new_len - old_len) > 1e-3:
                p0 = fit.geometry["PT0"]
                p2 = fit.geometry["PT2"]
                dist = math.dist(p0, p2)
                u = [(p2[i] - p0[i]) / dist for i in range(3)]
                new_pt2 = [round(p0[i] + u[i] * new_len, 4) for i in range(3)]
                delta = [new_pt2[i] - p2[i] for i in range(3)]
                edits.append({"handle": fh, "field": "fields.R28", "before": old_len, "after": new_len})
                doc.set_field(fh, "fields.R28", new_len)
                edits.append({"handle": fh, "field": "geometry.PT2", "before": p2, "after": new_pt2})
                doc.set_field(fh, "geometry.PT2", new_pt2)
                # Shift flange on slot 2 & downstream duct START/END
                fl2_h = fit.ports["2"]
                fl2 = doc.get_object(fl2_h)
                for k in ("PT0", "PT2"):
                    old_p = fl2.geometry[k]
                    new_p = [round(old_p[i] + delta[i], 4) for i in range(3)]
                    edits.append({"handle": fl2_h, "field": f"geometry.{k}", "before": old_p, "after": new_p})
                    doc.set_field(fl2_h, f"geometry.{k}", new_p)
                dn_duct_h = next(v for v in fl2.ports.values() if v != fh)
                dn_duct = doc.get_object(dn_duct_h)
                d_slot = next(s for s, v in dn_duct.ports.items() if v == fl2_h)
                end_key = "START" if d_slot == "1" else "END"
                old_dp = dn_duct.geometry[end_key]
                new_dp = [round(old_dp[i] + delta[i], 4) for i in range(3)]
                edits.append({"handle": dn_duct_h, "field": f"geometry.{end_key}", "before": old_dp, "after": new_dp})
                doc.set_field(dn_duct_h, f"geometry.{end_key}", new_dp)
        elif fit.kind == "tee":
            for s, r_w, r_h in [("1", "R5", "R3"), ("2", "R7", "R3"), ("3", "R9", "R10")]:
                fl = doc.get_object(fit.ports[s])
                adj_duct_h = next(v for v in fl.ports.values() if v != fh)
                adj_duct = doc.get_object(adj_duct_h)
                if adj_duct.kind == "duct":
                    w_val = float(adj_duct.fields["R2"])
                    h_val = float(adj_duct.fields["R3"])
                    if float(fit.fields[r_w]) != w_val:
                        edits.append({"handle": fh, "field": f"fields.{r_w}", "before": float(fit.fields[r_w]), "after": w_val})
                        doc.set_field(fh, f"fields.{r_w}", w_val)
                    if float(fit.fields[r_h]) != h_val:
                        edits.append({"handle": fh, "field": f"fields.{r_h}", "before": float(fit.fields[r_h]), "after": h_val})
                        doc.set_field(fh, f"fields.{r_h}", h_val)
            # Recompute tee PT0/PT2/PT3 geometry and shift adjacent flanges & duct endpoints (H14 parity)
            w_main = float(fit.fields["R5"])
            b_side = float(fit.fields["R9"])
            require(b_side <= w_main, f"三通 {fh} 支口宽度 {b_side} 大于直通宽度 {w_main}")
            p0_orig = list(fit.geometry["PT0"])
            p2_orig = list(fit.geometry["PT2"])
            center = [(p0_orig[i] + p2_orig[i]) / 2.0 for i in range(3)]
            for s, pt_key, target_len in [
                ("1", "PT0", b_side),
                ("2", "PT2", b_side),
                ("3", "PT3", max(b_side, w_main / 2.0 + 100.0)),
            ]:
                old_pt = list(fit.geometry[pt_key])
                d_len = math.dist(center, old_pt)
                require(d_len > 1e-6, f"三通 {fh} 几何退化")
                u_dir = [(old_pt[i] - center[i]) / d_len for i in range(3)]
                new_pt = [round(center[i] + u_dir[i] * target_len, 4) for i in range(3)]
                delta = [round(new_pt[i] - old_pt[i], 4) for i in range(3)]
                if math.hypot(*delta) > 1e-5:
                    edits.append({"handle": fh, "field": f"geometry.{pt_key}", "before": old_pt, "after": new_pt})
                    doc.set_field(fh, f"geometry.{pt_key}", new_pt)
                    fl_h = fit.ports[s]
                    fl_obj = doc.get_object(fl_h)
                    for fk in ("PT0", "PT2"):
                        old_fp = list(fl_obj.geometry[fk])
                        new_fp = [round(old_fp[i] + delta[i], 4) for i in range(3)]
                        edits.append({"handle": fl_h, "field": f"geometry.{fk}", "before": old_fp, "after": new_fp})
                        doc.set_field(fl_h, f"geometry.{fk}", new_fp)
                    adj_h = next(v for v in fl_obj.ports.values() if v != fh)
                    adj_d = doc.get_object(adj_h)
                    if adj_d.kind == "duct":
                        d_slot = next(sl for sl, v in adj_d.ports.items() if v == fl_h)
                        end_k = "START" if d_slot == "1" else "END"
                        other_k = "END" if end_k == "START" else "START"
                        old_dp = list(adj_d.geometry[end_k])
                        new_dp = [round(old_dp[i] + delta[i], 4) for i in range(3)]
                        require(math.dist(new_dp, adj_d.geometry[other_k]) >= 100.0, f"三通改径后相邻风管 {adj_h} 余长不足 100 mm")
                        edits.append({"handle": adj_h, "field": f"geometry.{end_k}", "before": old_dp, "after": new_dp})
                        doc.set_field(adj_h, f"geometry.{end_k}", new_dp)
        elif fit.kind == "elbow":
            for s, r_w, r_h in [("1", "R5", "R3"), ("2", "R7", "R8")]:
                fl = doc.get_object(fit.ports[s])
                adj_duct_h = next(v for v in fl.ports.values() if v != fh)
                adj_duct = doc.get_object(adj_duct_h)
                if adj_duct.kind == "duct":
                    w_val = float(adj_duct.fields["R2"])
                    h_val = float(adj_duct.fields["R3"])
                    if float(fit.fields[r_w]) != w_val:
                        edits.append({"handle": fh, "field": f"fields.{r_w}", "before": float(fit.fields[r_w]), "after": w_val})
                        doc.set_field(fh, f"fields.{r_w}", w_val)
                    if float(fit.fields[r_h]) != h_val:
                        edits.append({"handle": fh, "field": f"fields.{r_h}", "before": float(fit.fields[r_h]), "after": h_val})
                        doc.set_field(fh, f"fields.{r_h}", h_val)
            # Recompute elbow PT0/PT2 geometry and shift adjacent flanges & duct endpoints
            w_el = float(fit.fields["R5"])
            center = list(fit.geometry["PT1"])
            target_len = round(w_el + 50.2, 4)
            for s, pt_key in [("1", "PT0"), ("2", "PT2")]:
                old_pt = list(fit.geometry[pt_key])
                d_len = math.dist(center, old_pt)
                require(d_len > 1e-6, f"弯头 {fh} 几何退化")
                u_dir = [(old_pt[i] - center[i]) / d_len for i in range(3)]
                new_pt = [round(center[i] + u_dir[i] * target_len, 4) for i in range(3)]
                delta = [round(new_pt[i] - old_pt[i], 4) for i in range(3)]
                if math.hypot(*delta) > 1e-5:
                    edits.append({"handle": fh, "field": f"geometry.{pt_key}", "before": old_pt, "after": new_pt})
                    doc.set_field(fh, f"geometry.{pt_key}", new_pt)
                    fl_h = fit.ports[s]
                    fl_obj = doc.get_object(fl_h)
                    for fk in ("PT0", "PT2"):
                        old_fp = list(fl_obj.geometry[fk])
                        new_fp = [round(old_fp[i] + delta[i], 4) for i in range(3)]
                        edits.append({"handle": fl_h, "field": f"geometry.{fk}", "before": old_fp, "after": new_fp})
                        doc.set_field(fl_h, f"geometry.{fk}", new_fp)
                    adj_h = next(v for v in fl_obj.ports.values() if v != fh)
                    adj_d = doc.get_object(adj_h)
                    if adj_d.kind == "duct":
                        d_slot = next(sl for sl, v in adj_d.ports.items() if v == fl_h)
                        end_k = "START" if d_slot == "1" else "END"
                        other_k = "END" if end_k == "START" else "START"
                        old_dp = list(adj_d.geometry[end_k])
                        new_dp = [round(old_dp[i] + delta[i], 4) for i in range(3)]
                        require(math.dist(new_dp, adj_d.geometry[other_k]) >= 100.0, f"弯头改径后相邻风管 {adj_h} 余长不足 100 mm")
                        edits.append({"handle": adj_h, "field": f"geometry.{end_k}", "before": old_dp, "after": new_dp})
                        doc.set_field(adj_h, f"geometry.{end_k}", new_dp)


MODIFICATION_SCOPE_FIELDS: dict[str, frozenset[str]] = {
    "flow_only": frozenset({"fields.R27"}),
    "flow": frozenset({"fields.R27"}),
    "resize": frozenset(
        {
            "fields.R2",
            "fields.R3",
            "fields.R5",
            "fields.R6",
            "fields.R7",
            "fields.R8",
            "fields.R9",
            "fields.R10",
            "fields.R28",
            "geometry.START",
            "geometry.END",
            "geometry.PT0",
            "geometry.PT2",
            "geometry.PT3",
        }
    ),
    "tag": frozenset({"fields.S5"}),
    "text": frozenset({"text"}),
    "schedule": frozenset({"extra.rows"}),
}


def validate_authorized_scopes(authorized_scopes: list[str] | tuple[str, ...] | set[str], edits: list[dict[str, Any]]) -> list[str]:
    """Enforce strict scope mutual exclusion: flow_only / resize / tag / text / schedule NEVER imply each other."""
    require(
        isinstance(authorized_scopes, (list, tuple, set)) and len(authorized_scopes) > 0,
        "必须明确提供非空 authorized_scopes，禁止默认放行跨类别修改",
    )
    scopes = sorted({str(s) for s in authorized_scopes})
    unknown = [s for s in scopes if s not in MODIFICATION_SCOPE_FIELDS]
    require(not unknown, f"未知修改范围 authorized_scopes: {unknown}")
    if "flow_only" in scopes and len(scopes) > 1:
        raise ValueError(f"flow_only 为排他范围，严禁与其它范围混用: {scopes}")
    allowed_fields: set[str] = set()
    for s in scopes:
        allowed_fields.update(MODIFICATION_SCOPE_FIELDS[s])
    require(bool(edits), "修改列表 edits 不能为空")
    for idx, edit in enumerate(edits):
        field = edit.get("field")
        require(
            field in allowed_fields,
            f"修改项 #{idx} ({edit.get('handle')}.{field}) 超出已批准范围 {scopes}（允许字段: {sorted(allowed_fields)}），禁止隐含扩大范围",
        )
    return scopes


def apply_modification_to_doc(
    doc: SimDocument,
    request: dict[str, Any],
    *,
    authorized_scopes: list[str] | tuple[str, ...] | set[str] | None = None,
) -> list[dict[str, Any]]:
    """Apply flow, section, tag, or combo modification to SimDocument with strict binding & scope mutual-exclusion checks."""
    edits: list[dict[str, Any]] = []
    flow_updates: dict[str, float] = request.get("flow_updates", {})
    section_updates: dict[str, dict[str, float]] = request.get("section_updates", {})
    tag_updates: dict[str, str] = request.get("tag_updates", {})
    update_annotations = bool(request.get("update_annotations", False))
    update_schedule = bool(request.get("update_schedule", False))
    require_verified_binding = bool(request.get("require_verified_binding", True))
    batch_text_targets: list[str] = request.get("batch_text_targets", [])
    eff_scopes = authorized_scopes if authorized_scopes is not None else request.get("authorized_scopes")
    if eff_scopes is not None:
        scopes_norm = sorted({str(s) for s in eff_scopes})
        unknown = [s for s in scopes_norm if s not in MODIFICATION_SCOPE_FIELDS]
        require(bool(scopes_norm) and not unknown, f"非法 authorized_scopes: {eff_scopes}")
        if "flow_only" in scopes_norm and len(scopes_norm) > 1:
            raise ValueError(f"flow_only 为排他范围，严禁与其它范围混用: {scopes_norm}")
        if flow_updates and not ({"flow_only", "flow"} & set(scopes_norm)):
            raise ValueError(f"未授权风量修改 (authorized_scopes={scopes_norm})")
        if section_updates and "resize" not in scopes_norm:
            raise ValueError(f"未授权改径/几何修改 (authorized_scopes={scopes_norm})")
        if tag_updates and "tag" not in scopes_norm:
            raise ValueError(f"未授权设备代号修改 (authorized_scopes={scopes_norm})")
        if (update_annotations or batch_text_targets) and "text" not in scopes_norm:
            raise ValueError(f"未授权标注/文字修改 (authorized_scopes={scopes_norm})")
        if update_schedule and "schedule" not in scopes_norm:
            raise ValueError(f"未授权设备表修改 (authorized_scopes={scopes_norm})")

    # Strictly refuse batch text/annotation replacement when any target lacks verified binding!
    if batch_text_targets:
        for bh in batch_text_targets:
            b_obj = doc.get_object(bh)
            if require_verified_binding and not b_obj.extra.get("binding_verified", False):
                raise ValueError(f"标注/文字 {bh} 缺少已确认的实体绑定，严禁批量替换")

    # 1. Tag updates (FCU S5)
    for raw_h, new_tag in sorted(tag_updates.items()):
        fh = handle(raw_h)
        fcu = doc.get_object(fh)
        require(fcu.kind == "fcu", f"{fh} 不是风机盘管，不能改设备代号")
        old_tag = str(fcu.fields["S5"])
        if old_tag != new_tag:
            edits.append({"handle": fh, "field": "fields.S5", "before": old_tag, "after": new_tag})
            doc.set_field(fh, "fields.S5", new_tag)

    # 2. Flow updates on terminals + upstream duct synchronization
    if flow_updates:
        norm_flows = {handle(k): float(v) for k, v in flow_updates.items()}
        for th, q in sorted(norm_flows.items()):
            term = doc.get_object(th)
            require(term.kind == "terminal", f"{th} 不是送风口")
            require(0 < q <= 50000, f"风量超界: {q}")
            old_q = float(term.fields["R27"])
            if old_q != q:
                edits.append({"handle": th, "field": "fields.R27", "before": old_q, "after": q})
                doc.set_field(th, "fields.R27", q)

        duct_totals = _recompute_air_flows(doc, norm_flows)
        for dh, new_dq in sorted(duct_totals.items()):
            d_obj = doc.get_object(dh)
            old_dq = float(d_obj.fields["R27"])
            if abs(old_dq - new_dq) > 1e-6:
                edits.append({"handle": dh, "field": "fields.R27", "before": old_dq, "after": new_dq})
                doc.set_field(dh, "fields.R27", new_dq)

    # 3. Section updates (coupled ducts + tees/reducers/elbows/flanges)
    for raw_dh, dims in sorted(section_updates.items()):
        dh = handle(raw_dh)
        d_obj = doc.get_object(dh)
        require(d_obj.kind == "duct", f"{dh} 不是直风管")
        new_w = float(dims["width_mm"])
        new_h = float(dims.get("height_mm", d_obj.fields["R3"]))
        require(80 <= new_w <= 4000 and 80 <= new_h <= 2000, "截面尺寸超界")
        _sync_fitting_and_neighbors(doc, dh, new_w, new_h, edits)

    # 4. Bound annotations & professional dimensions
    if update_annotations:
        for ah, a_obj in sorted(doc.objects.items()):
            if a_obj.kind not in ("air_dim", "water_dim", "text"):
                continue
            target_h = a_obj.extra.get("target_handle")
            if not target_h:
                continue
            if require_verified_binding and not a_obj.extra.get("binding_verified", False):
                raise ValueError(f"标注 {ah} 未确认绑定，拒绝自动更新")
            t_obj = doc.get_object(target_h)
            if t_obj.kind == "duct":
                new_txt = f"{int(t_obj.fields['R2'])}×{int(t_obj.fields['R3'])} / {int(round(t_obj.fields['R27']))} m³/h"
            elif t_obj.kind == "fcu":
                z = t_obj.extra.get("zone")
                tot = round(
                    sum(
                        float(o.fields["R27"])
                        for o in doc.objects.values()
                        if o.kind == "terminal" and o.extra.get("zone") == z
                    ),
                    4,
                )
                new_txt = f"{t_obj.fields['S5']} / {int(round(tot))} m³/h"
            else:
                continue
            if a_obj.text != new_txt:
                edits.append({"handle": ah, "field": "text", "before": a_obj.text, "after": new_txt})
                doc.set_field(ah, "text", new_txt)

    # 5. Equipment schedule table
    if update_schedule:
        for th, t_obj in sorted(doc.objects.items()):
            if t_obj.kind != "schedule_table":
                continue
            require(
                not require_verified_binding or t_obj.extra.get("binding_verified", False),
                f"设备表 {th} 未确认绑定，拒绝更新",
            )
            old_rows = deepcopy(t_obj.extra.get("rows", []))
            new_rows = []
            for row in old_rows:
                fcu = doc.get_object(row["fcu_handle"])
                z = row["zone"]
                tot = round(
                    sum(
                        float(o.fields["R27"])
                        for o in doc.objects.values()
                        if o.kind == "terminal" and o.extra.get("zone") == z
                    ),
                    4,
                )
                upd = dict(row)
                upd["fcu_tag"] = fcu.fields["S5"]
                upd["total_flow_m3h"] = tot
                new_rows.append(upd)
            if new_rows != old_rows:
                edits.append({"handle": th, "field": "extra.rows", "before": old_rows, "after": new_rows})
                doc.set_field(th, "extra.rows", new_rows)

    require(bool(edits), "修改请求未产生任何实际变化")
    if eff_scopes is not None:
        validate_authorized_scopes(eff_scopes, edits)
    return edits


_SECTION_OR_GEOM_FIELDS = frozenset(
    {
        "fields.R2",
        "fields.R3",
        "fields.R5",
        "fields.R6",
        "fields.R7",
        "fields.R8",
        "fields.R9",
        "fields.R10",
        "fields.R28",
    }
)


def stage_live_modification(
    source_dwg: Path,
    job_dir: Path,
    edits: list[dict[str, Any]],
    before_objects: dict[str, dict[str, Any]],
    *,
    authorized_scopes: list[str] | tuple[str, ...] | set[str],
    expected_selection: dict[str, Any],
    parametric_geometry_handles: list[str] | set[str] | tuple[str, ...] | None = None,
    confirmation: str | None = None,
    user_prepare_confirm: bool = False,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Phase 1 ONLY: Validate scope mutual exclusion & freeze complete modification plan into job_dir/plan.json (zero COM, zero writes)."""
    from . import executor

    scopes = validate_authorized_scopes(authorized_scopes, edits)
    require(
        isinstance(expected_selection, dict) and expected_selection.get("mode") in ("exact_handles", "dual_system", "semantic_mapping"),
        "必须冻结明确的预期选集契约 expected_selection",
    )
    pg_handles = sorted({handle(h) for h in (parametric_geometry_handles or ())})
    if pg_handles:
        require("resize" in scopes, "parametric_geometry_handles 仅允许在包含 resize 范围的改径计划中声明")
    needs_rcov = any(
        e.get("field") in _SECTION_OR_GEOM_FIELDS or str(e.get("field", "")).startswith("geometry.")
        for e in edits
    )
    normalized_edits = [
        {**dict(e), "handle": handle(e["handle"])}
        for e in edits
    ]
    normalized_before = {handle(k): deepcopy(v) for k, v in before_objects.items()}
    plan_payload: dict[str, Any] = {
        "op": "live_modification",
        "authorized_scopes": scopes,
        "needs_rcov": needs_rcov,
        "target_handles": sorted({e["handle"] for e in normalized_edits}),
        "edits": normalized_edits,
        "before_objects": normalized_before,
        "expected_selection": deepcopy(expected_selection),
    }
    if pg_handles:
        plan_payload["parametric_geometry_handles"] = pg_handles
    return executor.prepare_execution(
        job_dir,
        source_dwg,
        plan_payload,
        confirmation=confirmation,
        user_prepare_confirm=user_prepare_confirm,
        project_binding=project_binding,
    )


def execute_staged_modification(
    job_dir: Path,
    *,
    request_id: str,
    review_sha256: str,
    plan_sha256: str,
    user_authorized_pid: int,
    fresh_challenge: dict[str, Any],
    challenge_sha256: str,
    confirmation: str,
    user_explicit_confirm: bool,
    select_fn: Any,
    user_license_confirmed: bool = False,
    license_basis: str = "",
    license_declaration: dict[str, Any] | None = None,
    live_app: Any = None,
    provider: Any = None,
    read_fn: Any = None,
    use_win32_variant: bool = True,
    allow_cleared_pid: bool = False,
    budget_ms: float = 240_000.0,
    superseding_authorization: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Phase 2b ONLY: Reload previously staged & verified plan.json from disk and execute strictly from frozen edits & scopes."""
    from . import executor, live_bridge

    require(select_fn is not None, "execute_staged_modification 必须提供非空 select_fn 执行重开后选集验证")
    plan, _review, _manifest = ExecutionGate.load_verified_staged_plan(
        job_dir, review_sha256, expected_plan_sha256=plan_sha256
    )
    require(plan.get("op") == "live_modification", f"工作包类型不匹配: {plan.get('op')!r}")
    frozen_edits = plan["edits"]
    frozen_before = plan["before_objects"]
    frozen_scopes = validate_authorized_scopes(plan["authorized_scopes"], frozen_edits)
    frozen_expected_selection = plan["expected_selection"]
    frozen_pg = sorted({handle(h) for h in (plan.get("parametric_geometry_handles") or [])})
    if frozen_pg:
        require("resize" in frozen_scopes, "冻结计划包含 parametric_geometry_handles 但缺少 resize 范围")
    needs_rcov = bool(plan["needs_rcov"])
    require(
        needs_rcov
        == any(
            e.get("field") in _SECTION_OR_GEOM_FIELDS or str(e.get("field", "")).startswith("geometry.")
            for e in frozen_edits
        ),
        "冻结计划 RCOV 标志与修改字段不一致",
    )

    def _apply_live(app, doc, work_path, stable, idle, log):
        if log:
            log("frozen_plan_loaded", plan_sha256=plan["plan_sha256"], scopes=frozen_scopes)
        trace = live_bridge.apply_com_property_queue(
            doc,
            frozen_edits,
            frozen_before,
            stable,
            idle,
            log=log,
            use_win32_variant=use_win32_variant,
        )
        if needs_rcov:
            rcov_res = live_bridge.run_rcov(app, doc, work_path, tag="mod-rcov", stable=stable)
            if log:
                log("rcov", **rcov_res)
            trace.append({"op": "RCOV", **rcov_res})
        doc.Regen(1)
        idle()
        return trace

    return executor.execute_authorized(
        job_dir,
        request_id,
        review_sha256,
        user_authorized_pid,
        fresh_challenge,
        challenge_sha256,
        confirmation,
        _apply_live,
        expected_plan_sha256=plan_sha256,
        live_app=live_app,
        provider=provider,
        read_fn=read_fn,
        select_fn=select_fn,
        expected_selection=frozen_expected_selection,
        expected_changes=frozen_edits,
        allowed_changed_handles={handle(e["handle"]) for e in frozen_edits} | set(frozen_pg),
        user_explicit_confirm=user_explicit_confirm,
        user_license_confirmed=user_license_confirmed,
        license_basis=license_basis,
        license_declaration=license_declaration,
        allow_cleared_pid=allow_cleared_pid,
        budget_ms=budget_ms,
        superseding_authorization=superseding_authorization,
    )


def execute_live_modification(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Retired single-call wrapper: fails closed to prevent bundling Phase 1 prepare + Phase 2a authorize + Phase 2b execute."""
    raise PermissionError(
        "禁止单次调用串联准备、授权与执行；请严格分阶段调用 "
        "stage_live_modification -> authorize_zero_doc_session -> execute_staged_modification"
    )


def execute_modification_for_project(
    source_dwg: Path,
    job_dir: Path,
    request: dict[str, Any],
    request_id: str = "project-mod-0001",
    host: SimHost | None = None,
    *,
    authorized_scopes: list[str] | tuple[str, ...] | set[str] | None = None,
    project_binding: str | None = None,
    authorization_file: Path | None = None,
) -> dict[str, Any]:
    """Run the simulated final write/readback test under one project authorization.

    The onboarding layer grants the project once.  This wrapper keeps the
    internal execution guards while removing per-operation protocol prompts.
    """
    from workspace_auth import require_project

    if authorization_file is not None:
        raise PermissionError("旧的授权文件参数已停用；请使用当前本地一次性项目授权。")
    grant = require_project(source=source_dwg, binding=project_binding, native=True)
    return execute_modification(
        source_dwg,
        job_dir,
        request,
        request_id=request_id,
        host=host,
        authorized_scopes=authorized_scopes,
        project_binding=grant.binding,
    )


def execute_modification(
    source_dwg: Path,
    job_dir: Path,
    request: dict[str, Any],
    request_id: str = "mod-req-0001",
    host: SimHost | None = None,
    *,
    authorized_scopes: list[str] | tuple[str, ...] | set[str] | None = None,
    project_binding: str | None = None,
) -> dict[str, Any]:
    """Execute a SimHost G05 offline test modification (test-only: deliverable_eligible=False)."""
    h_obj = host if host is not None else SimHost(pid=99300)
    st = ExecutionGate.stage_plan(
        job_dir,
        source_dwg,
        {"request": request, "authorized_scopes": sorted(authorized_scopes) if authorized_scopes is not None else None},
        confirmation=CONFIRM_PREPARE,
        project_binding=project_binding,
        user_prepare_confirm=True,
    )
    ch = ExecutionGate.issue_challenge(
        job_dir,
        st["review_sha256"],
        h_obj.pid,
        h_obj,
        provider=h_obj.snapshot_provider(),
        expected_plan_sha256=st["plan_sha256"],
    )
    receipt = execute_controlled_transaction(
        job_dir,
        request_id,
        st["review_sha256"],
        h_obj.pid,
        ch["fresh_challenge"],
        ch["challenge_sha256"],
        CONFIRM_EXECUTE,
        h_obj,
        lambda doc: apply_modification_to_doc(doc, request, authorized_scopes=authorized_scopes),
        expected_plan_sha256=st["plan_sha256"],
    )
    reopen_report = reopen_and_verify(job_dir / "result.dwg")
    return {
        "receipt": receipt,
        "reopen_verification": reopen_report,
    }
