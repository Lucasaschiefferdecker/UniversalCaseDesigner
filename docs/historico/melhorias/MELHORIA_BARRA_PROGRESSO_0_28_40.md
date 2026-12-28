# 0_28_40: barra de progresso (travava e o tempo restante só crescia)

Causa: a texturização (a etapa que mais demora) ocupava só 48→58% (ou 70→91%) da barra e não relatava nada por dentro;
o tempo restante era `percentual / tempo decorrido`, que subestima porque as etapas rápidas do começo fazem o ritmo parecer
alto. No modo "antes dos recortes" a correção de malha ainda emitia 66% no meio da textura (a barra pulava e ficava parada).

Mudanças
- `texture_engine/progress_hook.py`: relator opcional (fração 0..1 + texto) com janelas aninhadas; nunca volta atrás e nunca
  derruba a textura. Pontos de relato: classificação, remalhagem/refino adaptativo, passadas de refino por erro, deslocamento
  por região, passadas da suavização, limites e costura da área isolada.
- `engine/case_builder.py`: plano de etapas (`_PLANS` "plain" / "after" / "before") com faixas proporcionais ao tempo; a
  textura ocupa ~63% da barra (modo depois dos recortes) ou ~52% (antes dos recortes). `_stage(nome, texto, fração)` limita as
  mensagens (não inunda a interface). Se o modo "antes dos recortes" falhar, a barra segue o plano "depois" sem voltar atrás.
- `ui/task_progress.py`: o estimador aprende a forma da tarefa (mediana das últimas 6 execuções em
  `data/progress_history.json`, por tipo: `viewer-texture`, `viewer-texture-quick`, `texture-test-model`, `export-3d`).
  Sem histórico usa o ritmo médio, sem prometer menos do que o atraso já provou. A barra "anda sozinha" no máximo +3% e o
  texto da etapa mostra há quanto tempo ela roda.
- `perfil do lábio indisponível` agora vai para o log (antes as regiões do lábio sumiam em silêncio).

Testes: `tests/test_task_progress_0_28_40.py` (e `test_task_progress_0_28_34.py` continua passando).
Não executado aqui: a interface (PySide6) e uma geração real com manifold3d; os tempos reais só aparecem depois da 1ª
exportação concluída (o histórico começa vazio).
