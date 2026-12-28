# 0_46_2: base antiga (0_46) + otimizações de memória da 0_46_1

Base oficial: UniversalCaseDesigner_0_46_sobre_base_antiga. Da 0_46_1 foram trazidas SOMENTE as ideias de uso de RAM
da texturização (nada mais difere entre os dois pacotes).

- texture_engine/memory.py (novo): blocos, memória secundária em disco (np.memmap temporário), limite automático de triângulos pela RAM livre.
- texture_engine/apply.py: refino, classificação, suavização, fade e deslocamento em blocos (sem temporários do tamanho da malha); resultado idêntico ao anterior (mesma ordem de triângulos).
- texture_engine/case_hook.py: limite reduzido conforme a RAM livre, até 3 tentativas após MemoryError (metade do limite + disco), avisos no relatório.
- settings_manager.py + ui/global_settings_dialog.py: "Memória da texturização" (usar disco, limite automático, % da RAM livre 20–90, padrão 60).
- ui/editor_page.py: repassa as opções ao processo auxiliar (variáveis UCD_TEX_*).
- tests/test_texture_memory.py (novo).
