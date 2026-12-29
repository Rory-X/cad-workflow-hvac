"""No CAD, production grants, user samples, COM registration or desktop access."""
from copy import deepcopy
import os
from types import SimpleNamespace as NS
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cad_interfaces as ci
import cad_runtime as cr
import dwg_delivery as dwg
import native_acceptance as accept
import workspace_auth as auth
from t30_native import intent_registry


class Isolated(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, {}, clear=False))
        for key in list(os.environ):
            if key.startswith(("AUTOCAD_", "T20_", "T30_", "CAD_HVAC_")):
                del os.environ[key]


class Versions(Isolated):
    def setUp(self):
        super().setUp()
        self.hosts, self.tangents = [], []
        self.enterContext(patch.object(cr, "registry", return_value=(self.hosts, self.tangents)))
        self.enterContext(patch.object(cr, "_build", side_effect=lambda p: p.read_text()))
        self.enterContext(patch.object(cr, "_x64", return_value=True))
        self.machine = self.enterContext(patch.object(cr, "_machine", return_value="local-1"))

    def install(self, r="24.3", generations=("30V1",), product="ACAD-001:804", profile=None):
        root = self.root / ("CAD " + r)
        root.mkdir(exist_ok=True)
        for file in ("acad.exe", "accoreconsole.exe"):
            (root / file).write_text(r + ".100.0")
        profiles = []
        for generation in generations:
            h = cr.Hvac(self.root / generation, generation)
            if h not in self.tangents:
                self.tangents.append(h)
            name = profile or "THvac" + generation
            choice = cr.Runtime(cr.Installation(root, r, product), "build", "zh-CN", h, name)
            profiles.append(cr.Profile(name, (choice.modules,)))
            for f in list(choice.files())[2:]:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"synthetic")
        self.hosts.append(cr.Installation(root, r, product, tuple(profiles), True))
        return root

    def test_matrix_all_ten(self):
        for release, adapter in cr.HOSTS.items():
            for generation in cr.TANGENT:
                with self.subTest(release=release, generation=generation):
                    self.hosts.clear()
                    self.tangents.clear()
                    self.install(release, (generation,))
                    report, p, n = cr.discover()
                    self.assertEqual(p[0].adapter.year, adapter.year)
                    self.assertEqual(len(n), int(not (generation == "20V10" and release == "25.0")))
                    if n:
                        self.assertEqual(n[0].modules.name, f"sys{adapter.abi}x64")
                        self.assertEqual(n[0].interface.name, f"tch10_PipeBaseCom{adapter.abi}.dll")
                    self.assertFalse(report["verified"])
                    self.assertEqual(report["capabilities"]["linked_edit"], "unverified")

    def test_side_by_side_and_languages(self):
        self.install("24.0")
        root = self.install("24.3", product="ACAD-001:409")
        self.install("24.3")
        self.assertRaises(RuntimeError, cr.select)
        os.environ["AUTOCAD_YEAR"] = "2024"
        self.assertRaises(RuntimeError, cr.select)
        os.environ["AUTOCAD_LANGUAGE"] = "en-US"
        self.assertEqual(cr.select().language, "en-US")
        os.environ["AUTOCAD_INSTALL_ROOT"] = str(root)
        os.environ["AUTOCAD_EXE"] = str(self.hosts[0].root / "acad.exe")
        self.assertRaises(RuntimeError, cr.select)

    def test_multiple_profiles_and_generations(self):
        self.install(generations=("20V10", "30V1"))
        self.assertRaises(RuntimeError, cr.select, True)
        self.assertEqual(cr.select().adapter.year, 2024)
        os.environ["CAD_HVAC_VERSION"] = "T20"
        self.assertEqual(cr.select(True).profile, "THvac20V10")
        os.environ["CAD_HVAC_PROFILE"] = "THvac30V1"
        self.assertRaises(RuntimeError, cr.select, True)
        os.environ["CAD_HVAC_VERSION"] = "T30"
        os.environ["T30_INSTALL_ROOT"] = str(self.root / "20V10")
        self.assertRaises(RuntimeError, cr.select, True)

    def test_unrelated_profile_and_custom_choice(self):
        self.install(profile="Team A")
        self.assertRaises(RuntimeError, cr.select, True)
        os.environ["CAD_HVAC_PROFILE"] = "Team A"
        self.assertEqual(cr.select(True).profile, "Team A")
        h = self.hosts.pop()
        self.hosts.append(cr.Installation(h.root, h.release, h.product, (cr.Profile("Team A", ()),), True))
        self.assertRaises(RuntimeError, cr.select, True)

    def test_offline_unknown_and_missing(self):
        self.assertEqual(cr.discover()[0]["capabilities"]["offline"], "available")
        self.install("26.0", ())
        self.assertRaises(RuntimeError, cr.select)
        root = self.install(generations=())
        self.assertRaises(RuntimeError, cr.select, True)
        self.assertEqual(cr.select().acad.parent, root)
        (root / "accoreconsole.exe").write_text("25.0.1")
        self.assertRaises(RuntimeError, cr.select)
        (root / "accoreconsole.exe").unlink()
        self.assertRaises(RuntimeError, cr.select)

    def test_hardware_plugin_and_language_binding(self):
        self.install()
        selected = cr.select(True)
        original = selected.fingerprint()
        self.machine.return_value = "other"
        self.assertNotEqual(original, selected.fingerprint())
        self.machine.return_value = "local-1"
        selected.interface.write_bytes(b"changed")
        self.assertNotEqual(original, selected.fingerprint())
        selected.interface.unlink()
        self.assertRaises(RuntimeError, cr.select, True)
        self.assertEqual(cr.select().language, "zh-CN")

    def test_profile_conflict_and_non_matching_abi(self):
        self.install()
        c = cr.select(True)
        h = self.hosts.pop()
        self.hosts.append(cr.Installation(h.root, h.release, h.product,
                                         h.profiles + (cr.Profile("THvac30V1-copy",(c.modules,)),), True))
        self.assertRaises(RuntimeError, cr.select, True)
        os.environ["CAD_HVAC_PROFILE"] = "THvac30V1"
        self.assertEqual(cr.select(True).profile, "THvac30V1")
        self.assertEqual(cr.select(True).adapter.progid,"AutoCAD.Application.24.3")
        (c.modules / cr.ARX[0]).unlink()
        self.assertRaises(RuntimeError, cr.select, True)
        self.assertEqual(cr.select().adapter.abi,24)

    def test_plain_console_passes_the_selected_language_and_rechecks_identity(self):
        import cad_probe
        self.install(product="ACAD-001:409")
        choice = cr.select()
        synthetic = self.root / "test"
        synthetic.mkdir()
        (synthetic / "seed.dxf").touch()
        grant = NS(folder=synthetic,adapter=choice.console)
        self.enterContext(patch.object(cad_probe.subprocess, "CREATE_NO_WINDOW", 134217728, create=True))
        self.enterContext(patch.object(auth,"check_attempt"))
        self.enterContext(patch.object(cad_probe, "find_core", return_value=choice.console))
        runner = self.enterContext(patch.object(cad_probe.subprocess,"run",return_value=NS(returncode=0,stdout=b"ok")))
        cad_probe._console(grant, "seed.dxf", "synthetic", readonly=False)
        self.assertEqual(runner.call_args.args[0][-2:], ["/l","en-US"])
        self.assertEqual(runner.call_args.args[0][0],str(choice.console))
        self.assertEqual(runner.call_args.kwargs["creationflags"],134217728)

    def test_declared_abi(self):
        rows = []
        for name, guid in ci.INTERFACES.values():
            members = []
            for field, (number, vt) in ci.REQUIRED.items():
                for put in (False, True):
                    members.append(dict(name=field, dispid=number, flags=0, optional=0,
                                        invoke="INVOKE_PROPERTYPUT" if put else "INVOKE_PROPERTYGET",
                                        parameters=[dict(type=vt, flags=1)] if put else [],
                                        returns="VT_VOID" if put else vt))
            rows.append(dict(name=name, guid=guid, kind="TKIND_DISPATCH", members=members))
        ci.check_contract(rows)
        for field, value in (("dispid", 12), ("returns", "VT_UNKNOWN"), ("optional", 1)):
            changed = deepcopy(rows)
            changed[0]["members"][0][field] = value
            self.assertRaises(PermissionError, ci.check_contract, changed)
        rows[-1]["members"].pop()
        self.assertRaises(PermissionError, ci.check_contract, rows)


