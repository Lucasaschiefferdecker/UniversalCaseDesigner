"""
Versão do programa e de onde vêm as atualizações (sem Qt).

PARA PUBLICAR UMA ATUALIZAÇÃO:
  1. aumente APP_VERSION aqui;
  2. crie uma Release no GitHub cuja tag seja igual à versão (ex.: "v0.16.0");
  3. anexe à Release o .zip do programa (veja docs/desenvolvimento/PUBLICACAO.md).

O repositório abaixo é um LINK DE EXEMPLO. O workflow de Release do GitHub o troca sozinho pelo repositório real
(tools/set_repo.py); para compilar à mão, rode antes: python tools/set_repo.py dono/repositorio
"""

APP_VERSION = "1.0.1"
# Servidor dedicado compilado (UCD-Servidor): versão e Releases próprias, com tag "server-v<versão>".
# Rodando pelo código-fonte, tudo (inclusive o servidor) segue a versão do programa.
SERVER_VERSION = "1.0.0"
SERVER_TAG_PREFIX = "server-v"

GITHUB_OWNER = "Lucasaschiefferdecker"
GITHUB_REPO = "UniversalCaseDesigner"

# Chave pública Ed25519 (hex, 64 caracteres) usada para conferir a assinatura do .zip da Release.
# Vazia = não exige assinatura (só HTTPS + SHA-256). Quando preenchida, a Release precisa ter o arquivo
# "<nome do zip>.sig" e uma atualização sem assinatura válida é recusada.
UPDATE_PUBLIC_KEY_HEX = ""


def repo_configured():
    """False enquanto o dono do repositório for o de exemplo: nesse caso nada é consultado nem instalado."""
    return GITHUB_OWNER != "usuario" + "-exemplo"


def repo_url():
    return f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
