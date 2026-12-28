# Melhorias 0_43_0

## Texturização: botão "Aplicar à capinha"
- Ativo sempre que há textura carregada. Grava as edições pendentes, liga "Texturização ativada" e avisa que o relevo
  entra na exportação STL (a pré-visualização 3D continua lisa). Sem região escolhida, avisa que nada será texturizado.
- Código: ui/texture_window.py (apply_to_case).

## Texturização: aviso de espessura mínima
- Linha laranja na janela, só quando necessário. Regra do motor: depressão permitida = parede - espessura mínima.
- Código: texture_engine/quality.py (thickness_warning). Testes: tests/test_texture_thickness_warning.py (6).

## Item 7: suportes já posicionados para imprimir
- Exportar > configurações > "Suportes já posicionados para imprimir" (padrão ligado). Cada suporte (pasta cortes do .zip)
  sai girado para a extremidade plana (lado de dentro do furo) ficar na mesa e a boca chanfrada para cima; centralizado
  em X/Y no zero, base em Z = 0. Rotações próprias (sem espelhar). Desmarcado = posição original do furo.
- Premissa: as duas opções do pedido ("boca chanfrada para cima" e "lado plano para baixo") são a MESMA orientação.
  Cada suporte é um arquivo separado, então "mesma posição X/Y" (centralizado no zero) foi o adotado; lado a lado só
  faria sentido num arquivo único.
- Código: engine/cutters.py (orient_for_print), engine/case_builder.py, geometry/case_parameters.py (support_print_orient),
  ui/export_3d_dialog.py. Testes: tests/test_support_orient.py.

## Item 2: Corrigir com esferas UV achatadas + união
- O "Corrigir" agora põe, em cada ponto fino (agrupados numa grade de 0,8 x o raio), uma esfera UV achatada (elipsoide
  de 8 x 14) e UNE à malha com o manifold3d; depois mede de novo e repete (até 4 passadas). A esfera sobe a falta de
  espessura acima da superfície e afunda no máximo 0,3 mm (nunca mais que metade da parede fina).
- Se o manifold3d faltar ou a união falhar, cai sozinho no método antigo (puxar vértices) e anota o motivo.
- FixConfig.method = "spheres" (padrão) ou "pull"; max_spheres = 4000 por passada.
- Código: geometry/thickness_fix.py. Testes: tests/test_fix_spheres.py (6, com backend falso).
- NÃO testado com o manifold3d real (não existe neste ambiente).

## Item 8: lábio acima de 0,8 mm
- Varredura de 14.112 combinações (altura 0,6 a 3,0; espessura 0,5 a 3; segmentos 1 a 32; bevel 0,3 a 1; com e sem
  sobreposição): o perfil 2D do lábio é sempre válido. A causa, se existir, está nas booleanas, que não rodam aqui.
- Proteção nova: se o perfil (recesso ou bevel) sair inválido, o lábio é feito sem ele e o relatório traz um AVISO.
- Código: engine/primitives.py (profile_issue), engine/case_builder.py (_lip_mesh).

## Não feitos
- Item 6 (overhang pintando pontos errados): precisa de print/modelo de exemplo.
- Item 10 (solução automática de overhang): depende do 6 e de decidir se mexe em ângulos ou remove material.
- Texturizar ANTES dos recortes: só se você quiser (refaz as booleanas).
