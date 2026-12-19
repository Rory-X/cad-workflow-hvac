"""Compare planned vs observed deltas on independent channels. Reopen evidence cannot be supplied as arbitrary JSON."""

import math
from pathlib import Path
from eng import require
from hvac_stage.store import sha, regular, decode
from t30_local import model, jobs as local_jobs
from t30_disk import store, evidence
from t30_engine import versions, resize, jobs as branch
from t30_routing import solver, geometry
from . import scene, planner

VISIBLE = ("dxf_class", "layer", "point", "end", "text", "display", "color_index")


def disk_changes(before, after):
    changes = []
    a = before["rows"]
    b = after["rows"]
    for h in sorted(a.keys() | b.keys()):
        if h not in a or h not in b:
            changes.append(planner.event(h, "presence", h in a, h in b))
            continue
        left = a[h]
        right = b[h]
        for key in ("kind", "layout_tag", "dxf_class", "other_references", "historic_points_not_wcs"):
            if left.get(key) != right.get(key):
                changes.append(planner.event(h, key, left.get(key), right.get(key)))
        for cat in ("fields", "geometry", "ports"):
            for key in sorted(left[cat].keys() | right[cat].keys()):
                x, y = left[cat].get(key), right[cat].get(key)
                if x != y:
                    changes.append(planner.event(h, cat + "." + key, x, y))
    return changes


def top_changes(base, cand, omit_add=()):
    changes = []
    left = base["rows"]
    right = cand["rows"]
    require(base["meta"]["units"] == cand["meta"]["units"], "不同单位不能按同一坐标比较")
    if base["meta"]["layout_names_sha256"] != cand["meta"]["layout_names_sha256"]:
        changes.append(
            planner.event(
                "layouts",
                "names",
                base["meta"]["layout_names_sha256"],
                cand["meta"]["layout_names_sha256"],
            )
        )
    for h in sorted(left.keys() | right.keys()):
        if h not in left or h not in right:
            if h not in omit_add or h in left:
                changes.append(planner.event(h, "presence", h in left, h in right))
            continue
        for key in VISIBLE:
            a, b = left[h].get(key), right[h].get(key)
            if a != b:
                changes.append(planner.event(h, key, a, b))
    return changes


def close(a, b):
    if a == b:
        return True
    if type(a) in (int, float) and type(b) in (int, float):
        return abs(a - b) < 0.000001
    if (
        type(a) is list
        and type(b) is list
        and len(a) == len(b) == 3
        and all(type(v) in (int, float) for v in a + b)
    ):
        return math.dist(a, b) < 0.002
    return False


def contrast(wanted, actual, unread=()):
    exp = {(e["handle"], e["field"]): e for e in wanted}
    obs = {(e["handle"], e["field"]): e for e in actual}
    require(len(exp) == len(wanted) and len(obs) == len(actual), "字段证据重复")
    missing = []
    unexpected = []
    wrong = []
    unseen = []
    covered = []
    for k in sorted(exp.keys() | obs.keys()):
        if k not in exp:
            unexpected.append(obs[k])
        elif k not in obs:
            if k in unread:
                unseen.append(exp[k])
            else:
                missing.append(exp[k])
        elif all(close(exp[k][part], obs[k][part]) for part in ("before", "after")):
            covered.append(obs[k])
        else:
            wrong.append(dict(expected=exp[k], observed=obs[k]))
    n = len(missing) + len(unexpected) + len(wrong)
    return dict(
        covered=len(covered),
        missing=missing[:24],
        unexpected=unexpected[:24],
        wrong_values=wrong[:24],
        unseen=unseen[:24],
        unseen_count=len(unseen),
        mismatch_count=n,
        observed_count=len(obs),
        truncated=any(len(v) > 24 for v in (missing, unexpected, wrong, unseen)),
        verified_visible_only=not n and not unseen,
    )


