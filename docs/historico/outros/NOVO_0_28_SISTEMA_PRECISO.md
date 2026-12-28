# Sistema de verificação PRECISO (nuvem de pontos)

## Por quê
O sistema nativo é **guiado pelas feições da malha** (arestas entre triângulos não coplanares): mede mais perto de
cantos, suavizações e furos e quase nada nos planos. É rápido, mas a qualidade depende de como a malha foi montada
(pontos com muitas faces x poucas faces), e a medida é feita no modelo oculto de 6 segmentos.

O sistema **preciso** não olha a estrutura da malha: espalha uma **nuvem de pontos de densidade fixa** por toda a
superfície e mede cada ponto, **na malha real mostrada**.

## Como funciona
* `engine/thickness_features.sample_cloud`: candidatos densos por área, afinados numa grade 3D de célula `spacing`
  (sobra o ponto mais perto do centro de cada célula, **por orientação da normal**: as duas faces de uma parede fina
  caem na mesma célula e ganham um ponto cada). Se passar do teto de pontos, o espaçamento cresce sozinho.
* `ThicknessConfig(cloud=True, cloud_spacing_mm=0.5)`: `analyze_thickness` mede a nuvem inteira (sem zona, sem pool,
  sem refino). Mesmos relatórios, regiões, "Detalhes", "Corrigir" e "Copiar relatório" do sistema nativo.
* Pintura da superfície: continua refinando a malha só perto dos pontos medidos. Como os pontos são uniformes, a área
  pintada não muda com o número de triângulos (testado: 46,5 mm² com 44 triângulos, 46,3 mm² com 704).

## Onde mexer
* **Configurações Globais > Visualizador 3D**, grupos separados: *Pontos finos: verificação* (analisar, intervalo,
  destaques, espessura mínima), *Pontos finos: sistema de verificação* ("Sistema de verificação" Nativo | Preciso,
  "Distância entre pontos" 0,1–3,0 mm padrão 0,5, núcleos) e *Pontos finos: botão "Corrigir"*. Escolher **Preciso**
  abre um aviso (pode travar, lento, muita RAM); recusar mantém o nativo.
* **Visualizador 3D** (janelinha reorganizada em três blocos: barra de modos/ações, seção ESPESSURA, seção SALIÊNCIAS):
  * **Pontos precisos** (botão de CLIQUE ÚNICO, não é chave): limpa a pintura de espessura atual e repinta tudo com a
    nuvem precisa, uma vez. O resultado fica na tela até algo mudar (modelo novo, "Corrigir", mudança nas
    Configurações ou novo clique em **Verificar**); aí volta a pintura do sistema escolhido nas Configurações.
    Some quando o sistema Preciso já é o escolhido (toda verificação já é precisa).
  * **Ver pontos** (chave, azul quando ligada): desenha cada ponto medido por cima da capa (vermelho = abaixo do mínimo,
    amarelo = perto, verde = OK). Só existe quando há uma nuvem calculada.
  * **Verificar** (antes "Espessura"/"Saliências"): calcula agora com o sistema escolhido. **Detalhes** e **Corrigir**
    ficam à direita, só quando há resultado.
* Configurações salvas: `thickness_system` ("native" | "precise") e `thickness_precise_spacing_mm`.

## Custo
Superfície ≈ 30 000 mm². A 0,5 mm são ~120 mil pontos; a 0,25 mm, ~480 mil (quatro vezes mais).
Teto: `ThicknessConfig.max_samples` (1,5 milhão), acima disso o espaçamento aumenta sozinho.

## Testes
`tests/test_precise_system.py` (15 testes): contagem de pontos independente do número de triângulos, densidade,
faces opostas de parede fina, orçamento, resultado igual em malha grossa e densa, cores/centralização da nuvem,
área pintada, configuração e persistência. A parte OpenGL (botão e desenho dos pontos) não tem teste automatizado.
