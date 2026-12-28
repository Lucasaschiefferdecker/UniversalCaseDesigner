# 0_28_9 - Texturizador: precisão geométrica, refino por erro e suavização de vales

Implementado sobre o motor existente (mesmo `apply_texture`, `adaptive.py`, `regularize.py`, `melt.py`, cache, isolamento). Nenhum
segundo texturizador foi criado.

## Modos de qualidade (Texturizar > Qualidade)
| Modo | Significado |
|---|---|
| Econômico / Baixo / Médio / Alto / Ultra | densidade de referência de 1 / 2 / 3 / 4 / 5 faces por pixel, na resolução ORIGINAL da imagem |
| Máximo | refina até o erro ficar dentro da tolerância; sem teto de passes ou de qualidade |
| Limitado | tamanho mínimo de pixel em mm; o mapa é REDUZIDO por média de área exata ANTES da escultura |

Política de precisão (em `texture_engine/precision.py`): tolerância = max(fração do modo x relevo, 3 x ruído estimado, meio nível
de cinza, 0,002 mm). Nenhuma aresta fica abaixo de meio pixel da fonte (por isso o Máximo converge sozinho). tempo e passadas máximas são só SEGURANÇA; memória e triângulos não têm limite (ver adiante).

Projetos antigos: Baixa/Média/Alta/Altíssima/Personalizada viram Limitado com o mesmo detalhe (resultado igual ao de antes);
Automático-qualidade vira Máximo e Automático-só o necessário vira Baixo. Padrão novo = Limitado 0,15 mm (igual à antiga Média).

## Pipeline (ordem real)
validar alturas (NaN/inf viram neutro) -> preparar fonte (original ou reduzida) -> plano de precisão -> malha-base + campo de tamanho
(textura, curvatura, borda; `adaptive.py`, agora com a tolerância do modo) -> **refino por erro** (`error_refine.py`) -> deslocamento
direto da fonte -> suavização progressiva -> limites de espessura. O refino por erro mede, em 3 pontos médios + centroide de cada
face, a diferença entre a fonte e a interpolação da malha; também subdivide arestas com degrau de altura grande (paredes de vale e
bordas) para haver vértices ao longo da transição. Divisão conforme (sem T-junctions), pontos novos projetados no envelope,
flips de Delaunay no fim. Faces que não melhoram na passada seguinte são congeladas (estagnação/ruído).

## Suavização
`melt.py`: a proteção de borda deixou de ser binária pela inclinação. Uma aresta íngreme só continua protegida se for um salto
isolado (força de borda vinda da imagem: gradiente em escala de pixel / gradiente suavizado). Parede contínua de vale tem a condutância
liberada progressivamente. Picos e fundos significativos não podem perder mais de 25 % da altura. Fora da máscara/contorno nada muda
(como antes). O despike/derretimento/limite de inclinação anteriores continuam (equivalem ao "denoising" opcional da especificação).

## Relatório (log da exportação)
modo, fonte original/reduzida, aresta-alvo, tolerância, ruído, passadas, triângulos acrescentados, menor aresta, erro médio/p95/máx.,
triângulos degenerados, tempo e motivo da parada.

## Testes
`tests/test_texture_precision_0_28_9.py` (16): A plano, B rampa, C vale em V (+ C2 parede íngreme), D vale em U, E pico, F borda real,
G ruído, H Limitado, I densidades, J Máximo (convergência e parada de segurança), K integridade, ids antigos, NaN/cancelamento,
política de tolerância, estimativa. Teste L (regressão): suíte de texturização antiga passa (29+4+17+7+16+... testes); testes que fixavam
os presets antigos foram atualizados (`test_quality_auto_0_47_3.py` foi reduzido; `test_texture_phase5.py`/`phase2_3.py` ajustados).

## Multinúcleo
A etapa nova usa os núcleos configurados em Configurações Globais (`workers`; 0 = automático, 1 = uma thread), pelo mesmo `resolve_workers`
do resto do motor. `error_refine.parallel_rows` divide em ~2 blocos por núcleo (threads; numpy/scipy soltam o GIL) a leitura da altura da
fonte em vértices e pontos de amostra, o erro por face em cada passada do refino, a força de borda por vértice e a estimativa final de
erro. Malhas pequenas ficam em uma thread. O resultado desta etapa é idêntico ao de uma thread (teste dedicado). Obs.: a remalhagem
regularizada que já existia particiona por núcleo e pode gerar uma malha-base ligeiramente diferente com outro nº de núcleos (antes disso).
A sandbox onde isto foi feito tem 1 núcleo, então o ganho de velocidade NÃO foi medido aqui.

## Sem limite de memória: o que faltar de RAM vai para o disco
Não existe mais limite de triângulos nem teto de RAM (o campo "Limite de triângulos" saiu da tela; valores antigos de projetos são
ignorados). Quando a RAM aperta, o excesso passa para o disco (memória secundária, arquivos temporários), na MESMA qualidade:
1. `memory.spill_if_low`: RAM livre abaixo do piso liga o modo disco e segue (antes levantava MemoryError). Chamado a cada fase.
2. O vigia do processo auxiliar (`build_worker`) deixou de encerrar o processo: liga o modo disco (e continua vigiando).
3. Refino por erro: MemoryError/`std::bad_alloc` numa passada liga o disco e REPETE a mesma passada (até 3 vezes); só para, mantendo a
   última malha válida, se nem o disco comportar ("sem memória nem espaço em disco").
4. `build_case`: MemoryError refaz a geração com o disco (2 tentativas), sem reduzir a qualidade. O 3D Viewer faz o mesmo com o processo
   auxiliar (o modo disco é herdado pelo ambiente `UCD_TEX_FORCE_DISK`).
Só falha se o DISCO temporário também não tiver espaço. Fica mais lento quando usa o disco; a qualidade não muda.
Restam só como segurança: tempo máximo do refino (1 h), estagnação do erro e passadas máximas de última instância. A visualização de
teste (barquinho/placa) ainda tem seu teto próprio de triângulos para o OpenGL, e o 3D Viewer recusa desenhar malhas enormes.
Testes: `tests/test_memory_ladder_0_28_9.py` (8).

## Limites conhecidos (honestos)
- Rodado só com numpy/scipy: sem PySide6, sem manifold3d (Booleans/furos) e sem Blender. A interface (`texture_window.py`) foi só compilada.
- O erro é medido em 4 pontos por face: feições menores que a face podem escapar da verificação (o campo de tamanho a priori ajuda).
- Faces nas emendas entre regiões de mapeamento diferente (tampa x parede x lábio) não entram no refino por erro; seguem a mistura de emendas.
- O refinamento depois da suavização (item 6.8) NÃO foi feito: o refino de vales acontece antes do deslocamento; a verificação pós-suavização
  restaura picos/fundos, mas não refaz a malha.
- Taubin e filtro bilateral de malha separados não foram adicionados (o derretimento com condutância de borda já cumpre o papel).
- Modelos de teste (barquinho/placa) usam a fonte original, mas ainda refinam de forma uniforme na aresta-alvo (sem laço de erro).
- Modos de densidade sobre imagens de 1024 px reais podem esbarrar no limite de segurança: use Limitado para texturas pesadas.
- `test_inward_clamp_preserves_wall` já falhava antes (conhecido).
