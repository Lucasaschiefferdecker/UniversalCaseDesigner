# Texturas realistas e autorais (0_28_43 e 0_28_44)

14 texturas novas na aba **Sistema** (total 24), geradas por código em `texture_engine/system_textures.py`
(PNG prontos em `texture_engine/assets/system/`): couro rugoso, rocha, areia (ondulações), casca de árvore,
metal escovado, linho (tela), tricô, concreto, metal martelado, escamas, mármore (veios), tijolos,
carbono forjado e casca de laranja. As 10 antigas (chaves e ordem) não mudaram.

Regras de projeto (para funcionarem em 3D, não só como imagem):
- 1024 x 1024 px, escala de cinza, neutro 128, repetem sem emenda, determinísticas.
- Com 20 mm por repetição (padrão) 1 px = ~0,02 mm: nenhum detalhe útil abaixo de ~15 px (0,3 mm).
- Sem paredes verticais: bordas com rampa; sem degraus de 1 px (testes: percentil 99,5 do salto entre pixels <= 45 níveis,
  máximo <= 70). Fios, pontos e escamas sobem e descem de forma contínua (sem penhascos).
- Emenda testada (diferença na borda <= 3x a diferença típica entre pixels vizinhos).

Regenerar os PNG: `python tools/generate_system_textures.py --only-system`
(sem `--only-system` ele também substitui "Minhas texturas" pelas do catálogo).

## 0_28_44: 16 texturas autorais
ondas d'água, seigaiha (ondas japonesas), estrelas geométricas, cristal facetado, madeira (anéis e nós; chave
`madeira_aneis`, a `madeira` antiga não mudou), folhas, bolhas, cesto trançado, corda, terraços (curvas de nível),
xadrez escocês (tartan), sarja (jeans), ágata (bandas fluidas), rosácea, basalto (colunas) e pele de dragão.
Total do catálogo: 40. Mesmas regras e mesmos testes (`tests/test_texture_preview_0_28_42.py`).

Também na 0_28_44: o modelo de teste padrão (e primeiro da lista) é a **placa plana**.
