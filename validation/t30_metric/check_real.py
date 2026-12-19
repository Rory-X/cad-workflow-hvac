import os
# ruff: noqa: E402
"""Read-only replay of AutoCAD's ordinary nested selection and dimension observations."""

from pathlib import Path
from collections import Counter
import math
import json
import sys
import re

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from t30_metric import survey, locate
from t30_placements import store, query, align
from t30_local.model import fingerprint, point_dist
from hvac_stage.store import regular, sha, decode
from eng import require
from t30_disk.store import disk_source

FIX = E / "runs/placement-test-18d943b8508a"
KEY = "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853"
PINS = {
    "fixture.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    "expected.json": "969a84e7b6ac00bb20fbb61f581426e8d7e47b8195d572e674a7b3fad5144f8d",
    "case.dxf": "da24620077676ce11700568c786cd94d87b6c503598cb6a8dca18c6e6d97adb2",
    "create.log": "91ecbe434dc8a8eec3604af6938ea627f068a15d497f64b27f61b0269a922227",
    "single/read.log": "9d80845eff1a6384c30507aa948963ad556b5782343a627e11a0a72aca584e14",
    "single/result.txt": "bc228dc591e1921c0696b3e7259ab1baf6555341e640c2cc88d9c72f861d96c5",
    "single/Read.scr": "768508b085568033329ec8b8c9403ce505858a85aa00d5674cce35a744758fd0",
    "single/temporary.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    "pick/err.txt": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "pick/log.txt": "e3d4c9ef0614d1aa0c47a063c42938267a59d16163c3ad3401087190cb5eb91d",
    "pick/Pick.scr": "3d2a234c1dc8f1fd49e33109836c17d5ae63ec34eb4f91aa4649c30752117983",
    "pick/probe.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    "pick/result.txt": "f17e318328e6cbfa12a982da17e52bd1052f36b1db736601b711e341a7ce12db",
    "sample-grid/err.txt": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "sample-grid/log.txt": "344e903989bdc665e3dd8a9a49adff716f62b959b3303b7eeb1c29b749bbb467",
    "sample-grid/Pick.scr": "a876477a005ec42b11cd20957f12a14a626d5bd41c27b4da43dec610e5b0c682",
    "sample-grid/probe.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    "sample-grid/result.txt": "3235331cbd963dc6d73c209eb3ae9e97eb872416c01fdc3afce49b433e76e09c",
    "sample-grid/targets.json": "513b7bad3a1cc9e7fa23135f7561828ce66997d4bc1eedb0b9f85a5bd578e9ef",
    "dim-matrix/err.txt": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "dim-matrix/log.txt": "c09062cc003a4eb2cad738400e67d76a8e7162b1552a32d2042a052439b5b989",
    "dim-matrix/numbers.txt": "c2cea244ec52c910da06e38d0740cdb245d64d38bc42fb95bac9a366c4ba3411",
    "dim-matrix/probe.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    "dim-matrix/Read.scr": "a3e9a3b8059b812affba2cbb26f1f0e9ef1244179cbec3a37d1dfd13c9707381",
    "dim-matrix/results.txt": "6239b36cb574add812b010067fba7be2937039868dd779c1d0a9b03cdc70ed24",
    "dim-control/err.txt": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "dim-control/log.txt": "65c815e39f3d7ab1a7118f13f75219a3fe4eb522f6e4843974acc7c37e47a2c1",
    "dim-control/probe.dwg": "b222f78d0721381bb0871c68c883d038cd55ae71466e7d46bf277769e99d2853",
    "dim-control/Read.scr": "b1a95df1eae40fcea83d18149cd1743830c00d50b5333259895d5b8ccd76b4cf",
}


def check_inputs(names):
    for n, h in PINS.items():
        if n.split("/")[0] in names and n.endswith("/err.txt"):
            f = FIX / n
            require(
                f.is_file() and f.resolve() == f and f.stat().st_size == 0 and sha(f) == h,
                "stderr 非空或变化",
            )
        elif n.split("/")[0] in names:
            require(sha(regular(FIX / n)) == h, "原始测试记录有变化 " + n)


