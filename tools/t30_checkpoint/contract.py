"""Read pinned type metadata only; no activation or registration."""

from pathlib import Path
import math
from eng import require
from hvac_stage.store import sha, run_locked
from localcad import SHELL
from t30_engine import desktop
from t30_local.model import fingerprint
from . import QUEUE

BRIDGE = Path(__file__).resolve().with_name("declarations.ps1")
BRIDGE_SHA = "99b8ace4d41b38ea1db1cc3b612c321723bc17948a1f248cbb2e8ff3eb6868f9"
META = "d31b7759f9746571f60046af0c58035820a2289db1c4d441e3abeb9c725788ee"
PROFILES = {
    "TCH_DBHVACDUCT": ("IHvacDuctEntity", "8962fab0-880f-432d-98e6-1087349016ca", {"duct": 1}),
    "TCH_DBHFITTING": (
        "IHvacFittingEntity",
        "74f756ee-8b5c-4520-a619-4883e7612475",
        {"reducer": 4, "tee": 5, "flange": 9},
    ),
    "TextEntity": ("IAcadText", "c55a31fc-ef95-428d-b7bb-083a692dfc8c", {"text": None}),
}
IDS = {
    "Hvac_Start": 257,
    "Hvac_End": 258,
    "Hvac_Pt0": 177,
    "Hvac_Pt2": 179,
    "Hvac_Pt3": 180,
    "Hvac_R2": 51,
    "Hvac_R5": 54,
    "Hvac_R7": 56,
    "Hvac_R9": 58,
    "Hvac_R28": 77,
    "TextString": 1,
}


def inspect(lib, ref, c):
    name, guid, kinds = PROFILES[ref["dxf_class"]]
    kind = c["kind"]
    h = c["handle"]
    field = c["field"]
    value = c["after"]
    require(
        h == ref["handle"]
        and ref["kind"] == kind
        and field in desktop.FIELDS[kind]
        and kind in kinds
        and (kind == "text" or ref["fields"]["RUNTIME"] == kinds[kind]),
        "changed identity",
    )
    symbol = desktop.PROPS[field]
    t = "VT_VARIANT" if field.startswith("geometry.") else "VT_BSTR" if field == "text" else "VT_R8"
    code = IDS[symbol]
    if t == "VT_VARIANT":
        require(
            type(value) is list
            and len(value) == 3
            and all(type(x) in (int, float) and math.isfinite(x) for x in value),
            "bad XYZ",
        )
    elif t == "VT_R8":
        require(type(value) in (int, float) and math.isfinite(value) and value > 0, "bad real")
    else:
        require(
            type(value) is str and 0 < len(value) < 120 and not any(v in value for v in "\r\n%\\"),
            "unexpected label",
        )
    files = ["acax24chs.tlb", "axdb24chs.tlb"] if kind == "text" else ["tch10_PipeBaseCom24.dll"]
    for file in files:
        matches = [q for q in lib[file]["types"] if q["name"] == name]
        require(
            len(matches) == 1 and matches[0]["guid"] == guid and matches[0]["kind"] == "TKIND_DISPATCH",
            "unexpected type",
        )
        rows = [
            x
            for x in matches[0]["members"]
            if x["name"].casefold() == symbol.casefold() or x["dispid"] == code
        ]
        require(
            len(rows) == 2
            and all(
                v["name"] == symbol and v["dispid"] == code and v["optional"] == v["flags"] == 0
                for v in rows
            ),
            "property identity",
        )
        by = {v["invoke"]: v for v in rows}
        require(set(by) == {"INVOKE_PROPERTYGET", "INVOKE_PROPERTYPUT"}, "no direct setter")
        g = by["INVOKE_PROPERTYGET"]
        p = by["INVOKE_PROPERTYPUT"]
        require(
            g["parameters"] == []
            and g["returns"] == t
            and p["parameters"] == [{"type": t, "flags": 1}]
            and p["returns"] == "VT_VOID",
            "signature discrepancy",
        )
    return dict(
        handle=h,
        kind=kind,
        field=field,
        interface=name,
        member=symbol,
        dispid=code,
        declared=t,
        proposed="VT_ARRAY|VT_R8 × 3" if t == "VT_VARIANT" else t,
        runtime=kinds[kind],
        evidence="type_library_only",
        may_invoke=False,
    )


def attest(m, queue):
    require(fingerprint(queue) == QUEUE and len(queue) == 34, "字段校验计划未锁定")
    require(
        BRIDGE.is_file()
        and BRIDGE.resolve() == BRIDGE
        and not any(v.lstat().st_file_attributes & 1024 for v in (BRIDGE, *BRIDGE.parents))
        and BRIDGE.stat().st_nlink == 1
        and sha(BRIDGE) == BRIDGE_SHA,
        "字段声明读取器改变",
    )
    lib = run_locked([str(SHELL), "-NoProfile", "-NonInteractive", "-File", str(BRIDGE)], seconds=24)
    require(sha(BRIDGE) == BRIDGE_SHA and fingerprint(lib) == META, "类型库声明不符")
    result = [inspect(lib, m["rows"][c["handle"]], c) for c in queue]
    require(len({(x["interface"], x["member"]) for x in result}) == 12, "未确认全部接口声明")
    return fingerprint([META, result])
