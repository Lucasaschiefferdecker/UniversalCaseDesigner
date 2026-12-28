# 0_28_7 - Menu Texturizar mais enxuto: opções técnicas foram para as Configurações Globais

A aba **Relevo > Acabamento** da janela Texturizar tinha 13 controles. Oito eram opções técnicas da malha que quase
ninguém troca de uma textura para outra (e todas vinham ligadas). Foram para **Configurações Globais > "Malha da
texturização (opções técnicas)"**, logo abaixo de "Memória da texturização", e valem para **todos os projetos**.

## Mudaram de lugar (Texturizar -> Configurações Globais)
| Opção | Campo global |
|---|---|
| Refazer a superfície como malha regular | `texture_regularize` |
| Malha de quadriláteros (quads) | `texture_quad_mesh` |
| Malha adaptativa que preserva as feições | `texture_adaptive_mesh` |
| Deslocamento geodésico | `texture_geodesic` |
| Mapeamento que acompanha a superfície | `texture_surface_mapping` |
| Emendar regiões vizinhas (tampa x parede) | `texture_seam_blend` |
| Processar só as áreas texturizadas | `texture_isolate_areas` |
| Guardar a malha preparada em disco (cache) + tamanho do cache + "Limpar cache da malha" | `texture_remesh_cache` |

## Ficaram na janela Texturizar (mudam o resultado de cada textura e é prático mexer ali)
Profundidade e Inverter relevo · Largura da textura · Suavização da malha · Proteger borda dos furos ·
Texturizar antes dos recortes · Fechar a volta sem emenda · Suavizar borda da região · Regiões · Qualidade · Teste.
A aba Relevo ganhou uma linha de dica dizendo onde as opções técnicas foram parar.

## Como funciona por baixo
- `texture_engine/engine_options.py` (novo, sem Qt): `configure()` chamado pelo aplicativo junto da configuração de memória
  (`ui/editor_page.py`); o valor vai também para a variável de ambiente `UCD_TEX_OPTS`, então o processo auxiliar da
  geração 3D herda, como já era com a memória.
- O global **vence** o valor gravado no projeto (os projetos antigos continuam com as chaves no .ucdproj, só que ignoradas).
  Sem `configure()` (testes, servidor, scripts) valem os valores do projeto: nada muda nesses casos.
- Usado em `texture_engine/case_hook.py`, `engine/case_builder.py` (isolamento) e `texture_engine/test_model.py` (cache do
  modelo de teste). A janela deixou de editar essas chaves, mas preserva as do projeto ao gravar.
- A janela de teste marca o resultado como "desatualizado" também quando uma opção global muda.
- Padrão de todas: **ligado**, igual ao de antes. Arquivos de configuração antigos (sem os campos novos) carregam com ligado.

## Testes
`tests/test_engine_options_0_28_6.py` (6 novos): padrão sem configurar, sobreposição, herança pelo ambiente, ambiente
corrompido, ida e volta do arquivo de configurações, arquivo antigo. `test_remesh_cache_0_47_7.py` passou a conferir os
controles no novo lugar. Suíte de texturas: 177 ok; 1 falha que já existia (`test_inward_clamp_preserves_wall`).
Interface só compilada (sem PySide6 aqui): vale abrir Configurações Globais e a aba Relevo para conferir o visual.
