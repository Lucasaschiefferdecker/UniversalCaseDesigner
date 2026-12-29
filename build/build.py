"""
Compila o Universal Case Designer.

    python build/build.py               menu (também com duplo clique)
    python build/build.py principal     programa principal (interface + servidor com --server)
    python build/build.py servidor      só o servidor
    python build/build.py tudo          os dois
    python build/build.py instalador    Windows: programa principal + Setup.exe (instala o Inno Setup se faltar)

    --arch x64|x86|ambos   arquitetura (padrão: a do Python atual). O programa principal só existe em 64 bits
                           (PySide6, SciPy e manifold3d não publicam pacotes de 32 bits); em x86 sai o servidor.
    --python32 CAMINHO     Python de 32 bits (no Windows é achado sozinho pelo "py -3-32")

    --sem-venv    usa o Python atual (com as dependências já instaladas) em vez de build/_venv
    --limpo       apaga o cache de compilação antes

Saída: dist/UniversalCaseDesigner/ e dist/UCD-Servidor/ (x86: dist/UCD-Servidor-x86/). Recompilar NÃO apaga a pasta "data" nem os .json de
configuração que já estiverem lá.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import urllib.request

BUILD = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BUILD)
sys.path.insert(0, ROOT)

from updates.platform_info import arch_tag  # noqa: E402

ARCH = arch_tag()
SUFIXO = "" if ARCH == "x64" else "-" + ARCH
VENV = os.path.join(BUILD, "_venv-" + ARCH)
TRABALHO = os.path.join(BUILD, "_trabalho", ARCH)
SAIDA = os.path.join(TRABALHO, "saida")         # o PyInstaller apaga a pasta de saída: nunca é a dist direto
DIST = os.path.join(ROOT, "dist")
EXE = ".exe" if os.name == "nt" else ""

PYINSTALLER = "pyinstaller>=6.10"

# Usados só quando o Inno Setup não está instalado (ver obter_iscc).
INNO_WINGET = "JRSoftware.InnoSetup.7"
INNO_URL = "https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe"
INNO_ASSINANTE = "Pyrsys B.V."

ALVOS = {
    "principal": {
        "nome": "UniversalCaseDesigner",
        "spec": "principal.spec",
        "pasta": True,
        "pacotes": ["-r", os.path.join(ROOT, "requirements.txt")],
        # (origem na raiz, nome ao lado do executável)
        "soltos": [("medidas_padrao.json", "medidas_padrao.json"),
                   ("reference_nodes.json", "reference_nodes.json"),
                   ("server_config.example.json", "server_config.example.json"),
                   ("LICENSE", "LICENSE.txt")],
    },
    "servidor": {
        "nome": "UCD-Servidor",
        "spec": "servidor.spec",
        "pasta": False,
        "pacotes": ["cryptography>=42"],
        "soltos": [("server_config.example.json", "server_config.json"),
                   ("reference_nodes.json", "reference_nodes.json"),
                   ("LICENSE", "LICENSE.txt")],
    },
}


ALVOS["painel"] = {"nome": "UCD-Painel", "spec": "painel.spec", "pasta": False, "pacotes": ["cryptography>=42"],
                   "destino": "UCD-Servidor", "soltos": []}


class ErroDeBuild(Exception):
    pass


def rodar(comando):
    print("\n> " + subprocess.list2cmdline(comando), flush=True)
    if subprocess.run(comando, cwd=TRABALHO).returncode != 0:
        raise ErroDeBuild("o comando acima falhou; a causa está nas mensagens antes deste aviso.")


def preparar_python(sem_venv):
    if sys.version_info < (3, 11):
        raise ErroDeBuild("é preciso Python 3.11 ou mais novo (este é o %s)." % sys.version.split()[0])
    if sem_venv:
        return sys.executable
    python = os.path.join(VENV, "Scripts" if os.name == "nt" else "bin", "python" + EXE)
    if not os.path.isfile(python):
        rodar([sys.executable, "-m", "venv", VENV])
    return python


def publicar(alvo):
    """Copia o resultado para dist/<nome>, preservando dados e configurações de quem já rodou de lá."""
    nome = alvo["nome"]
    destino = os.path.join(DIST, alvo.get("destino", nome) + SUFIXO)
    os.makedirs(destino, exist_ok=True)
    try:
        if alvo["pasta"]:
            internos = os.path.join(destino, "_internal")
            if os.path.isdir(internos):
                shutil.rmtree(internos)          # bibliotecas de uma compilação anterior
            shutil.copytree(os.path.join(SAIDA, nome), destino, dirs_exist_ok=True)
        else:
            shutil.copy2(os.path.join(SAIDA, nome + EXE), os.path.join(destino, nome + EXE))
        for origem, final in alvo["soltos"]:
            caminho = os.path.join(destino, final)
            if os.path.exists(caminho):
                print("mantido (já existia): %s" % caminho)
            else:
                shutil.copy2(os.path.join(ROOT, origem), caminho)
    except PermissionError as exc:
        raise ErroDeBuild("não consegui substituir os arquivos em %s.\nFeche o %s (e o processo em segundo "
                          "plano, no Gerenciador de Tarefas) e compile de novo.\n%s" % (destino, nome, exc))
    return os.path.join(destino, nome + EXE)


def compilar(chave, python, limpo):
    alvo = ALVOS[chave]
    print("\n=== %s ===" % alvo["nome"])
    rodar([python, "-m", "pip", "install", "--disable-pip-version-check", "--prefer-binary", PYINSTALLER] + alvo["pacotes"])
    comando = [python, "-m", "PyInstaller", "--noconfirm",
               "--distpath", SAIDA, "--workpath", os.path.join(TRABALHO, chave),
               os.path.join(BUILD, alvo["spec"])]
    if limpo:
        comando.insert(-1, "--clean")
    rodar(comando)
    return publicar(alvo)


def preparar_painel(python, limpo):
    """Compila o painel e deixa a cópia que build/servidor.spec embute no servidor."""
    if subprocess.run([python, "-c", "import tkinter"]).returncode != 0:
        raise ErroDeBuild("falta o tkinter para o painel (Linux: sudo apt install python3-tk).")
    painel = compilar("painel", python, limpo)
    copia = os.path.join(TRABALHO, "UCD-Painel.bin")
    shutil.copy2(painel, copia)
    os.environ["UCD_PAINEL"] = copia
    return painel


def achar_iscc():
    """Caminho do ISCC.exe (Inno Setup 7 ou 6), ou None."""
    iscc = shutil.which("ISCC")
    if iscc:
        return iscc
    bases = (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"))
    for versao in ("7", "6"):                 # 6 e 7 podem estar instalados lado a lado
        for base in bases:
            caminho = os.path.join(base or "", "Inno Setup " + versao, "ISCC.exe")
            if os.path.isfile(caminho):
                return caminho
    return None


def assinatura_ok(arquivo):
    """Confere a assinatura digital do Windows antes de executar um arquivo baixado."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:UCD_ARQUIVO; "
              "if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -like '*%s*') { exit 0 } "
              "exit 1" % INNO_ASSINANTE)
    ambiente = dict(os.environ, UCD_ARQUIVO=arquivo)
    ambiente.pop("PSModulePath", None)        # o do PowerShell 7 quebra este comando no Windows PowerShell
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          env=ambiente).returncode == 0


