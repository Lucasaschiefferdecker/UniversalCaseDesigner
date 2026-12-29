# Universal Case Designer

**Editor de capinhas de celular: mapeie os recortes, aplique texturas e exporte o modelo 3D para impressão.**

[Baixar a última versão](https://github.com/Lucasaschiefferdecker/UniversalCaseDesigner/releases/latest) · Windows e Linux · Python + Qt (PySide6)

## Recursos
- Editor 2D de furos e recortes com medidas reais, calibração e alinhamento.
- Visualizador 3D, texturas em relevo e análise de espessura e saliências.
- Exportação para impressão 3D e dados CAD.
- Comunidade P2P opcional para compartilhar projetos (só ativa com o seu consentimento).
- Atualização automática pelas Releases do GitHub.

## Distribuição oficial
| Componente | Windows | Linux |
|---|---|---|
| Programa | Instalador ou portátil (x64) | Código Python (x64) |
| Servidor dedicado | Executável (x64 e x86) | Código Python |

Executáveis para Linux ainda não são publicados; o compilador já faz parte do projeto (`build/`).
A interface só existe em 64 bits. O Windows e os workflows ainda precisam da primeira validação.

## Versões
| O quê | Versão em `app_version.py` | Tag da Release |
|---|---|---|
| Programa (e tudo que roda pelo código-fonte) | `APP_VERSION` | `v<versão>` |
| Servidor compilado | `SERVER_VERSION` | `server-v<versão>` |

## Instalar
Windows: baixe o instalador em **Releases**. Linux: baixe `UniversalCaseDesigner-source.zip`, descompacte e siga
a seção abaixo (bibliotecas do sistema em [docs/usuario/LINUX.md](docs/usuario/LINUX.md)).

## Rodar pelo código-fonte
Python 3.11 ou mais novo, 64 bits:

    python -m venv .venv
    . .venv/bin/activate          # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python main.py

Só o servidor (também em 32 bits): `pip install cryptography` e `python main_terminal.py --help`.

## Compilar
    python build/build.py tudo --arch ambos

Detalhes em [build/LEIA-ME.txt](build/LEIA-ME.txt).

## Testar
    pip install -r requirements.txt pytest pytest-timeout
    pytest

## Estrutura
| Pasta | Conteúdo |
|---|---|
| `ui/`, `commands/`, `objects/` | interface e edição |
| `geometry/`, `engine/`, `texture_engine/`, `gpu_accel/` | geometria, malha 3D e texturas |
| `project/` | projetos, salvamento e migrações |
| `sharing/` | rede P2P e servidor |
| `updates/` | atualização automática |
| `build/`, `deploy/`, `tools/` | compilação, serviço systemd e utilitários |
| `docs/`, `tests/` | documentação e testes |
