# Melhorias 0_42_0

## Item 5 - "unable to allocate ... float" ao calcular pontos precisos
Não tive o traceback completo, então a correção cobre os DOIS lugares do sistema preciso que alocam memória em
massa; em ambos, faltar memória deixa de derrubar a verificação:

1. **Geração da nuvem** (`engine/thickness_features.py`, `sample_cloud`): os candidatos chegam a 5 milhões de
   pontos, cada um com vários vetores de 64 bits. Se a alocação falha (MemoryError), o teto de candidatos cai
   pela metade (mínimo 100 mil) e a nuvem sai um pouco mais espaçada. O espaçamento realmente usado já aparece
   no relatório ("Amostragem ajustada para X mm entre pontos").
2. **Medição dos raios** (`engine/thickness_analysis.py`, `_measure_segment`): os blocos de trabalho crescem com a
   RAM TOTAL do computador (`memory_budget`), mas a RAM LIVRE pode ser bem menor (outros programas, vários
   trabalhadores). Se faltar memória, os blocos caem pela metade e o segmento é refeito (resultado idêntico,
   só mais lento; pisos: 20 mil células e 500 pares). Vale também para os processos auxiliares.

Só quando nem o piso cabe o erro volta a subir, como antes.

Testes: `tests/test_memory_backoff.py` (4 testes, usam `monkeypatch` do pytest).
Além disso, rodei uma análise real no modo preciso numa placa fina: continua achando o ponto abaixo do mínimo.

Se o erro continuar, me mande a linha completa do erro (a que diz o tamanho e o "shape" do array): ela mostra
qual array estourou.