def fixture():
    check_inputs(["pick", "sample-grid", "expected.json", "fixture.dwg"])
    w = store.load((FIX / "fixture.dwg").as_posix(), KEY)
    expected = decode(FIX / "expected.json")
    matrices = []
    samples = []
    for i, line in enumerate((FIX / "pick/result.txt").read_text("ascii").splitlines()):
        seq, layout, viewport, h, *vals = line.split("|")
        vals = list(map(float, vals))
        require(
            int(seq) == i
            and h == "3A"
            and len(vals) == 22
            and all(map(math.isfinite, vals))
            and layout == expected[i]["root"],
            "矩阵序号或布局异常",
        )
        matrix = vals[6:]
        require(matrix[-4:] == [0, 0, 0, 1], "矩阵尾部异常")
        points = [
            [sum(q * r for q, r in zip(matrix[j : j + 4], vals[k : k + 3] + [1])) for j in (0, 4, 8)]
            for k in (0, 3)
        ]
        a, b = expected[i]["xyz"]
        pt = [(x + y) / 2 for x, y in zip(a, b)]
        paper = layout != "Model"
        out = locate.pick(w, h, pt, 0.0001, "paper" if paper else "model", "1B" if paper else None)
        require(
            out["status"] == "single_in_expanded_set" and (int(viewport) == 1) == paper, "拾取未唯一"
        )
        item = out["items"][0]
        gap = max(math.dist(c, d) for c, d in zip(points, (a, b)))
        require(
            max(math.dist(item["points"][name], pos) for name, pos in [("START", a), ("END", b)]) < 1e-6,
            "几何偏移",
        )
        require((gap < 0.000001) == (i not in (7, 8, 9, 10, 11)), "阵列复用矩阵反例有变")
        matrices.append(
            dict(
                index=i,
                scope=item["scope"],
                handle=h,
                identity=item["identity_sha256"],
                path=item["path"],
                matrix=matrix,
                endpoint_error=gap,
                matrix_confirms=gap < 0.000001,
            )
        )
    require(
        len(matrices) == 13
        and len({r["identity"] for r in matrices}) == 13
        and len({tuple(r["matrix"]) for r in matrices[6:12]}) == 1,
        "矩阵覆盖不符",
    )
    raw = decode(FIX / "sample-grid/targets.json")
    actual = (FIX / "sample-grid/result.txt").read_text("ascii").splitlines()
    require(len(raw) == len(actual) == 66, "取样数不符")
    tot = Counter()
    for i, (s, line) in enumerate(zip(raw, actual)):
        number, *picked = line.split("|")
        x = s["fixture_index"]
        a, b = expected[x]["xyz"]
        pt = s["point"]
        distance = point_dist(pt[:2], a[:2], b[:2])
        require(
            i == s["id"] == int(number)
            and x == 6 + i // 11
            and ((s["expected"] and distance < 0.0001) or (not s["expected"] and distance > 20)),
            "取样位置异常",
        )
        out = locate.pick(w, "3A", pt[:2], 0.001, parents=["51"])
        yes = bool(s["expected"])
        require(
            picked == (["3A", "51"] if yes else ["NONE"])
            and out["matched"] == int(yes)
            and out["chosen_identity"] == (matrices[x]["identity"] if yes else None),
            "认错实例或不应命中",
        )
        tot["positive" if yes else "negative"] += 1
        samples.append(
            dict(
                **s,
                autocad=picked,
                identity=out["chosen_identity"],
                path=out["items"][0]["path"] if yes else [],
            )
        )
    require(tot == {"positive": 30, "negative": 36}, "正反样本数不符")
    check_inputs(["pick", "sample-grid", "expected.json", "fixture.dwg"])
    return dict(
        source_sha256=w.key,
        matrices=matrices,
        counts=dict(tot),
        samples=samples,
        autocad_matrix_confirms=sum(v["matrix_confirms"] for v in matrices),
        ordinary_only=True,
    )


def historical():
    path = E / "kb/source/dwg-hashes.json"
    require(sha(path) == "ee73d796745c234ba07bef1f93153d87c7e4ae41cb7c50023794d7fbfc9d0af5", "基线变化")
    items = []
    verified = []
    for src in ["SampleProject", "gz-5f-h10", "h13-04"] + ["sample:" + n for n in sorted(decode(path))]:
        key = disk_source(src)[1]
        w, raw = survey.load(src, key)
        v = survey.audit(w, raw)
        row = dict(
            source=src,
            version=w.version,
            units=w.units,
            sha256=key,
            profile=v["summary"],
            pre_window_polys=len(raw["outlines"]),
            ledger_sha256=v["ledger_sha256"],
        )
        items.append(row)
        if src in ("SampleProject", "gz-5f-h10"):
            verified.append(
                [
                    {k: v for k, v in item.items() if k != "layer_flags"}
                    for item in survey.ledger(w, raw)[1]
                ]
            )
        survey.guard(src, key)
    require(
        len(items) == 22 and len(verified[0]) == 4492 and verified[0] == verified[1],
        "普通尺寸基准与旧套绘未对齐",
    )
    return items


