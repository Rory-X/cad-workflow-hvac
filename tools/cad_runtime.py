"""Local, read-only Windows discovery. A selected installation is never a permission."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import locale
import os
from pathlib import Path
import re
import struct
import uuid

import workspace_auth as auth


@dataclass(frozen=True)
class Adapter:
    year: int
    progid: str
    abi: int


# Keep release, automation class and binary family independent.
HOSTS = {
    "24.0": Adapter(2021, "AutoCAD.Application.24", 24),
    "24.1": Adapter(2022, "AutoCAD.Application.24.1", 24),
    "24.2": Adapter(2023, "AutoCAD.Application.24.2", 24),
    "24.3": Adapter(2024, "AutoCAD.Application.24.3", 24),
    "25.0": Adapter(2025, "AutoCAD.Application.25", 25),
}
TANGENT = {"20V10": "T20", "30V1": "T30"}
ARX = ("tch_kernal.arx", "tch_hvaccmd.arx", "tch_pipebase.arx",
       "tch_initstart.arx", "tch_hvactoolcmd.arx")


@dataclass(frozen=True)
class Profile:
    name: str
    search: tuple[Path, ...]


@dataclass(frozen=True)
class Installation:
    root: Path
    release: str
    product: str
    profiles: tuple[Profile, ...] = ()
    com_registered: bool = False


@dataclass(frozen=True)
class Hvac:
    root: Path
    generation: str


@dataclass(frozen=True)
class Runtime:
    host: Installation
    build: str
    language: str
    hvac: Hvac | None = None
    profile: str | None = None

    @property
    def adapter(self):
        return HOSTS[self.host.release]

    @property
    def acad(self):
        return self.host.root / "acad.exe"

    @property
    def console(self):
        return self.host.root / "accoreconsole.exe"

    @property
    def modules(self):
        return self.hvac.root / f"sys{self.adapter.abi}x64"

    @property
    def interface(self):
        return self.modules / f"tch10_PipeBaseCom{self.adapter.abi}.dll"

    @property
    def ini(self):
        return self.hvac.root / "sys/ThvacUserData.ini"

    def files(self):
        yield self.acad
        yield self.console
        if self.hvac:
            yield self.hvac.root / "TGStart.exe"
            yield self.ini
            yield self.interface
            yield from (self.modules / f for f in ARX)

    def summary(self):
        return dict(**asdict(self.adapter), release=self.host.release, product=self.host.product,
                    build=self.build, root=str(self.host.root), language=self.language,
                    console=str(self.console), profile=self.profile,
                    generation=self.hvac.generation if self.hvac else None,
                    tangent_root=str(self.hvac.root) if self.hvac else None,
                    interface=str(self.interface) if self.hvac else None)

    def fingerprint(self):
        # Includes the exact installation, patch level, paths, profile, user settings,
        # binaries and local machine. Never persist a raw machine identifier.
        search = [str(s) for p in self.host.profiles if p.name == self.profile for s in p.search]
        data = [self.summary(), search, _machine(), [(str(p), auth.digest(p)) for p in self.files()]]
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _value(hive, key, name="", view=0):
    import winreg
    try:
        with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as k:
            value, kind = winreg.QueryValueEx(k, name)
            if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                return os.path.expandvars(value)
    except OSError:
        pass
    return ""


def _keys(hive, path, view=0):
    import winreg
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_READ | view) as k:
            return [winreg.EnumKey(k, i) for i in range(winreg.QueryInfoKey(k)[0])]
    except OSError:
        return []


def _machine():
    import winreg
    guid = _value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                  "MachineGuid", winreg.KEY_WOW64_64KEY)
    auth.check(guid, "无法绑定本机标识。")
    return str(uuid.UUID(guid))


def registry():
    if os.name != "nt":
        return [], []
    import winreg
    lm, cu = winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER
    v = winreg.KEY_WOW64_64KEY
    hosts, tangents = [], set()
    base = r"SOFTWARE\Autodesk\AutoCAD"
    for r in _keys(lm, base, v):
        if not re.fullmatch(r"R\d+\.\d+", r):
            continue
        products = _keys(lm, base + "\\" + r, v)
        for product in products:
            key = "\\".join((base, r, product))
            location = _value(lm, key, "AcadLocation", v)
            if ":" in product and not location:
                location = _value(lm, key.split(":", 1)[0], "AcadLocation", v)
            if not location or (":" not in product and any(k.startswith(product + ":") for k in products)):
                continue  # prefer locale-specific records over duplicate family keys
            profiles = []
            for name in _keys(cu, key + r"\Profiles", v):
                search = _value(cu, key + "\\Profiles\\" + name + "\\General", "ACAD", v)
                paths = tuple(Path(s.strip('" ')) for s in search.split(";") if s.strip())
                profiles.append(Profile(name, paths))
            adapter = HOSTS.get(r[1:])
            clsid = adapter and _value(winreg.HKEY_CLASSES_ROOT, adapter.progid + r"\CLSID", "", v)
            hosts.append(Installation(Path(location), r[1:], product, tuple(profiles), bool(clsid)))
    base = r"SOFTWARE\Tangent\THvac"
    for view in (v, winreg.KEY_WOW64_32KEY):
        for key in _keys(lm, base, view):
            path = _value(lm, base + "\\" + key, "Location", view)
            if path:
                tangents.add(Hvac(Path(path), key.upper()))
    return hosts, sorted(tangents, key=lambda h: (h.generation, str(h.root)))


def _x64(p):
    with auth.safe_path(p, existing=True).open("rb") as f:
        if f.read(2) != b"MZ":
            return False
        f.seek(60)
        f.seek(struct.unpack("<I", f.read(4))[0])
        return f.read(6) == b"PE\0\0\x64\x86"


def _build(path):
    import win32api
    if not _x64(path):
        raise ValueError("需要 x64 PE。")
    t = win32api.GetFileVersionInfo(str(path), r"\VarFileInfo\Translation")[0]
    value = win32api.GetFileVersionInfo(str(path), r"\StringFileInfo\%04x%04x\ProductVersion" % t)
    if not re.fullmatch(r"R?\d+\.\d+(?:\.\d+)+", value):
        raise ValueError("产品版本不可识别。")
    return value.removeprefix("R")


def _locale(product):
    try:
        return locale.windows_locale[int(product.rsplit(":", 1)[1], 16)].replace("_", "-")
    except (IndexError, KeyError, ValueError):
        return ""


def _roots(env):
    paths = set()
    for var, filename in (("AUTOCAD_INSTALL_ROOT", ""), ("AUTOCAD_EXE", "acad.exe"),
                          ("AUTOCAD_CORE_CONSOLE", "accoreconsole.exe")):
        if env.get(var):
            p = auth.safe_path(Path(env[var]).expanduser(), existing=True)
            if filename and p.name.lower() != filename:
                raise ValueError("CAD 路径与程序名不符。")
            paths.add(p.parent if filename else p)
    if len(paths) > 1:
        raise ValueError("CAD 显式路径不属于同一安装。")
    return paths


def _plain(hosts, env, issues):
    roots = _roots(env)
    if roots and not any(h.root in roots for h in hosts):
        # A standalone, explicitly selected pair still needs matching PE versions,
        # explicit language and Autodesk signatures. No inferred native profile.
        root = next(iter(roots))
        build = _build(root / "acad.exe")
        hosts = [Installation(root, ".".join(build.split(".")[:2]), "explicit")]
    choices = []
    for h in hosts:
        if roots and h.root not in roots:
            continue
        if env.get("AUTOCAD_PRODUCT") and env["AUTOCAD_PRODUCT"].lower() != h.product.lower():
            continue
        if h.release not in HOSTS:
            issues.append(f"R{h.release} 缺少适配器")
            continue
        if env.get("AUTOCAD_YEAR") and env["AUTOCAD_YEAR"] != str(HOSTS[h.release].year):
            continue
        language = _locale(h.product)
        requested = env.get("AUTOCAD_LANGUAGE", "")
        if requested and language and requested.lower() != language.lower():
            continue
        language = language or requested
        if not re.fullmatch("[a-z]{2}-[A-Z]{2}", language):
            issues.append(f"{h.product} 语言未知，请指定 AUTOCAD_LANGUAGE")
            continue
        try:
            build = _build(h.root / "acad.exe")
            if not build.startswith(h.release + ".") or _build(h.root / "accoreconsole.exe") != build:
                raise ValueError()
        except Exception:
            issues.append(f"R{h.release} 宿主或 Core Console 缺失、路径或版本不符")
            continue
        choices.append(Runtime(h, build, language))
    return choices


def _native(plain, tangents, env, issues):
    if not plain.host.com_registered or ":" not in plain.host.product:
        issues.append(f"{plain.adapter.progid} 未注册")
        return []
    selected = env.get("CAD_HVAC_VERSION", "").upper()
    wanted = env.get("CAD_HVAC_PROFILE", "")
    explicit = {kind: Path(env[kind + "_INSTALL_ROOT"]).expanduser()
                for kind in TANGENT.values() if env.get(kind + "_INSTALL_ROOT")}
    options = []
    registered = list(tangents)
    tangents = registered.copy()
    for generation, kind in TANGENT.items():
        if kind in explicit and not any(t.root == explicit[kind] for t in tangents):
            # Explicit roots are still tied to a matching registered profile and module search path.
            tangents.append(Hvac(explicit[kind], generation))
    for t in tangents:
        kind = TANGENT.get(t.generation)
        if not kind:
            issues.append(f"THvac {t.generation} 缺少适配器")
            continue
        if (selected and selected != kind) or (explicit and explicit.get(kind) != t.root):
            continue
        if kind == "T20" and plain.adapter.abi == 25:
            issues.append("T20 V10.0 与 R25 的专业接口未确认")
            continue
        for p in plain.host.profiles:
            if not p.name.lower().startswith("thvac" + t.generation.lower()) and t.root in explicit.values():
                if not any(x.root == t.root and x.generation == t.generation for x in registered):
                    continue
            if wanted and p.name != wanted:
                continue
            if wanted and re.match(r"thvac\d+v\d+", p.name, re.I) and not re.match(
                    r"thvac" + t.generation + r"(?!\d)", p.name, re.I):
                continue
            if not wanted and not re.fullmatch(r"thvac" + t.generation + r"(?:[ _.-].+)?", p.name, re.I):
                continue
            if not re.fullmatch(r"[\w .()-]{1,100}", p.name):
                continue
            option = Runtime(plain.host, plain.build, plain.language, t, p.name)
            modules = [s for s in p.search if re.fullmatch(r"sys\d+x64", s.name, re.I)]
            if set(modules) != {option.modules}:
                issues.append(f"{p.name} 插件搜索路径与宿主不匹配或有冲突")
                continue
            try:
                for path in option.files():
                    auth.safe_path(path, existing=True)
                    if not path.is_file() or (path.suffix.lower() in (".arx", ".dll") and not _x64(path)):
                        raise ValueError()
            except Exception:
                issues.append(f"{p.name} 缺少匹配的 ARX、接口库或配置")
                continue
            options.append(option)
    return options


def discover():
    """Return independent choices. An ambiguous professional profile never selects a desktop."""
    hosts, tangents = registry()
    issues = []
    try:
        plain = _plain(hosts, os.environ, issues)
    except Exception:
        issues.append("显式 CAD 路径、产品或版本无效，未切换其他安装")
        plain = []
    native = _native(plain[0], tangents, os.environ, issues) if len(plain) == 1 else []
    if len(plain) != 1:
        issues.append("请唯一指定 AUTOCAD_INSTALL_ROOT、AUTOCAD_PRODUCT 或 AUTOCAD_YEAR")
    elif len(native) != 1:
        issues.append("请核对天正安装、CAD_HVAC_VERSION 和 CAD_HVAC_PROFILE，普通 DWG 可独立测试")
    report = dict(
        platform=os.name,
        installations=[dict(root=str(h.root), release=h.release, product=h.product,
                            profiles=[p.name for p in h.profiles]) for h in hosts],
        tangent=[dict(root=str(t.root), generation=t.generation) for t in tangents],
        plain_candidates=[c.summary() for c in plain], native_candidates=[c.summary() for c in native],
        issues=issues, capabilities=dict(offline="available", plain_dwg="candidate" if len(plain)==1 else "blocked",
                                        native_read="candidate" if len(native)==1 else "blocked",
                                        native_write="unverified", linked_edit="unverified"),
        verified=False, cad_started=False)
    return report, plain, native


def select(native=False):
    report, plain, specialized = discover()
    options = specialized if native else plain
    if len(options) != 1:
        raise RuntimeError("；".join(report["issues"]) or "未唯一确认 CAD 组合。")
    return options[0]


def binding(adapter, native):
    choice = select(native)
    auth.check(choice.console == Path(adapter), "已切换 CAD 安装。")
    return choice.fingerprint()