def real_proof(s, plan, cand, job_id):
    proof = None
    if job_id is not None:
        require(cand.source not in versions.ALIAS, "已封存结果须用其归档证据，不拼接其他任务")
        if isinstance(job_id,str) and job_id.startswith('project-'):
            from t30_project import jobs as project
            status=project.status(job_id)
            require(status['state']=='verified_copy' and status['verified_output'] and status['source_sha256']==s.sha and status['plan_sha256']==plan['plan_sha256'] and status['receipt']['result_sha256']==cand.sha and Path(status['result'])==store.disk_source(cand.source,cand.sha)[0] and status['receipt']['checks']['raw']['raw_change_set_matches'],'新项目实测回执或输入不符')
            backup=project.item(project.folder(job_id),'base.dwg')
            return dict(type='verified_project_copy',bound=True,observed=status['receipt']['checks']['observed'],evidence_id=job_id,selection=None,reopened=True,source_backup_sha256=sha(backup),backend_match=True)
        if job_id == branch.JOB:
            r = branch.status(job_id)
            require(
                r["verified_output"]
                and plan["family"] == "network"
                and plan["backend_plan_sha256"] == r["plan_sha256"]
                and s.sha == r["source_sha256"]
                and cand.sha == r["receipt"]["result_sha256"]
                and store.disk_source(cand.source, cand.sha)[0] == Path(r["result"]),
                "H14 无匹配的已核实结果",
            )
            return dict(
                type="verified_branch_receipt",
                bound=True,
                observed=plan["changes"],
                evidence_id=job_id,
                selection=len(r["receipt"]["selected"]),
                reopened=True,
                source_backup_sha256=s.sha,
                backend_match=True,
            )
        r = local_jobs.status(job_id)
        require(
            r["verified_output"]
            and r["backend"] == "t30_isolated"
            and r["plan_sha256"] == plan["backend_plan_sha256"]
            and r["source_sha256"] == s.sha
            and r["receipt"]["result_sha256"] == cand.sha
            and Path(r["result_path"]) == store.disk_source(cand.source, cand.sha)[0],
            "没有同任务同版本重开凭证",
        )
        path = local_jobs.jobpath(job_id)
        b = decode(regular(path / "before.json"))
        a = decode(regular(path / "reopened.json"))
        proof = dict(
            type="verified_local_receipt",
            bound=True,
            observed=planner.order(resize.fields_delta(b, a)),
            evidence_id=job_id,
            reopened=True,
            source_backup_sha256=sha(regular(path / "base.dwg")),
            backend_match=True,
            selection=None,
        )
    elif cand.source in versions.ALIAS:
        code = versions.ALIAS[cand.source]
        target, spec, b, a, result = versions.proof(code)
        require(
            spec["source"] == s.source
            and spec["source_sha256"] == s.sha
            and result["result_sha256"] == cand.sha,
            "归档并非本源同版成果；不能跨试件按相同句柄比对",
        )
        base = versions.evidence(result["base"])
        require(sha(base) == s.sha and not base.samefile(target), "归档对照基准不符")
        proof = dict(
            type=result["route"],
            bound=True,
            observed=planner.order(resize.fields_delta(b, a)),
            evidence_id=cand.source,
            reopened=True,
            selection=None,
            backend_match=spec["plan_sha256"] == plan["backend_plan_sha256"],
            source_backup_sha256=sha(base),
            native_objects=len(a),
            original_job_auto_success=result["route"] == "mcp_verified_copy",
        )
    return proof


