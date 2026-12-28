# Fase 27 — Arquivo único dos nós de referência (interface + terminal)

## Problema
- A **interface** não tinha referência nenhuma de fábrica: `BUILTIN_SEEDS` era uma tupla vazia no código (mudar
  exigia editar Python e lançar nova versão) e não havia tela para as sementes importadas.
- O **terminal** lia as referências de `network.seeds` dentro do `server_config.json`, misturadas com o resto.

## Solução: `reference_nodes.json` (`sharing/refnodes.py`)
Um arquivo **só para isso**, editável à mão, lido pelos dois programas com o mesmo código.

```json
{
  "v": 1,
  "seeds": [
    "ucd://203.0.113.10:47778/<id de 64 hex>",
    {"invite": "ucd://[2001:db8::1]:47778/<id>", "note": "servidor da comunidade"},
    {"invite": "ucd://velho.example.org:47778/<id>", "enabled": false}
  ],
  "bootstrap": ["198.51.100.7:47778"]
}
```

- **Fase 28:** escreva as referências com um **nome DDNS** (`ucd://meuno.duckdns.org:47778/<id>`) em vez de IP; o nome é
  re-resolvido a cada tentativa e acompanha as trocas de IP do operador. IP fixo ainda funciona, mas gera aviso.
  Veja `FASE28_DDNS_NOS_DE_REFERENCIA.md`.
- `seeds`: nós com **identidade conhecida** (recomendado; o handshake recusa quem responder com outra chave).
  Aceita o texto do convite ou um objeto (`invite` ou `id`+`host`+`port`, `note`, `enabled`).
- `bootstrap`: só `host:porta`, sem identidade (menos seguro).
- Chaves que começam com `_` são comentários. `"enabled": false` desliga uma entrada sem apagá-la.
- **A ordem do arquivo é a ordem de consulta** da varredura da Fase 26.
- Entrada inválida nunca derruba o programa: é ignorada, vai para o log e aparece na janela/`--check`.
  Arquivo ausente, vazio ou corrompido = lista vazia. Limites: 256 KB, 64 sementes, 32 bootstrap.

## Onde o arquivo é procurado
| Programa   | Ordem |
|------------|-------|
| Interface  | `reference_nodes.json` ao lado de `main.py` / do executável |
| Terminal   | `network.reference_file` → `reference_nodes.json` ao lado do `server_config.json` → pasta do programa |

As sementes do arquivo viram as sementes **embutidas** (`SeedList.set_builtin`): não podem ser removidas pela
interface; as importadas pelo usuário (`seeds.json`) continuam funcionando e vêm depois. No terminal,
`network.seeds` continua valendo e vem antes das do arquivo.

O arquivo é relido toda vez que a rede é ligada: editar + desligar/ligar a rede basta. Com a rede ligada,
`ShareService.reload_references()` (botão **Recarregar**) entrega as referências novas ao nó na hora.

## Interface
Botão **Referências...** ao lado de "Identidade..." no indicador de rede (`ui/reference_nodes_dialog.py`):
lista as referências em uso, mostra os avisos do arquivo, **Abrir arquivo** (cria um modelo se não existe) e **Recarregar**.

## Terminal
- `network.reference_file` (opcional) no `server_config.json`.
- `python main_terminal.py --check -c server_config.json` mostra quantas referências leu e **falha (código 2)** se o
  arquivo tiver entradas inválidas ou se `reference_file` apontar para um arquivo inexistente.
- Na partida o log traz `nós de referência: N semente(s), M bootstrap`.
- `build\build.py` copia `reference_nodes.json` para `dist\UCD-Servidor\`.

## Ferramenta
```
python -m sharing.refnodes --init [arquivo]   # cria um modelo comentado (nunca sobrescreve)
python -m sharing.refnodes [arquivo]          # valida e lista (código 1 se houver entradas inválidas)
python -m sharing.refnodes --resolve [arquivo] # idem + resolve cada nome DDNS agora e mostra os IPs (Fase 28)
```

## Atenção ao atualizar
O atualizador sobrescreve arquivos da pasta do programa (só `data/` e `.ucdproj` são protegidos). Isso é de
propósito: uma nova versão pode trazer uma lista de referências atualizada. Referências **pessoais** do usuário
devem ser importadas pelo serviço (`add_seeds`, gravadas em `seeds.json` na pasta de configuração, que sobrevive
a atualizações). Quem roda o terminal e quer manter a lista própria pode deixar o arquivo ao lado do
`server_config.json` (ele tem prioridade sobre o da pasta do programa).

## Testes
`python -m unittest tests.test_refnodes` (25 testes: formatos, erros, limites, serviço, reload com a rede ligada,
terminal, `--check`). A janela Qt foi verificada só com stubs (sem PySide6 no ambiente de desenvolvimento).
