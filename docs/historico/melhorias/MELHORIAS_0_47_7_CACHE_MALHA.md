# 0_47_7 - Cache da malha preparada, barquinho de capinha e dica de custo

## O que mudou
1. **Dica de custo**: aviso curto perto do botão "Aplicar textura" (com botão "Ir para a aba Teste") e aviso completo no topo da aba Teste.
2. **Barquinho do tamanho de uma capinha**: 160 mm de comprimento por padrão (`texture_engine/test_model.py: BOAT_LENGTH_MM`); a janela usa o comprimento real da capinha do projeto quando consegue calculá-lo.
3. **Cache em disco da malha preparada** (`texture_engine/remesh_cache.py`), em `data/cache/malha_texturizacao`.

## Como o cache decide
Chave = hash exato da malha de entrada + regiões + tolerância + limite de triângulos + detalhe + opções de malha + versão do algoritmo.
Mudou o modelo base, as regiões ou uma opção de malha: a chave muda e a malha é recalculada (nada para "lembrar de invalidar").
Entradas antigas saem sozinhas (máx. 6 entradas e 25% do espaço livre / 6 GB). Gravação atômica; erro de disco = segue sem cache.

| Estágio | Guarda | Depende da textura? |
|---|---|---|
| base | malha-base regular da região | não |
| final | malha final + região + normais | só no modo adaptativo (hash da profundidade na chave) |
| teste | malha refinada do modelo de teste | não (só aresta e limite) |
| modelo | barquinho montado | não |

Medido na malha de teste: malha uniforme 0,4 s com cache contra ~8 s; adaptativa com outra textura 3,3 s contra 4,6 s (só a base é reaproveitada); resultado idêntico ao sem cache.

## Processo auxiliar do 3D Viewer
`main.py` grava a pasta do cache em `UCD_TEX_CACHE_DIR`; o processo `engine.build_worker` herda e usa a mesma pasta.

## Configuração
`remesh_cache` (padrão ligado) nas configurações da textura; botão "Limpar cache da malha".

## Não verificado
Janela (PySide6) só compilada e conferida no código. Não testado com o construtor real da capinha (manifold3d): se a malha de entrada não sair idêntica a cada geração, o cache não acerta (seguro, mas sem ganho). O relatório da exportação indica "malha reaproveitada" ou "calculada".
