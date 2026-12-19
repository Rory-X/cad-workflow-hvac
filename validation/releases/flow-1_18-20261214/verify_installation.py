"""Read-only 1.18 installation and archival evidence verifier. Does not import CAD code."""

from pathlib import Path
import os
import sys
import json
import tomllib
import hashlib

E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
R = Path(__file__).resolve().parent
PRE = E / "validation/releases/notes-1_17-20261214"
KEY = "9e6514145b407f926e8b8937119f2d41ec07b848f64a32bc769b6aa34dfb981b"
LOCK = "1900a785bf640a643b43ed372736218416352282fcdd672933d1b79c9a7c5a53"
OLD = "6ec7c1cb6432a03830d54186a6ef954d26672ff94445e804873a0d39043ab26c"
J = E / "runs/retired-job-a"
S = E / "runs/retired-job-b"


def require(x):
    if not x:
        raise ValueError("inconsistent evidence")


def sha(p):
    require(
        p.resolve() == p
        and p.is_absolute()
        and ".." not in p.parts
        and p.is_file()
        and p.stat().st_nlink == 1
        and not any(x.lstat().st_file_attributes & 1024 for x in (p, *p.parents))
    )
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(p):
    def unique(seq):
        data = dict(seq)
        require(len(data) == len(seq))
        return data

    return json.loads(p.read_bytes(), object_pairs_hook=unique)


def diff(folder, items):
    failures = []
    for n, h in items.items():
        try:
            require((folder / n).relative_to(folder).as_posix() == n and sha(folder / n) == h)
        except (ValueError, OSError):
            failures.append(n)
    return failures


