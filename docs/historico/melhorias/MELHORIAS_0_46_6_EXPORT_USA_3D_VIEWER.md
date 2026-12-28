# 0_46_6: exportação usa o modelo pronto do 3D Viewer

- Configurações da janela Exportar valem na hora (gravadas no projeto a cada mudança; o 3D Viewer é avisado).
- Exportar STL nunca recria a capinha: pega o modelo pronto do 3D Viewer.
  - Modelo pronto (com textura, se configurada): grava direto.
  - Modelo liso e textura configurada ainda não calculada: o viewer calcula a textura e mostra nele mesmo; ao terminar, exporta.
  - Sem modelo: o viewer gera (com textura, se configurada); ao terminar, exporta.
  - Export só faz os processos secundários (suportes, pacote .zip). O .json não usa malha.
- Textura: suavização padrão "Baixa"; região "Tampa (fundo externo)" desligada por padrão (projetos já salvos mantêm o que tinham).
