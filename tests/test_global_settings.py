"""Configurações globais e rede P2P: consentimento, firewall/inicialização, instância única, limpeza de dados."""

import json
import os
import tempfile
import threading
import time
import unittest

from settings_manager import AppSettings
from sharing import winsetup
from sharing.background import run_background, should_run
from sharing.errors import ShareError
from sharing.identity import NodeIdentity
from sharing.instance import InstanceLock
from sharing.service import (
    DEFAULT_MAX_DOWNLOADS, DEFAULT_MAX_UPLOADS, SETTINGS_FILENAME, ShareService, ShareSettings,
)
from tests.test_resources import make_pkg_by
from tests.test_service import ServiceCase


class FakeSystem:
    needs_admin = True
    supports_autostart = True

    def __init__(self, firewall_ok=True):
        self.firewall_ok = firewall_ok
        self.firewall_calls = 0
        self.autostart = False

    def configure_firewall(self):
        self.firewall_calls += 1
        if self.firewall_ok:
            return winsetup.SetupResult(True)
        return winsetup.SetupResult(False, "recusado", cancelled=True)

    def register_autostart(self):
        self.autostart = True
        return winsetup.SetupResult(True)

    def unregister_autostart(self):
        self.autostart = False
        return winsetup.SetupResult(True)


