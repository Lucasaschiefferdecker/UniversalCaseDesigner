# 0_46_3: correção de malha e recursos do motor

## 1. Correção de malha
- A correção (consertar, remover faces/vértices ruins, unir vértices próximos, recalcular normais) roda antes e depois
  da texturização (`CaseBuilder._correct_mesh_for_texture`), somente quando o projeto tem textura ligada.
- A reconstrução/remalhagem regular da superfície continua ocorrendo uma única vez, dentro de `apply_texture`, depois
  da correção pré-textura e antes do deslocamento do relevo. Não é repetida no pós-processamento.
- No modo "textura antes dos recortes", a segunda correção acontece depois dos furos/recortes, na malha final.
- O diálogo de exportação identifica o grupo como "Correção da malha (antes e depois de texturizar)".
- O botão "Corrigir" (espessura, no visualizador 3D) é manual e não mudou.

## 2. Computador lento/travado (engine/resource_guard.py)
- Modo automático deixa núcleos livres (1 com 3-4 núcleos, 2 com 5 ou mais) e o teto caiu de 8 para 6; vale para o motor
  e para a análise de espessura (que antes usava TODOS os núcleos).
- Threads escondidas do numpy/BLAS limitadas (no programa e nos processos auxiliares).
- Processos auxiliares e a thread da exportação rodam com prioridade abaixo do normal.
- Piso de RAM livre (maior entre 768 MB e 8% da RAM total): antes de cada fase da texturização, se a RAM livre estiver
  abaixo dele o motor levanta MemoryError (e tenta de novo com disco e limite menor) em vez de deixar o Windows paginar.
  O processo auxiliar tem um vigia que se encerra com mensagem clara antes de o computador travar.
- Reserva de RAM da texturização subiu de 768 MB para 1 GB.
- Quem quiser outro número de núcleos continua podendo: Configurações Globais > threads do motor.
