# ruff: noqa: E402
"""G03 Controlled execution, 2-phase separation, license negative-signal gate, Mock-COM 3-mode separation, and 6-fault tests."""

from __future__ import annotations

import os

from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

BASE = Path(os.environ.get("CAD_WORKFLOW_ROOT", Path(__file__).resolve().parents[2]))
if str(BASE / "tools") not in sys.path:
    sys.path.insert(0, str(BASE / "tools"))

from t30_native import cua_guard, executor, generator, guard, ledger, live_bridge, modifier, reconnect, split_sheets
from t30_native.model import (
    ACAD_IMAGE,
    LOCKED_LIVE_PID,
    RETIRED_H14_JOB,
    RETIRED_H15_JOB,
    THVAC_PROFILE,
    SimHost,
    read_json,
    save_sim_dwg,
)

MOCK_LICENSE_BASIS = "mock-unit-test-external-license-confirmation-only"


class _MockComObject:
    def __init__(self, h: str, props: dict, dxf_class: str = "TCH_DBHVACDUCT", layer: str = "DUCT-送风管"):
        self.Handle = h.upper()
        self._dxf_class = dxf_class
        self._layer = layer
        for k, v in props.items():
            setattr(self, k, v)


def _format_lisp_val(val) -> str:
    if isinstance(val, (list, tuple)):
        return "(" + " ".join(f"{float(x):.4f}" for x in val) + ")"
    if isinstance(val, str):
        return f'"{val}"'
    return f"{float(val):.4f}"


class _MockComDocument:
    def __init__(self, path: Path, read_only: bool, objects: dict[str, _MockComObject], app: "_MockComApp | None" = None):
        self.path = path
        self.FullName = str(path)
        self.Name = path.name
        self.ReadOnly = read_only
        self.Saved = True
        self._dbmod = 4 if read_only else 0
        self._objects = objects
        self._app = app
        self._lastprompt = "所选系统无连接错误。"
        self.posted_commands: list[str] = []
        self.simulate_skip_stretch = False
        self.simulate_empty_rcov = False
        self.simulate_stale_xtxz = False
        self.simulate_broken_links = False

    def GetVariable(self, name: str):
        mapping = {
            "CPROFILE": THVAC_PROFILE,
            "CMDNAMES": "",
            "CMDACTIVE": 0,
            "INSUNITS": 4,
            "TILEMODE": 1,
            "WORLDUCS": 1,
            "UCSORG": (0, 0, 0),
            "UCSXDIR": (1, 0, 0),
            "UCSYDIR": (0, 1, 0),
            "DBMOD": self._dbmod,
            "LASTPROMPT": self._lastprompt,
        }
        return mapping[name]

    def HandleToObject(self, h: str):
        return self._objects[h.upper()]

    def Regen(self, mode: int) -> None:
        self._dbmod |= 1
        self.Saved = False

    def SaveAs(self, new_path: str) -> None:
        self.path = Path(new_path)
        self.FullName = str(self.path)
        self.Name = self.path.name
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(b"AC1032_MOCK_FRESH_SAVEAS\n")
        self._dbmod = 0
        self.Saved = True

    def Save(self) -> None:
        data = self.path.read_bytes() + b"\n;MOCK_COM_SAVED\n"
        self.path.write_bytes(data)
        self._dbmod = 0
        self.Saved = True

    def Close(self, save_changes: bool = False) -> None:
        self._closed = True

    def _serialize_air_scan(self) -> str:
        if not self._objects:
            return (
                '("137" "TCH_DBHEQUIPMENT" "EQ-风机盘管" "1001" (HVAC_RUNTIME 8.0) (HVAC_S5 "FCU-W1"))\n'
                '("1B1" "TCH_DBHFITTING" "DUCT-送风管" "1002" (HVAC_RUNTIME 2.0))\n'
                '("1D8" "TCH_DBHVACDUCT" "DUCT-送风管" "1003" (HVAC_RUNTIME 1.0) (HVAC_R2 630.0) (HVAC_R27 2000.0))\nDONE\n'
            )
        lines = []
        uid = 0x1001
        for h, obj in sorted(self._objects.items()):
            if obj._dxf_class == "TCH_PIPE":
                continue
            parts = [f'"{h}"', f'"{obj._dxf_class}"', f'"{obj._layer}"', f'"{uid:X}"']
            uid += 1
            for attr, val in sorted(vars(obj).items()):
                if attr.startswith("Hvac_"):
                    key = attr.upper()
                    parts.append(f"({key} {_format_lisp_val(val)})")
            if self.simulate_broken_links:
                parts.append("(HVAC_IDCNT1 999999)")
            lines.append("(" + " ".join(parts) + ")")
        return "\n".join(lines) + "\nDONE\n"

    def PostCommand(self, cmd: str) -> None:
        self.posted_commands.append(cmd)
        if self._app is not None:
            self._app.all_posted_commands.append(cmd)
        if not self.ReadOnly and any(
            k in cmd for k in ('"FGHZ"', '"SGGX"', '"SBLG"', "vla-copy", "vla-move", '"_.STRETCH"', "(entdel", '"RCOV"', "_.-WBLOCK", "_.-INSERT")
        ):
            self._dbmod |= 1
            self.Saved = False

        if "(entdel e)" in cmd:
            m_list = re.search(r"\(foreach h '\(([^)]+)\)", cmd)
            if m_list:
                for del_h in re.findall(r'"([A-F0-9]+)"', m_list.group(1)):
                    self._objects.pop(del_h.upper(), None)

        m = re.search(r'\(open "([^"]+)" "w"\)', cmd)
        if not m:
            return
        out_path = Path(m.group(1))
        if "_.STRETCH" in cmd:
            if self.simulate_skip_stretch:
                out_path.write_text('("137" "1B1" "1C5") ("137" "1B1") \nDONE\n', encoding="utf-8")
            else:
                out_path.write_text('("137" "1B1" "1C5") ("137" "1B1") S ("137" "1B1" "1C5")\nDONE\n', encoding="utf-8")
        elif '"_.-WBLOCK"' in cmd:
            wm = re.search(r'"_.-WBLOCK"\s+"([^"]+)"', cmd)
            if wm:
                Path(wm.group(1)).write_bytes(b"AC1032_MOCK_WBLOCK_FRESH_HANDLES\n")
            out_path.write_text('("WBLOCK" 210 "")\nDONE\n', encoding="utf-8")
        elif '"_.-INSERT"' in cmd:
            out_path.write_text('("IMPORTED" 117 "B00")\nDONE\n', encoding="utf-8")
        elif '"RCOV"' in cmd:
            if self.simulate_empty_rcov:
                out_path.write_text('("RCOV" 0 "")\nDONE\n', encoding="utf-8")
            else:
                out_path.write_text('("RCOV" 36 "")\nDONE\n', encoding="utf-8")
        elif "XTXZ" in cmd and '"S" "S"' in cmd:
            rm = re.search(r'\(handent "([A-F0-9]+)"\)', cmd)
            rh = rm.group(1) if rm else "FF0"
            if self.simulate_stale_xtxz:
                out_path.write_text(f'{rh} ("{rh}") DONE\n', encoding="utf-8")
            elif self._app is not None and self._app.xtxz_water_handler is not None:
                hs = self._app.xtxz_water_handler(self, cmd)
                out_path.write_text(f'{rh} (' + " ".join(f'"{x}"' for x in hs) + ") DONE\n", encoding="utf-8")
            else:
                out_path.write_text(f'{rh} ("137" "20E" "212") DONE\n', encoding="utf-8")
        elif "XTXZ" in cmd and '"F"' in cmd:
            rm = re.search(r'\(handent "([A-F0-9]+)"\)', cmd)
            rh = rm.group(1) if rm else "FF0"
            if self.simulate_stale_xtxz:
                out_path.write_text(f'{rh} ("{rh}") DONE\n', encoding="utf-8")
            elif self._app is not None and self._app.xtxz_air_handler is not None:
                hs = self._app.xtxz_air_handler(self, cmd)
                out_path.write_text(f'{rh} (' + " ".join(f'"{x}"' for x in hs) + ") DONE\n", encoding="utf-8")
            else:
                out_path.write_text(f'{rh} ("137" "1B1" "1D8") DONE\n', encoding="utf-8")
        elif "_.-PLOT" in cmd:
            pm = re.search(r'"([A-Za-z]:/[^"]+\.pdf)"', cmd)
            if pm:
                Path(pm.group(1)).write_bytes(b"%PDF-1.4\n%mock\n")
            out_path.write_text('("PLOTTED" "")\nDONE\n', encoding="utf-8")
        elif '"INERT"' in cmd:
            out_path.write_text('("INERT" "F0F0" "LINE" "WALL")\nDONE\n', encoding="utf-8")
        elif '"TXT"' in cmd:
            out_path.write_text("DONE\n", encoding="utf-8")
        elif "TCH_PIPE*" in cmd:
            out_path.write_text(
                '("20E" "TCH_PIPE" "PIPE-空冷供水" (2200 8700 3000) (2500 8700 3000) (SYSTYPE "空冷供水") (DNDIAMETER 20.0))\n'
                '("212" "TCH_PIPE" "PIPE-空冷回水" (2200 8900 3200) (2500 8900 3200) (SYSTYPE "空冷回水") (DNDIAMETER 20.0))\nDONE\n',
                encoding="utf-8",
            )
        elif "TCH_DBHVACDUCT" in cmd:
            out_path.write_text(self._serialize_air_scan(), encoding="utf-8")
        elif "ARCH-底图" in cmd:
            out_path.write_text(
                '("F1" "G-A/1" (6056050.0 -94800.0 0.0))\n'
                '("F2" "G-A/8" (6157900.0 -94800.0 0.0))\n'
                '("F3" "G-D/8" (6157900.0 -107200.0 0.0))\n'
                '("F4" "G-D/1" (6056050.0 -107200.0 0.0))\nDONE\n',
                encoding="utf-8",
            )
        else:
            out_path.write_text("OK\nDONE\n", encoding="utf-8")


