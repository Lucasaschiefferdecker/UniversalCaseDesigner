# Fase 14 — Configurações Globais e módulo P2P em segundo plano

## O que mudou para o usuário
- **Engrenagem ⚙** no canto superior esquerdo da tela inicial e do editor (CAD) → mesma tela de **Configurações Globais**.
- **Configurações Globais** (abas): *Geral* (idioma, salvamento automático), *CAD* (ímã/snap), *Rede P2P* (ativar/desativar,
  upload/download simultâneos — padrão 10 e 10 —, **limite de velocidade de upload e download — padrão infinito** —, espaço em disco, privacidade, moderação).
- **Aba Comunidade**: sem nenhuma opção; só status (🔴 não conectado · 🟡 procurando rede · 🟢 conectado) e informações.
- **Ativar a rede (1ª vez)**: pop-up de consentimento (módulo em segundo plano, necessário para a comunidade, permissão de
  administrador para o firewall) → UM pedido de administrador → liga. Recusou o administrador: nada é gravado e o pop-up volta
  na próxima vez que abrir a Comunidade.
- **Desativar** (só em Configurações Globais): aviso "Desativar sua contribuição reduz a qualidade da rede..." → segundo aviso
  "Isso também excluirá os dados baixados pela rede deste dispositivo..." → desativa e apaga. "Não" em qualquer um cancela tudo.
- **Reabrir a Comunidade depois de desativar**: pergunta se quer reativar. Nunca reativa sozinho.

## O que é apagado ao desativar
Depois que o usuário confirma os dois avisos, é apagado **tudo o que veio de outros usuários**: pacotes de outros autores
(inclusive os fixados), downloads incompletos (`*.part`) e caches de rede (`known_catalog.json`, `peers.json`, `bans.json`).
Mantido, porque foi feito pelo próprio usuário: seus projetos do CAD (`.ucdproj`, Auto Save, histórico de saves — outras
pastas) e **tudo o que você publicou, incluindo versões, correções e forks de projetos de outros autores** (o pacote tem o
seu `author_id`, então continua disponível localmente). Também ficam sua identidade, moderação/avaliações/sementes e configurações.

## Arquitetura
| Peça | Arquivo |
|---|---|
| Configurações gerais/CAD (`data/app_settings.json`) | `settings_manager.py` |
| Firewall (elevado, uma vez) + inicialização automática (Agendador de Tarefas) | `sharing/winsetup.py` |
| Módulo P2P em segundo plano (`main.py --p2p-background`) | `sharing/background.py` |
| Instância única + "passa a vez" janela ↔ módulo | `sharing/instance.py` |
| Ativar/desativar/limpar, padrões 10/10 | `sharing/service.py` (`prepare_system_integration`, `remove_autostart`, `purge_network_data`) |
| Estado vermelho/amarelo/verde, `activate()`/`deactivate()` | `ui/share_controller.py`, `ui/network_status.py` |
| Textos e fluxos de consentimento/desativação/reativação | `ui/p2p_flows.py` |
| Tela e engrenagens | `ui/global_settings_dialog.py`, `ui/home_page.py`, `ui/main_window.py` |

- **Firewall**: regra de entrada por *programa* (perfis Privado e Domínio), criada por um auxiliar elevado
  (`--elevated-firewall-setup`) que só roda `netsh` e termina. A regra é mantida ao desativar, então reativar não pede
  administrador de novo.
- **Inicialização automática**: tarefa do **Agendador de Tarefas** do Windows, "ao fazer logon" do usuário atual, sem
  privilégio elevado (como o Chrome faz), nome `Universal Case Designer - Rede P2P`. Primeiro tenta criar/remover sem
  administrador; se o Windows negar, usa o auxiliar elevado (`--elevated-task-setup`), que pede o UAC. Não usa mais a chave
  `Run` do Registro (se existir uma da versão anterior, ela é apagada).
- **Limite de velocidade**: upload e download (KB/s), na aba *Rede P2P*; **0 = infinito, que é o padrão**. Vale na hora.
- **Multithreading**: o nó tem um pool de threads próprio (2 por núcleo, de 8 a 32) para disco/JSON/hash; a limpeza ao
  desativar lê e classifica os pacotes em paralelo.
- **Janela × módulo**: só um processo é dono da rede. Ao abrir o CAD, ele pede a vez ao módulo (arquivo `handover.request`);
  ao fechar, devolve a rede ao módulo (se a rede continua ativada). Log do módulo: `~/.universal_case_designer/p2p/background.log`.
- **Nome no Gerenciador de Tarefas**: é o do executável. Empacotado (PyInstaller) aparece o nome do programa; rodando pelo
  código-fonte aparece `pythonw.exe`/`python.exe`.

## Teste manual (Windows)
1. Primeira vez: engrenagem → *Rede P2P* → **Ativar** (ou abra **Comunidade**). Confira o pop-up, UM UAC e o status 🟡→🟢.
2. `netsh advfirewall firewall show rule name="Universal Case Designer - Rede P2P"` deve listar a regra.
3. Feche o CAD: no Gerenciador de Tarefas o módulo continua. Abra o CAD: a rede passa para a janela (sem erro de porta).
4. Confira a tarefa: `schtasks /Query /TN "Universal Case Designer - Rede P2P"` (ou abra o Agendador de Tarefas).
   Reinicie o Windows: o módulo inicia sozinho. Desative a rede e confira que a tarefa sumiu (pode pedir UAC se o
   Windows negar a remoção sem administrador).
5. Desative: dois avisos → módulo some da inicialização; baixados somem; projetos do CAD e os que você publicou continuam.
6. Reabra a Comunidade: pergunta se quer reativar; "Sim" não pede UAC nem consentimento de novo.

## Testes automáticos
`tests/test_global_settings.py` (24 testes): configurações, comandos de firewall, UAC uma vez, tarefa agendada (XML, sem
administrador, com auxiliar elevado, remoção da chave antiga), instância única, padrões 10/10, velocidade infinita, pool
de threads, limpeza (inclui forks meus). Os fluxos de tela foram exercitados com um Qt simulado; a tela real precisa de teste manual.
