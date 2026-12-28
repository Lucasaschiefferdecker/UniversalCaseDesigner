# Aceleração por GPU (AMD / NVIDIA) — 0.28.8 + GPU

## 1. Renderização do 3D (3D Viewer e teste de textura)
Os dois usam a mesma classe (GLMeshView, QOpenGLWidget). Configurações Globais > Visualizador 3D > "GPU":
- Usar a GPU (desligado = renderização por software/CPU).
- Placa de vídeo: dedicada (padrão) / automático / integrada. Windows: grava a preferência de GPU do aplicativo
  (HKCU\Software\Microsoft\DirectX\UserGpuPreferences); Linux: DRI_PRIME e NVIDIA PRIME offload (só se houver NVIDIA).
- Caminho do OpenGL: automático / OpenGL do driver (QT_OPENGL=desktop) / software.
- Suavização de bordas (MSAA 0/2/4/8) e vsync.
- Mostra qual placa o OpenGL está usando e avisa (log + barra de status) se caiu em software.
Placa/caminho valem na próxima abertura do programa; MSAA/vsync no próximo 3D Viewer aberto.
Nunca sobrescreve variáveis de ambiente que o usuário já definiu.

## 2. Texturizador na GPU (experimental, desligado por padrão)
Perfil de uma texturização (modelo mini, 270 s com 1 thread): a consulta "ponto mais próximo em triângulos"
(envelope._query / closest_on_triangles) responde por ~22% do tempo; o resto é k-d tree, ordenações, agrupamentos e
passos esparsos da malha (pouco adequados à GPU). Só a parte aritmética densa foi levada à GPU. Ganho máximo teórico
~10-20% do tempo total (lei de Amdahl).
- Backends: CuPy (NVIDIA/CUDA) e PyOpenCL (AMD, NVIDIA, Intel). Opcionais: `pip install pyopencl` ou `cupy-cuda12x`.
- Precisão dupla (igual à CPU). Placa sem fp64 não é usada.
- Autotestes: compara com a CPU (tolerância 1e-9) antes de usar; erro em execução desliga a GPU na sessão e segue na CPU.
- Lotes pequenos ficam na CPU (limite configurável); GPU ocupada = a CPU faz o bloco.
- O subprocesso do 3D Viewer herda a configuração pela variável UCD_GPU_COMPUTE.

## Verificado sem placa de vídeo
- Texto do kernel OpenCL compilado como C (gcc) e comparado com a CPU: diferença < 1e-9 (inclui triângulos degenerados).
- Lógica de ambiente, registro do Windows (falso), detecção de placas (parsers), autoteste, fallback, ocupação.
## NÃO verificado
- Execução real em placa AMD/NVIDIA (PyOpenCL/CuPy) e a tela de configurações (PySide6).