def result(s, plan, cand, created=None, job_id=None):
    sa, ca = s.disk["summary"], cand.disk["summary"]
    require(
        sa["version"] == ca["version"] == "AC1032"
        and sa["units"] == ca["units"] == "Millimeters"
        and not ca["unmapped_selected"]
        and not ca["other_classes"],
        "候选必须是可完整覆盖的同版毫米存储",
    )
    if plan["family"] != "route":
        require(created is None, "本意图没有新增件映射")
    a = s.top or model.load(s.source, s.sha)
    b = cand.top or model.load(cand.source, cand.sha)
    proof = real_proof(s, plan, cand, job_id)
    all_edits = plan["changes"]
    want_plain = [e for e in all_edits if e["field"] in VISIBLE]
    want_native = [e for e in all_edits if e["field"] not in VISIBLE]
    route = None
    flow = None
    if plan["family"] == "route":
        require(proof is None, "不能借用属性修改证据验收重布")
        gm = geometry.model(s.floor, s.disk, plan["adapter"]["zone"])
        r = plan["action"]
        p, rows, labels = solver.solve(gm, r["dx_mm"], r["dy_mm"], plan["limits"])
        require(p["plan_sha256"] == plan["backend_plan_sha256"], "移动预案变更")
        route = solver.compare_rows(
            gm, p, rows, labels, cand.disk["rows"], {} if created is None else created
        )
        changes = []
        unread = set()
    else:
        changes = disk_changes(s.disk, cand.disk)
        unread = set()
        for item in want_native:
            h = item["handle"]
            field = item["field"]
            bits = field.split(".")
            if len(bits) == 2 and (
                h not in s.disk["rows"]
                or h not in cand.disk["rows"]
                or any(bits[1] not in d["rows"][h].get(bits[0], {}) for d in (s.disk, cand.disk))
            ):
                unread.add((h, field))
    plain = contrast(want_plain, top_changes(a, b, (created or {}).values()))
    disk = contrast(want_native, changes, unread) if route is None else None
    measured = (
        contrast(want_native, [e for e in proof["observed"] if e["field"] not in VISIBLE])
        if proof
        else None
    )
    if (
        plan["action"]["op"] in ("set_flow", "room_each", "room_total")
        and "duct_paths" in plan["details"]
    ):
        try:
            _, network, _ = evidence.projection_basis(cand.disk)
            d = plan["details"]
            r = network[d["root"]]
            passed = r["total_m3h"] == d["new_m3h"] and all(
                r["terminals"][h]["ducts"] == path
                and r["terminals"][h]["flow_m3h"] == d["new_per_outlet"][h]
                for h, path in d["duct_paths"].items()
            )
            flow = dict(rebuilt=True, total_m3h=r["total_m3h"], same_paths_and_requested_flows=passed)
        except (ValueError, KeyError) as exc:
            flow = dict(rebuilt=False, same_paths_and_requested_flows=False, reason=str(exc)[:140])
    if s.sha == cand.sha:
        grade = "unchanged_source"
    elif (
        not plain["verified_visible_only"]
        or (disk and disk["mismatch_count"])
        or (route and not route["projected_fields_match"])
        or (flow and not flow["same_paths_and_requested_flows"])
        or (proof and (not proof["backend_match"] or not measured["verified_visible_only"]))
    ):
        grade = "mismatch"
    elif proof:
        grade = "verified_reopen_for_exact_plan"
    elif disk and disk["unseen_count"]:
        grade = "insufficient_evidence"
    else:
        grade = "visible_only"
    verified = grade == "verified_reopen_for_exact_plan"
    labels = plan["details"].get("label_review")
    return dict(
        status=grade,
        source_sha256=s.sha,
        candidate_sha256=cand.sha,
        plan_sha256=plan["plan_sha256"],
        expected_fields=len(all_edits) if route is None else None,
        top_level_checked=len(a["rows"]),
        visible_index=plain,
        disk_native=disk,
        route=route,
        airflow=flow,
        reopen_comparison=measured,
        proof=proof,
        exact_reopen_confirmed=verified,
        unresolved_label_review=sorted(labels) if labels else [],
        lineage_evidenced=bool(proof),
        live_read=False,
        can_write=False,
        engineering_approved=False,
        scope="来自已登记的重开记录或本机任务回执，非当前内存。仅支持的顶层可见字段、已读专业字段，不认证未知内部属性、普通图面同步、厂家选型或工程合规。磁盘缺值须与持有同版的专业回读分开。",
    )


