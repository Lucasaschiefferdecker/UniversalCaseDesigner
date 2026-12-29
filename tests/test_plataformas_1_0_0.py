"""Compatibilidade Windows/Linux e 32/64 bits (1.0.0)."""

import os

import pytest

from sharing import winsetup
from tools.set_repo import set_repo
from updates import apply, github
from updates.errors import UpdateError
from updates.platform_info import arch_of_binary, arch_of_name, arch_tag

NAMES = ["UniversalCaseDesigner-source.zip", "UniversalCaseDesigner-windows-x64.zip",
         "UniversalCaseDesigner-Setup-1.0.1-x64.exe", "UniversalCaseDesigner-linux-x64.zip",
         "UCD-Servidor-windows-x64.exe", "UCD-Servidor-windows-x86.exe",
         "UCD-Servidor-linux-x64", "UCD-Servidor-linux-x86"]
ASSETS = [{"name": n, "browser_download_url": "https://github.com/x/" + n} for n in NAMES]


def pick(**kw):
    args = dict(frozen=True, onefile=False, setup=False)
    args.update(kw)
    found = github.pick_asset(ASSETS, **args)
    return found and found["name"]


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize("arch", ["x64", "x86"])
def test_servidor_recebe_o_proprio_sistema_e_arquitetura(windows, arch):
    system, ext = ("windows", ".exe") if windows else ("linux", "")
    assert pick(windows=windows, arch=arch, product=github.SERVER_PRODUCT, onefile=True) == \
        f"UCD-Servidor-{system}-{arch}{ext}"


@pytest.mark.parametrize("arch", ["x86", "arm64"])
def test_interface_nunca_recebe_outra_arquitetura(arch):
    for windows in (True, False):
        assert pick(windows=windows, arch=arch, product=github.APP_PRODUCT, setup=windows) is None


def test_setup_e_codigo_fonte():
    assert pick(windows=True, arch="x64", product=github.APP_PRODUCT, setup=True).endswith("-x64.exe")
    assert pick(frozen=False, windows=False, arch="x86", product=github.APP_PRODUCT) == NAMES[0]


def test_arquitetura_pelo_nome_e_pelo_processo():
    assert arch_of_name("a-linux-x86_64.zip") == "x64"
    assert arch_of_name("a-linux-i686") == "x86"
    assert arch_of_name("a-windows.zip") is None
    assert arch_tag("win32", 32) == "x86"
    assert arch_tag("win-amd64", 64) == "x64"
    assert arch_tag("linux-aarch64", 64) == "arm64"


def test_recusa_executavel_de_outra_arquitetura(tmp_path):
    other = 3 if arch_tag() == "x64" else 62
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    header[18:20] = other.to_bytes(2, "little")
    assert arch_of_binary(bytes(header)) not in (None, arch_tag())
    target = tmp_path / "programa"
    target.write_bytes(b"antigo")
    if os.name != "nt":
        with pytest.raises(UpdateError):
            apply.install_binary(bytes(header), str(target))
    assert target.read_bytes() == b"antigo"


def test_autostart_linux(tmp_path):
    system = winsetup.LinuxIntegration(config_home=str(tmp_path))
    assert not system.autostart_registered()
    assert system.register_autostart().ok
    with open(system.autostart_path(), encoding="utf-8") as f:
        assert winsetup.BACKGROUND_FLAG in f.read()
    assert system.unregister_autostart().ok and system.unregister_autostart().ok
    assert not system.autostart_registered()


def test_set_repo(tmp_path):
    path = tmp_path / "v.py"
    path.write_text('GITHUB_OWNER = "usuario-exemplo"\nGITHUB_REPO = "a"\n', encoding="utf-8")
    set_repo("dono/repo", str(path))
    assert path.read_text(encoding="utf-8") == 'GITHUB_OWNER = "dono"\nGITHUB_REPO = "repo"\n'
    with pytest.raises(ValueError):
        set_repo("errado", str(path))


def test_servidor_e_programa_seguem_a_mesma_release(monkeypatch):
    for product in (github.SERVER_PRODUCT, github.APP_PRODUCT):
        monkeypatch.setattr(github, "current_product", lambda p=product: p)
        assert github.api_url().endswith("/releases/latest")
        assert github.current_version() == github.app_version.APP_VERSION


def test_release_sem_source_e_com_portatil():
    names = ["UniversalCaseDesigner-Portatil-windows-x64.zip", "UniversalCaseDesigner-Setup-1.1.1-x64.exe",
             "UCD-Servidor-windows-x64.exe", "UCD-Servidor-windows-x86.exe"]
    assets = [{"name": n, "browser_download_url": "https://github.com/x/" + n} for n in names]
    args = dict(frozen=True, windows=True, onefile=False, setup=False, arch="x64")
    assert github.pick_asset(assets, product=github.APP_PRODUCT, **args)["name"] == names[0]
    # código-fonte: nenhum arquivo anexado serve; vale o "Source code" do GitHub
    assert github.pick_asset(assets, frozen=False, windows=True) is None
    doc = {"tag_name": "v9.0.0", "assets": assets, "zipball_url": "https://api.github.com/zip"}
    assert github.parse_release(doc, frozen=False).download_url == doc["zipball_url"]
