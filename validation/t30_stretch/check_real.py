import os
# ruff: noqa: E402
"""Read only: verify actual AutoCAD outputs, negative cases, and H13 source fingerprints. Never rerun host commands."""

import sys
import json
import math
import hashlib
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
sys.path[:0] = [str(HERE.parent), str(E / "tools")]
from eng import require
from hvac_stage.store import sha, regular, decode
from t30_stretch import evidence as ev, commands, jobs
from t30_project import records
from t30_engine import jobs as branch
from t30_disk.store import disk_source
from t30_local.model import fingerprint

LAB = E / "runs/stretch-control-36bd7e5c3e14"
PINS = {
    "native3/state.json": "9393c6ce8bdec0327573a38d28042345ce6fc642621ed827d39998e7322fd36a",
    "native3/facts.txt": "6dce5d1703dfedad24f0cd3d80ae6b7c1cd8a78ff45e74f145db859b66f89734",
    "native3/probe.dwg": "acb3abdfe8ec0e12f82dd7fdb5007b780748da25d21205b6cfa971c7933aab1c",
    "native3/stdout.log": "9185118dc8857e831fd7f6dd5bd4e92c9c59514d22eb7af6939f4ea5d63e0f3d",
    "native4/state.json": "334f31fe7afc7cfcb1df04f5d674979be8a457a0efcf911bf09dbd5a89efbd43",
    "native4/facts.txt": "b81262215dea6ad8eeaff3b0fe365819060001ca29fd41bcd6b5d9e16aabbb67",
    "native4/probe.dwg": "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482",
    "native4/stdout.log": "a896f6ccd7f3943c4ee41705ceb3f227c5682d01f90ed1ca65778be054167d4a",
    "plain1/control-state.json": "8263575a5480fb1e6dfb2b44c4b87ffd5642e7f068ebcc32a95602bcc9a79b22",
    "plain1/control.dxf": "6d92f02be2e99c2d44303cd2dc046e836d3dc509bfcbfb4afaa50041918a6dc0",
    "plain1/expected.json": "2c8fd53a0c6acc260c4dedf5fb4325f58c8fcb3ec18555c62d1416f5d8eb9589",
    "plain1/Seed.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "plain1/stdout.log": "1e3af7b59ec0c5a02094e25202b92d7e5af5c41f401109b82f764705a777442c",
    "exact0/control-state.json": "4fbe6f5e32b874536539d3d814b92ce1872e4bd07225fe52ccb6696789f23178",
    "exact0/facts.txt": "9fa960e66310f2ae0b3a623165d2bc77131d359eb392ad2ba86ad4e35ba9b13b",
    "exact0/probe.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "exact0/stdout.log": "42d63b6ddac72230ad276859967f76208d28dea8fbb98928012620332a869ef3",
    "shift1/control-state.json": "a7cebcc6362d2117ecdb310cba51dfa7d56f75b18efff82058bb40b830302b4c",
    "shift1/After.dwg": "aa1e82562a760e9ed323e5ca0bb128275faafbf25db18d84d07a39ec488cbf0f",
    "shift1/facts.txt": "8232e64ab81145ae072070679c59b1d254ee79104a18589d4e8a5edf2b292df4",
    "shift1/probe.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "shift1/stdout.log": "8abfc8049fbe63f1da0e28577d45a6e840a2088402b76c20393eb5130db80dae",
    "exact1/control-state.json": "a4da0f62f6dd6db0ca6b25f58d147c97a5a3bf8c3fe0f785938779da6923b948",
    "exact1/facts.txt": "8232e64ab81145ae072070679c59b1d254ee79104a18589d4e8a5edf2b292df4",
    "exact1/probe.dwg": "aa1e82562a760e9ed323e5ca0bb128275faafbf25db18d84d07a39ec488cbf0f",
    "exact1/stdout.log": "e87af6595d0247867b37d8b26259e07547254d5948e766e5d57e4934ebdf6a17",
    "undo1/control-state.json": "9e1738a1615c0399b877f6253ef82bc64d7b75b629a1d67b068346f154496fbe",
    "undo1/facts.txt": "9fa960e66310f2ae0b3a623165d2bc77131d359eb392ad2ba86ad4e35ba9b13b",
    "undo1/probe.dwg": "aa1e82562a760e9ed323e5ca0bb128275faafbf25db18d84d07a39ec488cbf0f",
    "undo1/Reversed.dwg": "5e8b133d50a9729fd636f7c5e84df73623f840b412694b3edaa126de342265fc",
    "undo1/stdout.log": "7c7912b21d3daea91ed0a9f6f56d8180c21dfff000a218f597d4f85d8a7579f0",
    "exact2/control-state.json": "5defe116603c0d848e7f4422c75e1810aa73e1138c81e515b74c25ea5709d64f",
    "exact2/facts.txt": "9fa960e66310f2ae0b3a623165d2bc77131d359eb392ad2ba86ad4e35ba9b13b",
    "exact2/probe.dwg": "5e8b133d50a9729fd636f7c5e84df73623f840b412694b3edaa126de342265fc",
    "exact2/stdout.log": "edd8b8e9061b830aec13c7088c6f530cfc85d1fb2ed2c9e7506020b97f5a3dcd",
    "truncated/control-state.json": "5357d8f86a7133e39ae63ab4c87bcdde386a62067d99f0657ab204467b826a8c",
    "truncated/facts.txt": "9fa960e66310f2ae0b3a623165d2bc77131d359eb392ad2ba86ad4e35ba9b13b",
    "truncated/probe.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "truncated/stdout.log": "1efcd4e97b114640e2ed73b9a64ab7aad3ab8f1372e210407de4024d44e392fb",
    "overshoot/control-state.json": "e6f2be61f965cc8fcc220908b5e953cfb654ffa109e464ddd356fff2c93845c6",
    "overshoot/facts.txt": "9fa960e66310f2ae0b3a623165d2bc77131d359eb392ad2ba86ad4e35ba9b13b",
    "overshoot/probe.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "overshoot/stdout.log": "acf73b192c63a518c049b7319f1166bd4d61c0575064fb8e3ba5e6d2b86500cf",
    "scriptReady/control-state.json": "c5455167d681d441865c148445ed0b0e1ddd1fcfc6c5bee7c1859e6528d75e97",
    "scriptReady/facts.txt": "8232e64ab81145ae072070679c59b1d254ee79104a18589d4e8a5edf2b292df4",
    "scriptReady/probe.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "scriptReady/proof.txt": "672a2dfe6ce151155a056b148f889b99c14a690fa4ed5708c3389dcb0c16f9e6",
    "scriptReady/stdout.log": "bc3b30e3cc281046b3b5d39d0f2f9f287950039f41d0aac51f2497f36206b6dd",
    "scriptBlocked/control-state.json": "3d05850b29e1ed3adcf25aee6ff07221a63ef522870338dd689787e59976353a",
    "scriptBlocked/facts.txt": "9fa960e66310f2ae0b3a623165d2bc77131d359eb392ad2ba86ad4e35ba9b13b",
    "scriptBlocked/probe.dwg": "8dbb7c98c11503e7d984deecddd32e9ce2540b355cfd8158e4f76c9ffa5f4c3b",
    "scriptBlocked/proof.txt": "a4dcee8f21da28837da88a35baf3264ccb33a1edac1dc2146c737e7c19fb02a8",
    "scriptBlocked/stdout.log": "fb425af065b41e2226add348ce27f1d10553e5d683b5d2d01447891ca6c7dbf0",
}