class _MockComApp:
    """Mock AutoCAD 2024 + THvac30V1 COM Application for offline end-to-end live_bridge verification."""

    def __init__(
        self,
        pid: int = 99777,
        host_started: int = 1765700001000,
        objects: dict[str, _MockComObject] | None = None,
        caption: str = "Autodesk AutoCAD 2024",
    ):
        self.mock_pid = pid
        self.host_started = host_started
        self.HWND = 777001
        self.Caption = caption
        self.Version = "24.3s (Mock)"
        self.FullName = str(ACAD_IMAGE)
        self.window_enabled = True
        self.loaded_arx = set(live_bridge.ESSENTIAL_ARX)
        self._docs: list[_MockComDocument] = []
        self._objects = objects if objects is not None else {}
        self.all_posted_commands: list[str] = []
        self.xtxz_air_handler = None
        self.xtxz_water_handler = None

        class _State:
            IsQuiescent = True

        class _Profiles:
            ActiveProfile = THVAC_PROFILE

        class _Prefs:
            Profiles = _Profiles()

        class _Documents:
            def __init__(self, app: "_MockComApp"):
                self._app = app

            @property
            def Count(self) -> int:
                return len(self._app._docs)

            def _attach_close(self, d: _MockComDocument) -> _MockComDocument:
                orig_close = d.Close

                def _close_and_pop(save_changes: bool = False):
                    orig_close(save_changes)
                    if d in self._app._docs:
                        self._app._docs.remove(d)

                d.Close = _close_and_pop
                self._app._docs.append(d)
                return d

            def Open(self, path_str: str, read_only: bool = False):
                d = _MockComDocument(Path(path_str), read_only=read_only, objects=self._app._objects, app=self._app)
                return self._attach_close(d)

            def Add(self):
                d = _MockComDocument(Path("CAD_WORKFLOW_ROOT/runs/Drawing1.dwg"), read_only=False, objects={}, app=self._app)
                return self._attach_close(d)

        self._state = _State()
        self.Preferences = _Prefs()
        self.Documents = _Documents(self)

    def GetAcadState(self):
        return self._state

    @property
    def ActiveDocument(self):
        return self._docs[-1]

    def snapshot_provider(self):
        app = self

        class _Prov:
            def scan(self):
                return [(app.mock_pid, 16)]

            def probe(self, pid: int):
                return {
                    "pid": app.mock_pid,
                    "start_ms": app.host_started,
                    "exe": str(ACAD_IMAGE),
                    "elevated": False,
                    "running": True,
                }

        return _Prov()