def baixar_e_instalar_inno():
    """Plano B (sem winget): instalador oficial, só para o usuário atual (não pede administrador)."""
    with tempfile.TemporaryDirectory() as pasta:
        arquivo = os.path.join(pasta, INNO_URL.rsplit("/", 1)[-1])
        print("Baixando " + INNO_URL, flush=True)
        try:
            with urllib.request.urlopen(INNO_URL, timeout=60) as resposta, open(arquivo, "wb") as saida:
                shutil.copyfileobj(resposta, saida)
        except OSError as exc:
            raise ErroDeBuild("não consegui baixar o Inno Setup (%s). Confira a internet." % exc)
        if not assinatura_ok(arquivo):
            raise ErroDeBuild("a assinatura do Inno Setup baixado não confere; o arquivo NÃO foi executado.")
        codigo = subprocess.run([arquivo, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
                                 "/CURRENTUSER"]).returncode
        if codigo != 0:
            raise ErroDeBuild("a instalação do Inno Setup falhou (código %s)." % codigo)


def obter_iscc():
    """Acha o Inno Setup; se não existir, instala sozinho."""
    iscc = achar_iscc()
    if iscc:
        return iscc
    print("\nInno Setup não encontrado. Instalando automaticamente...", flush=True)
    if shutil.which("winget"):
        subprocess.run(["winget", "install", "--id", INNO_WINGET, "-e", "-s", "winget", "--silent",
                        "--accept-package-agreements", "--accept-source-agreements"])
        iscc = achar_iscc()
    if not iscc:
        baixar_e_instalar_inno()
        iscc = achar_iscc()
    if not iscc:
        raise ErroDeBuild("instalei o Inno Setup, mas não achei o ISCC.exe. Feche o terminal e tente de novo.")
    return iscc


