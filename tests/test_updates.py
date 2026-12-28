"""Atualização automática (GitHub): versões, consulta, download, instalação transacional, elevação e reinício."""

import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

import app_version
from updates import apply, github, installer
from updates.errors import OfflineError, PermissionRefused, UpdateError
from updates.versioning import is_newer, parse_version

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_zip(files, prefix="", extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(prefix + name, data)
        for info, data in (extra or []):
            z.writestr(info, data)
    return buf.getvalue()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FakeGitHub:
    """Servidor local que imita /repos/<dono>/<repo>/releases/latest e o download do .zip."""

    def __init__(self):
        self.release = None      # dict ou None (-> 404)
        self.status = None       # força um status
        self.raw = None
        self.assets = {}         # caminho -> bytes
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.endswith("/releases/latest"):
                    if outer.status:
                        self.send_response(outer.status); self.end_headers(); return
                    if outer.release is None:
                        self.send_response(404); self.end_headers(); return
                    body = outer.raw if outer.raw is not None else json.dumps(outer.release).encode()
                elif self.path in outer.assets:
                    body = outer.assets[self.path]
                else:
                    self.send_response(404); self.end_headers(); return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def publish(self, tag, zip_bytes, name="UniversalCaseDesigner-source.zip", digest=True, notes="Novidades"):
        self.assets["/dl/" + name] = zip_bytes
        asset = {"name": name, "browser_download_url": f"{self.base}/dl/{name}", "size": len(zip_bytes)}
        if digest:
            asset["digest"] = "sha256:" + sha(zip_bytes)
        self.release = {"tag_name": tag, "body": notes, "assets": [asset], "html_url": "x"}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)
        patcher = mock.patch.dict(os.environ, {"UCD_UPDATE_API_URL": self.gh.base,
                                               "UCD_ALLOW_INSECURE_UPDATE_HOST": "1"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def path(self, *p):
        return os.path.join(self.tmp.name, *p)


class VersionTests(unittest.TestCase):
    def test_ordering(self):
        self.assertTrue(is_newer("v0.16.0", "0.15.0"))
        self.assertTrue(is_newer("1.0", "0.99.9"))
        self.assertTrue(is_newer("1.0.1", "1.0"))
        self.assertFalse(is_newer("0.15.0", "0.15.0"))
        self.assertFalse(is_newer("0.14.9", "0.15.0"))

    def test_prerelease_is_lower_than_final(self):
        self.assertTrue(is_newer("1.0.0", "1.0.0-beta.1"))
        self.assertFalse(is_newer("1.0.0-beta.1", "1.0.0"))
        self.assertTrue(is_newer("1.0.0-beta.2", "1.0.0-beta.1"))
        self.assertTrue(is_newer("1.0.0-beta.10", "1.0.0-beta.9"))

    def test_garbage_is_never_newer(self):
        self.assertIsNone(parse_version("nightly"))
        self.assertFalse(is_newer("nightly", "0.15.0"))
        self.assertFalse(is_newer("9.9.9", "banana"))


class AssetTests(unittest.TestCase):
    def a(self, name):
        return {"name": name, "browser_download_url": "https://github.com/x/" + name}

    def test_source_install_prefers_source_zip(self):
        assets = [self.a("UniversalCaseDesigner-windows.zip"), self.a("UniversalCaseDesigner-source.zip")]
        self.assertEqual(github.pick_asset(assets, frozen=False, windows=True)["name"],
                         "UniversalCaseDesigner-source.zip")

    def test_frozen_prefers_windows_zip(self):
        assets = [self.a("UniversalCaseDesigner-source.zip"), self.a("UniversalCaseDesigner-windows.zip")]
        self.assertEqual(github.pick_asset(assets, frozen=True, windows=True)["name"],
                         "UniversalCaseDesigner-windows.zip")

    def test_no_zip_falls_back_to_zipball(self):
        doc = {"tag_name": "v1.0.0", "assets": [], "zipball_url": "https://api.github.com/zipball/v1.0.0"}
        r = github.parse_release(doc, frozen=False, windows=False)
        self.assertEqual(r.download_url, "https://api.github.com/zipball/v1.0.0")

    def test_draft_and_prerelease_ignored(self):
        self.assertIsNone(github.parse_release({"tag_name": "v9", "draft": True}))
        self.assertIsNone(github.parse_release({"tag_name": "v9", "prerelease": True}))

    def test_digest_is_read(self):
        h = "a" * 64
        doc = {"tag_name": "v1.0.0", "assets": [dict(self.a("UniversalCaseDesigner.zip"), digest="sha256:" + h)]}
        self.assertEqual(github.parse_release(doc, False, False).sha256, h)

    def test_untrusted_hosts_rejected(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("UCD_ALLOW_INSECURE_UPDATE_HOST", None)
            self.assertTrue(github._host_ok("https://objects.githubusercontent.com/a"))
            self.assertTrue(github._host_ok("https://github.com/a"))
            self.assertFalse(github._host_ok("http://github.com/a"))
            self.assertFalse(github._host_ok("https://evilgithub.com/a"))
            self.assertFalse(github._host_ok("https://github.com.evil.io/a"))


class CheckTests(EnvCase):
    def test_newer_release_found(self):
        self.gh.publish("v0.16.0", make_zip({"main.py": "x"}))
        r = github.check_latest("0.15.0")
        self.assertEqual(r.status, github.CheckResult.AVAILABLE)
        self.assertEqual(r.release.version, "0.16.0")
        self.assertEqual(r.release.notes, "Novidades")
        self.assertEqual(len(r.release.sha256), 64)

    def test_same_or_older_is_up_to_date(self):
        self.gh.publish("v0.15.0", make_zip({"main.py": "x"}))
        self.assertEqual(github.check_latest("0.15.0").status, github.CheckResult.UP_TO_DATE)
        self.assertEqual(github.check_latest("0.20.0").status, github.CheckResult.UP_TO_DATE)

    def test_repo_without_release_is_up_to_date(self):
        self.gh.release = None   # 404, como o link de exemplo
        self.assertEqual(github.check_latest("0.15.0").status, github.CheckResult.UP_TO_DATE)

    def test_server_errors_are_not_offline_nor_blocking(self):
        self.gh.status = 500
        self.assertEqual(github.check_latest("0.15.0").status, github.CheckResult.ERROR)
        self.gh.status = 403
        self.assertEqual(github.check_latest("0.15.0").status, github.CheckResult.ERROR)

    def test_malformed_json(self):
        self.gh.release = {}
        self.gh.raw = b"<html>nope"
        self.assertEqual(github.check_latest("0.15.0").status, github.CheckResult.ERROR)

    def test_offline(self):
        self.gh.close()
        self.assertEqual(github.check_latest("0.15.0", timeout=2).status, github.CheckResult.OFFLINE)

    def test_sidecar_hash(self):
        data = make_zip({"main.py": "x"})
        self.gh.publish("v0.16.0", data, digest=False)
        name = "UniversalCaseDesigner-source.zip"
        self.gh.assets["/dl/" + name + ".sha256"] = (sha(data) + "  " + name + "\n").encode()
        self.gh.release["assets"].append({"name": name + ".sha256",
                                          "browser_download_url": f"{self.gh.base}/dl/{name}.sha256"})
        r = github.check_latest("0.15.0")
        self.assertEqual(r.release.sha256, sha(data))


class DownloadTests(EnvCase):
    def test_download_ok_and_progress(self):
        data = make_zip({"main.py": "x" * 5000})
        self.gh.publish("v0.16.0", data)
        release = github.check_latest("0.15.0").release
        calls = []
        digest = github.download(release, self.path("u.zip"), lambda d, t: calls.append((d, t)))
        self.assertEqual(digest, sha(data))
        self.assertEqual(calls[-1][0], len(data))

    def test_corrupted_download_rejected(self):
        data = make_zip({"main.py": "x"})
        self.gh.publish("v0.16.0", data)
        release = github.check_latest("0.15.0").release
        release.sha256 = "0" * 64
        with self.assertRaises(UpdateError):
            github.download(release, self.path("u.zip"))

    def test_connection_lost_is_offline(self):
        self.gh.publish("v0.16.0", make_zip({"main.py": "x"}))
        release = github.check_latest("0.15.0").release
        self.gh.close()
        with self.assertRaises(OfflineError):
            github.download(release, self.path("u.zip"))


class InstallTests(EnvCase):
    def make_app(self, files=None):
        d = self.path("app")
        os.makedirs(d, exist_ok=True)
        for name, content in (files or {"main.py": "old", "mod.py": "old"}).items():
            full = os.path.join(d, *name.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(content)
        return d

    def read(self, d, name):
        with open(os.path.join(d, *name.split("/"))) as f:
            return f.read()

    def test_replaces_adds_and_wrapped_root(self):
        d = self.make_app()
        # README fica fora da pasta do programa (um nível acima) e não deve entrar
        z = make_zip({"README.md": "r"}, prefix="owner-repo-abc123/", extra=[
            ("owner-repo-abc123/UniversalCaseDesigner/main.py", "new"),
            ("owner-repo-abc123/UniversalCaseDesigner/mod.py", "new"),
            ("owner-repo-abc123/UniversalCaseDesigner/pkg/x.py", "new")])
        written = apply.install_package(z, d)
        self.assertEqual(sorted(written), ["main.py", "mod.py", "pkg/x.py"])
        self.assertEqual(self.read(d, "main.py"), "new")
        self.assertEqual(self.read(d, "pkg/x.py"), "new")
        self.assertFalse(os.path.exists(os.path.join(d, "README.md")))
        self.assertEqual([f for f in os.listdir(d) if f.endswith((apply.OLD_SUFFIX, apply.NEW_SUFFIX))], [])

    def test_user_data_and_projects_are_preserved(self):
        d = self.make_app({"main.py": "old", "data/app_settings.json": "mine", "Meu.ucdproj": "mine"})
        z = make_zip({"main.py": "new", "data/app_settings.json": "default", "Meu.ucdproj": "default",
                      "data/library/shapes/new.json": "added", "__pycache__/a.pyc": "x"})
        apply.install_package(z, d)
        self.assertEqual(self.read(d, "main.py"), "new")
        self.assertEqual(self.read(d, "data/app_settings.json"), "mine")
        self.assertEqual(self.read(d, "Meu.ucdproj"), "mine")
        self.assertEqual(self.read(d, "data/library/shapes/new.json"), "added")
        self.assertFalse(os.path.exists(os.path.join(d, "__pycache__")))

    def test_nothing_is_deleted(self):
        d = self.make_app({"main.py": "old", "extra.py": "keep"})
        apply.install_package(make_zip({"main.py": "new"}), d)
        self.assertEqual(self.read(d, "extra.py"), "keep")

    def test_rollback_restores_everything(self):
        d = self.make_app({"main.py": "old", "a.py": "old", "z.py": "old"})
        z = make_zip({"main.py": "new", "a.py": "new", "z.py": "new", "brand_new.py": "n"})
        with self.assertRaises(UpdateError):
            apply.install_package(z, d, fail_at="z.py")
        for name in ("main.py", "a.py", "z.py"):
            self.assertEqual(self.read(d, name), "old", name)
        self.assertFalse(os.path.exists(os.path.join(d, "brand_new.py")))
        self.assertEqual([f for f in os.listdir(d) if ".ucd-" in f], [])

    def test_zip_slip_rejected(self):
        d = self.make_app()
        for bad in ("../evil.py", "/abs/evil.py", "a/../../evil.py"):
            z = make_zip({"main.py": "x"}, extra=[(bad, "evil")])
            with self.assertRaises(UpdateError, msg=bad):
                apply.install_package(z, d)
        self.assertEqual(self.read(d, "main.py"), "old")

    def test_symlink_rejected(self):
        d = self.make_app()
        info = zipfile.ZipInfo("link.py")
        info.external_attr = (0o120777 << 16)
        z = make_zip({"main.py": "x"}, extra=[(info, "/etc/passwd")])
        with self.assertRaises(UpdateError):
            apply.install_package(z, d)

    def test_package_without_program_rejected(self):
        d = self.make_app()
        with self.assertRaises(UpdateError):
            apply.install_package(make_zip({"readme.txt": "x"}), d)
        with self.assertRaises(UpdateError):
            apply.install_package(b"not a zip", d)

    def test_leftovers_are_cleaned_next_time(self):
        d = self.make_app()
        old = os.path.join(d, "x.py" + apply.OLD_SUFFIX)
        with open(old, "w") as f:
            f.write("stale")
        with open(os.path.join(d, apply.LEFTOVERS_FILE), "w") as f:
            json.dump(["x.py" + apply.OLD_SUFFIX], f)
        apply.install_package(make_zip({"main.py": "new"}), d)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(os.path.join(d, apply.LEFTOVERS_FILE)))

    def test_locked_old_file_is_remembered(self):
        d = self.make_app()
        real_remove = os.remove

        def fake_remove(p):
            if p.endswith(apply.OLD_SUFFIX):
                raise PermissionError("em uso")
            real_remove(p)

        with mock.patch("updates.apply.os.remove", fake_remove):
            apply.install_package(make_zip({"main.py": "new"}), d)
        self.assertEqual(self.read(d, "main.py"), "new")
        with open(os.path.join(d, apply.LEFTOVERS_FILE)) as f:
            self.assertEqual(json.load(f), ["main.py" + apply.OLD_SUFFIX])


class SecurityTests(unittest.TestCase):
    def test_wrong_hash(self):
        with self.assertRaises(UpdateError):
            apply.verify_package(b"abc", "0" * 64)
        with self.assertRaises(UpdateError):
            apply.verify_package(b"abc", "")
        apply.verify_package(b"abc", sha(b"abc"))

    def test_signature(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key = Ed25519PrivateKey.generate()
        pub = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        data = b"pacote"
        apply.verify_package(data, sha(data), key.sign(data), pub)
        with self.assertRaises(UpdateError):
            apply.verify_package(data, sha(data), None, pub)
        with self.assertRaises(UpdateError):
            apply.verify_package(data, sha(data), key.sign(b"outro"), pub)
        with self.assertRaises(UpdateError):
            apply.verify_package(data, sha(data), b"\0" * 64, pub)


class HelperTests(EnvCase):
    def setUp(self):
        super().setUp()
        self.app = self.path("app")
        os.makedirs(self.app)
        with open(os.path.join(self.app, "main.py"), "w") as f:
            f.write("old")
        self.data = make_zip({"main.py": "new"})
        self.zip = self.path("u.zip")
        with open(self.zip, "wb") as f:
            f.write(self.data)

    def main_text(self):
        with open(os.path.join(self.app, "main.py")) as f:
            return f.read()

    def run_helper(self, argv):
        return apply.run_elevated_update_helper(argv, public_key_hex="", frozen=False, run=mock.Mock())

    def test_ok(self):
        self.assertEqual(self.run_helper([self.zip, sha(self.data), self.app]), apply.EXIT_OK)
        self.assertEqual(self.main_text(), "new")

    def test_swapped_zip_is_refused(self):
        evil = make_zip({"main.py": "evil"})
        self.assertEqual(self.run_helper([self.zip, sha(evil), self.app]), apply.EXIT_VERIFY)
        self.assertEqual(self.main_text(), "old")

    def test_bad_args(self):
        self.assertEqual(self.run_helper([self.zip]), apply.EXIT_BAD_ARGS)
        self.assertEqual(self.run_helper([self.zip, sha(self.data), self.path("nao-existe")]), apply.EXIT_BAD_ARGS)
        self.assertEqual(self.run_helper([self.zip, sha(self.data), self.path()]), apply.EXIT_BAD_ARGS)

    def test_apply_failure_exit_code(self):
        with mock.patch("updates.apply.install_package", side_effect=UpdateError("x")):
            self.assertEqual(self.run_helper([self.zip, sha(self.data), self.app]), apply.EXIT_APPLY)

    def test_pip_runs_only_when_requirements_changed(self):
        with open(os.path.join(self.app, "requirements.txt"), "w") as f:
            f.write("a\n")
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        same = make_zip({"main.py": "n", "requirements.txt": "a\n"})
        changed = make_zip({"main.py": "n", "requirements.txt": "a\nb\n"})
        for payload, expected in ((same, 0), (changed, 1)):
            run.reset_mock()
            with open(self.zip, "wb") as f:
                f.write(payload)
            apply.run_elevated_update_helper([self.zip, sha(payload), self.app], public_key_hex="", frozen=False,
                                             run=run)
            self.assertEqual(run.call_count, expected)


class InstallerFlowTests(EnvCase):
    """Fluxo completo: GitHub falso -> verificação -> download -> 'UAC' (simulado) -> instalação."""

    def setUp(self):
        super().setUp()
        self.app = self.path("app")
        os.makedirs(self.app)
        with open(os.path.join(self.app, "main.py"), "w") as f:
            f.write("old")
        for target, value in (("updates.installer.install_dir", lambda: self.app),
                              ("updates.installer.work_dir", lambda: self.path("work")),
                              ("updates.installer.state_dir", lambda: self.path("state"))):
            p = mock.patch(target, value)
            p.start()
            self.addCleanup(p.stop)

    def helper_as_elevate(self, args):
        from sharing.winsetup import ELEVATED_UPDATE_FLAG
        return apply.run_elevated_update_helper(args[args.index(ELEVATED_UPDATE_FLAG) + 1:],
                                                public_key_hex="", frozen=False, run=mock.Mock())

    def test_end_to_end(self):
        self.gh.publish("v0.16.0", make_zip({"main.py": "new", "mod.py": "m"}))
        result = github.check_latest("0.15.0")
        self.assertEqual(result.status, github.CheckResult.AVAILABLE)
        zip_path, digest, sig = installer.download_release(result.release)
        installer.run_install(zip_path, digest, sig, elevate=self.helper_as_elevate)
        with open(os.path.join(self.app, "main.py")) as f:
            self.assertEqual(f.read(), "new")
        installer.record_installed(result.release.tag)
        self.assertEqual(github.check_latest(installer.effective_version()).status, github.CheckResult.UP_TO_DATE)

    def test_user_refusing_uac_is_permission_refused(self):
        def refuse(args):
            raise PermissionError("recusado")
        with self.assertRaises(PermissionRefused):
            installer.run_install("a.zip", "0" * 64, elevate=refuse)

    def test_exit_codes_map_to_errors(self):
        for code in (apply.EXIT_VERIFY, apply.EXIT_APPLY, 1, 259):
            with self.assertRaises(UpdateError, msg=code):
                installer.run_install("a.zip", "0" * 64, elevate=lambda a, c=code: c)
        installer.run_install("a.zip", "0" * 64, elevate=lambda a: 0)

    def test_tag_ahead_of_code_does_not_loop(self):
        self.gh.publish("v99.0.0", make_zip({"main.py": "n"}))
        self.assertEqual(github.check_latest(installer.effective_version()).status, github.CheckResult.AVAILABLE)
        installer.record_installed("v99.0.0")
        self.assertEqual(installer.effective_version(), "v99.0.0")
        self.assertEqual(github.check_latest(installer.effective_version()).status, github.CheckResult.UP_TO_DATE)

    def test_signature_required_when_key_configured(self):
        self.gh.publish("v0.16.0", make_zip({"main.py": "n"}))
        release = github.check_latest("0.15.0").release
        with mock.patch.object(app_version, "UPDATE_PUBLIC_KEY_HEX", "ab" * 32):
            with self.assertRaises(UpdateError):
                installer.download_release(release)

    def test_wait_for_pid(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])
        threading.Thread(target=proc.wait, daemon=True).start()   # na vida real o novo processo não é pai do antigo
        self.assertTrue(installer.wait_for_pid(proc.pid, timeout=10))
        self.assertTrue(installer.wait_for_pid(proc.pid, timeout=1))   # já saiu


class PerTypeTests(unittest.TestCase):
    NAMES = ["UniversalCaseDesigner-source.zip", "UniversalCaseDesigner-windows.zip",
             "UniversalCaseDesigner-linux.zip", "UCD-Servidor-windows.exe", "UCD-Servidor-linux",
             "UCD-Servidor-windows.exe.sha256", "UCD-Servidor-linux.sig"]

    def pick(self, frozen, windows, product="universalcasedesigner", onefile=False, names=None):
        assets = [{"name": n, "browser_download_url": "https://github.com/x/" + n} for n in names or self.NAMES]
        found = github.pick_asset(assets, frozen, windows, product, onefile)
        return found and found["name"]

    def test_matrix(self):
        for windows in (True, False):
            self.assertEqual(self.pick(False, windows), "UniversalCaseDesigner-source.zip")
        self.assertEqual(self.pick(True, True), "UniversalCaseDesigner-windows.zip")
        self.assertEqual(self.pick(True, False), "UniversalCaseDesigner-linux.zip")
        self.assertEqual(self.pick(True, True, "ucd-servidor", True), "UCD-Servidor-windows.exe")
        self.assertEqual(self.pick(True, False, "ucd-servidor", True), "UCD-Servidor-linux")

    def test_folder_build_never_takes_a_lone_exe(self):
        self.assertIsNone(self.pick(True, True, names=["UniversalCaseDesigner.exe"]))

    def test_executable_never_takes_source(self):
        doc = {"tag_name": "v9.0.0", "zipball_url": "https://api.github.com/z",
               "assets": [{"name": "UniversalCaseDesigner-source.zip",
                           "browser_download_url": "https://github.com/x"}]}
        self.assertIsNone(github.parse_release(doc, frozen=True, windows=True))

    def test_binary_replaces_executable(self):
        magic = b"MZ" if os.name == "nt" else b"\x7fELF"
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "UCD-Servidor")
            with open(exe, "wb") as f:
                f.write(b"old")
            apply.install_data(magic + b"new", d, frozen=True, executable=exe)
            with open(exe, "rb") as f:
                self.assertEqual(f.read(), magic + b"new")
            self.assertEqual(os.listdir(d), ["UCD-Servidor"])
            for data, frozen in ((b"<html>", True), (magic, False)):
                with self.assertRaises(UpdateError):
                    apply.install_data(data, d, frozen=frozen, executable=exe)

    def test_server_config_is_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("main.py", "server_config.json"):
                with open(os.path.join(d, name), "w") as f:
                    f.write("mine")
            apply.install_package(make_zip({"main.py": "new", "server_config.json": "default"}), d)
            with open(os.path.join(d, "server_config.json")) as f:
                self.assertEqual(f.read(), "mine")


class SetupTests(unittest.TestCase):
    NAMES = ["UniversalCaseDesigner-windows.zip", "UniversalCaseDesigner-Setup-1.2.0.exe"]

    def pick(self, setup):
        assets = [{"name": n, "browser_download_url": "https://github.com/x/" + n} for n in self.NAMES]
        return github.pick_asset(assets, True, True, "universalcasedesigner", False, setup)["name"]

    def test_installed_copy_takes_setup_and_portable_takes_zip(self):
        self.assertEqual(self.pick(True), self.NAMES[1])
        self.assertEqual(self.pick(False), self.NAMES[0])

    def test_runs_silently_after_checking_hash(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "update.exe")
            with open(path, "wb") as f:
                f.write(b"MZsetup")
            run = mock.Mock(return_value=mock.Mock(returncode=0))
            installer.run_setup(path, sha(b"MZsetup"), "", "v2", visible=False, relaunch=True, keep_pid=7, run=run)
            args = run.call_args[0][0]
            for flag in ("/VERYSILENT", "/TAG=v2", "/RELAUNCH=1", "/KEEPPID=7"):
                self.assertIn(flag, args)
            run.reset_mock()
            with self.assertRaises(UpdateError):
                installer.run_setup(path, "0" * 64, "", "v2", visible=False, relaunch=False, run=run)
            run.assert_not_called()
            run.return_value.returncode = 2
            with self.assertRaises(UpdateError):
                installer.run_setup(path, sha(b"MZsetup"), "", "v2", visible=True, relaunch=True, run=run)


@unittest.skipIf(os.name == "nt", "script do Linux")
class LinuxInstallerTests(unittest.TestCase):
    def test_reinstall_replaces_program_and_keeps_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "pacote"), os.path.join(tmp, "com espaço", "app")
            os.makedirs(os.path.join(src, "_internal"))
            script = shutil.copy(os.path.join(ROOT, "build", "instalar_linux.sh"), src)
            env = dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=os.path.join(tmp, "cfg"))

            def write(path, text):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as f:
                    f.write(text)

            def read(name):
                with open(os.path.join(dst, name)) as f:
                    return f.read()

            write(os.path.join(src, "UniversalCaseDesigner"), "v1")
            write(os.path.join(src, "reference_nodes.json"), "padrao")
            write(os.path.join(src, "_internal", "velho.so"), "x")
            subprocess.run(["sh", script, "--silent", "--dir", dst], env=env, check=True, capture_output=True)
            write(os.path.join(dst, "data", "meu.json"), "meu")
            write(os.path.join(dst, "reference_nodes.json"), "editado")
            write(os.path.join(src, "UniversalCaseDesigner"), "v2")
            os.remove(os.path.join(src, "_internal", "velho.so"))
            subprocess.run(["sh", script, "--silent"], env=env, check=True, capture_output=True)
            self.assertEqual(read("UniversalCaseDesigner"), "v2")
            self.assertEqual(read("data/meu.json"), "meu")
            self.assertEqual(read("reference_nodes.json"), "editado")
            self.assertFalse(os.path.exists(os.path.join(dst, "_internal", "velho.so")))