class Candidate(Isolated):
    def setUp(self):
        super().setUp()
        self.engine = self.root / "engine"
        self.engine.mkdir()
        self.project = self.root / "project"
        self.project.mkdir()
        self.enterContext(patch.object(auth, "ROOT", self.engine))
        self.enterContext(patch.object(auth, "STATE", self.engine / "state"))
        self.enterContext(patch.object(dwg, "BASE", self.engine))
        self.enterContext(patch.object(intent_registry, "BASE", self.engine))
        self.enterContext(patch.object(intent_registry, "DEFAULT_LIVE_REGISTRY_PATH", self.engine/"intent.json"))
        self.binding = self.enterContext(patch.object(cr, "binding", return_value="f"*64))
        adapter = self.root / "synthetic.exe"
        adapter.write_bytes(b"test")
        self.pending = auth.propose(adapter, project_root=self.project, project_session=True, allow_native_cad=True)
        self.source = self.project / "air.dwg"
        self.source.write_bytes(b"AC1032" + b"\0"*5 + bytes(range(256))*5)
        self.enterContext(patch.object(cr, "select", return_value=Mock(hvac=Mock(generation="30V1"))))
        self.data = dict(native={"1A": "TCH_DBHVACDUCT"}, xrefs=[], issues=[], reactors={}, blocks={}, layers=[])
        self.reader = self.enterContext(patch.object(dwg, "inventory", return_value=self.data))

    def activate(self):
        g = auth.consume(self.pending["request_id"])
        g.folder.mkdir(parents=True)
        (g.folder / "probe.dwg").write_bytes(b"synthetic")
        auth.finish(g, auth.digest(g.folder / "probe.dwg"))
        return g

    def test_requires_current_grant_and_bound_build(self):
        self.assertRaises(PermissionError, dwg.package, self.source)
        self.activate()
        self.binding.return_value = "a"*64
        self.assertRaises(PermissionError, dwg.package, self.source)
        self.assertRaises(PermissionError, auth.status)

    def test_independent_copy_and_external_deps(self):
        self.activate()
        ref = self.project / "ref" / "base.dwg"
        ref.parent.mkdir()
        ref.write_bytes(self.source.read_bytes() + b"ref")
        self.reader.side_effect = lambda path, _: dict(self.data, xrefs=["ref/base.dwg"]) if path == self.source else dict(self.data, native={})
        original = auth.digest(self.source)
        report = dwg.package(self.source, "30V1")
        self.assertFalse(report["deliverable_eligible"])
        self.assertEqual(report["status"], "awaiting_native_trial")
        dest = Path(report["main"])
        self.assertFalse(dest.samefile(self.source))
        self.assertEqual(auth.digest(dest), original)
        self.assertEqual(auth.digest(dest.parent/"ref/base.dwg"), auth.digest(ref))
        args = (report["job_id"], report["review_sha256"])
        dwg.reviewed(*args)
        self.assertFalse(dwg.status(args[0])["deliverable_eligible"])
        with dest.open("ab") as f:
            f.write(b"not the source")
        self.assertRaises(PermissionError, dwg.reviewed, *args)
        self.assertEqual(auth.digest(self.source), original)

    def test_unknown_or_flattened_input(self):
        self.activate()
        self.data["native"] = {}
        self.data["xrefs"] = ["../other.dwg", "missing.dwg"]
        report = dwg.package(self.source, "30V1")
        self.assertIn("source_has_no_detected_native_objects_possible_T3", report["issues"])
        self.assertIn("unresolved_or_unsafe_xref", report["issues"])
        self.reader.side_effect = RuntimeError()
        report = dwg.package(self.source, "30V1")
        self.assertIsNone(report["native_records"])
        self.assertFalse(report["deliverable_eligible"])
        self.assertIn("disk_inventory_unverified", report["issues"])

    def test_no_approval_replay_or_external_receipt(self):
        grant = self.activate()
        report = dwg.package(self.source, "30V1")
        job = report["job_id"]
        (self.engine / "runs" / job / "receipt.json").write_text('{"deliverable_eligible":true}')
        self.assertRaises(PermissionError, dwg.status, job)
        self.assertRaises(PermissionError, accept.verify, job, report["review_sha256"], 10, "", False, "", False)
        auth.revoke(grant.request_id)
        self.assertRaises(PermissionError, dwg.package, self.source)

    def test_generation_and_shared_directory(self):
        self.activate()
        self.assertIn("source_generation_unconfirmed", dwg.package(self.source)["issues"])
        self.assertIn("cross_generation_unverified", dwg.package(self.source,"20V10")["issues"])
        nested = self.project / "sheets" / "system.dwg"
        nested.parent.mkdir()
        nested.write_bytes(self.source.read_bytes())
        self.reader.side_effect = lambda p, _: dict(self.data, xrefs=["../air.dwg"]) if p == nested else dict(self.data, native={})
        report = dwg.package(nested, "30V1")
        self.assertEqual(set(report["files"]), {"air.dwg","sheets/system.dwg"})
        dwg.reviewed(report["job_id"], report["review_sha256"])

    def test_cycle_and_changed_reference(self):
        self.activate()
        ref = self.project/"other.dwg"
        ref.write_bytes(self.source.read_bytes())
        self.reader.side_effect = lambda p, _: dict(self.data, xrefs=["other.dwg"]) if p == self.source else dict(self.data, native={}, xrefs=["air.dwg"])
        self.assertIn("circular_xref",dwg.package(self.source,"30V1")["issues"])
        self.reader.side_effect = lambda p, _: dict(self.data, xrefs=["other.dwg"]) if p == self.source else dict(self.data, native={})
        rep = dwg.package(self.source,"30V1")
        ref.write_bytes(ref.read_bytes()+b"change")
        self.assertRaises(PermissionError,dwg.reviewed,rep["job_id"],rep["review_sha256"])

    def test_actual_trial_orchestration_on_synthetic_objects_only(self):
        grant = self.activate()
        self.data["native"] = {"1":"TCH_DBHVACDUCT","3":"TCH_HVACDIMENSION"}
        self.data["reactors"] = {"1":["3"],"3":["1"]}
        report = dwg.package(self.source,"30V1")
        job, plan, _, bundle = dwg.reviewed(report["job_id"],report["review_sha256"])
        case = Conservation()
        case.setUp()
        main = Path(report["main"])
        target = NS(ObjectName="TDbHvacDuct",Handle="1",Hvac_Runtime=1,Hvac_R2=500.,
                    OwnerID=17,Layer="A",Visible=True)
        layer = NS(Lock=False,LayerOn=True,Freeze=False)
        doc = NS(HandleToObject=lambda _:target,Layers=NS(Item=lambda _:layer),ModelSpace=NS(ObjectID=17))
        app = NS(Caption="AutoCAD synthetic",Preferences=NS(Profiles=NS(ActiveProfile="THvac30V1")))
        cr.select.return_value.profile="THvac30V1"
        live = accept.live
        self.enterContext(patch.object(live, "_enum_loaded_t30_arx",return_value=live.ESSENTIAL_ARX))
        opened = self.enterContext(patch.object(live,"open_isolated_copy",return_value=(doc,lambda:None,0)))
        self.enterContext(patch.object(live,"close_verified"))
        self.enterContext(patch.object(live,"wait_idle"))
        self.enterContext(patch.object(accept,"snapshot",side_effect=[
            case.before,case.before,case.changed,case.changed,case.before]))
        def save(_app, _doc, path, key, _stable):
            self.assertTrue(path.is_relative_to(job / "trial"))
            self.assertEqual(target.Hvac_R2, 501.)
            path.write_bytes(path.read_bytes()+b"simulation")
            return auth.digest(path)
        self.enterContext(patch.object(live,"save_and_confirm",side_effect=save))
        evidence = accept._trial(app, dict(pid=100,host_started=55),job,plan,grant,bundle,{})
        self.assertNotIn("deliverable_eligible",evidence)
        self.assertEqual([(c.args[1], c.kwargs["read_only"]) for c in opened.call_args_list],
                         [(main,True),(job/"trial"/main.name,False),(job/"trial"/main.name,True),(main,True)])
        self.assertEqual(auth.digest(main), auth.digest(self.source))
        self.assertFalse(dwg.status(report["job_id"])["deliverable_eligible"])

    def test_invalid_format_locked_and_outside(self):
        self.activate()
        outside = self.root / "outside.dwg"
        outside.write_bytes(self.source.read_bytes())
        self.assertRaises(PermissionError, dwg.package, outside)
        lock = self.source.with_suffix(".dwl2")
        lock.touch()
        self.assertRaises(PermissionError, dwg.package, self.source)
        lock.unlink()
        self.source.write_bytes(b"AC1027" + self.source.read_bytes()[6:])
        self.assertRaises(PermissionError, dwg.package, self.source)


