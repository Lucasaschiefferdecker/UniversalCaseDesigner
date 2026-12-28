"""0.27: nome do projeto e do arquivo, recentes com marca/modelo, pasta data, privacidade IPv6, referências."""

import json
import os
import tempfile
import unittest

import app_paths
from project import device_brands as db
from project.reveal import reveal_command, reveal_in_file_manager
from project.save_library import (
    PROJECT_EXT, SaveLibrary, project_file_name, project_file_stem, read_project_identity, unique_project_path,
)
from sharing import refnodes, winsetup
from sharing.errors import ShareError
from tests.test_service import ServiceCase


# ----------------------------------------------------------------------------------------------- nome do projeto

class ProjectNameTests(unittest.TestCase):
    def test_requirements_carry_the_project_name(self):
        r = db.validate_new_project_requirements("Samsung", "A06", 160, 75, 8, 0, project_name="  Capa   azul ")
        self.assertEqual(r["project_name"], "Capa azul")

    def test_requirements_without_name_keep_the_old_shape(self):
        r = db.validate_new_project_requirements("Samsung", "A06", 160, 75, 8)
        self.assertNotIn("project_name", r)

    def test_empty_or_long_name_is_refused(self):
        with self.assertRaises(ValueError):
            db.validate_new_project_requirements("Samsung", "A06", 160, 75, 8, 0, project_name="   ")
        with self.assertRaises(ValueError):
            db.validate_project_name("x" * (db.MAX_PROJECT_NAME_LENGTH + 1))


class FileNameTests(unittest.TestCase):
    def test_stem_is_project_dash_brand_model(self):
        self.assertEqual(project_file_stem("Capa azul", "Samsung", "A06"), "Capa azul - Samsung A06")
        self.assertEqual(project_file_name("Capa azul", "Samsung", "A06"), "Capa azul - Samsung A06" + PROJECT_EXT)

    def test_without_device_it_is_only_the_name(self):
        self.assertEqual(project_file_stem("Capa", "", ""), "Capa")

    def test_invalid_characters_are_replaced(self):
        stem = project_file_stem('Meu/Projeto?', "Redmi/Xiaomi", "Note: 12")
        for ch in '/\\?:<>|*"':
            self.assertNotIn(ch, stem)

    def test_unique_path_adds_a_counter(self):
        with tempfile.TemporaryDirectory() as d:
            first = unique_project_path(d, "Capa", "Apple", "iPhone 12")
            open(first, "w").close()
            second = unique_project_path(d, "Capa", "Apple", "iPhone 12")
            self.assertNotEqual(first, second)
            self.assertTrue(second.endswith("Capa - Apple iPhone 12 (2)" + PROJECT_EXT))


# ---------------------------------------------------------------------------------------- recentes (tela inicial)

class RecentProjectsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = SaveLibrary(os.path.join(self.tmp.name, "cfg"))
        self.lib.update_settings(default_save_dir=os.path.join(self.tmp.name, "proj"))

    def make(self, name, brand, model, folder=None):
        folder = folder or self.lib.default_save_dir()
        path = os.path.join(folder, project_file_name(name, brand, model))
        os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"name": name, "brand": brand, "model": model}, f)
        return path

    def test_recent_items_have_name_brand_model_folder_and_file_name(self):
        path = self.make("Capa azul", "Samsung", "A06")
        self.lib.register_save(path, "Capa azul", "Samsung", "A06")
        item = self.lib.recent_projects()[0]
        self.assertEqual((item["name"], item["brand"], item["model"]), ("Capa azul", "Samsung", "A06"))
        self.assertEqual(item["file_name"], "Capa azul - Samsung A06" + PROJECT_EXT)
        self.assertEqual(os.path.normcase(item["folder"]), os.path.normcase(os.path.dirname(path)))

    def test_old_index_without_brand_is_filled_from_the_file(self):
        path = self.make("Antiga", "Motorola", "G24")
        self.lib.register_save(path, "Antiga")                      # índice antigo: sem marca/modelo
        item = self.lib.recent_projects()[0]
        self.assertEqual((item["brand"], item["model"]), ("Motorola", "G24"))
        entry = self.lib._load_index()[0]
        self.assertEqual(entry["brand"], "Motorola")                # aprendido uma vez e guardado

    def test_files_found_only_in_the_default_folder_are_described_too(self):
        self.make("Solta", "LG", "K10")
        item = self.lib.recent_projects()[0]
        self.assertEqual((item["name"], item["brand"], item["model"]), ("Solta", "LG", "K10"))

    def test_read_identity_survives_garbage(self):
        p = os.path.join(self.tmp.name, "x.ucdproj")
        with open(p, "w") as f:
            f.write("não é json")
        self.assertEqual(read_project_identity(p), ("", "", ""))

    def test_default_dir_path_uses_the_device(self):
        path = self.lib.unique_path_in_default_dir("Capa", "Apple", "iPhone 12")
        self.assertTrue(os.path.basename(path).startswith("Capa - Apple iPhone 12"))


