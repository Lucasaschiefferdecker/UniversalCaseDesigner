0_46_10 - Correção das quedas (Qt6Core.dll, c0000409) em qualidade muito alta

CAUSA PROVÁVEL (não consegui reproduzir a queda aqui: sem Windows/PySide6/GPU; conclusão por leitura do código)
c0000409 com código 7 é o Qt abortando de propósito (qFatal). O caso que bate com o seu sintoma é
"QThread: Destroyed while thread is still running". O callback "renderização pronta" da janela de textura
(ui/texture_window.py: _on_test_done -> _end_test_run) soltava a única referência Python da thread enquanto ela ainda
terminava o run() (liberando os GBs da malha). Em qualidade média a thread termina na hora e a corrida quase nunca
perde; em "Altíssima" (10 milhões de triângulos) a liberação demora e o Qt aborta. O mesmo padrão existe nas outras threads.
Segunda causa, de memória: a malha de visualização usava ~6-10 GB de temporários (np.unique em linhas, tobytes() de ~720 MB
para a GPU); sem memória o Qt também aborta (std::bad_alloc).

FEITO
- ui/thread_guard.py (novo, ligado em main.py): toda QThread iniciada fica num registro até terminar de verdade;
  ao fechar o programa cancela e espera as threads (até 8 s; se alguma não terminar, encerra o processo sem destruí-la).
- Log de mensagens do Qt (qInstallMessageHandler): se o Qt abortar, o motivo fica no log do programa.
- Malha de visualização (geometry/preview_mesh.py) em blocos e float32: sem np.unique de linhas, sem hstack duplicado;
  suavização de normais só até 3 milhões de triângulos (acima disso, normais planas).
- Envio à GPU (ui/preview_3d.py) em pedaços de 32 MB, sem copiar a malha inteira; malha > 2 GB vira erro tratado, não queda.
- Testes: tests/test_crash_0_46_10.py (o teste da thread precisa de PySide6; no sandbox ele foi ignorado, rode no seu PC).

FALTA / NÃO VERIFICADO
- Não confirmei na sua máquina. Se ainda cair, envie data/logs/native_crash.log e o log do programa (agora com a mensagem do Qt).
- Revisão geral: pytest dos módulos de textura passou, exceto test_inward_clamp_preserves_wall (já falhava na 0_46_6).
- Pendências antigas: lábio sobressalente (item 10), lábio > 0,8 mm (item 8), paralelizar a etapa quad, estiramento do plano da tampa.