def gerar_instalador():
    """Compila build/instalador.iss com o Inno Setup."""
    if os.name != "nt":
        raise ErroDeBuild("o Setup.exe só pode ser gerado no Windows.")
    iscc = obter_iscc()
    from app_version import APP_VERSION
    rodar([iscc, "/DAppVersion=" + APP_VERSION, os.path.join(BUILD, "instalador.iss")])
    return os.path.join(DIST, f"UniversalCaseDesigner-Setup-{APP_VERSION}-x64.exe")


def perguntar():
    print("O que compilar?\n  1) Programa principal (com servidor)\n  2) Só o servidor\n  3) Os dois\n  4) Programa principal + instalador (Windows)")
    opcoes = {"1": "principal", "2": "servidor", "3": "tudo", "4": "instalador"}
    while True:
        escolha = input("Opção [3]: ").strip() or "3"
        if escolha in opcoes:
            return opcoes[escolha]


def achar_python(arch, python32):
    """Interpretador da outra arquitetura, ou erro explicando o que instalar."""
    if arch == "x86" and python32:
        return [python32]
    if os.name == "nt" and shutil.which("py"):
        comando = ["py", "-3-32" if arch == "x86" else "-3-64"]
        if subprocess.run(comando + ["-c", "pass"], capture_output=True).returncode == 0:
            return comando
    raise ErroDeBuild("não achei um Python %s. Instale-o ou informe --python32 CAMINHO." % arch)


def alvos_de(alvo, arch):
    """Quais programas compilar nesta arquitetura."""
    chaves = {"tudo": ["principal", "servidor"], "instalador": ["principal"]}.get(alvo, [alvo])
    if arch == "x64":
        return chaves
    if alvo in ("principal", "instalador"):
        raise ErroDeBuild("o programa principal não existe em %s: PySide6, SciPy e manifold3d só publicam "
                          "pacotes de 64 bits. Compile o alvo 'servidor'." % arch)
    if "principal" in chaves:
        print("Aviso: em %s só o servidor é compilado (a interface exige 64 bits)." % arch)
    return ["servidor"]


def main():
    ap = argparse.ArgumentParser(description="Compila o Universal Case Designer.")
    ap.add_argument("alvo", nargs="?", choices=["principal", "servidor", "tudo", "instalador"])
    ap.add_argument("--sem-venv", action="store_true")
    ap.add_argument("--limpo", action="store_true")
    ap.add_argument("--arch", choices=["x64", "x86", "ambos"], default=ARCH if ARCH in ("x64", "x86") else None)
    ap.add_argument("--python32")
    args = ap.parse_args()

    interativo = args.alvo is None          # duplo clique: pergunta e não fecha a janela no fim
    codigo = 0
    try:
        alvo = args.alvo or perguntar()
        arches = ["x64", "x86"] if args.arch == "ambos" else [args.arch or ARCH]
        prontos = []
        for arch in arches:
            chaves = alvos_de(alvo, arch)
            if arch != ARCH:                 # este mesmo script, com o Python da outra arquitetura
                extras = [f for f, on in (("--sem-venv", args.sem_venv), ("--limpo", args.limpo)) if on]
                comando = achar_python(arch, args.python32) + [os.path.abspath(__file__), alvo, "--arch", arch]
                if subprocess.run(comando + extras).returncode != 0:
                    raise ErroDeBuild("a compilação %s falhou." % arch)
                continue
            if arch == "x64" and os.name == "nt" and alvo in ("instalador", "tudo"):
                obter_iscc()                  # antes da compilação demorada
            os.makedirs(TRABALHO, exist_ok=True)
            python = preparar_python(args.sem_venv)
            for chave in chaves:
                if chave == "servidor":       # o painel é compilado antes: vai dentro do servidor e na mesma pasta
                    prontos.append(preparar_painel(python, args.limpo))
                prontos.append(compilar(chave, python, args.limpo))
            if arch == "x64" and (alvo == "instalador" or (alvo == "tudo" and os.name == "nt")):
                prontos.append(gerar_instalador())
        print("\nCONCLUÍDO:")
        for caminho in prontos:
            print("  " + caminho)
    except ErroDeBuild as exc:
        print("\nERRO: %s" % exc)
        codigo = 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelado.")
        return 1
    except Exception:  # noqa: BLE001 - a janela não pode fechar sem mostrar o erro
        traceback.print_exc()
        codigo = 1
    if interativo:
        try:
            input("\nPressione Enter para fechar.")
        except (KeyboardInterrupt, EOFError):
            pass
    return codigo


if __name__ == "__main__":
    sys.exit(main())