def signature(data):
    return hashlib.sha256(
        json.dumps(
            data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def verify():
    require(
        R == E / "validation/releases/flow-1_18-20261214"
        and sha(R / "baseline.json") == LOCK
        and sha(R / "installed.json") == KEY
        and sha(PRE / "installed.json") == OLD
    )
    b = read(R / "baseline.json")
    m = read(R / "installed.json")
    prior = read(PRE / "installed.json")
    require(
        b["predecessor"] == OLD
        and b["target"] == KEY
        and sha(R / "restore.md") == b["restore"]
        and sha(R / "added.json") == b["added_sha256"]
        and sha(R / "replaced.json") == b["replaced_sha256"]
    )
    original = prior | b["adopt"]
    patch = b["candidate"]
    added = read(R / "added.json")
    old = read(R / "replaced.json")
    require(
        len(prior) == 273
        and len(b["adopt"]) == 21
        and not set(b["adopt"]).intersection(prior)
        and len(m) == 298
        and original | patch == m
        and set(added)
        == set(
            [
                "tools/t30_multizone/handoff.py",
                "validation/t30_multizone/test_handoff.py",
                "validation/t30_multizone/handoff_rpc.py",
                "skills/tangent-hvac-modeler/references/flow.md",
            ]
        )
        and added == {k: v for k, v in patch.items() if k not in original}
        and len(old) == 42
        and old == {k: original[k] for k in patch if k in original}
        and all(m[n] != h for n, h in old.items())
    )
    require(len(b["records"]) == 312 and len(b["trial"]) == 9 and len(b["proof"]) == 10)
    issues = {
        k: diff(folder, table)
        for k, folder, table in [
            ("installed", E, m),
            ("backup", R / "backup", old),
            ("history", E, b["records"]),
            ("proof", R / "proof", b["proof"]),
        ]
    }
    core = {k: v for k, v in m.items() if k.startswith(("tools/", "cases/"))}
    require(len(core) == 169)
    jobs = "tools/t30_engine/jobs.py"
    circuit = "tools/t30_circuit/reader.py"
    notes = "tools/t30_notes/reader.py"
    if not issues["installed"]:
        sigs = {
            jobs: signature({k: h for k, h in core.items() if k != jobs}),
            circuit: signature({k: h for k, h in core.items() if k not in (jobs, circuit)}),
            notes: b["reader_pin"],
            "tools/t30_dimchain/reader.py": b["reader_pin"],
            "tools/t30_multizone/reader.py": b["reader_pin"],
        }
        table = m.copy()
        for n, h in sigs.items():
            data = (E / n).read_bytes()
            require(len(h) == 64 and data.count(h.encode()) == 1)
            table[n] = hashlib.sha256(data.replace(h.encode(), b"0" * 64)).hexdigest()
        require(signature(table) == b["reader_pin"])
    if not any(issues.values()):
        rpc = read(R / "proof/checkpoint.json")
        dims = read(R / "proof/dims.json")
        control = read(PRE / "proof/checkpoint.json")
        job = rpc["job"]
        require(
            rpc["tools"] == 131
            and rpc["read_only"] == 120
            and rpc["parent_sha256"]
            == control["all_schemas_sha256"]
            == "9718694df51e8c4c1ff3890f55939d5094a4b843e592ff854b0cfaa22ab4ac47"
            and rpc["all_schemas_sha256"]
            == "bb69c0d659cc79a4f0b160989b4b9b87b933c366dd91cb0308e5c4fadd545ae0"
            and rpc["flow_sha256"] == "a1739e5eff61450c87e985ebb4343ed9606a2809fe6f4d59e2e75e478e305e0f"
            and rpc["flow"]
            == {
                "version": "1.18.0",
                "first": "t30_flow_review",
                "compare": "t30_flow_compare",
                "read_only": 11,
                "registered_write_actions_added": 0,
                "multizone": "multizone-0.2.0",
                "dimchain": "dimchain-0.1.0",
                "can_write": False,
                "live_checked": False,
            }
        )
        require(
            all(
                rpc[k] == v
                for k, v in control.items()
                if k not in ("tools", "read_only", "all_schemas_sha256")
            )
        )
        require(
            job["retirement"]["evidence_intact"]
            and job["execution_retired"]
            and not any(job[k] for k in ("verified_output", "allow_retry", "can_stage", "can_write"))
            and rpc["h15"] == "not_prepared"
        )
        flows = read(R / "proof/flow.json")
        multi = read(R / "proof/multi.json")
        study = read(R / "proof/study.json")
        for result in (dims, flows, multi):
            require(
                result["passed"]
                and not result["desktop_used"]
                and result["configuration_unchanged"]
                and result["write_requests"] == 0
            )
        require(
            dims["schemas_sha256"] == "7f5ffe121c08ca13ace2f4034973657c963cf3303a152e6c1d5dea9367cf49db"
            and len(dims["calls"]) == 44
            and dims["expected_rejections"] == 24
            and dims["source_pair"]["by_state"] == {"same_selected_fields": 1241}
        )
        require(
            study["passed"]
            and study["coverage"]["compositions"] == 5303
            and study["coverage"]["ducts"] == 52
            and study["coverage"]["paths"] == 17
            and not study["desktop_used"]
            and not study["engineering_clearance"]
            and study["actual_equipment_selected"] is None
        )
        for tag, mode, n, reject in [
            (flows["channels"], "source", 17, 0),
            (flows["channels"], "projection", 28, 18),
            (multi["servers"], "registered", 45, 29),
            (multi["servers"], "autocad_hvac", 12, 0),
        ]:
            row = tag[mode]
            require(
                row["schema_sha256"] == rpc["all_schemas_sha256"]
                and len(row["calls"]) == n
                and sum(v["rejected"] for v in row["calls"]) == row["expected_rejections"] == reject
            )
        require(
            signature(flows["requests"]) == flows["source_requests_sha256"]
            and flows["ambiguous"]["status"] == "needs_choice"
        )
        for case, v in flows["reviews"].items():
            require(
                v["page_sha256"] == signature({k: x for k, x in v.items() if k != "page_sha256"})
                and v["review_sha256"]
                == signature({k: x for k, x in v.items() if k not in ("review_sha256", "page_sha256")})
                and not any(
                    v[k]
                    for k in (
                        "can_write",
                        "can_stage",
                        "executed",
                        "live_read",
                        "engineering_clearance",
                    )
                )
            )
        w = flows["reviews"]["w2"]
        require(
            len(w["flow"]["changes"]) == 6
            and len(w["advisory_plan"]["changes"]) == 27
            and w["labels"]["ordinary_count"] == 5
            and w["labels"]["plain_sizes"]["attention"] == ["3C0E5", "3C12C"]
        )
        archive = flows["checks"]["historical_saved_copy"]
        require(
            archive["flow_only_status"] == "disk_scope_matches"
            and archive["flow_only_raw"]["unchanged_entity_records"] == 290
            and archive["flow_only_native"]["covered"] == 4
            and archive["archived_single_intent"]["exact_reopen_confirmed"]
            and not archive["combined_reopen_verified"]
            and len(archive["labels"]) == 3
            and all(x["state"] == "original" for x in archive["labels"])
        )
        require(
            flows["checks"]["existing_source"]["flow_only_status"] == "unchanged_source"
            and flows["checks"]["missing_pressure"]["full_max_pa"] is None
        )
        audit = read(R / "proof/handoff.json")
        plan = audit["branch"]["plan"]
        require(
            audit == read(PRE / "proof/handoff.json")
            and plan["adapter"]["exact_trial_plan"]
            and not plan["adapter"]["permission"]
            and not plan["can_write"]
            and not plan["executed"]
            and len(plan["changes"]) == 34
        )
        for file, tests in [
            ("unit.txt", 45),
            ("join.txt", 24),
            ("dimension.txt", 25),
            ("safety.txt", 11),
        ]:
            results = (R / "proof" / file).read_text("utf8")
            require(results.strip().endswith("OK") and f"Ran {tests} tests" in results)
    trial = diff(J, b["trial"])
    other = (
        sorted({f.name for f in J.iterdir()} - set(b["trial"]) - {"work.dwl", "work.dwl2"})
        if J.is_dir()
        else ["missing"]
    )
    intact = not trial and not other and not (J / "base.dwg").samefile(J / "work.dwg")
    cfg = Path.home() / ".codex/config.toml"
    endpoint = tomllib.loads(cfg.read_text("utf-8-sig"))["mcp_servers"]["autocad_hvac"]
    registered = sha(cfg) == b["config"] and [endpoint["command"], *endpoint["args"]] == [
        str(E / "venv/Scripts/python.exe"),
        "-I",
        "-B",
        "-X",
        "utf8",
        str(E / "tools/server.py"),
    ]
    return dict(
        version="1.18.0",
        verified=registered and not any(issues.values()),
        registration_unchanged=registered,
        manifest_sha256=KEY,
        issues=issues,
        installed_and_dependencies=len(m),
        engine_files=len(core),
        backup_files=len(old),
        added_files=len(added),
        archived_records=len(b["records"]),
        candidate_proof=len(b["proof"]),
        h14_disk_evidence_intact=intact,
        h14_evidence_issues=trial,
        unexpected_h14_files=other,
        h15_folder_exists=os.path.lexists(S),
        allow_retry=False,
        desktop_used=False,
        live_commands_sent=0,
        native_result_assessed=False,
    )


if __name__ == "__main__":
    try:
        x = verify()
        print(json.dumps(x, ensure_ascii=False, indent=2))
        sys.exit(
            0 if x["verified"] and x["h14_disk_evidence_intact"] and not x["h15_folder_exists"] else 1
        )
    except (ValueError, TypeError, KeyError, OSError) as exc:
        print(json.dumps(dict(verified=False, error=type(exc).__name__, allow_retry=False)))
        sys.exit(1)
