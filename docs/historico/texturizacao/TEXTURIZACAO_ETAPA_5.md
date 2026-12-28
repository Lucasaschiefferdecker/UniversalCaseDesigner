# Texturização — Etapa 5 (0_32_0): relevo na geometria da capinha

A textura **ativada** agora é aplicada automaticamente na **exportação em STL** (Projeto > Exportar, também no
pacote .zip com cortes). A pré-visualização 3D e as análises de espessura/overhang NÃO aplicam o relevo.
Se algo falhar, o relatório da exportação registra o motivo e a capinha sai lisa (a exportação não quebra).

## Como funciona (`texture_engine/apply.py`, `texture_engine/case_hook.py`)
Depois dos furos, do lábio e da interseção com o envelope, sobre a malha final (sem Boolean, sem manifold3d):
1. **Seleção**: triângulos com os 3 vértices a ≤ 0,08 mm do envelope externo (caixa de cantos arredondados +
   raio da borda Z). Paredes internas, bolso e paredes dos furos não entram.
2. **Refino conforme**: só a região externa é subdividida até a aresta ≈ tamanho do pixel (nunca menor que 0,08 mm);
   vizinhos acompanham sem frestas. A malha continua fechada. Orçamento de 4 milhões de triângulos: acima disso o
   tamanho da aresta sobe automaticamente (ex.: capinha 75x160 mm, textura 256 px em 20 mm -> ~2 milhões, ~4 s).
3. **Mapeamento**: projeção pelo eixo dominante da normal (topo/fundo = XY, laterais = YZ/XZ), sem espelhar vista
   de fora. A imagem repete a cada **"Largura da textura na capinha"** (novo campo na aba Profundidade, padrão 20 mm).
4. **Deslocamento**: cada vértice anda `depth_map` mm pela normal suave do envelope. Relevo sai para fora (a capinha
   fica até `profundidade` maior); **depressões são limitadas** a (espessura da parede − espessura mínima de impressão)
   para preservar a espessura. O relatório diz quantos vértices foram limitados.

## Limites conhecidos
- Emendas visíveis onde o eixo dominante troca (quinas arredondadas): é o mapeamento por caixa; melhorias possíveis depois.
- Região fixa = toda a superfície externa (inclui o topo plano do lábio). Escolha de regiões = Etapa 7.
- Borda dos furos e lábio: só o que cai na superfície externa é deslocado (Etapa 11 trata antes/depois dos recortes).
- Se a espessura mínima padrão ("Raio borda Z + 5 mm") for maior que a parede, depressões ficam em 0: ajuste a espessura
  mínima nos parâmetros.
- Sem manifold3d/PySide6 aqui: o motor foi testado com cascos sintéticos (testes), não com uma capinha real do projeto.

## Projeto (.ucdproj)
`texture.settings.tile_mm` (opcional; padrão 20). Projetos antigos abrem normalmente.

## Testes
`python -m pytest tests/test_texture_phase5.py` (14 testes). Suíte completa: 1488 passaram; as 5 falhas restantes já
existiam em 0_30_0 (test_edge_profile, test_phase25, 2x test_thickness_check, test_viewer_fixes) e test_transfer
(instável, rede).

## Próximas etapas
6 limites de resolução · 7 regiões · 8 suavização · 9 texturas do sistema · 10 persistência completa · 11 furos e lábios.
