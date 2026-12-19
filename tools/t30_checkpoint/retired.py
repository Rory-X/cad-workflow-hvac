"""Terminal record. Missing / altered evidence never restores eligibility. No CAD calls."""

from pathlib import Path
import os
from eng import BASE, require
from hvac_stage.store import regular, sha, decode

NAME = "retired-job-a"
ARCHIVE = BASE / "runs" / NAME
PINS = {
    "attempt.json": "436ef1c25f6391ec7ec4675d9d0020a65472dc7e6554c82285dd09e9a23a1e79",
    "consumed.json": "436ef1c25f6391ec7ec4675d9d0020a65472dc7e6554c82285dd09e9a23a1e79",
    "journal.jsonl": "a1c1196c8c6718885d08abb4ff34293a2da79ba923fc4ac7f938aee1db2ff281",
    "failure.json": "c1a8dcd6eef95a88d96dc5bc7e1ee73b9e5c0bb3c0954dd6c932c7f2f4db8026",
    "base.dwg": "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482",
    "work.dwg": "9b7e430734d21d0b75b046914c6d9147a34aadba3e15bd541cb10ff2e9b28482",
    "manifest.json": "a168fe03f2d6a6c3604d65ca78c1bcb2bf680436c2a951f483b14b3d942e473a",
    "plan.json": "0461199a6aa9d8ead124de67491fcfc13a544336a2aa4af50735be953dbcb571",
    "projection.json": "b68d1dd8f9bde494582bb59a7643f99f6b6fd6d16e2b31a9da1dd45feea0fc92",
}


def archived(root):
    return isinstance(root, Path) and root == ARCHIVE


def require_new(root):
    require(not archived(root), "本次 H14 已永久封存，仅允许查状态，不能重新准备或执行")


def details(root):
    require(archived(root), "只核对指定的历史试验")
    # Lock files can appear/disappear normally. They are not evidence and are never opened.
    names = {p.name for p in root.iterdir()}
    require(PINS.keys() <= names <= PINS.keys() | {"work.dwl", "work.dwl2"}, "历史试验痕迹增减")
    for n, h in PINS.items():
        p = regular(root / n, 1_000_000)
        require(p.stat().st_nlink == 1 and sha(p) == h, "历史试验证据摘要不符")
    require(not (root / "work.dwg").samefile(root / "base.dwg"), "试件非独立副本")
    first = decode(regular(root / "attempt.json"))
    import json

    lines = [json.loads(x) for x in regular(root / "journal.jsonl").read_bytes().splitlines()]
    require(
        first["job"] == NAME
        and [x["phase"] for x in lines] == ["enter", "copied", "open", "read", "stop"]
        and lines[-2]["stage"] == "before"
        and not os.path.lexists(root / "receipt.json"),
        "不是预期中止阶段",
    )
    return dict(
        evidence_intact=True,
        at="read_before",
        baseline_complete=False,
        seconds_to_stop=round((lines[-1]["time_ns"] - first["started"]) / 1e9, 6),
        seconds_from_read_to_stop=round((lines[-1]["time_ns"] - lines[-2]["time_ns"]) / 1e9, 6),
        writes_recorded=False,
        save_recorded=False,
        work_disk_matches_base=True,
        memory_checked=False,
        reopened_verified=False,
        selection_verified=False,
        note="仅本次中止记录和磁盘副本；不能推断内存状态或据此保存、关闭、重发。",
    )
