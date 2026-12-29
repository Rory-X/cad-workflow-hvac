"""Read registered installation metadata without registering or activating a COM server."""
from pathlib import Path
import json
import os
import subprocess

import workspace_auth as auth

SCRIPT = Path(__file__).resolve().parent / "t30_checkpoint/declarations.ps1"
PIN = "6cc928d8147a1ed9ad681bb3b772ab8f434ccb319011145b2b2d61ac48a2f0f9"
INTERFACES = {
    "TDbHvacDuct": ("IHvacDuctEntity", "8962fab0-880f-432d-98e6-1087349016ca"),
    "TDbHvacFitting": ("IHvacFittingEntity", "74f756ee-8b5c-4520-a619-4883e7612475"),
    "TDbHvacEquipment": ("IHvacEquipmentEntity", "9b07d335-bd6a-4d1e-9c92-82b162c13753"),
    "TDbHvacDimension": ("IHvacDimensionEntity", "10838cb9-e093-49b1-bb86-04645e55e10c"),
}
REQUIRED = {
    "Hvac_Runtime": (256, "VT_I4"), "Hvac_R27": (76, "VT_R8"),
    "Hvac_R2": (51, "VT_R8"), "Hvac_R3": (52, "VT_R8"),
    "Hvac_S5": (102, "VT_BSTR"), "Hvac_El": (252, "VT_R8"),
    **{f"Hvac_IdCNT{i}": (247 + i, "VT_I4") for i in range(1, 5)},
}


def check_contract(types):
    for name, guid in INTERFACES.values():
        matches = [t for t in types if t["name"] == name or t["guid"] == guid]
        auth.check(len(matches) == 1 and matches[0]["name"] == name and
                   matches[0]["guid"] == guid and matches[0]["kind"] == "TKIND_DISPATCH",
                   "专业接口名称、类型或 IID 不匹配。")
        members = matches[0]["members"]
        for field, (number, variant) in REQUIRED.items():
            rows = [m for m in members if m["name"].lower() == field.lower() or m["dispid"] == number]
            by = {m["invoke"]: m for m in rows}
            auth.check(len(rows) == 2 and set(by) == {"INVOKE_PROPERTYGET", "INVOKE_PROPERTYPUT"}
                       and all(m["name"] == field and m["dispid"] == number and
                               m["optional"] == m["flags"] == 0 for m in rows)
                       and by["INVOKE_PROPERTYGET"]["parameters"] == []
                       and by["INVOKE_PROPERTYGET"]["returns"] == variant
                       and by["INVOKE_PROPERTYPUT"]["parameters"] == [{"type": variant, "flags": 1}]
                       and by["INVOKE_PROPERTYPUT"]["returns"] == "VT_VOID",
                       f"{name}.{field} 接口不匹配。")


def inspect(choice, *, include_properties=False):
    exe = auth.safe_path(Path(os.environ["ProgramFiles"]) / "PowerShell/7/pwsh.exe", existing=True)
    lib = choice.interface
    key = auth.digest(lib)
    auth.check(auth.digest(SCRIPT) == PIN, "声明读取器已变化。")
    proc = subprocess.run(
        [str(exe), "-NoProfile", "-NonInteractive", "-File", str(SCRIPT),
         "-InspectHvac", str(lib), "-ExpectedHash", key],
        timeout=25, capture_output=True, stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, env={**os.environ, "PSModulePath": str(exe.parent/"Modules")})
    auth.check(proc.returncode == 0 and auth.digest(SCRIPT) == PIN and auth.digest(lib) == key,
               "无法只读核验天正类型库。")
    evidence = json.loads(proc.stdout.decode("utf-8-sig"))[lib.name]
    auth.check(evidence["sha256"] == key)
    check_contract(evidence["types"])
    result = dict(status="declarations_match", scope="air", sha256=key, live_verified=False)
    if include_properties:
        result["properties"] = {
            t["name"]: {m["name"]: m["dispid"] for m in t["members"]
                        if m["name"].startswith("Hvac_") and m["invoke"] == "INVOKE_PROPERTYGET"
                        and not m["parameters"]} for t in evidence["types"]}
    return result


def report():
    import cad_runtime
    result, _, native = cad_runtime.discover()
    if len(native) == 1:
        try:
            result["interface_check"] = inspect(native[0])
        except Exception as exc:
            result["interface_check"] = dict(status="blocked", error=type(exc).__name__)
            result["capabilities"]["native_read"] = "blocked"
            result["issues"].append("天正类型库无法核实或不匹配")
    try:
        scope = auth.status()
        if scope.get("active") and scope.get("cad_write_verified"):
            result["capabilities"]["plain_dwg"] = "verified_project_probe"
            result["project_probe"] = dict(runtime_id=scope["runtime_id"], expires_at_s=scope["expires_at_s"],
                                           native_allowed=scope["native_allowed"], native_verified=False)
    except Exception:
        result["issues"].append("当前授权或验证记录与环境不匹配，请重新核实")
    return result
