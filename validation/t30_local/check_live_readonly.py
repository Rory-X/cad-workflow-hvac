"""Optional preflight ONLY: compare each pinned model object using getters in the current registered H10 session."""

# ruff: noqa: E402
import collections
import json
import sys
import time
from pathlib import Path

K = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(K / "tools"), "CAD_WORKFLOW_ROOT/tools"]
from eng import require
from hvac_stage.resident import call_live, identify
from hvac_stage.store import regular, sha
from t30_local.live import get_live, guard, host, ids, match
from t30_local.model import fingerprint, load


def check():
    start = time.monotonic()
    m = load("gz-5f-h10")
    s = call_live()
    require(s.get("readable") and s.get("registered_h10"), "未找到唯一匹配的 H10 现场，不触碰其他图")
    with host(s["pid"]) as (app, info, trial):
        state, p = identify(app, info)
        require(s == state and p is not None, "状态变化")
        d = app.ActiveDocument

        def stable():
            guard(app, d, p, info["pid"], s["read_only_document"])
            require(
                d.GetVariable("DBMOD") == s["dbmod"]
                and bool(d.Saved) == s["saved"]
                and d.ModelSpace.Count == len(m["rows"]),
                "用户更改现场，停止",
            )

        objects, lookup = ids(d, m, stable)
        counts = collections.Counter()
        by_layer = []
        errors = []
        live = {}
        n = 0
        pairs = 0
        unknown = []
        for i, (h, o) in enumerate(objects.items()):
            if i % 8 == 0:
                stable()
            row = m["rows"][h]
            obs = get_live(o, row, lookup)
            live[h] = obs
            assessment = match(row, obs)
            counts[obs["kind"]] += 1
            n += assessment["checked"]
            pairs += len(obs["ports"])
            if assessment["different_fields"]:
                errors.append([h, assessment["different_fields"]])
            if "readback_layer" in row:
                by_layer.append(
                    dict(handle=h, disk=row["layer"], reopen=row["readback_layer"], now=obs["layer"])
                )
            if "unresolved" in obs["ports"].values():
                unknown.append(h)
        stable()
        after, last = trial.connect()
        end, location = identify(after, last)
        require(end == state and location == p and sha(regular(location)) == m["sha256"], "前后状态不符")
        return dict(
            mode="read_only_current_h10",
            saved_before=state["saved"],
            saved_after=end["saved"],
            dbmod_before=state["dbmod"],
            dbmod_after=end["dbmod"],
            pre_post_match=True,
            source_sha256=m["sha256"],
            object_count=len(live),
            fields_checked=n,
            classes=dict(counts),
            nonzero_port_references=pairs,
            unresolved=unknown,
            differences=errors,
            layer_observations=by_layer,
            live_fingerprint=fingerprint(live),
            elapsed_s=round(time.monotonic() - start, 2),
            scope="本次只读所有登记原生候选的指定字段及引用，非全属性、系统选择或接管；不代表未保存图等于磁盘。",
        )


if __name__ == "__main__":
    print(json.dumps(check(), ensure_ascii=False, indent=2))
