# 0_47_11 - o disco como memória no motor direto de textura

## O que mudou
- Solda por chave em faixas, com arrays no disco (`texture_engine/out_of_core.py`).
- Alturas, marcas e suavização final em blocos; lotes juntados no disco quando passam de 25% do orçamento.
- Com o disco ligado, o teto de triângulos vem do espaço livre em disco (antes: RAM + paginação) e
  `RamGuard.check()` não interrompe mais por falta de RAM.

## Medição (Linux, 2 núcleos, memória anônima limitada com RLIMIT_DATA)
Placa 300x200x10 mm, 7,4 milhões de triângulos, suavização Alta: com 700 MB a 0_47_10 falha e a 0_47_11
termina (48 s; 27 s sem limite), com a malha idêntica bit a bit.

## O que ainda exige RAM
- Suavização: a divisão em blocos usa uma tabela de vizinhança na RAM; o teste falha com 450 MB ou menos.
- União booleana da capinha (manifold3d), perfil do lábio, correção de malha e montagem do STL.
