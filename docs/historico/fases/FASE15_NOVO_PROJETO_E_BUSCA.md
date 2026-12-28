# Fase 15 — Novo projeto obrigatório e busca da Comunidade

## Novo projeto
- Ao criar um projeto o programa abre **antes** o diálogo "Novo projeto" (`ui/new_project_dimensions_dialog.py`).
  Marca, modelo, altura, largura e espessura são **obrigatórios**; só o raio de canto é opcional. Não existe "Pular".
  Cancelar não cria nada.
- Marca: Samsung, Motorola, Redmi/Xiaomi, Apple, Realme, LG, Infinix, Itel, Oppo ou "Personalizada..." (texto livre).
  Modelo: texto livre, em branco por padrão. Regras (sem Qt) em `project/device_brands.py`.
- Projetos antigos sem marca/modelo: menu Projeto > "Marca, Modelo e Dimensões do Aparelho...". Publicar exige os dois.

## Busca na Comunidade (`ui/community_dialog.py`)
- Parâmetros: texto, **marca** e **modelo** (preenchidos com os do projeto aberto) e filtros: ordenação, situação, nota
  mínima, downloads/comentários mínimos, datas de modificação (de/até), "só compatíveis", "só a versão mais recente".
- Botão **Buscar** em destaque. Depois de clicar, **nenhum parâmetro pode ser editado** até a busca terminar.
  "Cancelar busca" só habilita depois do tempo mínimo de busca pela rede (`ShareService.COMMUNITY_MIN_CANCEL_WAIT`, 3 s;
  janela total da rede `COMMUNITY_NETWORK_WINDOW`, 6 s). Resultados locais aparecem primeiro; a rede entra depois.
- Cada resultado: `Modelo` / `Marca: ...`, situação (**Local**, **Baixado** ou **Para baixar**, por cor), nota,
  comentários, data de modificação e downloads.
- Ranking dinâmico (`sharing/ranking.py`), não uma ordem rígida: nome 38% > nota 22% > situação neste computador 16%
  (feito/baixado **e** compatível sobe) > downloads 10% > comentários 6% + tendência (novidade) 8%.
  Ordens fixas opcionais: mais recentes/antigos, melhor/pior avaliados, mais/menos baixados, mais comentados.
- Compatível = marca igual (Redmi/Xiaomi vale por Redmi ou Xiaomi) e modelo igual ou contendo as palavras buscadas
  ("A06" encontra "Galaxy A06").

## Downloads
- Arquivos baixados ficam em `<pasta do programa>/data/downloads` (a pasta de execução), não na pasta do usuário.
  O que já existia em `~/.universal_case_designer/p2p/store` é movido para lá na primeira execução.
  Com `config_dir` próprio (testes/ferramentas) continua `<config>/store`.
- Baixados **não têm opção de excluir** (botão ausente e `ShareService.forget` recusa). Só o que o próprio usuário fez
  pode ser removido.
- Contador de downloads: a rede é P2P, não há contador global. Mostra o piso conhecido por este computador
  (`sharing/downloadstats.py`: usuários diferentes que terminaram de baixar daqui, ou quem serve o arquivo agora).

## Testes
`tests/test_community_search.py` (35 testes). Suíte completa: 561 testes; os 3 erros restantes são importações de
`pytest` ausente em testes antigos (já ocorriam na Fase 14).