def audit(
    ticket, plan_sha256, candidate, candidate_sha256, master=None, limits=None, created=None, job_id=None
):
    s, p = planner.rebuild(ticket, plan_sha256, master, limits)
    cand = scene.load(candidate, candidate_sha256, need_top=True)
    out = result(s, p, cand, created, job_id)
    scene.current(s)
    scene.current(cand)
    return {**out, "audit_sha256": model.fingerprint(out)}


def handback(s, p, cand, report):
    require(
        report["exact_reopen_confirmed"]
        and report["proof"]["source_backup_sha256"] == s.sha
        and p["plan_sha256"] == report["plan_sha256"]
        and report["candidate_sha256"] == cand.sha,
        "没有同版的已核实重开与原始基准，不推断可撤回",
    )
    if cand.source in versions.ALIAS:
        _, _, _, _, r = versions.proof(versions.ALIAS[cand.source])
        backup = versions.evidence(r["base"])
    elif report['proof']['type']=='verified_project_copy':
        from t30_project import jobs as project
        backup=project.item(project.folder(report['proof']['evidence_id']),'base.dwg')
    elif report["proof"]["evidence_id"] == branch.JOB:
        backup = regular(branch.directory(branch.JOB) / "base.dwg")
    else:
        backup = regular(local_jobs.jobpath(report["proof"]["evidence_id"]) / "base.dwg")
    require(
        sha(backup) == s.sha and not backup.samefile(store.disk_source(cand.source, cand.sha)[0]),
        "基准与结果不是两个版本",
    )
    pairs = [
        planner.event(t["handle"], t["field"], t["after"], t["before"]) for t in reversed(p["changes"])
    ]
    out = dict(
        mode="recover_by_independent_baseline_copy",
        source=s.source,
        baseline_path=str(backup),
        baseline_sha256=s.sha,
        keep_candidate=cand.source,
        keep_sha256=cand.sha,
        plan_sha256=p["plan_sha256"],
        reversed_fields_for_review_only=pairs,
        can_write=False,
        executed=False,
        scope="返回未改动基准的校验信息，仅恢复到新文件，不覆盖或关闭现图。字段反向清单不是执行脚本，恢复整版会舍弃后续变更，不能代替局部撤销。",
    )
    return {**out, "handoff_sha256": model.fingerprint(out)}


def recover(
    ticket,
    plan_sha256,
    candidate,
    candidate_sha256,
    job_id=None,
    master=None,
    limits=None,
    returned=None,
    returned_sha256=None,
):
    require((returned is None) == (returned_sha256 is None), "回退副本和指纹须成对填写")
    s, p = planner.rebuild(ticket, plan_sha256, master, limits)
    cand = scene.load(candidate, candidate_sha256, need_top=True)
    report = result(s, p, cand, None, job_id)
    info = handback(s, p, cand, report)
    ret = None
    if returned is not None:
        path, digest = store.disk_source(returned, returned_sha256)
        require(
            Path(returned).is_absolute()
            and all(
                not path.samefile(q)
                for q in (
                    Path(info["baseline_path"]),
                    store.disk_source(s.source, s.sha)[0],
                    store.disk_source(cand.source, cand.sha)[0],
                )
            )
            and path.stat().st_nlink == 1,
            "须另存新的授权独立文件，不能复用基准、结果或硬链接",
        )
        ret = dict(
            sha256=digest,
            byte_identical_to_baseline=digest == s.sha,
            independent_file=True,
            native_reopen_checked=False,
        )
    scene.current(s)
    scene.current(cand)
    require(sha(Path(info["baseline_path"])) == s.sha, "基准文件有变化")
    return dict(restore=info, returned=ret, executed=False)
