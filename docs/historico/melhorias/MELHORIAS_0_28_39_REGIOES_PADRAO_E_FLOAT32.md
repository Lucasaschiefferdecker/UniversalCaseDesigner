# 0_28_39: regiões padrão, preset "Laterais + suaves" e float32 global

- Regiões marcadas por padrão (e somente elas): Arredondamento tampa ↔ parede, Paredes externas, Cantos verticais,
  Arredondamento parede ↔ topo e Lábio externo (topo, parte plana). `texture_engine/apply.py: DEFAULT_REGIONS` e
  `texture_engine/depth.py: DEFAULT_SETTINGS["regions"]`. Projetos já salvos com outra escolha mantêm a escolha deles.
- O botão "Laterais + cantos" virou "Laterais + suaves" e marca esse mesmo conjunto.
- "Suavização com menos memória (float32)": padrão LIGADO e agora é global (Configurações Globais > Texturização >
  Malha da texturização), como as outras opções técnicas (`texture_melt_float32` em settings_manager.py e
  engine_options.py). Saiu da aba Regiões da janela Texturizar. Quando o app configura as opções globais, o valor global
  vale para todos os projetos, inclusive os salvos com a caixa desligada.
- A função `apply_texture(...)` continua com `melt_low_memory=False` como padrão do parâmetro (chamadas diretas e testes de
  comparação exata não mudam).
- Testes: tests/test_texture_phase5.py (novo teste dos padrões) e ajustes em test_texture_phase5/phase2_3.
- Não executado: a interface (PySide6).