class TestG03GuardAndFaults(unittest.TestCase):
    def test_rejects_locked_live_pid_pid_and_retired_h14_h15(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.dwg"
            save_sim_dwg(src, {"format": "T30_NATIVE_SIM_DWG_V1", "version": "AC1032", "units": "Millimeters", "objects": {}})

            with self.assertRaises(PermissionError):
                guard.verify_host_identity(LOCKED_LIVE_PID)

            with self.assertRaises(PermissionError):
                executor.authorize_zero_doc_session(root / "job1", "0" * 64, LOCKED_LIVE_PID, user_explicit_confirm=True)

            with self.assertRaises(PermissionError):
                executor.authorize_zero_doc_session(root / "job1", "0" * 64, 99001, user_explicit_confirm=False)

            with self.assertRaises(PermissionError):
                executor.prepare_execution(root / RETIRED_H14_JOB, src, {"op": "test"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)

            with self.assertRaises(PermissionError):
                executor.prepare_execution(root / RETIRED_H15_JOB, src, {"op": "test"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)

            with self.assertRaises(PermissionError):
                executor.prepare_execution(
                    root / "job-bad-conf", src, {"op": "test"}, confirmation="H15_PREPARE_3PORT_SHIFT_COPY", user_prepare_confirm=True
                )

            with self.assertRaises(PermissionError):
                executor.execute_authorized(
                    root / "job-no-pid",
                    "req-00001",
                    "a" * 64,
                    None,
                    None,
                    None,
                    guard.CONFIRM_EXECUTE,
                    lambda d: [],
                )

    def test_license_caption_negative_signals_and_external_confirmation_gate(self) -> None:
        """Caption check detects negative signals ONLY; clean caption stays unknown_unverified until externally confirmed."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.dwg"
            src.write_bytes(b"AC1032_LICENSE_TEST")

            # Negative caption signal -> negative_signal_blocked even with user_license_confirmed=True
            unlic_app = _MockComApp(pid=99701, caption="Autodesk AutoCAD 2024 - 未注册版")
            rep = live_bridge.probe_live_t30(app_override=unlic_app, provider=unlic_app.snapshot_provider())
            self.assertEqual(rep["license_status"], "negative_signal_blocked")
            self.assertTrue(rep["negative_signal_detected"])
            self.assertFalse(rep["license_verified"])
            self.assertFalse(rep["ready_for_zero_doc_write"])

            # Clean caption WITHOUT external license confirmation -> unknown_unverified -> BLOCKED!
            clean_app = _MockComApp(pid=99702, caption="Autodesk AutoCAD 2024")
            rep_unk = live_bridge.probe_live_t30(app_override=clean_app, provider=clean_app.snapshot_provider())
            self.assertEqual(rep_unk["license_status"], "unknown_unverified")
            self.assertFalse(rep_unk["negative_signal_detected"])
            self.assertFalse(rep_unk["license_verified"])
            self.assertFalse(rep_unk["ready_for_zero_doc_write"])

            with self.assertRaises(PermissionError):
                live_bridge.connect_live_t30(app_override=clean_app, provider=clean_app.snapshot_provider())

            # Clean caption WITH external license confirmation passes connect & authorize
            rep_ok = live_bridge.probe_live_t30(
                app_override=clean_app,
                provider=clean_app.snapshot_provider(),
                user_license_confirmed=True,
                license_basis=MOCK_LICENSE_BASIS,
            )
            self.assertEqual(rep_ok["license_status"], "externally_confirmed_no_negative_caption")
            self.assertTrue(rep_ok["license_verified"])
            self.assertTrue(rep_ok["ready_for_zero_doc_write"])

            # All negative caption markers MUST fail closed EVEN IF user_license_confirmed=True!
            for idx, bad_caption in enumerate(
                [
                    "Autodesk AutoCAD 2024 - 未注册版",
                    "Autodesk AutoCAD 2024 - Unlicensed",
                    "Autodesk AutoCAD 2024 - Trial Expired",
                    "Autodesk AutoCAD 2024 - Read-Only License",
                    "",
                ]
            ):
                bad_app = _MockComApp(pid=99710 + idx, caption=bad_caption)
                with self.assertRaises(PermissionError):
                    live_bridge.connect_live_t30(
                        app_override=bad_app,
                        provider=bad_app.snapshot_provider(),
                        user_license_confirmed=True,
                        license_basis=MOCK_LICENSE_BASIS,
                    )
                jdir = root / f"job-unlic-{idx}"
                st = executor.prepare_execution(jdir, src, {"k": idx}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
                with self.assertRaises(PermissionError):
                    executor.authorize_zero_doc_session(
                        jdir,
                        st["review_sha256"],
                        bad_app.mock_pid,
                        expected_plan_sha256=st["plan_sha256"],
                        live_app=bad_app,
                        provider=bad_app.snapshot_provider(),
                        user_explicit_confirm=True,
                        user_license_confirmed=True,
                        license_basis=MOCK_LICENSE_BASIS,
                    )

    def test_fail_closed_elevation_and_manifest_tamper_rejection(self) -> None:
        import psutil
        import win32api

        prov = guard.WindowsSnapshotProvider()
        fake_proc = unittest.mock.MagicMock()
        fake_proc.pid = 99888
        fake_proc.create_time.return_value = 1765700000.0
        with (
            patch.object(psutil, "Process", return_value=fake_proc),
            patch.object(win32api, "OpenProcess", side_effect=OSError(5, "Access is denied")),
        ):
            with self.assertRaises(PermissionError):
                prov.probe(99888)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.dwg"
            save_sim_dwg(src, {"format": "T30_NATIVE_SIM_DWG_V1", "version": "AC1032", "units": "Millimeters", "objects": {}})
            host = SimHost(pid=99055)
            jdir = root / "job-tamper"
            st = executor.prepare_execution(jdir, src, {"k": 1}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch = executor.authorize_zero_doc_session(
                jdir, st["review_sha256"], host.pid, host, expected_plan_sha256=st["plan_sha256"], user_explicit_confirm=True
            )
            (jdir / "plan.json").write_text('{"tampered": true}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                executor.execute_authorized(
                    jdir,
                    "req-tamper-1",
                    st["review_sha256"],
                    host.pid,
                    ch["fresh_challenge"],
                    ch["challenge_sha256"],
                    guard.CONFIRM_EXECUTE,
                    lambda d: [],
                    expected_plan_sha256=st["plan_sha256"],
                    host_obj=host,
                )

    def test_dual_snapshot_rejects_pid_reuse_elevation_and_multi_host(self) -> None:
        class _SwitchProvider:
            def __init__(self):
                self.n = 0

            def scan(self):
                return [(99010, 12)]

            def probe(self, pid):
                self.n += 1
                return {"pid": pid, "start_ms": 1000 if self.n == 1 else 2000, "exe": str(guard.ACAD_IMAGE), "elevated": False, "running": True}

        with self.assertRaises(ValueError):
            guard.verify_host_identity(99010, provider=_SwitchProvider())

        class _MultiProvider:
            def scan(self):
                return [(99010, 12), (99011, 8)]

            def probe(self, pid):
                return {"pid": pid, "start_ms": 1000, "exe": str(guard.ACAD_IMAGE), "elevated": False, "running": True}

        with self.assertRaises(ValueError):
            guard.verify_host_identity(99010, provider=_MultiProvider())

        class _ElevatedProvider:
            def scan(self):
                return [(99010, 12)]

            def probe(self, pid):
                return {"pid": pid, "start_ms": 1000, "exe": str(guard.ACAD_IMAGE), "elevated": True, "running": True}

        with self.assertRaises(ValueError):
            guard.verify_host_identity(99010, provider=_ElevatedProvider())

    def test_7_stage_timing_ledger_and_expired_challenge_rejection(self) -> None:
        tl = ledger.TimingLedger(budget_ms=5000.0)
        for st in ledger.STAGES:
            tl.run_stage(st, lambda: time.sleep(0.001))
        summary = tl.summary()
        self.assertTrue(summary["all_completed"])
        self.assertEqual([r["stage"] for r in summary["stages"]], list(ledger.STAGES))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src.dwg"
            save_sim_dwg(src, {"format": "T30_NATIVE_SIM_DWG_V1", "version": "AC1032", "units": "Millimeters", "objects": {}})
            host = SimHost(pid=99050)
            st = executor.prepare_execution(root / "job-exp", src, {"x": 1}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch = executor.authorize_zero_doc_session(
                root / "job-exp", st["review_sha256"], host.pid, host, expected_plan_sha256=st["plan_sha256"], user_explicit_confirm=True
            )
            expired = dict(ch["fresh_challenge"], expires_at_s=time.time() - 10.0)
            with self.assertRaises(ValueError):
                executor.execute_authorized(
                    root / "job-exp",
                    "req-expired-1",
                    st["review_sha256"],
                    host.pid,
                    expired,
                    ch["challenge_sha256"],
                    guard.CONFIRM_EXECUTE,
                    lambda d: [],
                    expected_plan_sha256=st["plan_sha256"],
                    host_obj=host,
                )

    def test_live_transaction_mandatory_selection_and_reopen_invariants_p1_4(self) -> None:
        """Reject select_fn=None, undefined expected_selection, broken_air_links, untargeted drift, readback mismatch, source tamper & stale XTXZ reset."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "seed_p14.dwg"
            src.write_bytes(b"AC1032_P14_SEED")
            exp_sel = {"mode": "exact_handles", "discipline": "air", "handles": ["137", "1B1", "1D8"]}

            def _dummy_select(a, ro_doc, wp, st):
                return live_bridge.run_xtxz_air(a, ro_doc, wp, [2500.0, 7000.0, 3000.0], "FF0", read_only=True, stable=st)

            # 1. select_fn=None MUST raise ValueError and write failure.json with verified_output=False!
            app1 = _MockComApp(pid=99731, objects={"1D8": _MockComObject("1D8", {"Hvac_R2": 500.0})})
            j1 = root / "job-no-sel"
            st1 = executor.prepare_execution(j1, src, {"op": "no_sel"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch1 = executor.authorize_zero_doc_session(
                j1, st1["review_sha256"], app1.mock_pid, expected_plan_sha256=st1["plan_sha256"], live_app=app1, provider=app1.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            with self.assertRaisesRegex(ValueError, "select_fn"):
                ledger.execute_live_t30_transaction(
                    j1, "req-nosel-01", st1["review_sha256"], app1.mock_pid, ch1["fresh_challenge"], ch1["challenge_sha256"],
                    guard.CONFIRM_EXECUTE, lambda a, d, wp, st, idl, lg: [],
                    expected_plan_sha256=st1["plan_sha256"], select_fn=None, expected_selection=exp_sel,
                    user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                    app_override=app1, provider=app1.snapshot_provider(),
                )
            self.assertFalse(read_json(j1 / "failure.json")["verified_output"])

            # 2. Non-empty broken_air_links on reopen MUST fail closed!
            app2 = _MockComApp(pid=99732, objects={"1D8": _MockComObject("1D8", {"Hvac_R2": 500.0})})
            j2 = root / "job-broken-links"
            st2 = executor.prepare_execution(j2, src, {"op": "broken"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch2 = executor.authorize_zero_doc_session(
                j2, st2["review_sha256"], app2.mock_pid, expected_plan_sha256=st2["plan_sha256"], live_app=app2, provider=app2.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )

            def _read_broken(a, d, wp, st, tag):
                return {
                    "air": {"1D8": {"handle": "1D8", "R2": 630.0 if tag != "before" else 500.0}},
                    "broken_air_links": [("1D8", "1", "?")] if tag == "reopened" else [],
                    "water": {},
                }

            with self.assertRaisesRegex(RuntimeError, "broken_air_links"):
                executor.execute_authorized(
                    j2, "req-broken-1", st2["review_sha256"], app2.mock_pid, ch2["fresh_challenge"], ch2["challenge_sha256"],
                    guard.CONFIRM_EXECUTE, lambda a, d, wp, st, idl, lg: (d.Regen(1), [{"handle": "1D8", "field": "fields.R2", "after": 630.0}])[1],
                    expected_plan_sha256=st2["plan_sha256"], live_app=app2, provider=app2.snapshot_provider(),
                    read_fn=_read_broken, select_fn=_dummy_select, expected_selection=exp_sel,
                    user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                )
            self.assertFalse(read_json(j2 / "failure.json")["verified_output"])
            app2._docs.clear()

            # 3. Untargeted entity drift on reopen MUST fail closed!
            app3 = _MockComApp(pid=99733)
            j3 = root / "job-drift"
            st3 = executor.prepare_execution(j3, src, {"op": "drift"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch3 = executor.authorize_zero_doc_session(
                j3, st3["review_sha256"], app3.mock_pid, expected_plan_sha256=st3["plan_sha256"], live_app=app3, provider=app3.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )

            def _read_drift(a, d, wp, st, tag):
                return {
                    "air": {
                        "1D8": {"handle": "1D8", "R2": 630.0 if tag != "before" else 500.0},
                        "1F1": {"handle": "1F1", "R27": 999.0 if tag == "reopened" else 500.0},
                    },
                    "broken_air_links": [],
                    "water": {},
                }

            with self.assertRaisesRegex(RuntimeError, "非目标.*对象"):
                executor.execute_authorized(
                    j3, "req-drift-01", st3["review_sha256"], app3.mock_pid, ch3["fresh_challenge"], ch3["challenge_sha256"],
                    guard.CONFIRM_EXECUTE, lambda a, d, wp, st, idl, lg: (d.Regen(1), [{"handle": "1D8", "field": "fields.R2", "after": 630.0}])[1],
                    expected_plan_sha256=st3["plan_sha256"], live_app=app3, provider=app3.snapshot_provider(),
                    read_fn=_read_drift, select_fn=_dummy_select, expected_selection=exp_sel,
                    allowed_changed_handles={"1D8"}, user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                )
            self.assertFalse(read_json(j3 / "failure.json")["verified_output"])
            app3._docs.clear()

            # 3b. Reopened measured value mismatch MUST fail closed!
            app3b = _MockComApp(pid=99736)
            j3b = root / "job-readback-mismatch"
            st3b = executor.prepare_execution(j3b, src, {"op": "mismatch"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch3b = executor.authorize_zero_doc_session(
                j3b, st3b["review_sha256"], app3b.mock_pid, expected_plan_sha256=st3b["plan_sha256"], live_app=app3b, provider=app3b.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            with self.assertRaisesRegex(RuntimeError, "重开实测值与预期变更不符"):
                executor.execute_authorized(
                    j3b, "req-mismatch-1", st3b["review_sha256"], app3b.mock_pid, ch3b["fresh_challenge"], ch3b["challenge_sha256"],
                    guard.CONFIRM_EXECUTE, lambda a, d, wp, st, idl, lg: (d.Regen(1), [{"handle": "1D8", "field": "fields.R2", "after": 630.0}])[1],
                    expected_plan_sha256=st3b["plan_sha256"], live_app=app3b, provider=app3b.snapshot_provider(),
                    read_fn=lambda a, d, wp, st, tag: {"air": {"1D8": {"R2": 500.0}}, "broken_air_links": [], "water": {}},
                    select_fn=_dummy_select, expected_selection=exp_sel,
                    user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                )
            self.assertFalse(read_json(j3b / "failure.json")["verified_output"])
            app3b._docs.clear()

            # 4. Source file tampered during transaction MUST fail closed!
            src_tamper = root / "seed_tamper.dwg"
            src_tamper.write_bytes(b"AC1032_ORIGINAL_SOURCE")
            app4 = _MockComApp(pid=99734)
            j4 = root / "job-src-tamper"
            st4 = executor.prepare_execution(j4, src_tamper, {"op": "tamper_src"}, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True)
            ch4 = executor.authorize_zero_doc_session(
                j4, st4["review_sha256"], app4.mock_pid, expected_plan_sha256=st4["plan_sha256"], live_app=app4, provider=app4.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )

            def _apply_and_tamper_source(a, d, wp, st, idl, lg):
                d.Regen(1)
                src_tamper.write_bytes(b"AC1032_TAMPERED_SOURCE!")
                return [{"handle": "1D8", "field": "fields.R2", "after": 630.0}]

            with self.assertRaisesRegex(RuntimeError, "源图纸文件被篡改"):
                executor.execute_authorized(
                    j4, "req-srctmp-1", st4["review_sha256"], app4.mock_pid, ch4["fresh_challenge"], ch4["challenge_sha256"],
                    guard.CONFIRM_EXECUTE, _apply_and_tamper_source,
                    expected_plan_sha256=st4["plan_sha256"], live_app=app4, provider=app4.snapshot_provider(),
                    read_fn=lambda a, d, wp, st, tag: {"air": {"1D8": {"R2": 630.0}}, "broken_air_links": [], "water": {}},
                    select_fn=_dummy_select, expected_selection=exp_sel,
                    user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                )
            self.assertFalse(read_json(j4 / "failure.json")["verified_output"])
            app4._docs.clear()

            # 5. Stale reset_handle left in XTXZ result MUST be rejected!
            app5 = _MockComApp(pid=99735)
            d5 = app5.Documents.Open(str(src), read_only=True)
            d5.simulate_stale_xtxz = True
            with self.assertRaisesRegex(ValueError, "残留复位句柄"):
                live_bridge.run_xtxz_air(app5, d5, src, [2500.0, 7000.0, 3000.0], "FF0", read_only=True, tag="stale-air")
            with self.assertRaisesRegex(ValueError, "残留复位句柄"):
                live_bridge.run_xtxz_water(
                    app5, d5, src, [6220.0, 8700.0, 3000.0], [6220.0, 8400.0, 3000.0], "FF0", read_only=True, tag="stale-w"
                )
            d5.Close(False)

    def test_mock_com_live_bridge_2phase_end_to_end_and_flange_ordering(self) -> None:
        """Prove COM property ordering, 2-phase staged modification, RCOV, and Mock COM mode separation."""
        before_objs = {
            "1D7": {"kind": "reducer", "geometry": {"PT0": [4000, 7000, 3000], "PT2": [4692.82, 7000, 3000]}},
            "1D9": {"kind": "flange", "geometry": {"PT0": [4692.82, 7000, 3000], "PT2": [4693.02, 7000, 3000]}},
            "1D8": {"kind": "duct", "geometry": {"START": [4693.02, 7000, 3000], "END": [7400, 7000, 3000]}},
        }
        edits = [
            {"handle": "1D7", "field": "fields.R28", "before": 692.82, "after": 580.237},
            {"handle": "1D7", "field": "fields.R7", "before": 500.0, "after": 630.0},
            {"handle": "1D9", "field": "geometry.PT2", "before": [4693.02, 7000, 3000], "after": [4580.437, 7000, 3000]},
            {"handle": "1D9", "field": "geometry.PT0", "before": [4692.82, 7000, 3000], "after": [4580.237, 7000, 3000]},
            {"handle": "1D8", "field": "fields.R2", "before": 500.0, "after": 630.0},
        ]
        ordered = live_bridge.order_com_property_queue(edits, before_objs)
        keys = [(e["handle"], e["field"]) for e in ordered]
        self.assertLess(keys.index(("1D7", "fields.R7")), keys.index(("1D7", "fields.R28")))
        self.assertLess(keys.index(("1D9", "geometry.PT0")), keys.index(("1D9", "geometry.PT2")))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "seed.dwg"
            src.write_bytes(b"AC1032_MOCK_BINARY_HEADER_SEED")
            mock_objs = {
                "137": _MockComObject("137", {"Hvac_Runtime": 8.0, "Hvac_S5": "FCU-W1"}, "TCH_DBHEQUIPMENT", "EQ-风机盘管"),
                "1B1": _MockComObject("1B1", {"Hvac_Runtime": 2.0}, "TCH_DBHFITTING", "DUCT-送风管"),
                "1D7": _MockComObject("1D7", {"Hvac_R7": 500.0, "Hvac_R28": 692.82}, "TCH_DBHFITTING"),
                "1D9": _MockComObject("1D9", {"Hvac_Pt0": [4692.82, 7000.0, 3000.0], "Hvac_Pt2": [4693.02, 7000.0, 3000.0]}, "TCH_DBHFITTING"),
                "1D8": _MockComObject("1D8", {"Hvac_R2": 500.0}, "TCH_DBHVACDUCT"),
                "1F1": _MockComObject("1F1", {"Hvac_R27": 500.0}, "TCH_DBHEQUIPMENT"),
            }
            app = _MockComApp(pid=99777, objects=mock_objs)
            prov = app.snapshot_provider()

            # Phase 1: Stage ONLY (zero COM!)
            jdir = root / "job-mock-live"
            exp_sel = {"mode": "dual_system", "air_handles": ["137", "1B1", "1D8"], "water_handles": ["137", "20E", "212"], "expected_overlap": ["137"]}
            st = modifier.stage_live_modification(
                src, jdir, edits, before_objs,
                authorized_scopes=["resize"],
                expected_selection=exp_sel,
                confirmation=guard.CONFIRM_PREPARE,
                user_prepare_confirm=True,
            )
            self.assertEqual(st["status"], "staged")
            self.assertFalse(st["com_touched"])
            self.assertEqual(len(app.all_posted_commands), 0)

            # Phase 2a: Authorize session
            ch = executor.authorize_zero_doc_session(
                jdir, st["review_sha256"], app.mock_pid, expected_plan_sha256=st["plan_sha256"],
                live_app=app, provider=prov, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            self.assertEqual(ch["execution_mode"], "mock_com_test")

            def _select(a, ro_doc, wp, st_cb):
                air = live_bridge.run_xtxz_air(a, ro_doc, wp, [2500.0, 7000.0, 3000.0], "FF0", read_only=True, stable=st_cb)
                water = live_bridge.run_xtxz_water(a, ro_doc, wp, [6220.0, 8700.0, 3000.0], [6220.0, 8400.0, 3000.0], "FF0", read_only=True, stable=st_cb)
                return {"air": air, "water": water, "overlap": sorted(set(air["selected"]) & set(water["selected"]))}

            # Phase 2b: Execute strictly from frozen plan.json
            res = modifier.execute_staged_modification(
                jdir,
                request_id="mock-live-001",
                review_sha256=st["review_sha256"],
                plan_sha256=st["plan_sha256"],
                user_authorized_pid=app.mock_pid,
                fresh_challenge=ch["fresh_challenge"],
                challenge_sha256=ch["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE,
                user_explicit_confirm=True,
                user_license_confirmed=True,
                license_basis=MOCK_LICENSE_BASIS,
                select_fn=_select,
                live_app=app,
                provider=prov,
                use_win32_variant=False,
            )
            self.assertEqual(res["execution_mode"], "mock_com_test")
            self.assertEqual(res["status"], "mock_com_test_passed")
            self.assertTrue(res["test_passed"])
            self.assertTrue(res["mock_com_harness"])
            self.assertFalse(res["verified_output"])
            self.assertFalse(res["live_cad_verified"])
            self.assertFalse(res["deliverable_eligible"])
            self.assertTrue(res["source_unchanged"])
            self.assertEqual(res["reopen_audit"]["verified_expected_changes"], 5)
            self.assertEqual(res["reopen_audit"]["untargeted_entities_verified_unchanged"], 5)
            self.assertTrue(any(c.get("op") == "RCOV" for c in res["changes"]))
            self.assertEqual(res["selection"]["overlap"], ["137"])
            self.assertEqual(mock_objs["1D8"].Hvac_R2, 630.0)
            self.assertEqual(app.Documents.Count, 0)

    def test_mock_com_staged_generator_reconnect_adapters_and_split_sheets(self) -> None:
        """Exercise 2-phase G04, G06 (all 4 live adapters), and G08 (disjoint handles, 7-zone semantic mapping) under Mock COM."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "seed.dwg"
            src.write_bytes(b"AC1032_MOCK_SEED_H10")
            app = _MockComApp(pid=99778)
            prov = app.snapshot_provider()

            def _sel_air(a, ro_doc, wp, st):
                return live_bridge.run_xtxz_air(a, ro_doc, wp, [2500.0, 7000.0, 3000.0], "FF0", read_only=True, stable=st)

            # 1a. Generator LISP checks: 3D vertical riser + systype + Hvac_R27 + LISP injection rejection
            riser_lisp = generator._sggx_lisp_for_pipe([2200.0, 8700.0, 2897.0], [2200.0, 8700.0, 3200.0], 25.0, "空冷供水")
            self.assertIn("空冷供水", riser_lisp)
            self.assertIn("2897.0000", riser_lisp)
            self.assertIn("3200.0000", riser_lisp)
            self.assertIn("SysType", riser_lisp)

            duct_lisp = generator._fghz_lisp_for_duct([0.0, 0.0, 3000.0], [2000.0, 0.0, 3000.0], 500.0, 200.0, 3.0, flow_m3h=1300.0)
            self.assertIn("Hvac_R27 1300.0000", duct_lisp)

            spec_bad_tag = {
                "zones": [
                    {
                        "id": "Z1",
                        "fcu_tag": 'FCU" (entdel (entlast)) "',
                        "fcu_point_mm": [3000, 7000, 2897],
                        "rooms": [{"id": "R1", "terminals": [{"id": "T1", "point_mm": [8000, 4200, 2800], "flow_m3h": 600}]}],
                    }
                ]
            }
            compiled_bad = generator.compile_network(spec_bad_tag)
            with self.assertRaisesRegex(ValueError, "LISP"):
                generator.stage_live_generation(
                    src, root / "job-bad-tag", compiled_bad,
                    expected_selection={"mode": "exact_handles", "discipline": "air", "handles": ["137"]},
                    seed_fcu_handle="137", confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
                )

            # 1b. 2-phase Live Generation: fail-closed when missing seeds, complete when all seeds frozen
            spec = {
                "zones": [
                    {
                        "id": "Z1",
                        "fcu_point_mm": [3000, 7000, 2897],
                        "rooms": [
                            {"id": "R1", "terminals": [{"id": "T1", "point_mm": [8000, 4200, 2800], "flow_m3h": 600}]},
                            {"id": "R2", "terminals": [{"id": "T2", "point_mm": [12000, 4200, 2800], "flow_m3h": 700}]},
                        ],
                    }
                ]
            }
            compiled = generator.compile_network(spec)
            gen_exp_sel = {"mode": "exact_handles", "discipline": "air", "handles": ["137", "1B1", "1D8"]}

            j_gen_fail = root / "job-live-gen-missing-seeds"
            st_gf = generator.stage_live_generation(
                src, j_gen_fail, compiled, expected_selection=gen_exp_sel,
                confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_gf = executor.authorize_zero_doc_session(
                j_gen_fail, st_gf["review_sha256"], app.mock_pid, expected_plan_sha256=st_gf["plan_sha256"],
                live_app=app, provider=prov, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            with self.assertRaisesRegex(ValueError, "拒绝静默跳过"):
                generator.execute_staged_generation(
                    j_gen_fail, request_id="mock-gen-fail", review_sha256=st_gf["review_sha256"], plan_sha256=st_gf["plan_sha256"],
                    user_authorized_pid=app.mock_pid, fresh_challenge=ch_gf["fresh_challenge"], challenge_sha256=ch_gf["challenge_sha256"],
                    confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                    user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                    select_fn=_sel_air, live_app=app, provider=prov,
                )
            app._docs.clear()

            j_gen = root / "job-live-gen"
            st_g = generator.stage_live_generation(
                src, j_gen, compiled, expected_selection=gen_exp_sel,
                seed_fcu_handle="137", seed_terminal_handle="142", seed_annotation_handle="45", seed_schedule_handle="99",
                sblg_triples=[("137", "202", "1FE")], confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_g = executor.authorize_zero_doc_session(
                j_gen, st_g["review_sha256"], app.mock_pid, expected_plan_sha256=st_g["plan_sha256"],
                live_app=app, provider=prov, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            res_g = generator.execute_staged_generation(
                j_gen, request_id="mock-gen-001", review_sha256=st_g["review_sha256"], plan_sha256=st_g["plan_sha256"],
                user_authorized_pid=app.mock_pid, fresh_challenge=ch_g["fresh_challenge"], challenge_sha256=ch_g["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                select_fn=_sel_air, live_app=app, provider=prov,
            )
            self.assertEqual(res_g["execution_mode"], "mock_com_test")
            self.assertTrue(res_g["test_passed"])
            self.assertFalse(res_g["verified_output"])
            self.assertEqual(res_g["reopen_audit"]["custom"]["op"], "live_generation")
            self.assertEqual(len(res_g["changes"]), generator.build_desktop_commands(compiled)["step_count"])

            # 2a. G06 2-phase axial reconnect: skipped _.STRETCH rejected; executed _.STRETCH passes!
            dual_sel = {"mode": "dual_system", "air_handles": ["137", "1B1", "1D8"], "water_handles": ["137", "20E", "212"], "expected_overlap": ["137"]}
            app_skip = _MockComApp(pid=99779)
            orig_open = app_skip.Documents.Open

            def _open_skip(path_str: str, read_only: bool = False):
                d = orig_open(path_str, read_only)
                d.simulate_skip_stretch = True
                return d

            app_skip.Documents.Open = _open_skip
            (root / "rc-skip").mkdir(exist_ok=True)
            j_rc_skip = root / "rc-skip" / "job-live-reconn-skip"
            st_rcs = reconnect.stage_live_reconnect(
                src, j_rc_skip, "137", [750.0, 6050.0], [1975.0, 8950.0], -50.0, 0.0, ["137", "1B1", "1C5"], ["137", "1B1"],
                air_seed_xyz=[2500.0, 7000.0, 3000.0], water_supply_xyz=[6220.0, 8700.0, 3000.0], water_return_xyz=[6220.0, 8400.0, 3000.0],
                reset_handle="FF0", expected_selection=dual_sel, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_rcs = executor.authorize_zero_doc_session(
                j_rc_skip, st_rcs["review_sha256"], app_skip.mock_pid, expected_plan_sha256=st_rcs["plan_sha256"],
                live_app=app_skip, provider=app_skip.snapshot_provider(), user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            with self.assertRaisesRegex(ValueError, "未确认单次拉伸执行标记 S"):
                reconnect.execute_staged_reconnect(
                    j_rc_skip, request_id="mock-rc-skip", review_sha256=st_rcs["review_sha256"], plan_sha256=st_rcs["plan_sha256"],
                    user_authorized_pid=app_skip.mock_pid, fresh_challenge=ch_rcs["fresh_challenge"], challenge_sha256=ch_rcs["challenge_sha256"],
                    confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                    user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                    live_app=app_skip, provider=app_skip.snapshot_provider(),
                )

            (root / "rc-ok").mkdir(exist_ok=True)
            j_rc = root / "rc-ok" / "job-live-reconn"
            st_rc = reconnect.stage_live_reconnect(
                src, j_rc, "137", [750.0, 6050.0], [1975.0, 8950.0], -50.0, 0.0, ["137", "1B1", "1C5"], ["137", "1B1"],
                air_seed_xyz=[2500.0, 7000.0, 3000.0], water_supply_xyz=[6220.0, 8700.0, 3000.0], water_return_xyz=[6220.0, 8400.0, 3000.0],
                reset_handle="FF0", expected_selection=dual_sel, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_rc = executor.authorize_zero_doc_session(
                j_rc, st_rc["review_sha256"], app.mock_pid, expected_plan_sha256=st_rc["plan_sha256"],
                live_app=app, provider=prov, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            res_rc = reconnect.execute_staged_reconnect(
                j_rc, request_id="mock-rc-001", review_sha256=st_rc["review_sha256"], plan_sha256=st_rc["plan_sha256"],
                user_authorized_pid=app.mock_pid, fresh_challenge=ch_rc["fresh_challenge"], challenge_sha256=ch_rc["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                live_app=app, provider=prov,
            )
            self.assertEqual(res_rc["selection"]["overlap"], ["137"])
            self.assertEqual(res_rc["execution_mode"], "mock_com_test")
            self.assertEqual(res_rc["reopen_audit"]["custom"]["op"], "live_axial_reconnect")

            # 2b. G06 2-phase non-axial reconnect, splice merge, and gap repair
            app_nonax = _MockComApp(
                pid=99780,
                objects={
                    "137": _MockComObject("137", {"Hvac_Runtime": 8.0, "Hvac_S5": "FCU-1"}, "TCH_DBHEQUIPMENT"),
                    "1B1": _MockComObject("1B1", {"Hvac_Runtime": 2.0}, "TCH_DBHFITTING"),
                    "1D8": _MockComObject("1D8", {"Hvac_Runtime": 1.0, "Hvac_R2": 500.0}, "TCH_DBHVACDUCT"),
                    "1C5": _MockComObject("1C5", {"Hvac_Runtime": 1.0, "Hvac_R2": 500.0}, "TCH_DBHVACDUCT"),
                },
            )
            j_na = root / "job-live-nonax"
            st_na = reconnect.stage_live_non_axial_reconnect(
                src, j_na, "137", 200.0, -1600.0, move_handles=["137"], erase_handles=["1C5"],
                new_duct_segments=[{"start": [3200.0, 5400.0, 3000.0], "end": [5000.0, 5400.0, 3000.0], "width_mm": 500.0, "height_mm": 200.0, "flow_m3h": 1800.0}],
                new_water_pipes=[{"lo": [2400.0, 7100.0, 2897.0], "hi": [2400.0, 7100.0, 3200.0], "dn": 25.0, "systype": "空冷供水"}],
                sblg_triple=("137", "20E", "212"), air_seed_xyz=[4000.0, 5400.0, 3000.0],
                water_supply_xyz=[2400.0, 7100.0, 3200.0], water_return_xyz=[2400.0, 6800.0, 3200.0],
                reset_handle="FF0", expected_selection=dual_sel, confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_na = executor.authorize_zero_doc_session(
                j_na, st_na["review_sha256"], app_nonax.mock_pid, expected_plan_sha256=st_na["plan_sha256"],
                live_app=app_nonax, provider=app_nonax.snapshot_provider(), user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            res_nonax = reconnect.execute_staged_non_axial_reconnect(
                j_na, request_id="mock-nonax-1", review_sha256=st_na["review_sha256"], plan_sha256=st_na["plan_sha256"],
                user_authorized_pid=app_nonax.mock_pid, fresh_challenge=ch_na["fresh_challenge"], challenge_sha256=ch_na["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                live_app=app_nonax, provider=app_nonax.snapshot_provider(),
            )
            self.assertTrue(res_nonax["test_passed"])
            self.assertNotIn("1C5", app_nonax._objects)

            app_spl = _MockComApp(
                pid=99781,
                objects={
                    "137": _MockComObject("137", {"Hvac_Runtime": 8.0, "Hvac_S5": "FCU-1"}, "TCH_DBHEQUIPMENT"),
                    "1B1": _MockComObject("1B1", {"Hvac_Runtime": 2.0}, "TCH_DBHFITTING"),
                    "1D8": _MockComObject("1D8", {"Hvac_End": [2000.0, 7000.0, 3000.0]}, "TCH_DBHVACDUCT"),
                    "1D9": _MockComObject("1D9", {"Hvac_Runtime": 9.0}, "TCH_DBHFITTING"),
                    "1DA": _MockComObject("1DA", {"Hvac_Runtime": 4.0}, "TCH_DBHFITTING"),
                    "1DB": _MockComObject("1DB", {"Hvac_Runtime": 9.0}, "TCH_DBHFITTING"),
                    "1DC": _MockComObject("1DC", {"Hvac_Runtime": 1.0}, "TCH_DBHVACDUCT"),
                },
            )
            j_spl = root / "job-live-splice"
            st_spl = reconnect.stage_live_splice_merge(
                src, j_spl, "1D8", "geometry.END", [2000.0, 7000.0, 3000.0], [4500.0, 7000.0, 3000.0],
                ["1D9", "1DA", "1DB", "1DC"], {"1D8": {"kind": "duct", "geometry": {"END": [2000.0, 7000.0, 3000.0]}}},
                air_seed_xyz=[2500.0, 7000.0, 3000.0], reset_handle="FF0",
                expected_selection={"mode": "exact_handles", "discipline": "air", "handles": ["137", "1B1", "1D8"]},
                confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_spl = executor.authorize_zero_doc_session(
                j_spl, st_spl["review_sha256"], app_spl.mock_pid, expected_plan_sha256=st_spl["plan_sha256"],
                live_app=app_spl, provider=app_spl.snapshot_provider(), user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            res_spl = reconnect.execute_staged_splice_merge(
                j_spl, request_id="mock-spl-001", review_sha256=st_spl["review_sha256"], plan_sha256=st_spl["plan_sha256"],
                user_authorized_pid=app_spl.mock_pid, fresh_challenge=ch_spl["fresh_challenge"], challenge_sha256=ch_spl["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                live_app=app_spl, provider=app_spl.snapshot_provider(), use_win32_variant=False,
            )
            self.assertTrue(res_spl["test_passed"])
            self.assertEqual(app_spl._objects["1D8"].Hvac_End, [4500.0, 7000.0, 3000.0])

            app_gap = _MockComApp(
                pid=99782,
                objects={
                    "137": _MockComObject("137", {"Hvac_Runtime": 8.0, "Hvac_S5": "FCU-1"}, "TCH_DBHEQUIPMENT"),
                    "1D8": _MockComObject("1D8", {"Hvac_End": [3000.0, 2000.0, 3000.0]}, "TCH_DBHVACDUCT"),
                    "1B1": _MockComObject("1B1", {"Hvac_Runtime": 9.0}, "TCH_DBHFITTING"),
                },
            )
            j_gap = root / "job-live-gap"
            st_gap = reconnect.stage_live_gap_repair(
                src, j_gap, "1D8", "1B1", "geometry.END", [3000.0, 2000.0, 3000.0], [3012.0, 2000.0, 3000.0],
                {"1D8": {"kind": "duct", "geometry": {"END": [3000.0, 2000.0, 3000.0]}}},
                air_seed_xyz=[2500.0, 2000.0, 3000.0], reset_handle="FF0",
                expected_selection={"mode": "exact_handles", "discipline": "air", "handles": ["137", "1B1", "1D8"]},
                confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch_gap = executor.authorize_zero_doc_session(
                j_gap, st_gap["review_sha256"], app_gap.mock_pid, expected_plan_sha256=st_gap["plan_sha256"],
                live_app=app_gap, provider=app_gap.snapshot_provider(), user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )
            res_gap = reconnect.execute_staged_gap_repair(
                j_gap, request_id="mock-gap-001", review_sha256=st_gap["review_sha256"], plan_sha256=st_gap["plan_sha256"],
                user_authorized_pid=app_gap.mock_pid, fresh_challenge=ch_gap["fresh_challenge"], challenge_sha256=ch_gap["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                live_app=app_gap, provider=app_gap.snapshot_provider(), use_win32_variant=False,
            )
            self.assertTrue(res_gap["test_passed"])
            self.assertEqual(app_gap._objects["1D8"].Hvac_End, [3012.0, 2000.0, 3000.0])
            self.assertEqual(res_gap["reopen_audit"]["custom"]["op"], "live_gap_repair")

            # 3. G08 2-phase split_sheets with full frozen scope + 1:1 semantic identity mapping across 7 zones (210 air, 61 water)!
            zone_seeds = {
                "C1": [6090000.0, -98000.0, 3000.0],
                "C2": [6105000.0, -98000.0, 3000.0],
                "C3": [6120000.0, -98000.0, 3000.0],
                "E1": [6135000.0, -98000.0, 3000.0],
                "E2": [6150000.0, -98000.0, 3000.0],
                "W1": [6065000.0, -98000.0, 3000.0],
                "W2": [6078000.0, -98000.0, 3000.0],
            }
            zones_sorted = sorted(split_sheets.EXPECTED_H10_AIR_PER_ZONE)
            fcu_coords = {z: [6060000.0 + idx * 14000.0, -98000.0, 2897.0] for idx, z in enumerate(zones_sorted)}
            grids = [
                {"id": "G-A/1", "point_mm": [6056050.0, -94800.0, 0.0]},
                {"id": "G-A/8", "point_mm": [6157900.0, -94800.0, 0.0]},
                {"id": "G-D/8", "point_mm": [6157900.0, -107200.0, 0.0]},
                {"id": "G-D/1", "point_mm": [6056050.0, -107200.0, 0.0]},
            ]
            air_zone_handles: dict[str, list[str]] = {}
            air_reopen_objs: dict[str, dict] = {}
            air_expected_entities: list[dict] = []
            cur_a = 0x200
            for z in zones_sorted:
                cnt = split_sheets.EXPECTED_H10_AIR_PER_ZONE[z]
                zh = []
                for k in range(cnt):
                    hx = f"{cur_a:X}"
                    cur_a += 1
                    zh.append(hx)
                    if k == 0:
                        air_reopen_objs[hx] = {"handle": hx, "dxf_class": "TCH_DBHEQUIPMENT", "RUNTIME": 8.0, "S5": f"FCU-{z}", "PT0": fcu_coords[z]}
                        air_expected_entities.append({"semantic_id": f"{z}-FCU", "zone": z, "dxf_class": "TCH_DBHEQUIPMENT", "runtime": 8, "fcu_tag": f"FCU-{z}", "geom_sig": fcu_coords[z]})
                    else:
                        air_reopen_objs[hx] = {"handle": hx, "dxf_class": "TCH_DBHVACDUCT", "RUNTIME": 1.0, "R2": 400.0}
                        air_expected_entities.append({"semantic_id": f"{z}-AIR-{k:02d}", "zone": z, "dxf_class": "TCH_DBHVACDUCT", "runtime": 1})
                air_zone_handles[z] = zh

            water_reopen_fcus: dict[str, dict] = {}
            water_reopen_pipes: dict[str, dict] = {}
            water_expected_entities: list[dict] = []
            water_expected_reopen_entities: list[dict] = []
            cur_w = 0x800
            for z in zones_sorted:
                hx = f"{cur_w:X}"
                cur_w += 1
                water_reopen_fcus[hx] = {"handle": hx, "dxf_class": "TCH_DBHEQUIPMENT", "RUNTIME": 8.0, "S5": f"FCU-{z}", "PT0": fcu_coords[z]}
                ent_fcu = {"semantic_id": f"{z}-FCU", "dxf_class": "TCH_DBHEQUIPMENT", "runtime": 8, "fcu_tag": f"FCU-{z}", "geom_sig": fcu_coords[z]}
                water_expected_entities.append(ent_fcu)
                water_expected_reopen_entities.append({**ent_fcu, "semantic_id": f"REOPEN-{z}-FCU"})
            for k in range(54):
                hx = f"{cur_w:X}"
                cur_w += 1
                st_name = "空冷供水" if k < 27 else "空冷回水"
                lo_pt = [6070000.0 + k * 500.0, -99000.0, 3320.0]
                hi_pt = [6070000.0 + k * 500.0 + 400.0, -99000.0, 3320.0]
                water_reopen_pipes[hx] = {"handle": hx, "dxf_class": "TCH_PIPE", "SYSTYPE": st_name, "lo": lo_pt, "hi": hi_pt}
                ent_p = {"semantic_id": f"PIPE-{k:02d}", "dxf_class": "TCH_PIPE", "systype": st_name, "geom_sig": lo_pt, "end_sig": hi_pt}
                water_expected_entities.append(ent_p)
                water_expected_reopen_entities.append({**ent_p, "semantic_id": f"REOPEN-PIPE-{k:02d}"})
            water_reopen_fittings: dict[str, dict] = {}
            for k in range(56):
                hx = f"{cur_w:X}"
                cur_w += 1
                lo_pt = [6070000.0 + k * 450.0, -99500.0, 3320.0]
                hi_pt = [6070000.0 + k * 450.0 + 60.0, -99440.0, 3320.0]
                water_reopen_fittings[hx] = {"handle": hx, "dxf_class": "TCH_PIPEFITTING", "FITTINGTYPE": "弯头", "lo": lo_pt, "hi": hi_pt}
                water_expected_reopen_entities.append(
                    {"semantic_id": f"REOPEN-FIT-{k:02d}", "dxf_class": "TCH_PIPEFITTING", "fitting_type": "弯头", "geom_sig": lo_pt, "end_sig": hi_pt}
                )
            water_reopen_all = {**water_reopen_pipes, **water_reopen_fittings}

            protected_hs = ["3BE01", "3BE02", "3BE03", "3BE04", "3BE05", "3BE06", "3BE07"]
            air_scope = {
                "discipline": "air",
                "sheet_name": split_sheets.AIR_DWG_NAME,
                "pdf_name": split_sheets.AIR_PDF_NAME,
                "remove_handles": ["3BF01"],
                "retain_handles": protected_hs + ["3BE10"],
                "protected_handles": protected_hs,
                "reset_handle": "FF0",
                "zone_seeds": zone_seeds,
                "expected_entities": air_expected_entities,
                "plot_window_lo": [6050000.0, -112000.0],
                "plot_window_hi": [6165000.0, -88000.0],
            }
            water_scope = {
                "discipline": "water",
                "sheet_name": split_sheets.WATER_DWG_NAME,
                "pdf_name": split_sheets.WATER_PDF_NAME,
                "remove_handles": ["3BE10"],
                "retain_handles": protected_hs + ["3BF01"],
                "protected_handles": protected_hs,
                "reset_handle": "FF1",
                "water_supply_xyz": [6070000.0, -99000.0, 3000.0],
                "water_return_xyz": [6070000.0, -99300.0, 3000.0],
                "expected_entities": water_expected_entities,
                "expected_reopen_entities": water_expected_reopen_entities,
                "expected_water_total_objects": 117,
                "expected_pipe_count": 54,
                "expected_fitting_count": 56,
                "expected_fcu_count": 7,
                "plot_window_lo": [6050000.0, -112000.0],
                "plot_window_hi": [6165000.0, -88000.0],
            }

            split_root = root / "job-live-split"
            st_sp = split_sheets.stage_live_split_sheets(
                src, split_root, air_scope=air_scope, water_scope=water_scope,
                confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            self.assertEqual(st_sp["status"], "staged")
            self.assertFalse(st_sp["com_touched"])

            app_sp = _MockComApp(pid=99783)
            app_sp.xtxz_air_handler = lambda d, cmd: next((air_zone_handles[z] for z in zones_sorted if f"xtxz-air-{z}.txt" in cmd), air_zone_handles["C1"])
            app_sp.xtxz_water_handler = lambda d, cmd: sorted(set(water_reopen_fcus) | set(water_reopen_pipes))

            def _split_mock_read(a, d, wp, st, tag):
                if tag != "reopened":
                    return {
                        "air": {"3BE01": {"handle": "3BE01", "RUNTIME": 8.0, "S5": "FCU-C1", "PT0": fcu_coords["C1"]}},
                        "broken_air_links": [],
                        "water": {"3BF01": {"handle": "3BF01", "dxf_class": "TCH_PIPE"}},
                        "grids": grids,
                    }
                if split_sheets.AIR_DWG_NAME in str(wp):
                    return {"air": air_reopen_objs, "broken_air_links": [], "water": {}, "grids": grids}
                return {"air": water_reopen_fcus, "broken_air_links": [], "water": water_reopen_all, "grids": grids}

            ch_sp_air = executor.authorize_zero_doc_session(
                split_root / "split-air", st_sp["air"]["review_sha256"], app_sp.mock_pid,
                expected_plan_sha256=st_sp["air"]["plan_sha256"], live_app=app_sp, provider=app_sp.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
            )

            def _fresh_water_auth():
                ch_w = executor.authorize_zero_doc_session(
                    split_root / "split-water", st_sp["water"]["review_sha256"], app_sp.mock_pid,
                    expected_plan_sha256=st_sp["water"]["plan_sha256"], live_app=app_sp, provider=app_sp.snapshot_provider(),
                    user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                )
                return {
                    "request_id": "mock-sp-wtr-1",
                    "review_sha256": st_sp["water"]["review_sha256"],
                    "plan_sha256": st_sp["water"]["plan_sha256"],
                    "fresh_challenge": ch_w["fresh_challenge"],
                    "challenge_sha256": ch_w["challenge_sha256"],
                    "confirmation": guard.CONFIRM_EXECUTE,
                }

            res_sp = split_sheets.execute_staged_split_sheets(
                split_root,
                air_auth={
                    "request_id": "mock-sp-air-1",
                    "review_sha256": st_sp["air"]["review_sha256"],
                    "plan_sha256": st_sp["air"]["plan_sha256"],
                    "fresh_challenge": ch_sp_air["fresh_challenge"],
                    "challenge_sha256": ch_sp_air["challenge_sha256"],
                    "confirmation": guard.CONFIRM_EXECUTE,
                },
                water_auth_factory=_fresh_water_auth,
                user_authorized_pid=app_sp.mock_pid,
                user_explicit_confirm=True,
                user_license_confirmed=True,
                license_basis=MOCK_LICENSE_BASIS,
                live_app=app_sp,
                provider=app_sp.snapshot_provider(),
                read_fn=_split_mock_read,
            )
            self.assertEqual(res_sp["execution_mode"], "mock_com_test")
            self.assertFalse(res_sp["deliverable_eligible"])
            self.assertTrue(res_sp["cross_sheet_audit"]["disjoint_handles_verified"])
            self.assertEqual(res_sp["cross_sheet_audit"]["water_handle_count"], 117)
            self.assertEqual(res_sp["sheets"]["air"]["selection"]["dynamic_reset_handle"], "F0F0")
            self.assertEqual(res_sp["sheets"]["water"]["selection"]["dynamic_reset_handle"], "F0F0")
            self.assertEqual(res_sp["sheets"]["air"]["selection_audit"]["mapped_count"], 210)
            self.assertEqual(res_sp["sheets"]["water"]["selection_audit"]["mapped_count"], 61)
            self.assertEqual(res_sp["sheets"]["water"]["reopen_audit"]["custom"]["reopen_semantic_mapped_count"], 117)
            self.assertTrue((split_root / split_sheets.AIR_DWG_NAME).is_file())
            self.assertTrue((split_root / split_sheets.WATER_DWG_NAME).is_file())

    def test_allow_cleared_pid_plumbing_and_r6_r8_r10_com_props(self) -> None:
        """Regression tests for allow_cleared_pid plumbing, R6/R8/R10 COM props, and Win32 mutex cleanup."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "seed_height.dwg"
            src.write_bytes(b"AC1032_MOCK_SEED_HEIGHT")
            mock_objs = {
                "137": _MockComObject("137", {"Hvac_Runtime": 8.0, "Hvac_S5": "FCU-W1"}, "TCH_DBHEQUIPMENT", "EQ-风机盘管"),
                "1B1": _MockComObject("1B1", {"Hvac_Runtime": 2.0}, "TCH_DBHFITTING", "DUCT-送风管"),
                "1D8": _MockComObject("1D8", {"Hvac_Runtime": 1.0, "Hvac_R2": 500.0}, "TCH_DBHVACDUCT", "DUCT-送风管"),
                "1D7": _MockComObject("1D7", {"Hvac_R6": 200.0, "Hvac_R8": 200.0}, "TCH_DBHFITTING"),
                "1D5": _MockComObject("1D5", {"Hvac_R10": 200.0}, "TCH_DBHFITTING"),
            }
            before_objs = {"1D7": {"kind": "reducer", "geometry": {}}, "1D5": {"kind": "tee", "geometry": {}}}
            edits = [
                {"handle": "1D7", "field": "fields.R6", "before": 200.0, "after": 250.0},
                {"handle": "1D7", "field": "fields.R8", "before": 200.0, "after": 250.0},
                {"handle": "1D5", "field": "fields.R10", "before": 200.0, "after": 250.0},
            ]
            mock_pid_value = 99001
            mock_pid = _MockComApp(pid=mock_pid_value, objects=mock_objs)
            jdir = root / "job-cleared--1"
            st = modifier.stage_live_modification(
                src, jdir, edits, before_objs,
                authorized_scopes=["resize"],
                expected_selection={"mode": "exact_handles", "discipline": "air", "handles": ["137", "1B1", "1D8"]},
                confirmation=guard.CONFIRM_PREPARE, user_prepare_confirm=True,
            )
            ch = executor.authorize_zero_doc_session(
                jdir, st["review_sha256"], mock_pid_value, expected_plan_sha256=st["plan_sha256"],
                live_app=mock_pid, provider=mock_pid.snapshot_provider(),
                user_explicit_confirm=True, user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                allow_cleared_pid=True,
            )
            res = modifier.execute_staged_modification(
                jdir, request_id="mock--1-ok", review_sha256=st["review_sha256"], plan_sha256=st["plan_sha256"],
                user_authorized_pid=mock_pid_value, fresh_challenge=ch["fresh_challenge"], challenge_sha256=ch["challenge_sha256"],
                confirmation=guard.CONFIRM_EXECUTE, user_explicit_confirm=True,
                user_license_confirmed=True, license_basis=MOCK_LICENSE_BASIS,
                select_fn=lambda a, ro_doc, wp, st_cb: live_bridge.run_xtxz_air(a, ro_doc, wp, [2500.0, 7000.0, 3000.0], "FF0", read_only=True, stable=st_cb),
                live_app=mock_pid, provider=mock_pid.snapshot_provider(), use_win32_variant=False, allow_cleared_pid=True,
            )
            self.assertTrue(res["test_passed"])
            self.assertFalse(res["verified_output"])
            self.assertEqual(mock_objs["1D7"].Hvac_R6, 250.0)
            self.assertEqual(mock_objs["1D7"].Hvac_R8, 250.0)
            self.assertEqual(mock_objs["1D5"].Hvac_R10, 250.0)

        import win32api
        import win32event

        with (
            patch.object(win32event, "CreateMutex", return_value=12345),
            patch.object(win32event, "WaitForSingleObject", return_value=258),
            patch.object(win32api, "CloseHandle") as close_mock,
        ):
            with self.assertRaises(RuntimeError):
                with live_bridge.acquire_live_com_mutex(app_override=None):
                    pass
            close_mock.assert_called_once_with(12345)

    def test_cua_precheck_contract_and_report_validation(self) -> None:
        contract = cua_guard.build_cua_precheck_contract(333512, target_elevation_m=3.0)
        self.assertEqual(contract["ownership"], "coordinator_only")
        self.assertTrue(contract["session_policy"]["background_first"])
        self.assertTrue(contract["session_policy"]["mandatory_end_session"])

        ok = cua_guard.validate_cua_session_report(
            {
                "window_id": 333512,
                "background_mode": True,
                "session_ended": True,
                "unexpected_dialog": False,
                "presets_ok": True,
                "claimed_as_native_proof": False,
            }
        )
        self.assertTrue(ok["cua_precheck_passed"])
        with self.assertRaises(ValueError):
            cua_guard.validate_cua_session_report(
                {"background_mode": True, "session_ended": True, "unexpected_dialog": False, "presets_ok": True, "claimed_as_native_proof": True}
            )

    def test_all_6_fault_injections_and_baseline_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = ledger.run_fault_injection_suite(Path(tmp))
            self.assertTrue(report["all_passed"])
            self.assertEqual(report["execution_mode"], "simulated_host")
            self.assertFalse(report["deliverable_eligible"])
            self.assertEqual(report["fault_count"], 6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
