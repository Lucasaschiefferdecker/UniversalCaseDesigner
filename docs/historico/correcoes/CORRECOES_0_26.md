# Correções 0.26

- 3: círculo medido por DIÂMETRO no painel (o objeto guarda o raio).
- 4: objetos iguais selecionados são editados em conjunto (tudo, menos o nome); valores diferentes aparecem em branco ("vários").
- 5: editar uma cota move o(s) objeto(s) selecionado(s) (geometry/measurements.py: resolve_edit).
- 6: botão direito na imagem base: espelhar horizontal / vertical / os dois (troca os pixels; com Desfazer).
- 7: AVIF, HEIC/HEIF (pillow-heif), JPEG XL (pillow-jxl-plugin), TIFF, GIF, ICO, TGA, PSD... (project/image_formats.py). Pillow >= 11.3.
- 8: rebaixo: a margem de corte é um anel EXTRA depois da suavização plena na superfície (engine/cutters.py).
- 9: "Margem de erro de perfuração" (padrão 0,2 mm, base do aparelho): aplicada primeiro a todo furo/rebaixo; conector/microfone otimizados usam a medida do medidas_padrao.json depois, sem ela.
- Pendentes: 2 (Corrigir na pré-visualização) e 10 (correção na exportação, depende do 2).
