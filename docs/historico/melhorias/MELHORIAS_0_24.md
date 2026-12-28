# Melhorias (sobre a 0.23.2)

## 1. Flash: margem de corte nos DOIS lados
Causa: o papel **Flash** é um "rebaixo" (profundidade 0,5 mm). O gerador usava o cutter de rebaixo, que só estende a
margem para FORA (lado inferior da tampa) e deixava o lado de dentro (superior) sem margem. Agora o Flash usa o mesmo
cutter passante da Câmera (`THROUGH_PATH_ROLES = ("camera", "flash")`): plano de espelhamento
no meio da parede e margem de segurança dos dois lados. Vale também para o STL do flash no `.zip` de cortes.

## 2. Raio de canto obedece "Segmentos de arredondamento"
Os cantos dos cutters usavam `max(16, 2 × segmentos)` e vários mínimos fixos (lábio ≥ 2, bevel do lábio ≤ 8,
retângulo de cutter ≥ 4). Agora todos os cantos usam exatamente `edge_segments` por quarto de canto
(`corner_segments()`); mínimo 1. Círculos continuam com no mínimo 32 pontos (`4 × segmentos` se maior).
Além disso, a suavização pós-malha (item 4) mexia nos vértices dos cantos e escondia o efeito.

## 3 e 4. Removidos da exportação: "Bevel de acabamento" e "Suavizar"
Saíram do diálogo, de `CaseParameters`, do script gerado e dos testes. Projetos antigos que ainda tragam
`post_finish_bevel` / `post_bevel_mm` / `post_smooth` carregam normalmente (os campos são ignorados).
Continuam: remover vértices ruins, consertar malha e recalcular normais.

## 6. Pré-visualização 3D (janelinha em "Propriedades", canto inferior direito)
- A cada **20 s sem mudança** no modelo (e só se o modelo 3D realmente mudou) uma thread roda o motor Python em segundo
  plano, gera o STL e o carrega **só na memória** (pasta temporária apagada; nada fica em disco).
- Arrastar = girar; roda do mouse = zoom; duplo clique = reenquadrar; botão **⛶** = tela cheia (Esc fecha);
  **⟳** = atualizar agora; **✕** = ocultar.
- **Oculta = zero processamento**: timer parado, geração cancelada, nada desenhado. O botão "🧊 3D" volta a mostrar.
  A escolha (visível/oculta) é lembrada.
- Sem o `manifold3d`: mostra o aviso com a instrução de instalação.
- O desenho é sob demanda (OpenGL; só redesenha ao interagir ou ao chegar uma malha nova).
- Código sem Qt (testado): `geometry/preview_export.py`, `preview_mesh.py`, `preview_camera.py`, `preview_scheduler.py`
  (`tests/test_preview.py`). Interface: `ui/preview_3d.py`. Nova dependência: `numpy`.