class RevealTests(unittest.TestCase):
    def test_commands_per_platform(self):
        self.assertEqual(reveal_command("C:/p/a.ucdproj", "win32")[0], "explorer")
        self.assertTrue(reveal_command("C:/p/a.ucdproj", "win32")[1].startswith("/select,"))
        self.assertEqual(reveal_command("/p/a.ucdproj", "darwin")[:2], ["open", "-R"])
        self.assertEqual(reveal_command("/p/a.ucdproj", "linux")[0], "xdg-open")

    def test_runner_is_called_and_errors_are_swallowed(self):
        calls = []
        self.assertTrue(reveal_in_file_manager("/p/a.ucdproj", "linux", runner=calls.append))
        self.assertEqual(len(calls), 1)

        def boom(_cmd):
            raise OSError("sem explorador")
        self.assertFalse(reveal_in_file_manager("/p/a.ucdproj", "linux", runner=boom))


# ---------------------------------------------------------------------------------------------------- pasta data

class DataFolderTests(unittest.TestCase):
    def test_migrate_moves_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = os.path.join(d, "old"), os.path.join(d, "data", "p2p")
            os.makedirs(old)
            os.makedirs(new)
            for name, text in (("a.json", "antigo"), ("b.json", "antigo")):
                with open(os.path.join(old, name), "w") as f:
                    f.write(text)
            with open(os.path.join(new, "a.json"), "w") as f:
                f.write("novo")
            moved = app_paths.migrate_legacy_dir(old, new)
            self.assertEqual(moved, 1)
            self.assertEqual(open(os.path.join(new, "a.json")).read(), "novo")
            self.assertTrue(os.path.exists(os.path.join(new, "b.json")))
            self.assertFalse(os.path.exists(os.path.join(old, "b.json")))     # MOVIDO, não copiado

    def test_use_data_temp_points_tempfile_inside_data(self):
        with tempfile.TemporaryDirectory() as root:
            original_root, original_temp = app_paths.app_root_dir, tempfile.tempdir
            app_paths.app_root_dir = lambda: root
            try:
                used = app_paths.use_data_temp()
                self.assertEqual(os.path.normcase(used), os.path.normcase(os.path.join(root, "data", "temp")))
                fd, path = tempfile.mkstemp()
                os.close(fd)
                self.assertTrue(os.path.normcase(path).startswith(os.path.normcase(used)))
            finally:
                app_paths.app_root_dir = original_root
                tempfile.tempdir = original_temp

    def test_p2p_default_dir_is_inside_data_and_recreated_after_a_reset(self):
        from sharing import service
        with tempfile.TemporaryDirectory() as root:
            original = app_paths.app_root_dir
            app_paths.app_root_dir = lambda: root
            legacy = service.legacy_config_dir
            service.legacy_config_dir = lambda: os.path.join(root, "nao_existe")
            try:
                first = service.default_config_dir()
                self.assertEqual(os.path.normcase(first), os.path.normcase(os.path.join(root, "data", "p2p")))
                import shutil
                shutil.rmtree(os.path.join(root, "data"))               # "apagar data" = estado de fábrica
                self.assertTrue(os.path.isdir(service.default_config_dir()))
            finally:
                app_paths.app_root_dir = original
                service.legacy_config_dir = legacy

    def test_server_defaults_live_under_data(self):
        from sharing.headless import SCHEMA
        self.assertEqual(SCHEMA["data_dir"][1], "data/server")
        self.assertTrue(SCHEMA["logging"]["file"][1].startswith("data/"))


# ----------------------------------------------------------------------------------- privacidade IPv6 / administrador