def single(source, key):
    check_inputs(["dim-matrix", "dim-control"])
    w, raw = survey.load(source, key)
    summary = survey.audit(w, raw, filter="all", limit=1)
    _, rows = survey.ledger(w, raw)
    lookup = {r["handle"]: r for r in rows}
    require(
        len(lookup) == len(rows) == 1441
        and summary["summary"]["states"] == {"automatic_agrees": 1379, "explicit_differs": 62},
        "实图普通标注数变化",
    )
    values = list(map(float, (FIX / "dim-matrix/numbers.txt").read_text("ascii").splitlines()))
    texts = (FIX / "dim-matrix/results.txt").read_text("ascii").splitlines()
    require(len(values) == len(rows) * 5 and len(texts) == len(rows), "测量条数变化")
    ev = []
    seen = set()
    for i, r in enumerate(raw["dimensions"]):
        x = lookup[r["id"]]
        k = [None, 0.0, math.pi / 2].index(x["angle_rad"])
        points = [k, *x["first"][:2], *x["second"][:2]]
        require(
            max(abs(a - b) for a, b in zip(points, values[i * 5 : i * 5 + 5])) < 1e-7, "主机输入错位"
        )
        handle, typ, n = texts[i].split("|")
        length = float(n)
        error = abs(length - x["xy_length"])
        require(
            re.fullmatch("[0-9A-F]+", handle)
            and handle not in seen
            and int(typ) == (33 if k == 0 else 32)
            and error < 1e-6,
            "AutoCAD 样件量测异常",
        )
        seen.add(handle)
        ev.append(dict(source_handle=x["handle"], test_handle=handle, test_measure=length, error=error))
    titles = query.find(w, conditions={"kind": "drawing_name"}, limit=40)
    require(titles["matched"] == 17, "图名数变化")
    checks = []
    ownership = {}
    review = []
    for t in titles["items"]:
        f = t["fields"]
        box = [-26000, 0, 26000, 33000] if f["scale"] == "1:50" else [-45000, 0, 45000, 40000]
        area = dict(title=f["title"], title_handle=t["handle"], relative_box=box)
        win, local = survey.ledger(w, raw, area)
        count = survey.stats(local)
        explicit = survey.stats([r for r in local if r["explicit_text"]])
        for item in local:
            h = item["handle"]
            require(h not in ownership, "图名候选区重叠")
            ownership[h] = t["handle"]
        if local:
            checks.append(
                dict(area=area, window=win, title_scale=f["scale"], summary=count, explicit=explicit)
            )
        if f["title"] in ("四层空调风系统平面图", "一层空调风系统平面图"):
            pv = locate.view(w, raw, area, limit=1)
            review.append(dict(area=area, by_kind=pv["by_kind"], signature=pv["selection_sha256"]))
    require(
        len(ownership) == 1441
        and sum(r["explicit"]["count"] for r in checks if r["title_scale"] == "1:50") == 36
        and len(review) == 2,
        "候选窗或图名变化",
    )
    for x in rows:
        x["title_handle_candidate"] = ownership[x["handle"]]
    bs = query.find(w, "unplaced", {"kind": "drawing_name"})["items"]
    require(len(bs) == 1, "无唯一的定义图名")
    bid = bs[0]["owner"]
    plan = align.align(w, bid)
    require(plan["projection"] and plan["unique_matches"] == 496, "平移假设不符")

    def lines(b):
        return {h: w.objects[h] for h in w.groups[b] if w.headers[h][1] == "Line"}

    left = lines(bid)
    hits, rejected = align.mapping(left, lines(w.model), plan["projection"]["translation"])
    detail = [
        dict(
            stored=h,
            model=hit[0],
            error=hit[1],
            same_layer=left[h]["layer"] == w.objects[hit[0]]["layer"],
        )
        for h, hit in hits.items()
    ]
    require(
        len(left) == 701 and len(hits) == 633 and all(x["same_layer"] for x in detail),
        "附加直线对照不符",
    )
    survey.guard(source, key)
    check_inputs(["dim-matrix", "dim-control"])
    return dict(
        source_sha256=key,
        independent_dim_test=ev,
        dimensions=rows,
        ledger=summary,
        windows=checks,
        contexts=review,
        extra_line_pairs=detail,
        rejected_lines=rejected,
        unit_confirmed=False,
        autocad_read_source=False,
        real_edit=False,
    )


if __name__ == "__main__":
    args = sys.argv[1:]
    require(not args or len(args) == 3 and args[0] == "--copy", "仅显式指定的授权副本")
    data = dict(full=single(*args[1:])) if args else dict(fixture=fixture(), history=historical())
    print(
        json.dumps(
            dict(**data, passed=True, desktop_used=False, evidence_sha256=fingerprint(data)),
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    )
