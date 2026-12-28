# Melhorias 0_41_0

## Item 11 - Destaques azuis e vermelhos separados no visualizador 3D
- Nova linha "Mostrar:" na janela de pré-visualização 3D, com dois botões de liga/desliga:
  - **Vermelhos**: pontos finos de espessura (vermelho = abaixo do mínimo e amarelo = perto do mínimo; os dois
    são o mesmo assunto e andam juntos);
  - **Azuis**: saliências para TPU.
- A linha aparece só quando a chave geral "Destaques" está ligada (que continua mandando: desligada, nada é
  analisado nem pintado).
- É só um filtro de exibição: a análise continua e nada é recalculado ao alternar. Um multiplicador por tipo
  (`uMarkMask`) entra no shader antes de decidir a cor; esconder o vermelho deixa o azul/amarelo aparecerem
  onde antes eram cobertos (a prioridade vermelho > azul > amarelo só vale entre os tipos visíveis).
- Os botões começam ligados e valem só para a sessão (não há padrão nas Configurações Globais).
- Código: `ui/preview_3d.py` (`GLMeshView.set_mark_kinds`, `Preview3DOverlay._sync_mark_kinds`),
  `geometry/paint_field.py` (`mark_kind_mask`), `tests/test_mark_kinds.py`.