class SchedulerTests(unittest.TestCase):
    def test_windows_task_and_linux_units(self):
        from updates import scheduler
        args = ["/opt/a b/python", "/opt/a b/main.py", "--auto-update"]
        self.assertIn("<Interval>PT6H</Interval>", scheduler.task_xml(6, args, "u"))
        service, timer = scheduler.systemd_units(6, args)
        self.assertIn('ExecStart="/opt/a b/python" "/opt/a b/main.py" "--auto-update"', service)
        self.assertIn("OnUnitActiveSec=6h", timer)
        self.assertTrue(scheduler.cron_line(24, args).startswith("0 3 * * * "))

    def test_crontab_keeps_other_lines(self):
        from updates import scheduler
        written = []

        def run(command, text=None):
            if command == ["crontab", "-l"]:
                return 0, "1 1 * * * backup\nx # ucd-auto-update\n"
            written.append(text)
            return 0, ""

        with mock.patch.object(scheduler, "_run", run), \
                mock.patch.object(scheduler.shutil, "which", return_value="/usr/bin/crontab"):
            scheduler._cron_set(True, 6)
            scheduler._cron_set(False, 6)
        self.assertEqual(written[0].count("ucd-auto-update"), 1)
        self.assertEqual(written[1], "1 1 * * * backup\n")


