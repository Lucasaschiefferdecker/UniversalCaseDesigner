# Fase 25 — Correção do "flood provocado", reputação, lista amarela e lista azul

Código novo: `sharing/reputation.py`, `sharing/blue_list.json`, `tools/make_blue_list.py`, `ui/identity_dialog.py`.
Alterados: `sharing/bans.py` (reescrito), `topology.py`, `netsearch.py`, `node.py`, `service.py`, `ui/network_status.py`,
`ui/share_controller.py`. Testes: `tests/test_phase25.py` (49). `test_topology.py` e `test_netsearch.py` ajustados à nova política.

## 1. A vulnerabilidade

Banimento só vale com evidência assinada pelo próprio acusado. O furo: um nó honesto assina envelopes que **terceiros
conseguem provocar**, e eles contavam como "inundação". Exemplo real: o aviso de falha `down` é assinado a cada vizinho que
cai; um atacante com ~60 identidades conecta e desconecta todas de uma vez e a vítima gera 60 `down` na mesma janela
= evidência de flood contra ela. Com a nova política (sem reputação = banimento eterno) isso seria devastador.

Correções, em camadas:
1. **Só consultas (`q`) valem como flood** (`FLOOD_EVIDENCE_KINDS`, conferido em `verify_evidence`). A consulta só nasce da
   pesquisa do próprio usuário e passa pelo balde `own_rate`.
2. **Invariante**: `_safe_own_bucket` reduz qualquer configuração para que `burst + rate*FLOOD_WINDOW < FLOOD_COUNT`.
3. **Teto de emissão do `down`** (`down_rate`/`down_burst`): o nó não assina enxurrada; a suspeita local continua marcada.
4. **Nunca assinar o que seria "malformado"**: registro próprio e respostas `sr` são validados antes de assinar
   (um catálogo local alimentado por terceiro não faz o nó assinar resposta inválida).
5. **Tipo desconhecido não é "malformado"** (antes uma versão mais nova do programa podia ser banida por tipos novos).
6. **Acusação limitada por incidente** (uma por alvo/motivo a cada 5 min): alvo na lista amarela continua errando e não
   obriga o nó a verificar 60 assinaturas por mensagem.

## 2. Política de reputação (decidida localmente por cada nó)

| Alvo da denúncia verificada | Resultado |
|---|---|
| Sem reputação | **Banimento eterno** |
| Confiável | **Lista amarela** (continua conectando, sinalizado) |
| Amarelo, 3.º incidente (evidências ≥ 5 min distantes) | **Banimento de 24 h** e **perda total da confiança** (histórico zerado) |
| Fim das 24 h | Em observação (sem confiança) por 30 dias |
| Observação + nova evidência posterior ao banimento | **Banimento eterno** |
| Amarelo sem novo incidente por 30 dias | Sai da lista amarela |

**Confiável** = visto há ≥ 7 dias, ≥ 20 interações (máx. 25/dia) em ≥ 3 dias diferentes, listado como vizinho por ≥ 2 outros
nós do mapa de rotas. Tudo medido pelo próprio nó que avalia. Banimentos eternos são repassados a nós que entram
(`perm_sync`, com a evidência original, que o receptor reverifica; idade máxima 180 dias) e cada receptor aplica a SUA visão
de reputação (para quem confia no alvo, é só amarela). `bans.json` passou para a versão 2 (a 1 é migrada).

## 3. Lista azul

`sharing/blue_list.json`, dentro do programa, **assinada com a chave Ed25519 das atualizações**
(`app_version.UPDATE_PUBLIC_KEY_HEX`). Editada à mão = assinatura inválida = lista inteira ignorada.
Cada entrada tem `n` (único, nunca reaproveitado) e `issued`. Ela cobre evidências **até** `issued`: o banimento eterno cai,
a confiança é zerada, o nó fica "azul", e cópias antigas da mesma evidência não o banem de novo. Evidência **posterior**
bane para sempre e a entrada não vale mais; para perdoar outra vez, o administrador publica outra entrada.
Só vale em quem instalou a atualização: nós não atualizados continuam banindo.

Fluxo do administrador:
```
python tools/make_blue_list.py genkey                          # uma vez; a pública vai em app_version.py
python tools/make_blue_list.py add <node_id> --key chave.hex --note "revisado"
# aumente APP_VERSION e publique a Release
```
**Antes de publicar:** troque `CONTACT_EMAIL = "email@exemplo.com"` em `sharing/reputation.py` e preencha
`UPDATE_PUBLIC_KEY_HEX`. Com a chave vazia a lista azul é aceita sem assinatura (mesma regra das atualizações).

## 4. Interface

`NetworkStatusWidget` (abas Comunidade e Configurações) ganhou um selo com a situação do próprio nó
(verde "Sem restrições", amarelo "Denunciado", laranja "Banido por 24 h", vermelho "Banido para sempre", azul "Lista azul")
e o botão **Identidade...**, que abre a janela com: o identificador do nó (copiar), a situação, o e-mail de contato com
**Copiar pedido de revisão** / **Abrir e-mail**, e duas tabelas coloridas (vizinhos conectados; nós sinalizados). A barra de
status também avisa quando o nó está denunciado/banido. Quem recusa um banido agora lhe diz a situação no `link_no`; ele só
mostra "banido" quando ≥ 2 nós diferentes dizem isso.

## 5. Limites honestos
- Identidades continuam gratuitas (Sybil, FASE22 S5). A reputação encarece o ataque pelo **tempo**, não o impede; as
  "testemunhas" são alegações dos próprios nós.
- Nós de versões antigas ainda assinam `down` em enxurrada e ainda contam `down` como flood; as correções 1–2 protegem
  quem já atualizou, mas a rede só fica protegida por inteiro quando todos atualizam.
- Banimento eterno por equivocação pode atingir um usuário que copiou a pasta de identidade para dois computadores:
  é o caso típico para o e-mail de revisão.
- A interface foi verificada só por compilação e por um teste de fumaça com PySide6 simulado (o real não instalou no
  ambiente de desenvolvimento): abra a aba Comunidade e a janela "Identidade..." uma vez para conferir o visual.
- Teste preexistente `test_swap_lets_a_newcomer_in_when_everyone_is_full` (e, sob carga, os de convergência) é instável por
  tempo e falhou também antes desta fase.
