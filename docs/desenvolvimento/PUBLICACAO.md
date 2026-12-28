# Atualização automática (GitHub)

## O que o usuário vê
1. Ao abrir (e a cada 30 min) o programa consulta a última Release. Havendo versão nova, **pergunta** se quer
   atualizar; "Agora não" abre o programa normalmente, com a faixa amarela no topo.
2. **Configurações Globais > Geral > Atualizar automaticamente**: instala na abertura sem perguntar e agenda
   `main.py --auto-update` (ou `UniversalCaseDesigner.exe --auto-update`) no Agendador de Tarefas (Windows) ou
   em um timer systemd do usuário / crontab (Linux). Padrão: desligado; intervalo 6 h.
   A tarefa não mexe nos arquivos com a janela aberta e nunca pede administrador: para atualizar com o programa
   fechado, instale-o numa pasta em que o usuário possa gravar. Registro: `data/updates/auto_update.log`.

## Instalador
- **Windows:** `python build/build.py instalador` gera `UniversalCaseDesigner-Setup-<versão>.exe` (Inno Setup 6.3+).
  - Manual: assistente que pergunta se instala para todos ou só para o usuário, a pasta e o atalho.
  - Automático: o programa baixa o Setup da Release, confere o SHA-256 e o executa em silêncio. O Setup encerra o
    programa, remove a versão antiga, instala na mesma pasta e reabre. `data/` e as configurações ficam.
  - Em "Arquivos de Programas" o Windows pede a confirmação de administrador em cada atualização, e a tarefa
    agendada não instala sozinha (instala ao abrir o programa). Instalado "só para mim" atualiza sem perguntas.
  - Só o programa instalado pelo Setup usa o Setup. A pasta portátil continua usando o `.zip`, e o modo
    `--server` e o UCD-Servidor trocam os arquivos direto.
- **Linux:** o `-linux.zip` traz `instalar_linux.sh` (manual, ou `--silent`). As atualizações usam o mesmo `.zip`.

## Servidor (`main_terminal.py`, `--server`, UCD-Servidor)
Atualização automática **ligada por padrão**: confere ao iniciar e a cada `updates.interval_hours` (6), instala e
reinicia sozinho. Para desligar: `"updates": {"auto": false}` no `server_config.json`.
No Linux com systemd, o usuário do serviço precisa poder gravar na pasta do programa
(`sudo chown -R ucd:ucd /opt/ucd`). Rodando do código-fonte, use um ambiente virtual (venv): se o
`requirements.txt` mudar, o `pip install` falha no Python do sistema de distribuições recentes.

## Qual arquivo cada instalação baixa
| Como está rodando | Arquivo da Release |
|---|---|
| Python (qualquer sistema) | `UniversalCaseDesigner-source.zip` |
| Instalado pelo Setup, Windows 64 bits | `UniversalCaseDesigner-Setup-<versão>-x64.exe` |
| Portátil, Windows 64 bits | `UniversalCaseDesigner-windows-x64.zip` |
| Programa compilado, Linux 64 bits | `UniversalCaseDesigner-linux-x64.zip` |
| Servidor, Windows | `UCD-Servidor-windows-x64.exe` ou `-x86.exe` |
| Servidor, Linux | `UCD-Servidor-linux-x64` ou `-x86` |

A arquitetura é a **do programa que está rodando**: um executável de 32 bits continua em 32 bits, mesmo num
computador de 64. Antes de trocar um executável, o cabeçalho (ELF/PE) é conferido; arquitetura diferente é
recusada. Arquivo sem arquitetura no nome vale só para x64. A interface existe apenas em 64 bits.

O programa principal é compilado em **pasta** (`.exe` + `_internal`), por isso vem em `.zip`. Um executável nunca
baixa o código-fonte. `server_config.json`, `reference_nodes.json`, `medidas_padrao.json`, `data/` e projetos
existentes não são sobrescritos.

## Módulo P2P em segundo plano
`main.py --p2p-background` trata a linha de comando **antes** de qualquer código de atualização: nunca é
verificado, bloqueado nem encerrado. Arquivos em uso (inclusive o `.exe` dele) são **renomeados**
(`.ucd-old`), nunca apagados à força; ele segue rodando com o código antigo e já nasce atualizado na próxima
vez que a janela devolve a rede a ele.

## Como publicar uma versão
Programa: aumente `APP_VERSION`, faça o commit e envie `git tag v1.0.0 && git push origin main v1.0.0`.

Servidor compilado: aumente `SERVER_VERSION`, faça o commit e envie
`git tag server-v1.0.0 && git push origin main server-v1.0.0`. Essas Releases **não** podem ser marcadas como
"Latest" (o workflow já cuida disso), porque o programa principal consulta a Release "Latest".

No Linux a distribuição oficial é o código-fonte, publicado nas Releases do programa. Quem roda o servidor pelo
código Python recebe as atualizações dessas Releases, não das Releases `server-v`.

À mão: `python tools/set_repo.py dono/repositorio`, `python build/build.py ...`, `python tools/make_release.py` e
anexe à Release apenas os arquivos do que está publicando. Os executáveis Linux da tabela acima só existirão
quando forem publicados.

Enquanto `app_version.py` apontar para `usuario-exemplo`, nada é consultado nem instalado.

## Segurança
- Só HTTPS e só hosts do GitHub, inclusive nos redirecionamentos.
- O auxiliar elevado lê o `.zip` **uma vez**, confere o SHA-256 (e a assinatura, se configurada) e instala dessa
  cópia em memória: ninguém consegue trocar o arquivo depois do download.
- Opcional e recomendado: gere um par de chaves (`tools/make_release.py --gen-key`), coloque a pública em
  `UPDATE_PUBLIC_KEY_HEX` e assine cada release (`--sign`). Com a chave configurada, release sem assinatura válida
  é recusada.
- Caminhos do `.zip` com `..`, absolutos ou links são recusados.
- Instalação transacional: se qualquer arquivo falhar, tudo volta ao que era.
- Nunca apaga arquivos; não sobrescreve `data/` nem `.ucdproj` que já existam.
- Programa a partir do código-fonte: se `requirements.txt` mudou, roda `pip install -r` depois da instalação.

## Desenvolvimento
- `UCD_DISABLE_UPDATE_CHECK=1` desliga a verificação, `UCD_UPDATE_API_URL` e
  `UCD_ALLOW_INSECURE_UPDATE_HOST=1` apontam para um servidor de testes. **Só funcionam rodando do código-fonte**;
  o programa empacotado ignora as três.
- Se a tag publicada ficar à frente de `APP_VERSION`, o programa lembra a última Release instalada
  (`~/.universal_case_designer/update_state.json`) para não atualizar em laço.
- Testes: `python -m unittest tests.test_updates` (servidor GitHub falso local, sem internet).
