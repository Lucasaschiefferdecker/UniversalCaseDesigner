# Espessura mínima: sem verificação na exportação e análise guiada por feições

## 1. A exportação nunca verifica parede fina
A verificação existe só na **pré-visualização 3D**. O diálogo de exportação não mede mais o STL gerado, não abre
o relatório de espessura e o `ExportResult` não carrega mais `thickness`/`thickness_note`. (A ferramenta de linha
de comando `tools/check_thickness.py` continua existindo para quem quiser conferir um STL à mão.)

## 2. Análise de espessura mais rápida (engine/thickness_features.py + engine/thickness_analysis.py)
Os presets de velocidade (exata / normal / rápida / muito rápida) foram **removidos**: existe um só modo, o mais
rápido. A opção "Precisão da análise" saiu das Configurações Globais; o campo antigo `thickness_precision` de um
`app_settings.json` já gravado é simplesmente ignorado.

### Algoritmo de amostragem guiada por feições
1. Os vértices da malha são soldados e monta-se a tabela de arestas. Uma aresta é **feição** quando os dois
   triângulos vizinhos formam mais de `flat_angle_deg` (0,5°) ou quando ela não tem exatamente dois triângulos.
   Cantos, suavizações (bevels/raios) e buracos (furos, rebaixos) sempre geram arestas assim.
2. **Zona de atenção** = tudo a até `reach + 2 x espaçamento` de uma feição (distância 3D, contando as duas
   paredes). Só ali se mede com densidade; mesmo ali a 1ª passada é grossa (espaçamento x 2).
3. **Trechos planos** (a tampa, o fundo...) viram uma malha esparsa: **um ponto por trecho plano e por célula
   de 10 mm** (`flat_spacing_mm`). Entre planos paralelos a espessura é igual em qualquer lugar.
4. **Refino em cascata**: se um ponto da malha esparsa ou da borda da zona sai fino, os vizinhos que foram pulados
   são medidos, rodada a rodada, até a região fina fechar (cobre, por exemplo, uma cunha: dois planos que se
   aproximam devagar, longe de qualquer aresta). Se passar de `max_refine_rounds`, mede o que sobrou por inteiro.
Resultado idêntico ao da varredura completa (testado: mesmas violações), com 80 a 95 % menos pontos medidos.

### Núcleos, memória RAM e cache
- **Todos os núcleos** por padrão (sem o teto de 8 do motor; se você definir "Paralelismo do motor Python", vale
  esse número). Processos auxiliares **persistentes** e **pré-aquecidos** quando a janela de pré-visualização liga a
  verificação. Sem pausas artificiais (`cpu_share` saiu): a análise roda em prioridade baixa do sistema.
- **RAM**: blocos de cálculo dimensionados pela memória do computador (até 25 % dividido entre os núcleos).
- **Cache em RAM** (4 % da RAM, 32 a 512 MB): o resultado de cada segmento fica guardado por um resumo do conteúdo
  (pontos, normais e triângulos). Depois de uma pequena edição, só os segmentos que mudaram são medidos de novo.
  O modelo oculto de 6 segmentos também fica em cache enquanto os dados do projeto não mudam.
- Grade de segmentos de 8 mm alinhada ao mundo (os mesmos segmentos de uma verificação para a outra).

### Parâmetros (`ThicknessConfig`)
`sample_spacing_mm` 0,8 · `flat_spacing_mm` 10 · `zone_coarse` 2 · `rays_per_sample` 9 · `flat_angle_deg` 0,5 ·
`influence_mm` (0 = automático) · `segment_mm` 8 · `workers` (0 = todos) · `guided` (False = varredura completa,
para comparar) · `use_cache` · `max_refine_rounds` 200.

### Modelo oculto fixo em 6 segmentos
A pré-visualização usa os segmentos de arredondamento do projeto (1 a 32, padrão 6). A verificação de espessura
mede SEMPRE num modelo oculto com as arestas fixas em 6 segmentos (a opção "Análise rápida" saiu das Configurações:
não há mais como desligar) e pinta o resultado no modelo real. O modelo oculto nunca é mostrado nem exportado.

### Modelo oculto gerado pelo mesmo motor da pré-visualização
O modelo oculto de 6 segmentos é gerado pelo motor Python (`thickness_proxy._engine_builder`), o mesmo da
pré-visualização. Sem o `manifold3d` a construção falha e a verificação cai, sem aviso, na malha real de 32 segmentos.
O resultado fica em cache, então só a primeira verificação paga a geração.
