# Melhorias 0.27

## 1. Furos por último (motor Python)
Nova ordem: casco + lábio -> objetos sólidos -> **raio da borda Z (envelope)** -> **furos** (laterais/frontais,
rebaixos, gravuras) -> recomposição do fundo -> furos da tampa.
Agora é **nativo**: a opção `holes_last` ("Cortar os furos só no final da capa") e a ordem antiga foram removidas.
Arquivos: `engine/case_builder.py` (`apply_cutters(phase=...)`).

## 2. Projetos
* **Novo projeto** pede o **nome do projeto** (obrigatório); também editável em "Marca, Modelo e Dimensões do Aparelho".
* O arquivo se chama **`projeto - marca modelo.ucdproj`**. "Salvar como" escolhe só a **pasta**; o nome não é editável.
  Colisão com outro arquivo -> ` (2)`, ` (3)`... Salvar normal regrava o arquivo do projeto.
* **Tela inicial**: cada projeto recente mostra nome, marca, modelo, pasta + botão **Ver** (abre o explorador com o
  arquivo marcado), nome do arquivo e data. Marca/modelo ficam no índice (`data/saves/index.json`); índices antigos são
  completados lendo o arquivo uma vez.

## 3. Tudo em `data/` (estado de fábrica)
Configurações, rede P2P (identidade, moderação, avaliações, sementes, banco temporário), Auto Save, logs, atualização,
`medidas_padrao.json`, biblioteca e **temporários** (`data/temp`, via `tempfile`) ficam em `data/`. Apagar `data/` zera o
programa (a pasta é recriada vazia). Dados de versões anteriores (`~/.universal_case_designer`, AppData) são **movidos**
(não copiados) uma única vez, para que apagar `data/` realmente zere. Exceção: `reference_nodes.json` (ao lado do `main.py`).
Servidor: `data_dir` padrão `data/server`, log em `data/logs/server.log`.

## 4. Pré-configuração com administrador (rede P2P e servidor) — veja `PRE_CONFIGURACAO_ADMIN.md`

## 5. Nós de referência: botão **Adicionar...** (semente `ucd://...` ou bootstrap `host:porta`) que valida, evita
duplicatas e **salva** no `reference_nodes.json`, já entregando ao nó se a rede está ligada.
