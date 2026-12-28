# Otimização de RAM e disco (0_47_9)

Vale para o motor direto de textura. A malha gerada é a mesma, bit a bit.

| Item | O que mudou |
|---|---|
| Suavização por partes | `mesh_melt`: blocos compactos com um anel de sobreposição por passada. Só entram quando a malha inteira não cabe com folga na RAM |
| Superfície base | calculada em blocos antes da suavização |
| Conferência | `par_mesh.edge_counts_blocks` (acima de 1 milhão de triângulos); volume em blocos menores |
| Núcleos | `direct_engine._in_flight`: menos lotes simultâneos com pouca RAM livre (vale para a geração dos lotes) |
| Disco | `ram_guard.BlockStore`: lotes na RAM quando há folga; disco se a previsão não couber ou a RAM apertar |
| Estimativa | 350 B/triângulo de partida (antes 600); o pico medido fica em `data/calibracao_ram.json` |
| Aviso | previsão de RAM/disco no andamento e no registro; não há caixa de confirmação |

## Medição (placa 60x40x6 mm, 5,4 milhões de triângulos, suavização Alta, Linux, 2 núcleos)

| | Pico Python/numpy na suavização | Tempo da suavização |
|---|---|---|
| Antes | 1841 MB | 11 s |
| Depois, com RAM de folga | 1846 MB | 11 s |
| Depois, com RAM apertada (blocos) | 792 MB | 19 s |

Testes novos: `tests/test_low_ram_0_47_9.py`.
