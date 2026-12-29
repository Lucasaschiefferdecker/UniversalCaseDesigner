# Universal Case Designer

**Editor de capinhas de celular: mapeie os recortes, aplique texturas e exporte o modelo 3D para impressão.**

[Baixar a última versão](https://github.com/Lucasaschiefferdecker/UniversalCaseDesigner/releases/latest) · Windows e Linux · Python + Qt (PySide6)

## Recursos
- Editor 2D de furos e recortes com medidas reais, calibração e alinhamento.
- Conjuntos e formas rápidas prontos, somados aos que você salvar (botão "Restaurar padrões").
- Visualizador 3D, texturas em relevo e análise de espessura e saliências.
- Exportação para impressão 3D e dados CAD.
- Comunidade P2P opcional para compartilhar projetos (só ativa com o seu consentimento).
- Atualização automática pelas Releases do GitHub.

## Versão e downloads
Programa, servidor e painel têm **uma versão só** (`APP_VERSION`) e saem juntos na Release `v<versão>`.

## Qual arquivo baixar

| Arquivo | O que é | Para quem |
|---|---|---|
| `UniversalCaseDesigner-Setup-…-x64.exe` | Programa, **instalador** | Quem quer instalar no Windows, com atalhos |
| `UniversalCaseDesigner-Portatil-windows-x64.zip` | Programa, **versão portátil** | Quem quer só descompactar e usar (pendrive, sem instalar) |
| `UCD-Servidor-windows-x64.exe` | Servidor + painel | Quem quer manter um ponto da rede ligado (64 bits) |
| `UCD-Servidor-windows-x86.exe` | Servidor + painel | O mesmo, para Windows de 32 bits |

Os itens "Source code" são gerados automaticamente pelo GitHub e não são necessários no Windows.
No Linux ainda não há executável: baixe "Source code (zip)" e siga [docs/usuario/LINUX.md](docs/usuario/LINUX.md).

**Programa:** com o instalador, execute e siga o assistente. Na versão portátil, descompacte a pasta inteira e abra
`UniversalCaseDesigner.exe`.

## UCD-Servidor

**O que é:** um nó da rede de compartilhamento do Universal Case Designer que roda sozinho, sem interface.

**Para que serve:** fica sempre ligado para que outras pessoas encontrem a rede e troquem projetos, mesmo quando os
programas delas não estão conectados entre si.

**Para quem é:** para quem quer ajudar a manter a rede e tem um computador que fica ligado. **Quem só quer desenhar
capinhas não precisa dele.**

**Como usar:**
1. Baixe o `UCD-Servidor` da sua arquitetura e abra com duplo clique.
2. Aceite o pedido de administrador (uma vez). Ele se instala em `C:\ProgramData\UCD-Servidor`, libera o firewall e
   passa a iniciar junto com o Windows. Se recusar, roda só até desligar o computador, na pasta em que está.
3. Para ser alcançado de fora, libere a porta TCP 47778 no roteador.
4. Ele se atualiza sozinho a cada nova versão do programa.

## Painel do servidor

Já vem dentro do servidor e é gravado **na mesma pasta** dele (`UCD-Painel.exe`). Abra pelo Menu Iniciar em
**UCD - Painel do servidor**.

Mostra se o servidor está rodando, a porta, o id do nó, os vizinhos conectados e o log, e permite iniciar, parar,
reiniciar e alterar as configurações. Sem administrador ele funciona em modo de leitura; para mudar algo, use o botão
**Como administrador**.

**Desinstalar o servidor:** `UCD-Servidor.exe --uninstall-service`.

**Já tinha um servidor 1.1.1 ou anterior?** Ele não recebe esta versão sozinho. Baixe o `UCD-Servidor` novo e abra uma
vez: ele substitui o instalado e mantém a configuração e os dados.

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