@unittest.skipIf(os.name == "nt", "usa SIGTERM")
class ServerSelfUpdateTests(EnvCase):
    """Servidor real, em Python, numa cópia do programa: baixa, instala, reinicia e segue rodando."""

    def test_server_updates_itself_and_restarts(self):
        app = self.path("app")
        shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns("data", "tests", "docs", "__pycache__"))
        self.gh.publish("v99.0.0", make_zip({"main.py": open(os.path.join(ROOT, "main.py"), "rb").read(),
                                             "NOVA_VERSAO.txt": "ok"}))
        with open(os.path.join(app, "cfg.json"), "w") as f:
            json.dump({"network": {"listen_port": None, "listen_host": "127.0.0.1"},
                       "logging": {"file": "server.log", "console": False}}, f)
        env = dict(os.environ)
        env.pop("UCD_DISABLE_UPDATE_CHECK", None)
        proc = subprocess.Popen([sys.executable, "main_terminal.py", "-c", "cfg.json"], cwd=app, env=env)
        try:
            deadline = time.monotonic() + 40
            text = ""
            while time.monotonic() < deadline and not ("reiniciando" in text and "ouvindo na porta" in text):
                time.sleep(0.5)
                if os.path.exists(os.path.join(app, "server.log")):
                    with open(os.path.join(app, "server.log"), encoding="utf-8") as f:
                        text = f.read()
            self.assertTrue(os.path.isfile(os.path.join(app, "NOVA_VERSAO.txt")), text)
            self.assertEqual(text.count("reiniciando"), 1, text)
            self.assertIn("ouvindo na porta", text)
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            self.assertEqual(proc.wait(30), 0)


class BackgroundNeverBlockedTests(unittest.TestCase):
    """O módulo P2P em segundo plano não pode ser barrado nem interrompido pela atualização."""

    def test_background_branch_runs_before_update_gate(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertLess(text.index('"--p2p-background"'), text.index("run_startup_gate"))
        self.assertLess(text.index('"--p2p-background"'), text.index("from PySide6"))

    def test_background_module_does_not_use_updates(self):
        for name in ("background.py", "instance.py", "service.py"):
            with open(os.path.join(ROOT, "sharing", name), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("updates", text.replace("downloadstats", ""), name)

    def test_apply_never_kills_processes(self):
        with open(os.path.join(ROOT, "updates", "apply.py"), encoding="utf-8") as f:
            text = f.read()
        for word in ("taskkill", "os.kill", "terminate(", ".kill("):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