def check_files():
    for name, expected in PINS.items():
        require(sha(regular(LAB / name)) == expected, "对照证据有变化 " + name)


def host(name, t):
    root = LAB / name
    s = decode(root / "state.json")
    data = (root / "facts.txt").read_bytes().decode("gbk").splitlines()
    log = (root / "stdout.log").read_bytes().decode("utf16", "replace")
    require(
        s["ok"]
        and s["input_unchanged"]
        and not s["synthetic_mode"]
        and s["exit"] == 0
        and s["source"] == t.m["sha256"] == sha(root / "probe.dwg")
        and "(GXEND probe.dwg 0 4)" in log
        and not any(k in log for k in ["_.STRETCH", "_.SAVE", "XTXZ"]),
        "后台不是纯读取",
    )
    key = None
    groups = {}
    counts = {}
    for line in data[1:-1]:
        if line.startswith("|"):
            _, h, typ, layer = line.split("|")
            require(
                key in groups
                and h not in groups[key]
                and h in t.m["rows"]
                and t.m["rows"][h]["layer"] == layer,
                "后台句柄或层不同",
            )
            groups[key][h] = typ
        else:
            key, n = line.split("|")
            require(key not in groups, "重复记录分段")
            groups[key] = {}
            counts[key] = int(n)
    require(
        data[0].startswith("HEADER|")
        and data[0].split("|")[1:] == data[-1].split("|")[1:]
        and counts == {k: len(v) for k, v in groups.items()}
        and set(groups["MODEL"]) == set(t.m["rows"])
        and {h for h, v in groups["MODEL"].items() if v == "ACAD_PROXY_ENTITY"} == set(t.m["frame"])
        and not counts["DUCT"],
        "专业对象应为代理而非已加载的天正件",
    )
    return dict(
        source_sha256=s["source"],
        exit=s["exit"],
        dbmod=0,
        observed=counts,
        proxy=len(t.m["frame"]),
        crossing=sorted(groups["CROSS"]),
        native_proven=False,
    )