class Ipv6PrivacyTests(unittest.TestCase):
    EN = ("Temporary Address Parameters\n---------------------------------------------\n"
          "Use Temporary Addresses             : {}\nDuplicate Address Detection Attempts: 3\n")

    def test_parse_states(self):
        self.assertFalse(winsetup.parse_ipv6_privacy_output(self.EN.format("enabled")))
        self.assertTrue(winsetup.parse_ipv6_privacy_output(self.EN.format("disabled")))
        self.assertTrue(winsetup.parse_ipv6_privacy_output("Usar Endereços Temporários : desabilitado"))
        self.assertFalse(winsetup.parse_ipv6_privacy_output("Usar Endereços Temporários : habilitado"))
        self.assertIsNone(winsetup.parse_ipv6_privacy_output("lixo"))

    def test_command_is_the_one_the_user_asked_for(self):
        self.assertEqual(" ".join(winsetup.IPV6_PRIVACY_COMMAND), "netsh interface ipv6 set privacy state=disabled")
        self.assertEqual(winsetup.IPV6_PRIVACY_TEXT, "netsh interface ipv6 set privacy state=disabled")

    def test_question_text_lists_the_changes_and_the_command(self):
        text = winsetup.admin_preconfig_text(winsetup.preconfig_changes(autostart=True))
        self.assertIn("Deseja permitir execução administrativa para pré-configuração do servidor e rede P2P?", text)
        self.assertIn("netsh interface ipv6 set privacy state=disabled", text)
        self.assertIn("Firewall", text)
        self.assertIn("Agendador de Tarefas", text)

    def test_elevated_firewall_helper_also_runs_the_ipv6_command(self):
        ran = []
        self.assertEqual(winsetup.run_elevated_firewall_helper(run=lambda c: ran.append(c) or 0, programs=["p.exe"]), 0)
        self.assertEqual(ran[-1], winsetup.IPV6_PRIVACY_COMMAND)

    def test_ipv6_failure_does_not_fail_the_firewall_step(self):
        def run(c):
            return 1 if c == winsetup.IPV6_PRIVACY_COMMAND else 0
        self.assertEqual(winsetup.run_elevated_firewall_helper(run=run, programs=["p.exe"]), 0)

    def test_windows_integration_applies_directly_when_admin_else_elevates(self):
        ran, elevated = [], []
        direct = winsetup.WindowsIntegration(run=lambda c: ran.append(c) or 0, admin_check=lambda: True,
                                             elevate=lambda a: elevated.append(a) or 0)
        self.assertTrue(direct.configure_ipv6_privacy().ok)
        self.assertEqual(ran, [winsetup.IPV6_PRIVACY_COMMAND])
        self.assertEqual(elevated, [])
        ask = winsetup.WindowsIntegration(run=lambda c: 0, admin_check=lambda: False,
                                          elevate=lambda a: elevated.append(a) or 0)
        self.assertTrue(ask.configure_ipv6_privacy().ok)
        self.assertIn(winsetup.ELEVATED_IPV6_FLAG, elevated[0])

    def test_refused_uac_is_reported_as_cancelled(self):
        def refuse(_args):
            raise PermissionError("recusado")
        res = winsetup.WindowsIntegration(admin_check=lambda: False, elevate=refuse).configure_ipv6_privacy()
        self.assertFalse(res.ok)
        self.assertTrue(res.cancelled)

    def test_state_query_uses_the_capture(self):
        win = winsetup.WindowsIntegration(capture=lambda c: (0, self.EN.format("enabled")))
        self.assertFalse(win.ipv6_privacy_disabled())
        win = winsetup.WindowsIntegration(capture=lambda c: (1, ""))
        self.assertIsNone(win.ipv6_privacy_disabled())


class FakeWindows:
    needs_admin = True
    supports_autostart = True
    manages_ipv6_privacy = True

    def __init__(self, privacy_disabled=False, ipv6_ok=True):
        self.privacy_disabled = privacy_disabled
        self.ipv6_ok = ipv6_ok
        self.firewall_calls = self.ipv6_calls = 0

    def ipv6_privacy_disabled(self):
        return self.privacy_disabled

    def configure_firewall(self):
        self.firewall_calls += 1
        self.privacy_disabled = True            # o auxiliar elevado também desliga a privacidade
        return winsetup.SetupResult(True)

    def configure_ipv6_privacy(self):
        self.ipv6_calls += 1
        if not self.ipv6_ok:
            return winsetup.SetupResult(False, "recusado", cancelled=True)
        self.privacy_disabled = True
        return winsetup.SetupResult(True)

    def register_autostart(self):
        return winsetup.SetupResult(True)

    def unregister_autostart(self):
        return winsetup.SetupResult(True)