class Conservation(unittest.TestCase):
    def setUp(self):
        self.before = dict(layers={"A": ["10", False]}, layouts={"F": "Model"}, blocks={"AA": "*Model_Space"},
                           xrefs=["a.dwg"], reactors={"1":["3"],"3":["1"]}, objects={
                               "1": dict(cls="TDbHvacDuct", layer="A", links={"Hvac_IdCNT1":"2"},
                                         fields=dict(Hvac_Runtime=1, Hvac_R27=600., Hvac_El=3000., Hvac_R2=500., Hvac_R3=200., Hvac_I0=0)),
                               "2": dict(cls="TDbHvacEquipment", links={"Hvac_IdCNT1":"1"}, fields=dict(Hvac_S5="FCU")),
                               "3": dict(cls="TDbHvacDimension", links={}, fields=dict(Hvac_S0="DV_WIDTH0×DV_HEIGH0|||",Hvac_S1="500×200|||"))})
        self.changed = deepcopy(self.before)
        self.changed["objects"]["1"]["fields"]["Hvac_R2"] += 1
        self.changed["objects"]["3"]["fields"]["Hvac_S1"] = "501×200|||"

    def test_exact_delta_and_non_authority(self):
        proof = accept.compare(self.before, self.before, self.changed, self.changed, "1")
        self.assertTrue(proof["linked_edit_verified"])
        self.assertNotIn("deliverable_eligible", proof)
        self.before["objects"]["2"]["links"].clear()
        self.changed["objects"]["2"]["links"].clear()
        self.assertFalse(accept.compare(self.before, self.before, self.changed, self.changed, "1")["linked_edit_verified"])

    def test_one_way_label_cannot_authorize_linkage(self):
        self.before["reactors"].pop("3")
        changed = deepcopy(self.before)
        changed["objects"]["1"]["fields"]["Hvac_R27"] = 601.
        proof = accept.compare(self.before, self.before, changed, changed, "1")
        self.assertFalse(proof["linked_edit_verified"])
        self.assertEqual(proof["field"], "Hvac_R27")

    def test_no_op_and_loss(self):
        for tamper in [
            lambda s: s["layers"].clear(), lambda s: s["layouts"].clear(),
            lambda s: s["blocks"].clear(), lambda s: s["xrefs"].clear(),
            lambda s: s["objects"]["1"]["links"].clear(),
            lambda s: s["objects"]["1"]["fields"].pop("Hvac_El"),
            lambda s: s["objects"]["1"]["fields"].pop("Hvac_R2"),
            lambda s: s["objects"]["2"]["fields"].pop("Hvac_S5"),
            lambda s: s["objects"]["2"].update(cls="AcDbProxyEntity"),
            lambda s: s["objects"]["3"]["fields"].update(Hvac_S1="500×200|||"),
            lambda s: s["reactors"].clear(),
        ]:
            broken = deepcopy(self.changed)
            tamper(broken)
            self.assertRaises(PermissionError, accept.compare, self.before, self.before, self.changed, broken, "1")
        self.assertRaises(PermissionError, accept.compare, self.before, self.before, self.before, self.before, "1")
