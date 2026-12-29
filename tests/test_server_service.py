import os
from xml.dom.minidom import parseString

from sharing import server_service as service


def test_task_runs_at_boot_without_admin_rights():
    xml = service.task_xml(r"C:\ProgramData\UCD & Cia\UCD-Servidor.exe")
    parseString(xml.encode("utf-16"))
    assert "<BootTrigger>" in xml and "S-1-5-19" in xml and "LeastPrivilege" in xml


def test_install_and_uninstall(tmp_path):
    source = tmp_path / "down" / "UCD-Servidor.exe"
    source.parent.mkdir()
    source.write_bytes(b"exe")
    (source.parent / "server_config.json").write_text("{}")
    folder = tmp_path / "svc"
    done = []
    run = lambda command: done.append(command) or 0
    assert service.run_elevated(["install"], run=run, source=str(source), folder=str(folder)) == 0
    assert (folder / "server_config.json").exists() and (folder / service.MARKER).exists()
    assert any("profile=any" in c for c in done)
    assert service.run_elevated(["uninstall"], run=run, folder=str(folder)) == 0
    assert not os.path.exists(folder / service.MARKER)


def test_failed_step_does_not_mark_as_installed(tmp_path):
    source = tmp_path / "UCD-Servidor.exe"
    source.write_bytes(b"exe")
    folder = tmp_path / "svc"
    run = lambda command: 1 if command[0] == "icacls" else 0
    assert service.run_elevated(["install"], run=run, source=str(source), folder=str(folder)) != 0
    assert not (folder / service.MARKER).exists()


def test_painel_acompanha_o_servidor(tmp_path):
    embedded = tmp_path / "UCD-Painel.bin"
    embedded.write_bytes(b"v1")
    assert service.sync_panel(str(tmp_path), source=str(embedded))
    assert not service.sync_panel(str(tmp_path), source=str(embedded))
    embedded.write_bytes(b"v2-novo")
    assert service.sync_panel(str(tmp_path), source=str(embedded))
    assert (tmp_path / service.PANEL_NAME).read_bytes() == b"v2-novo"


def test_executavel_novo_substitui_o_instalado(tmp_path):
    source = tmp_path / "novo.exe"
    source.write_bytes(b"antigo")
    folder = tmp_path / "svc"
    assert service.run_elevated(["install"], run=lambda c: 0, source=str(source), folder=str(folder)) == 0
    assert not service.needs_reinstall(str(source), str(folder))
    source.write_bytes(b"mesma versao, conteudo novo")
    assert service.needs_reinstall(str(source), str(folder))
    done = []
    run = lambda command: done.append(command) or 0
    assert service.run_elevated(["install"], run=run, source=str(source), folder=str(folder)) == 0
    assert (folder / "UCD-Servidor.exe").read_bytes() == source.read_bytes()
    assert done[0][:2] == ["schtasks", "/End"]
    (folder / service.MARKER).write_text("999.0.0")
    source.write_bytes(b"outro")
    assert not service.needs_reinstall(str(source), str(folder))