class ServiceAdminPreconfigTests(ServiceCase):
    def test_first_run_lists_firewall_ipv6_and_autostart_and_uses_one_uac(self):
        system = FakeWindows()
        svc = self.service(system=system)
        changes = svc.pending_system_changes()
        self.assertEqual(len(changes), 3)
        self.assertIn("netsh interface ipv6 set privacy state=disabled", svc.admin_preconfig_text())
        svc.prepare_system_integration()
        self.assertEqual((system.firewall_calls, system.ipv6_calls), (1, 0))   # um só pedido (firewall + IPv6)
        self.assertEqual(svc.pending_system_changes(), [])

    def test_windows_turning_privacy_back_on_asks_only_for_the_command(self):
        system = FakeWindows()
        svc = self.service(system=system)
        svc.prepare_system_integration()
        system.privacy_disabled = False                      # desligou e religou: o Windows religou os temporários
        changes = svc.pending_system_changes()
        self.assertEqual(len(changes), 1)
        self.assertIn("netsh interface ipv6 set privacy state=disabled", changes[0])
        svc.prepare_system_integration()
        self.assertEqual((system.firewall_calls, system.ipv6_calls), (1, 1))
        self.assertTrue(system.privacy_disabled)

    def test_nothing_pending_means_no_uac(self):
        system = FakeWindows(privacy_disabled=True)
        svc = self.service(system=system)
        svc.prepare_system_integration()
        system.firewall_calls = 0
        self.assertEqual(svc.pending_system_changes(), [])
        svc.prepare_system_integration()
        self.assertEqual((system.firewall_calls, system.ipv6_calls), (0, 0))

    def test_refusing_only_the_ipv6_command_does_not_block_the_network(self):
        system = FakeWindows(ipv6_ok=False)
        svc = self.service(system=system)
        svc.prepare_system_integration()
        system.privacy_disabled = False
        svc.prepare_system_integration()                     # não levanta
        self.assertFalse(system.privacy_disabled)

    def test_answer_is_remembered(self):
        svc = self.service(system=FakeWindows())
        svc.set_admin_preconfig_answer(False)
        self.assertTrue(svc.settings.admin_preconfig_declined)
        self.assertFalse(svc.settings.admin_preconfig_accepted)
        svc.set_admin_preconfig_answer(True)
        self.assertTrue(svc.settings.admin_preconfig_accepted)
        self.assertFalse(svc.settings.admin_preconfig_declined)


# ------------------------------------------------------------------------------------------------ nós de referência

class AddReferenceTests(unittest.TestCase):
    NID = "cd" * 32

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "reference_nodes.json")

    def test_creates_the_file_and_saves_a_seed_with_note(self):
        entry = refnodes.add_reference(self.path, refnodes.KIND_SEED, f"ucd://no.duckdns.org:47778/{self.NID}", "Meu nó")
        self.assertEqual(entry[1:], ("no.duckdns.org", 47778, "Meu nó"))
        loaded = refnodes.load_reference_nodes(self.path)
        self.assertEqual(len(loaded.seeds), 1)
        self.assertEqual(loaded.errors, [])

    def test_bootstrap_and_comments_are_kept(self):
        refnodes.add_reference(self.path, refnodes.KIND_BOOTSTRAP, "boot.duckdns.org:47778")
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("_comentario", data)
        self.assertEqual(data["bootstrap"], ["boot.duckdns.org:47778"])

    def test_duplicates_and_invalid_are_refused_without_touching_the_file(self):
        refnodes.add_reference(self.path, refnodes.KIND_BOOTSTRAP, "boot.duckdns.org:47778")
        before = open(self.path, "rb").read()
        for kind, text in ((refnodes.KIND_BOOTSTRAP, "boot.duckdns.org:47778"), (refnodes.KIND_SEED, "lixo"),
                           (refnodes.KIND_BOOTSTRAP, "")):
            with self.assertRaises(ValueError):
                refnodes.add_reference(self.path, kind, text)
        self.assertEqual(open(self.path, "rb").read(), before)

    def test_malformed_file_is_never_overwritten(self):
        with open(self.path, "w") as f:
            f.write("{ quebrado")
        with self.assertRaises(ValueError):
            refnodes.add_reference(self.path, refnodes.KIND_BOOTSTRAP, "boot.duckdns.org:47778")
        self.assertEqual(open(self.path).read(), "{ quebrado")


class ServiceAddReferenceTests(ServiceCase):
    def test_service_adds_reloads_and_reports_errors(self):
        svc = self.service()
        svc.reference_file = os.path.join(svc.config_dir, "reference_nodes.json")
        info = svc.add_reference(refnodes.KIND_BOOTSTRAP, "boot.duckdns.org:47778")
        self.assertEqual(info["bootstrap"], [("boot.duckdns.org", 47778)])
        with self.assertRaises(ShareError):
            svc.add_reference(refnodes.KIND_BOOTSTRAP, "boot.duckdns.org:47778")


if __name__ == "__main__":
    unittest.main()
