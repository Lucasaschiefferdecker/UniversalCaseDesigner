# Ajustes 0.25.5

1. **Removida** a opção "Cortar os furos só no final da capa" (`holes_last`): os furos são sempre cortados por último
   (casco + lábio -> sólidos -> raio da borda Z -> furos -> recomposição -> furos da tampa). Código da ordem antiga excluído
   (motor Python, `CaseParameters`, diálogo). Projetos antigos com a chave continuam abrindo.
2. **Recompor o fundo antes dos furos da tampa**: o objeto de recomposição agora é a base do aparelho **sem raio de borda Z**,
   extrudada para baixo a partir do fundo do bolso com **metade da espessura da tampa** (face superior colada na face
   interna da capa). Antes era o casco (com raio de borda Z) recortado por um prisma. Não depende mais de cópia do casco.
   Arquivos: `engine/case_builder.py` (`_floor_prism`, `restore_floor`).
