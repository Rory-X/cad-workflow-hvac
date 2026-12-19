# ruff: noqa: E402
"""Two fresh processes, no result alias in the source stage. Offline fixtures only."""

from pathlib import Path
import sys
import json

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from protocol import server, ARGS, reader, bind, fingerprint, require
from t30_disk.store import disk_source
from hvac_stage.store import sha

RES = "t30_intent_resolve"
PLAN = "t30_intent_plan"
JOIN = "t30_flow_review"
MATCH = "t30_flow_compare"
HIST = {"source": "air-a", "expected_sha256": disk_source("air-a")[1]}
SENTENCES = {
    "w2": ["把 W2 区 5F-04 的风口风量改为1100 m³/h"],
    "left": ["把5F-10最左侧风口风量改为750m³/h"],
    "balanced": ["把5F-10最左侧风口风量改为680m³/h", "把5F-10最右侧风口风量改为670m³/h"],
    "c1": ["把5F-08风口风量改为375m³/h", "把5F-09风口风量改为825m³/h"],
    "fraction": ["把5F-10风口合计风量改为1350.0001m³/h，按原比例分配"],
    "office": ["把办公室 A 的风口风量改为800立方米每小时"],
}


def trace(registered):
    reader.require_parent()
    log = {}
    base = {}
    results = {}
    text = {}
    cfg = Path.home() / ".codex/config.toml"
    k = sha(cfg)
    with server(True, log, "source") as ask:
        ambiguous = ask(RES, request="把5F-10风口风量调到750 m³/h")
        require(
            ambiguous["status"] == "needs_choice"
            and ambiguous["matches"] == 2
            and ambiguous["ticket"] is None,
            "ambiguous room",
        )
        for label, phrases in SENTENCES.items():
            f = HIST if label == "office" else ARGS
            items = []
            for line in phrases:
                hit = ask(RES, f, request=line)
                require(hit["status"] == "resolved", "identity")
                t = hit["ticket"]
                p = ask(PLAN, dict(ticket=t))
                require(p["status"] == "projection" and not p["executed"], "intent")
                items.append(dict(ticket=t, plan_sha256=p["plan_sha256"]))
            base[label] = f | dict(requests=items)
    frozen = fingerprint(base)
    with server(registered, log, "projection") as ask:
        for label, kw in base.items():
            v = ask(JOIN, kw)
            require(
                v["review_sha256"]
                == fingerprint(
                    {k: x for k, x in v.items() if k not in ("review_sha256", "page_sha256")}
                )
                and not v["executed"]
                and v["field_scope"] == "R27_only",
                "scope",
            )
            results[label] = v
        kw = base["w2"]
        w = results["w2"]
        c = results["c1"]
        single = results["left"]
        both = results["balanced"]
        prior = results["office"]
        require(
            len(w["flow"]["changes"]) == 6
            and len(w["advisory_plan"]["changes"]) == 27
            and w["labels"]["ordinary_count"] == 5
            and w["labels"]["plain_sizes"]["attention"] == ["3C0E5", "3C12C"],
            "W2 flow",
        )
        require(
            len(c["flow"]["changes"]) == 4
            and len(c["flow"]["shared_cancelled"]) == 2
            and c["labels"]["ordinary_count"] == 3,
            "paired edits",
        )
        require(ask(JOIN, base["c1"], requests=base["c1"]["requests"][::-1]) == c, "input order")
        require(
            single["advisory_plan"]["terminal_flows"] == {"3BE7B": 675, "3BE7C": 750}
            and not single["advisory_plan"]["validated_geometry"]
            and single["as_drawn"]["above_velocity"] == ["3BEBB", "3BEBF"],
            "single selected",
        )
        require(
            results["fraction"]["advisory_plan"]["terminal_flows"] == {"3BE7B": 675, "3BE7C": 675.0001},
            "remainder",
        )
        require(
            len(both["flow"]["shared_cancelled"]) == 2 and both["labels"]["ordinary_count"] == 1,
            "no double count",
        )
        require(len(prior["flow"]["changes"]) == 4 and prior["advisory_plan"] is None, "unbound floor")
        packet = dict(
            basis_id="PENDING",
            plan_sha256=c["advisory_plan"]["plan_sha256"],
            pressure_basis="external_total_loss_equivalent",
            operating_m3h=1200,
            parts={},
            ends={},
        )
        rate = ask(JOIN, base["c1"], packet=packet)
        require(
            rate["review_sha256"] == c["review_sha256"]
            and rate["operating_point"]["full_max_pa"] is None
            and rate["operating_point"]["status"] == "missing_paths",
            "no made up fan",
        )
        for bad in [
            dict(execute=True),
            dict(requests=[]),
            dict(requests=kw["requests"] * 2),
            dict(requests=kw["requests"] + base["left"]["requests"]),
            dict(requests=[kw["requests"][0] | dict(plan_sha256="0" * 64)]),
            dict(requests=base["office"]["requests"]),
            dict(shrink=1),
            dict(packet=packet),
            dict(master={"case": "gz-5f-h10"}),
            dict(expected_sha256="b" * 64),
        ]:
            ask(JOIN, kw, reject=True, **bad)
        comp = kw | dict(
            review_sha256=w["review_sha256"],
            candidate=bind.H10,
            candidate_sha256=bind.H10_SHA,
            same_lineage=True,
        )
        for bad in [
            dict(same_lineage=False),
            dict(same_lineage=1),
            dict(review_sha256="f" * 64),
            dict(shrink=True),
            dict(live=True),
            dict(observed={}),
            dict(candidate_sha256="0" * 64),
        ]:
            ask(MATCH, comp, reject=True, **bad)
        neg = ask(MATCH, comp)
        require(
            neg["flow_only_status"] == "unchanged_source"
            and neg["flow_only_native"]["mismatch_count"] == 6
            and neg["sizing_hypothesis"]["native"]["unseen_count"] == 2
            and not neg["combined_reopen_verified"],
            "original is not an edit",
        )
        archive = "h13-04"
        comp = base["office"] | dict(
            review_sha256=prior["review_sha256"],
            candidate=archive,
            candidate_sha256=disk_source(archive)[1],
            same_lineage=True,
        )
        actual = ask(MATCH, comp)
        require(
            actual["flow_only_status"] == "disk_scope_matches"
            and actual["flow_only_raw"]["raw_change_set_matches"]
            and actual["flow_only_native"]["covered"] == 4
            and actual["archived_single_intent"]["exact_reopen_confirmed"]
            and len(actual["labels"]) == 3
            and all(row["state"] == "original" for row in actual["labels"])
            and not actual["combined_reopen_verified"],
            "independent archive",
        )
        ask(MATCH, comp, reject=True, candidate="h13-03", candidate_sha256=disk_source("h13-03")[1])
        text = {
            "existing_source": neg,
            "historical_saved_copy": actual,
            "missing_pressure": rate["operating_point"],
        }
    require(fingerprint(base) == frozen and sha(cfg) == k, "inputs changed")
    reader.require_parent()
    return dict(
        passed=True,
        desktop_used=False,
        configuration_unchanged=True,
        write_requests=0,
        source_requests_sha256=frozen,
        requests=base,
        ambiguous=ambiguous,
        channels=log,
        reviews=results,
        checks=text,
    )


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--registered"]), "unexpected option")
    print(
        json.dumps(
            trace(bool(sys.argv[1:])), ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True
        )
    )
