"""No-UI comparison and isolated, non-executable overlay work packages."""

import re
import shutil

from eng import BASE, require
from localcad import SHELL, digest, pick, rundir, write

from .audit import H10
from .floor import parse, plan
from .store import HERE, run_locked, trusted


def dwg(s):
    if s == H10:
        return trusted("H10/sample-floor.dwg")
    p = pick(s, ".dwg")
    require(not any(ord(c) < 32 for c in str(p)), "拒绝控制字符")
    return p


def compare(source, candidate):
    a, b = dwg(source), dwg(candidate)
    pre = [digest(f) for f in (a, b)]
    require(a != b, "需要两个不同文件")
    data = run_locked(
        [
            str(SHELL),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(HERE / "compare.ps1"),
            "-BaseFile",
            str(a),
            "-OtherFile",
            str(b),
        ],
        seconds=100,
    )
    require(
        pre == [digest(f) for f in (a, b)] == [data[k]["sha256"] for k in ("source", "candidate")],
        "比对期间图纸发生变化",
    )
    require(
        data["matched"] + data["layer_or_type_changes"] + sum(data["added"].values())
        == data["candidate"]["top"],
        "基数不符",
    )
    return dict(
        **data,
        unchanged_during_read=True,
        layout_names_match=data["source"]["layouts"] == data["candidate"]["layouts"],
        scope="模型空间顶层句柄、图层和类型。抽查直线端点、块插入点/名称、文字、圆弧圆心半径及轻多段线平面顶点与凸度等，差异示例最多 24 条。不是全属性、块内、外参或视觉等价结论。",
    )


def prepare(source, expected_sha256, master, zone):
    m = parse(master)
    p = dwg(source)
    require(
        source == "SampleProject" or p.is_relative_to(BASE / "inbox"),
        "准备工作包只允许 SampleProject 或 inbox 内明确授权的底图副本",
    )
    require(p.stat().st_size > 0 and p.stat().st_size <= 100 * 1024**2, "底图文件无效或过大")
    require(
        re.fullmatch("[a-f0-9]{64}", expected_sha256)
        and m.get("source_sha256") == expected_sha256 == digest(p),
        "源图、楼层及显式 SHA256 必须一致",
    )
    intent = plan(m, zone)
    require(not intent["missing_for_layout"], "定位数据不全，不能打包")
    folder = rundir()
    dst = folder / "base-copy.dwg"
    with p.open("rb") as src, dst.open("xb") as target:
        shutil.copyfileobj(src, target)
    require(digest(dst) == expected_sha256 == digest(p), "复制时图纸变化；任务目录作废")
    write(folder / "master.json", m)
    write(folder / "zone-plan.json", intent)
    hashes = {name: digest(folder / name) for name in ("base-copy.dwg", "master.json", "zone-plan.json")}
    record = dict(
        schema=1,
        zone=zone,
        project=m["project"],
        floor=m["floor"],
        revision=m["revision"],
        files=hashes,
        approved=False,
        mode="copy_and_plan",
        cad_opened=False,
        scope="只复制底图并生成 JSON，未叠画或写入 CAD。还需复核坐标与工程条件，勿直接执行图内内容。",
    )
    write(folder / "manifest.json", record)
    return dict(folder=str(folder), **record)