def ordinary():
    check_files()
    files = decode(LAB / "plain1/expected.json")
    keys = set(files)
    reverse = {v["handle"]: k for k, v in files.items()}
    require(len(keys) == len(reverse) == 89, "普通试件重复")
    expected = sorted(files[k]["handle"] for k in ev.MOVING)
    base = LAB / "plain1/Seed.dwg"
    after = LAB / "shift1/After.dwg"
    undone = LAB / "undo1/Reversed.dwg"
    phases = {}
    for n in (
        "exact0",
        "shift1",
        "exact1",
        "undo1",
        "exact2",
        "overshoot",
        "truncated",
        "scriptReady",
        "scriptBlocked",
    ):
        root = LAB / n
        record = decode(root / "control-state.json")
        txt = (root / "stdout.log").read_bytes().decode("utf16", "replace")
        require(
            record["input_sha256"]
            == sha(after if n in ("exact1", "undo1") else undone if n == "exact2" else base)
            == sha(root / "probe.dwg")
            and record["exit"] == 0
            and record["ok"]
            and record["unchanged_input"]
            and "(GXCOUNT 89)" in txt
            and "(GXSTOP " in txt
            and "_.QUIT" in txt,
            "过程失去身份 " + n,
        )
        raw = (root / "facts.txt").read_text("ascii").splitlines()
        found = {}
        changes = []
        worst = 0
        for line in raw:
            ly, h, k, e, *q = line.split("|")
            tag = reverse[h]
            v = files[tag]
            require(
                tag not in found and ly == "TEST_" + tag and k == v["kind"] and not e, "对照号或层不符"
            )
            got = list(map(float, q))
            initial = v["start"] + (v["end"] or [])
            goal = initial[:]
            require(len(initial) == len(got) and all(math.isfinite(x) for x in got), "端点格式不符")
            if n in ("shift1", "exact1", "scriptReady") and tag in ev.MOVING:
                goal[0] -= 50.0
                if tag in commands.RIGID and len(goal) == 6:
                    goal[3] -= 50.0
            err = max(abs(x - y) for x, y in zip(got, goal))
            worst = max(worst, err)
            require(err < 1e-5, "主机端点错位 " + tag)
            if math.dist(initial, got) > 1e-5:
                changes.append(tag)
            found[tag] = dict(test_handle=h, kind=k, points=got)
        require(
            set(found) == keys
            and sorted(changes) == (ev.MOVING if n in ("shift1", "exact1", "scriptReady") else []),
            "选区越界或漏改",
        )
        proof = dict(
            handles=len(found),
            max_gap_mm=worst,
            measured_sha256=fingerprint(found),
            changed=sorted(changes),
            input_sha256=record["input_sha256"],
            generated_sha256=record["generated_sha256"],
        )
        if n.startswith("exact"):
            proof["rows"] = found
        if n in ("overshoot", "truncated"):
            expected_counts = (19, 16) if n == "overshoot" else (13, 11)
            require(
                "(GXREJECT %d %d)" % expected_counts in txt
                and "(GXSHIFT " not in txt
                and "(GXSTOP probe.dwg 4 0)" in txt,
                "超界未拦截",
            )
            proof["rejected"] = list(expected_counts)
        if n in ("scriptReady", "scriptBlocked"):
            data = (root / "proof.txt").read_text("ascii")
            decoded = re.sub(r'"([0-9A-F]+)"', lambda m: '"' + reverse[m[1]] + '"', data).encode("ascii")
            if n == "scriptReady":
                proof["mapped"] = commands.parse(decoded, "stretch", {})
            else:
                require(b" S " not in decoded and "(GXSTOP probe.dwg 4 0)" in txt, "同数量异句柄未拒绝")
        phases[n] = proof
    require(
        phases["exact0"]["measured_sha256"]
        == phases["exact2"]["measured_sha256"]
        == phases["undo1"]["measured_sha256"]
        and phases["shift1"]["measured_sha256"]
        == phases["exact1"]["measured_sha256"]
        == phases["scriptReady"]["measured_sha256"],
        "主机独立重开不同",
    )
    for k, x in [("shift1", after), ("undo1", undone)]:
        require(phases[k]["generated_sha256"] == sha(x), "结果不是保存文件")
    states = [records.scan(str(path), sha(path)) for path in (base, after, undone)]
    sigs = {}
    for k, a, b in [("forward", 0, 1), ("reverse", 1, 2), ("roundtrip", 0, 2)]:
        val = records.compare(states[a], states[b], expected if k != "roundtrip" else [])
        require(
            val["raw_change_set_matches"]
            and not val["same_file"]
            and val["unchanged_entity_records"] == (89 if k == "roundtrip" else 72),
            "受保护实体或反向恢复失败",
        )
        sigs[k] = val
    check_files()
    return dict(
        proofs=phases,
        raw=sigs,
        synthetic_only=True,
        expression_sha256=hashlib.sha256(commands.geometry_body().encode("ascii")).hexdigest(),
    )


