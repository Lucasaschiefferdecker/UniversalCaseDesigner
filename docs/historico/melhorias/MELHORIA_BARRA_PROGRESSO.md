# Barra de progresso com duas barras e ETA
- Barra 1 "Etapa atual": andamento suave dentro da etapa (não só passa de item para item).
- Barra 2 "Tarefa": % feito e % que falta.
- ETA: "Faltam ~X · decorrido · termina por volta de HH:MM"; cresce honestamente se uma etapa demora mais que o normal.
- Onde: rodapé do 3D Viewer (textura), teste da janela de textura, diálogo de exportação (texto).
- Código: ui/task_progress.py (ProgressEstimator sem Qt + TaskProgressWidget). Testes: tests/test_task_progress_0_28_34.py.
