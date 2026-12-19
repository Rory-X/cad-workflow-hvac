# ruff: noqa: E402
"""Isolated read-only stdio MCP server and JSON CLI for G09 traceable HVAC design."""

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
    "__init__.py": "188e22bc910f0512819a7a184d903ae7750581b44bd38076e2b3831ba4389443",
    "air_balance.py": "add41fb964e3d96468660121acadf19b7d64a378b268a588529dca6698eef8b2",
    "bridge.py": "f8958bb0b6cd69d032ca7d98110ea6375d88865e98f732b7d650a70b1cda804e",
    "clearance.py": "4d0412b2da373f69f3eb5c1bf20171ba7fa63f1d8eaa877769fddd51fb0bac80",
    "common.py": "5eeb4c87c1edc495a86e7d18f066e11e362a1ffea03d69f0be9d24a90a9e6c2c",
    "condensate.py": "66cd9d41c2e942ebe0c7a438c2a83e667c4e2b0c9cfd38b30b0578eee65ac410",
    "duct_loss.py": "86db47b90122b762ea92eef8e4161cb88c82edf589819ccd537f8636437ffb17",
    "equipment.py": "f21027fec125e600b3f56f2f7703390216b641da132721d55bd3dc45ca632a3b",
    "esp_noise.py": "b37451cb89506824fbb5ab5db0c66b79a8be97327e99e05a799950455a2f5da8",
    "h10_audit.py": "05b37b15a69b9e73b153848a9d7880ad60b650304a85e4e0b8a37d5f52f20421",
    "hydronics.py": "a5284f266550339fdb41acc557101b8fac8025609f470be828e91152aba03e11",
    "loads.py": "ee271f7d4c7b7a3ae412bf1df992a411aa55affc41fc1c383b0f26c1d3e895c9",
    "psychro.py": "9f30da0ed8b3b8ecb10526e3dcdc390ee6f345227ea652c5d024dbe29d847183",
    "valves.py": "548d7d3e8e4855bdfa8eb31069886e35a271432b17a5eae514b353ae80bc565c",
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
        len(active_pins) != 14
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

    from t30_design import VERSION, bridge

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
        import warnings
        from importlib import import_module

        warnings.filterwarnings("ignore", message="CoolProp could not solve for quantity.*sigma.*")
        for module in (
            "numpy",
            "CoolProp.CoolProp",
            "psychrolib",
            "hvac",
            "hvac.fluids",
            "hvac.fluid_flow.conduit",
        ):
            import_module(module)
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations

        app = FastMCP(
            "t30_design_readonly",
            instructions="G09 可追溯暖通设计复算、设备边界筛查及示例项目 5F H10 专项只读核查。不操作 CAD，不填零伪造。",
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
