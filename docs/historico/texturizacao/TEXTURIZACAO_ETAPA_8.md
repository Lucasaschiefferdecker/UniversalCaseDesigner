# Texturização — Etapa 8 (0_35_0): suavização da malha

Aba **Profundidade > Suavização da malha**: Desligada (padrão) / Baixa / Média / Alta. Salvo em `texture.settings.smoothing`
(projetos antigos = Desligada).

## O que faz (`texture_engine/apply.py: smooth_values`)
Suaviza o **deslocamento** de cada vértice (um número em mm por vértice), não a posição: a direção de cada vértice
continua fixa, então a capinha **não encolhe**, a topologia não muda e a malha continua fechada. Cada passada move o
valor 50% em direção à média dos vizinhos (só entre vértices texturizados).

| Nível | Passadas |
|---|---|
| Baixa | 1 |
| Média | 3 |
| Alta | 6 |

A suavização acontece ANTES dos limites: a depressão máxima (espessura da parede livre) e a regra "regiões internas sem
relevo" valem sobre o resultado final. A altura máxima nunca passa de `profundidade`.
Efeito prático: tira o serrilhado de imagens pixeladas; marcas muito finas perdem altura (quanto mais alta, mais).
O alcance de uma passada é de ~1 aresta da malha, então o efeito visível depende da qualidade geométrica (Etapa 6).

Testes: `tests/test_texture_phase5.py` (30): redução de rugosidade, níveis monotônicos, limites preservados, malha fechada.
Interface só compilada (sem PySide6 aqui). Próximas: 9 texturas do sistema · 10 persistência completa · 11 furos e lábios.
