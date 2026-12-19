# ruff: noqa: E402
"""Isolated read-only stdio MCP server and JSON CLI for G10 heterogeneous building batch processing."""

import hashlib
import inspect
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
E = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[1]))
PYTHON = Path(os.environ.get("CAD_WORKFLOW_PYTHON", str(E / "venv/Scripts/python.exe")))
RELEASE = E / "validation/releases/flow-1_18-20261214/installed.json"
PIN = "933177d1a4628c241fdecb88c168ed0034f1b1b065e4621debd1312eb3ffd46e"

PINS = {
    "__init__.py": "3eafeb51ff2ad40069ca88014b6b7dea74bebd39397af8c8a8b3f629113fe7c1",
    "bridge.py": "11010d2bc6728ac30818dc61c4c063ad45305a84841bc9970ff58c13c1d00ec0",
    "engine.py": "d44f4d0d67053bc3860335e8bde3d00d4383c6e304c0b307ccbaf19f371910e7",
    "floors.py": "b466cee324a20da0f18e39cc0a28521f602db2131ab39ef9dd92ba5703ec514f",
    "reconcile.py": "ac5368754c0c2f85cdcf6ffef842bbfe1b1d6d99cc03611de414ebc52e5d2f36",
}


def check(p: Path, k: str) -> None:
    if not (
        p.is_file()
        and p.resolve() == p
        and p.stat().st_nlink == 1
        and not any(a.lstat().st_file_attributes & 1024 for a in (p, *p.parents))
        and hashlib.sha256(p.read_bytes()).hexdigest() == k
    ):
        raise ValueError("本机依赖改变：" + p.name)


def pairs(items):
    d = dict(items)
    if len(items) != len(d):
        raise ValueError("重复键")
    return d


def require_parent(pins: dict[str, str] | None = None) -> None:
    if (
        not sys.flags.isolated
        or not sys.dont_write_bytecode
        or sys.flags.optimize
        or not sys.flags.utf8_mode
        or Path(sys.executable) != PYTHON
    ):
        raise ValueError("请使用固定解释器和 -I -B -X utf8")
    if (
        not RELEASE.is_file()
        or RELEASE.stat().st_size > 200000
        or RELEASE.resolve() != RELEASE
        or RELEASE.stat().st_nlink != 1
        or any(p.lstat().st_file_attributes & 1024 for p in (RELEASE, *RELEASE.parents))
    ):
        raise ValueError("发布清单路径异常")
    data = RELEASE.read_bytes()
    if hashlib.sha256(data).hexdigest() != PIN:
        raise ValueError("需匹配 1.18.0 的完整发布清单")
    manifest = json.loads(data, object_pairs_hook=pairs)
    if type(manifest) is not dict or data != (
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode("utf8"):
        raise ValueError("发布清单格式变化")
    core = {n: h for n, h in manifest.items() if n.startswith(("tools/", "cases/"))}
    if len(core) != 169 or len(manifest) != 298:
        raise ValueError("依赖数量不符")
    for n, h in core.items():
        check(E / n, h)
    active_pins = PINS if pins is None else pins
    siblings = {p.name for p in HERE.parent.iterdir()}
    expected_names = set(active_pins) | {"reader.py"}
    if (
        len(active_pins) != 5
        or siblings != expected_names
        or any(HERE.parent.rglob("__pycache__"))
        or RELEASE.read_bytes() != data
    ):
        raise ValueError(f"组件或清单发生变化（含未登记文件或 __pycache__）: {sorted(siblings ^ expected_names)}")
    for n, h in active_pins.items():
        check(HERE.parent / n, h)
    check(RELEASE, PIN)


def main():
    require_parent()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    sys.path.insert(0, str(E / "tools"))
    if HERE.parents[1] != E / "tools":
        raise ValueError("须使用正式安装目录")

    from t30_batch import VERSION, bridge

    if Path(bridge.__file__).resolve() != HERE.parent / "bridge.py":
        raise ValueError("只允许同一目录的入口")
    funcs = {fn.__name__: fn for fn in bridge.READ}

    if sys.argv[1:] == ["--list"]:
        return {
            "version": VERSION,
            "can_write": False,
            "tools": {k: fn.__doc__ for k, fn in funcs.items()},
        }

    if sys.argv[1:] == ["--stdio"]:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations

        app = FastMCP(
            "t30_batch_readonly",
            instructions="G10 异构全楼批处理、跨层立管对账、设备去重及成套目录只读工具。不操作 CAD。",
            log_level="WARNING",
        )
        bridge.install(
            app, ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
        )
        app.run(transport="stdio")
        return None

    if len(sys.argv) != 2 or sys.argv[1] not in funcs:
        raise ValueError("只允许 --list、--stdio 或列表内的只读名称")

    raw = sys.stdin.buffer.read(524289)
    if not raw or len(raw) > 524288:
        raise ValueError("参数为空或超长")

    def reject(_):
        raise ValueError("非法数值")

    args = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs, parse_constant=reject)
    if type(args) is not dict:
        raise ValueError("只允许参数对象")

    from pydantic import validate_call

    f = funcs[sys.argv[1]]
    inspect.signature(f).bind(**args)
    return validate_call(f)(**args)


if __name__ == "__main__":
    try:
        data = main()
        if data is not None:
            print(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2))
    except Exception as e:
        print(
            json.dumps(
                {
                    "failed": True,
                    "can_write": False,
                    "reason": f"{type(e).__name__}: {e}",
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        sys.exit(2)