def checks():
    v = ordinary()
    a = ev.build("h14")
    b = ev.build("h15")
    require(b.review["review_sha256"] == jobs.REVIEW, "H15 基准变动")
    proxy = dict(h14=host("native4", a), h15=host("native3", b))
    neg = {}
    for name, t, alias in [
        ("nominal_b", a, "air-b"),
        ("same14", a, "h13-04"),
        ("same15", b, "h13-03"),
        ("only_tag", b, "hydro"),
    ]:
        result = ev.comparison(t, alias, disk_source(alias)[1])
        require(not result["disk_matches"] and not result["real_reopen"], "旧图误作新成果")
        neg[name] = result
    require(
        not neg["nominal_b"]["decoded_differences"]
        and neg["nominal_b"]["records"]["unexpected_count"] == 25
        and neg["same14"]["records"]["missing_count"] == 15
        and neg["same15"]["records"]["missing_count"] == 17
        and neg["only_tag"]["records"]["missing_count"] == 16,
        "独立拒绝证据有变",
    )
    real = records.compare_files("hydro", disk_source("hydro")[1], "h13-03", ev.SEED, ["137"])
    require(
        real["raw_change_set_matches"] and real["unchanged_entity_records"] == 313, "原生同源对照不符"
    )
    check_files()
    return dict(
        version=jobs.VERSION,
        control=v,
        proxy=proxy,
        earlier_native_name_test=real,
        comparators=neg,
        h14=a.review,
        h15=b.review,
        old_branch_plan=branch.PLAN,
        started_cad=False,
        real_native_trial=False,
    )


if __name__ == "__main__":
    require(len(sys.argv) == 1, "不接受文件或重放参数")
    o = checks()
    print(
        json.dumps(
            dict(**o, evidence_sha256=fingerprint(o), passed=True),
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
    )
