# SciPy obrigatório, caixa de erro e modo translúcido

## 1. SciPy obrigatório
`scipy>=1.10` entrou no `requirements.txt`. Saíram os caminhos que só usavam numpy quando o scipy não existia:
`_NumpyIndex` e `_USE_SCIPY` (geometry/paint_mesh.py), grade hash de `salience_analysis.py`, `_near_hash` e `_USE_KDTREE`
(engine/thickness_features.py), fallback da pintura (thickness_paint.py, salience_paint.py) e união-busca em Python.
Tudo usa `scipy.spatial.cKDTree` e `scipy.sparse.csgraph.connected_components`.
O numpy continua instalado (é o tipo de array do próprio scipy), e a medição de espessura por raios
(engine/thickness_analysis.py, geometry/thickness_proxy.py) segue em numpy: o scipy não tem interseção raio-triângulo.

## 2. Caixa de erro (error_dialog.py)
`main.py` instala os tratadores antes de qualquer importação. Qualquer erro não tratado (importação de PySide6/scipy/numpy,
slots do Qt, threads, `__del__`) abre uma caixa crítica: QMessageBox com "Mostrar detalhes" e "Copiar detalhes"; sem Qt,
MessageBoxW nativo do Windows (tkinter em Linux/macOS). Erro de biblioteca ausente mostra o `pip install` certo.
Não repete o mesmo erro por 30 s, nunca abre duas caixas ao mesmo tempo e tudo vai também para `data/logs`.
Uso manual: `error_dialog.report_error(exc, "ao salvar")`. Modos sem janela (`--p2p-background`, `--elevated-*`) só gravam log.

## 3. Modo translúcido
Causa: o desenho só pintava 2 camadas por ponto da tela (a face da frente e a de trás mais próximas). Tudo que fica atrás
da 1ª parede (lábio, bolso, borda interna dos furos, parede do outro lado) nunca era desenhado, então a capinha parecia
"uma casca meio apagada" em vez de transparente. Confirmado com um protótipo WebGL equivalente (capinha oca com pilar interno).
Também corrigido: `glClear(GL_DEPTH_BUFFER_BIT)` rodava com `glDepthMask(false)` na 2ª classe de faces, o que não limpa a
profundidade (sem efeito visível nos testes, mas era incorreto).
Agora o modo translúcido SEMPRE desenha todas as paredes, de trás para a frente, sem teste de profundidade (não existe
mais a opção "Mostrar todas as camadas" nem o modo antigo). A opacidade configurada vale para UMA parede; paredes empilhadas somam.
A pintura de destaque continua opaca e por cima.