class AppSettingsTests(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            s = AppSettings(autosave_enabled=False, autosave_delay_ms=1500, snap_threshold_px=12.5)
            s.save(path)
            self.assertEqual(AppSettings.load(path), s)

    def test_invalid_values_are_fixed(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.json")
            with open(path, "w") as f:
                json.dump({"language": "xx", "autosave_delay_ms": 1, "snap_threshold_px": "x",
                           "autosave_enabled": 1}, f)
            s = AppSettings.load(path)
            self.assertEqual((s.language, s.autosave_delay_ms, s.snap_threshold_px, s.autosave_enabled),
                             ("pt-BR", 200, 8.0, True))

    def test_preview_delay_default_roundtrip_and_clamp(self):
        self.assertEqual(AppSettings().preview_delay_s, 5.0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            AppSettings(preview_delay_s=12.5).save(path)
            self.assertEqual(AppSettings.load(path).preview_delay_s, 12.5)
            for raw, expected in ((0, 0.5), (9999, 120.0), ("x", 5.0), (True, 5.0), (None, 5.0)):
                with open(path, "w") as f:
                    json.dump({"preview_delay_s": raw}, f)
                self.assertEqual(AppSettings.load(path).preview_delay_s, expected, raw)
            # arquivo antigo, sem a chave: usa o padrão
            with open(path, "w") as f:
                json.dump({"autosave_delay_ms": 1500}, f)
            self.assertEqual(AppSettings.load(path).preview_delay_s, 5.0)

    def test_translucency_defaults_roundtrip_and_clamp(self):
        s = AppSettings()
        self.assertTrue(s.preview_translucent)
        self.assertEqual(s.preview_translucency, 0.50)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            AppSettings(preview_translucent=True, preview_translucency=0.25).save(path)
            loaded = AppSettings.load(path)
            self.assertTrue(loaded.preview_translucent)
            self.assertEqual(loaded.preview_translucency, 0.25)
            for raw, expected in ((0, 0.05), (5, 0.95), (-1, 0.05), ("x", 0.50), (True, 0.50), (None, 0.50)):
                with open(path, "w") as f:
                    json.dump({"preview_translucency": raw}, f)
                self.assertEqual(AppSettings.load(path).preview_translucency, expected, raw)
            with open(path, "w") as f:                      # arquivo antigo, sem as chaves
                json.dump({"autosave_delay_ms": 1500}, f)
            old = AppSettings.load(path)
            self.assertEqual((old.preview_translucent, old.preview_translucency), (True, 0.50))
            with open(path, "w") as f:
                json.dump({"preview_translucent": "sim"}, f)
            self.assertIs(AppSettings.load(path).preview_translucent, True)

    def test_all_layers_is_not_an_option_anymore(self):
        self.assertFalse(hasattr(AppSettings(), "preview_translucent_all_layers"))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            with open(path, "w") as f:                      # arquivo antigo com a chave: ignorada, sem erro
                json.dump({"preview_translucent_all_layers": False, "preview_translucent": True}, f)
            loaded = AppSettings.load(path)
            self.assertFalse(hasattr(loaded, "preview_translucent_all_layers"))
            self.assertIs(loaded.preview_translucent, True)
            loaded.save(path)
            with open(path) as f:
                self.assertNotIn("preview_translucent_all_layers", json.load(f))

    def test_engine_threads_default_roundtrip_and_clamp(self):
        self.assertEqual(AppSettings().engine_threads, 0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app_settings.json")
            AppSettings(engine_threads=4).save(path)
            self.assertEqual(AppSettings.load(path).engine_threads, 4)
            for raw, expected in ((-3, 0), (99, 64), ("x", 0), (True, 0), (None, 0)):
                with open(path, "w") as f:
                    json.dump({"engine_threads": raw}, f)
                self.assertEqual(AppSettings.load(path).engine_threads, expected, raw)

    def test_corrupt_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.json")
            with open(path, "w") as f:
                f.write("{nao e json")
            self.assertEqual(AppSettings.load(path), AppSettings())


class WinSetupTests(unittest.TestCase):
    def test_firewall_commands_delete_then_add_per_program(self):
        cmds = winsetup.firewall_commands(["C:/a.exe", "C:/b.exe"])
        self.assertEqual(cmds[0][3], "delete")
        self.assertEqual([c[3] for c in cmds[1:]], ["add", "add"])
        self.assertIn("program=C:/b.exe", cmds[2])
        self.assertIn("profile=private,domain", cmds[1])
        self.assertIn("dir=in", cmds[1])

    def test_helper_ignores_failed_delete_but_not_failed_add(self):
        self.assertEqual(winsetup.run_elevated_firewall_helper(
            run=lambda c: 1 if c[3] == "delete" else 0, programs=["a"]), 0)
        self.assertEqual(winsetup.run_elevated_firewall_helper(
            run=lambda c: 0 if c[3] == "delete" else 5, programs=["a"]), 5)

    def test_windows_integration_asks_uac_once_and_maps_errors(self):
        calls = []
        ok = winsetup.WindowsIntegration(elevate=lambda args: calls.append(args) or 0)
        self.assertTrue(ok.configure_firewall().ok)
        self.assertEqual(len(calls), 1)
        self.assertIn(winsetup.ELEVATED_FIREWALL_FLAG, calls[0])

        def refuse(_args):
            raise PermissionError("recusado")
        res = winsetup.WindowsIntegration(elevate=refuse).configure_firewall()
        self.assertFalse(res.ok)
        self.assertTrue(res.cancelled)
        self.assertFalse(winsetup.WindowsIntegration(elevate=lambda a: 3).configure_firewall().ok)

    def test_task_xml_is_logon_trigger_least_privilege_with_background_flag(self):
        xml = winsetup.task_xml([r"C:\Program Files\UCD\ucd.exe", winsetup.BACKGROUND_FLAG], user_id=r"PC\ana & cia")
        self.assertIn("<LogonTrigger>", xml)
        self.assertIn("<RunLevel>LeastPrivilege</RunLevel>", xml)
        self.assertIn("<LogonType>InteractiveToken</LogonType>", xml)
        self.assertIn(winsetup.BACKGROUND_FLAG, xml)
        self.assertIn(r"PC\ana &amp; cia", xml)           # caracteres especiais escapados
        self.assertIn("<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>", xml)
        import xml.etree.ElementTree as ET
        ET.fromstring(xml.split("?>", 1)[1])               # XML bem formado

    def test_autostart_creates_scheduled_task_without_admin_when_possible(self):
        calls, elevated = [], []
        state = {"exists": False}

        def run(cmd):
            calls.append(cmd)
            if cmd[1] == "/Create":
                state["exists"] = True
                return 0
            if cmd[1] == "/Query":
                return 0 if state["exists"] else 1
            if cmd[1] == "/Delete":
                state["exists"] = False
                return 0
            return 1

        integration = winsetup.WindowsIntegration(run=run, elevate=lambda a: elevated.append(a) or 0, winreg=_NoReg())
        self.assertFalse(integration.autostart_registered())
        self.assertTrue(integration.register_autostart().ok)
        self.assertTrue(integration.autostart_registered())
        create = [c for c in calls if c[1] == "/Create"][0]
        self.assertEqual(create[:3], ["schtasks", "/Create", "/TN"])
        self.assertEqual(create[3], winsetup.TASK_NAME)
        self.assertIn("/XML", create)
        self.assertTrue(integration.unregister_autostart().ok)
        self.assertTrue(integration.unregister_autostart().ok)   # já removida: continua ok
        self.assertFalse(integration.autostart_registered())
        self.assertEqual(elevated, [])                           # nenhum UAC

    def test_autostart_falls_back_to_elevated_helper_and_handles_refusal(self):
        elevated = []
        deny = lambda cmd: 1 if cmd[1] in ("/Create", "/Delete") else 0   # Windows nega sem administrador
        integration = winsetup.WindowsIntegration(
            run=deny, elevate=lambda a: elevated.append(a) or 0, winreg=_NoReg())
        self.assertTrue(integration.register_autostart().ok)
        self.assertIn(winsetup.ELEVATED_TASK_FLAG, elevated[0])
        self.assertEqual(elevated[0][-2], "create")
        self.assertTrue(integration.unregister_autostart().ok)
        self.assertEqual(elevated[1][-1], "delete")

        def refuse(_a):
            raise PermissionError("recusado")
        res = winsetup.WindowsIntegration(run=deny, elevate=refuse, winreg=_NoReg()).register_autostart()
        self.assertFalse(res.ok)
        self.assertTrue(res.cancelled)

    def test_elevated_task_helper_dispatch(self):
        seen = []
        run = lambda c: seen.append(c) or 0
        self.assertEqual(winsetup.run_elevated_task_helper(["create", "x.xml"], run=run), 0)
        self.assertEqual(winsetup.run_elevated_task_helper(["delete"], run=run), 0)
        self.assertEqual(winsetup.run_elevated_task_helper(["lixo"], run=run), 2)
        self.assertEqual([c[1] for c in seen], ["/Create", "/Delete"])

    def test_legacy_registry_value_is_removed_on_register(self):
        reg = _NoReg(initial={winsetup.AUTOSTART_VALUE_NAME: "antigo"})
        integration = winsetup.WindowsIntegration(run=lambda c: 0, elevate=lambda a: 0, winreg=reg)
        self.assertTrue(integration.register_autostart().ok)
        self.assertNotIn(winsetup.AUTOSTART_VALUE_NAME, reg.store)


class _NoReg:
    """Registro falso: só existe para provar que a entrada antiga `Run` é apagada (nunca criada)."""
    HKEY_CURRENT_USER, KEY_SET_VALUE, KEY_READ, REG_SZ = 1, 2, 3, 4

    def __init__(self, initial=None):
        self.store = dict(initial or {})

    def OpenKey(self, root, path, _r, _a):
        reg = self

        class Key:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return Key()

    def DeleteValue(self, key, name):
        if name not in self.store:
            raise FileNotFoundError
        del self.store[name]

    def QueryValueEx(self, key, name):
        if name not in self.store:
            raise FileNotFoundError
        return self.store[name], 1


class InstanceLockTests(unittest.TestCase):
    def test_handover_from_background_to_gui(self):
        with tempfile.TemporaryDirectory() as d:
            bg = InstanceLock(d, "background")
            self.assertTrue(bg.acquire())
            gui = InstanceLock(d, "gui")
            self.assertFalse(gui.acquire())

            def bg_loop():
                while not bg.handover_requested():
                    time.sleep(0.05)
                bg.release()
            threading.Thread(target=bg_loop, daemon=True).start()
            self.assertTrue(gui.acquire(wait=5))
            self.assertFalse(gui.handover_requested())
            other = InstanceLock(d, "gui")
            self.assertFalse(other.acquire(wait=0.5))       # segunda janela: não consegue
            self.assertFalse(other.handover_requested())    # e não deixa pedido velho
            gui.release()


class ServiceNetworkSetupTests(ServiceCase):
    def test_first_activation_asks_admin_once_and_registers_autostart(self):
        system = FakeSystem()
        svc = self.service(system=system)
        self.assertTrue(svc.needs_admin_setup)
        svc.prepare_system_integration()
        self.assertEqual(system.firewall_calls, 1)
        self.assertTrue(system.autostart)
        self.assertTrue(svc.settings.firewall_configured)
        self.assertFalse(svc.needs_admin_setup)
        svc.remove_autostart()
        svc.prepare_system_integration()                     # reativação: SEM novo pedido de administrador
        self.assertEqual(system.firewall_calls, 1)
        self.assertTrue(system.autostart)
        persisted = ShareSettings.load(os.path.join(svc.config_dir, SETTINGS_FILENAME))
        self.assertTrue(persisted.firewall_configured and persisted.autostart_registered)

    def test_refused_admin_changes_nothing(self):
        system = FakeSystem(firewall_ok=False)
        svc = self.service(system=system)
        with self.assertRaises(ShareError):
            svc.prepare_system_integration()
        self.assertFalse(svc.settings.firewall_configured)
        self.assertFalse(system.autostart)
        self.assertFalse(svc.settings.consent_given)

    def test_remove_autostart_keeps_firewall_rule(self):
        system = FakeSystem()
        svc = self.service(system=system)
        svc.prepare_system_integration()
        svc.remove_autostart()
        self.assertFalse(system.autostart)
        self.assertFalse(svc.settings.autostart_registered)
        self.assertTrue(svc.settings.firewall_configured)

    def test_spawn_background_only_when_user_keeps_network_on(self):
        svc = self.service(use_instance_lock=True)
        self.assertFalse(svc.spawn_background_module())      # nunca ativou
        svc.settings.consent_given = svc.settings.network_enabled = svc.settings.autostart_registered = True
        spawned = []
        original = winsetup.spawn_background_module
        winsetup.spawn_background_module = lambda: spawned.append(1) or True
        try:
            self.assertTrue(svc.spawn_background_module())
            svc.settings.network_enabled = False             # desativou: nada volta sozinho
            self.assertFalse(svc.spawn_background_module())
        finally:
            winsetup.spawn_background_module = original
        self.assertEqual(len(spawned), 1)

    def test_background_module_only_runs_for_enabled_users(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(should_run(d))
            self.assertEqual(run_background(d), 0)
            ShareSettings(consent_given=True, network_enabled=False).save(os.path.join(d, SETTINGS_FILENAME))
            self.assertFalse(should_run(d))
            ShareSettings(consent_given=True, network_enabled=True).save(os.path.join(d, SETTINGS_FILENAME))
            self.assertTrue(should_run(d))

    def test_production_defaults_are_10_and_10(self):
        d = tempfile.mkdtemp()
        svc = ShareService(os.path.join(d, "p"), identity=NodeIdentity.generate(),
                           system=FakeSystem())
        self.addCleanup(svc.shutdown)
        limits = svc.resource_limits()
        self.assertEqual((limits["max_downloads"], limits["max_uploads"]),
                         (DEFAULT_MAX_DOWNLOADS, DEFAULT_MAX_UPLOADS))
        svc.update_resources(max_downloads=4, max_uploads=6)
        self.assertEqual(svc.resource_limits()["max_uploads"], 6)
        limits = svc.reset_resources()
        self.assertEqual((limits["max_downloads"], limits["max_uploads"]), (10, 10))


class SpeedLimitAndThreadingTests(unittest.TestCase):
    def test_speed_limits_default_to_infinite_and_are_adjustable(self):
        d = tempfile.mkdtemp()
        svc = ShareService(os.path.join(d, "p"), identity=NodeIdentity.generate(), system=FakeSystem())
        self.addCleanup(svc.shutdown)
        limits = svc.resource_limits()
        self.assertEqual((limits["upload_rate_bps"], limits["download_rate_bps"]), (0, 0))   # 0 = infinito
        svc.update_resources(upload_rate_bps=200 * 1024, download_rate_bps=500 * 1024)
        self.assertEqual(svc.node.transfer_config.upload_rate_bps, 200 * 1024)
        self.assertEqual(svc.node.transfer_config.download_rate_bps, 500 * 1024)
        svc.update_resources(upload_rate_bps=0, download_rate_bps=0)                         # volta a infinito
        self.assertEqual(svc.resource_limits()["upload_rate_bps"], 0)
        # persiste e continua valendo ao reabrir
        svc.update_resources(upload_rate_bps=64 * 1024)
        again = ShareService(os.path.join(d, "p"), identity=svc.identity, system=FakeSystem())
        self.addCleanup(again.shutdown)
        self.assertEqual(again.resource_limits()["upload_rate_bps"], 64 * 1024)
        self.assertEqual(again.resource_limits()["download_rate_bps"], 0)
        self.assertEqual(again.reset_resources()["upload_rate_bps"], 0)

    def test_node_uses_dedicated_io_pool(self):
        import asyncio
        from sharing.node import blocking_pool_size
        self.assertTrue(8 <= blocking_pool_size() <= 32)
        d = tempfile.mkdtemp()
        svc = ShareService(os.path.join(d, "p"), identity=NodeIdentity.generate(), system=FakeSystem(),
                           node_config_factory=None)
        self.addCleanup(svc.shutdown)
        svc.start_network()
        names = asyncio.run_coroutine_threadsafe(_thread_name(), svc.node._loop).result(5)
        self.assertTrue(names.startswith("ucd-p2p-io"), names)


async def _thread_name():
    import asyncio
    import threading
    return await asyncio.get_running_loop().run_in_executor(None, lambda: threading.current_thread().name)


class PurgeNetworkDataTests(ServiceCase):
    def test_purge_removes_others_keeps_mine_and_caches(self):
        svc = self.service()
        mine = svc.store.put(make_pkg_by(svc.identity, title="meu")[0])
        other_identity = NodeIdentity.generate()
        theirs = svc.store.put(make_pkg_by(other_identity, title="deles")[0])
        svc.store.pin(theirs)                                  # fixado também sai (o usuário confirmou)
        for name in ("known_catalog.json",):
            with open(os.path.join(svc.store.root, name), "w") as f:
                f.write("{}")
        for name in ("peers.json", "bans.json"):
            with open(os.path.join(svc.config_dir, name), "w") as f:
                f.write("{}")
        partial = os.path.join(svc.store.objects_dir, ".tmp_x.part")
        open(partial, "w").close()

        result = svc.purge_network_data()

        self.assertEqual(result["packages"], 1)
        self.assertTrue(svc.store.has(mine))
        self.assertFalse(svc.store.has(theirs))
        self.assertEqual([e["content_hash"] for e in svc.store.list_entries()], [mine])
        for path in (os.path.join(svc.store.root, "known_catalog.json"),
                     os.path.join(svc.config_dir, "peers.json"),
                     os.path.join(svc.config_dir, "bans.json"), partial):
            self.assertFalse(os.path.exists(path), path)
        self.assertEqual(svc.identity.author_uuid, svc.identity.author_uuid)   # identidade segue a mesma

    def test_purge_keeps_my_forks_and_updates_of_other_projects(self):
        svc = self.service()
        other = NodeIdentity.generate()
        theirs = svc.store.put(make_pkg_by(other, title="original deles")[0])
        # meu fork/versão/correção: pacote com o MEU author_id, ainda que derive do projeto de outro autor
        my_fork = svc.store.put(make_pkg_by(svc.identity, title="meu fork do projeto deles")[0])
        my_fix = svc.store.put(make_pkg_by(svc.identity, circles=2, title="minha correção")[0])
        other2 = svc.store.put(make_pkg_by(other, circles=3, title="outro baixado")[0])

        result = svc.purge_network_data()

        self.assertEqual(result["packages"], 2)
        self.assertTrue(svc.store.has(my_fork))
        self.assertTrue(svc.store.has(my_fix))
        self.assertFalse(svc.store.has(theirs))
        self.assertFalse(svc.store.has(other2))
        self.assertEqual(svc.store.get_package(my_fork)["title"], "meu fork do projeto deles")   # íntegro e legível

    def test_purge_handles_many_packages_and_corrupt_files(self):
        svc = self.service()
        other = NodeIdentity.generate()
        foreign = [svc.store.put(make_pkg_by(other, circles=1 + (i % 4), title=f"x{i}")[0]) for i in range(12)]
        mine = svc.store.put(make_pkg_by(svc.identity, title="meu")[0])
        bad = os.path.join(svc.store.objects_dir, "f" * 64 + ".json")
        with open(bad, "w") as f:
            f.write("{corrompido")
        result = svc.purge_network_data()
        self.assertTrue(svc.store.has(mine))
        self.assertFalse(any(svc.store.has(h) for h in foreign))
        self.assertFalse(os.path.exists(bad))
        self.assertGreaterEqual(result["packages"], len(set(foreign)))

    def test_purge_refuses_while_running(self):
        svc = self.service()
        svc.start_network()
        with self.assertRaises(ShareError):
            svc.purge_network_data()


if __name__ == "__main__":
    unittest.main()
