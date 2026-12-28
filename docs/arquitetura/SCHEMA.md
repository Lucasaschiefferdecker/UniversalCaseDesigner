# SCHEMA.md — Formato de exportação CAD (`ucd_cad_export_v1`)

Este documento descreve, campo a campo, a estrutura produzida por
`geometry/cad_export.py` (`build_cad_export(project)`), e que pode
ser gravada em disco através do menu **Arquivo → Exportar dados CAD
(.json)...** (`EditorPage.export_cad_data()`).

Esta exportação é **só de inspeção/validação manual** do formato
por enquanto. Ela **não faz nenhuma geometria 3D** — é um contrato estável
para o motor 3D (`engine/`) e para ferramentas externas, para que eles
não precisem ler o código-fonte do editor para saber o formato dos
dados.

Todo o resultado é composto só de tipos nativos de JSON (dict,
list, str, float, int, bool, null) — nenhuma classe do Qt aparece
na saída.

---

## Estrutura raiz

```jsonc
{
  "format": "ucd_cad_export_v1",
  "device": { ... },
  "faces": {
    "Traseira": [ ... ],
    "Inferior": [ ... ],
    "Superior": [ ... ],
    "Esquerda": [ ... ],
    "Direita": [ ... ]
  }
}
```

| Campo    | Tipo   | Descrição                                                                 |
|----------|--------|----------------------------------------------------------------------------|
| `format` | string | Identificador fixo de versão do formato. Hoje sempre `"ucd_cad_export_v1"`. Um exportador futuro deve checar esse valor antes de consumir o restante do arquivo. |
| `device` | object | Dimensões reais do aparelho, em milímetros. Ver seção **device** abaixo.   |
| `faces`  | object | Um dicionário com uma chave por face do aparelho. Ver seção **faces** abaixo. |

---

## `device`

Vem diretamente de `Project.get_device_dimensions()`. Estático por
projeto — não varia por face nem por objeto.

| Campo             | Tipo  | Unidade | Descrição                                   |
|-------------------|-------|---------|----------------------------------------------|
| `altura_mm`       | float | mm      | Altura do aparelho.                          |
| `largura_mm`      | float | mm      | Largura do aparelho.                         |
| `espessura_mm`    | float | mm      | Espessura do aparelho.                       |
| `raio_canto_mm`   | float | mm      | Raio de canto aplicado à silhueta do aparelho. |

---

## `faces`

Dicionário fixo com exatamente estas cinco chaves (mesmo que a face
não tenha nenhum objeto — nesse caso o valor é uma lista vazia):

* `"Traseira"`
* `"Inferior"`
* `"Superior"`
* `"Esquerda"`
* `"Direita"`

Cada valor é uma **lista de objetos** (ver seção **Objeto** abaixo),
na ordem em que existem na face dentro do projeto.

---

## Objeto

Cada item das listas de `faces.<nome_da_face>` representa um único
objeto gráfico (retângulo ou círculo) daquela face, convertido para
milímetros usando a escala calibrada da própria face
(`Project.pixel_to_mm(px, face)`).

### Campos comuns (presentes em todo objeto)

| Campo           | Tipo             | Unidade | Descrição                                                                                     |
|-----------------|------------------|---------|-------------------------------------------------------------------------------------------------|
| `uuid`          | string           | —       | UUID persistente do objeto (`object_id`). Único dentro do projeto inteiro, entre todas as faces. |
| `name`          | string           | —       | Nome de exibição do objeto (`object_name`), editável em `ui/objects_panel.py`.                  |
| `role`          | string           | —       | Papel funcional (`object_role`). Ver `objects/roles.py` para a lista de papéis conhecidos e o que cada um significa (câmera, botão, furo de alto-falante, etc.). Pode ser um valor não mais registrado em `roles.py` (projeto antigo) — nesse caso o editor já trata como `"personalizado"` ao carregar, mas o valor bruto salvo é o que aparece aqui. |
| `face`          | string           | —       | Nome da face à qual o objeto pertence (repete a chave do dicionário `faces`, útil quando o objeto é consumido fora do contexto do dict pai). |
| `shape`         | string           | —       | Forma geométrica do objeto: `"rectangle"` ou `"circle"`.                                        |
| `x_mm`          | float            | mm      | Posição X do objeto, já convertida para mm.                                                     |
| `y_mm`          | float            | mm      | Posição Y do objeto, já convertida para mm.                                                     |
| `rotation`      | float            | graus   | Sempre `0.0` nesta versão. Rotação de objetos ainda não é suportada pelo editor (adiado explicitamente). Campo já reservado para quando a rotação for implementada. |
| `depth_mm`      | float ou `null`  | mm      | Profundidade usada pelo motor 3D quando o papel tem operação `"rebaixo"` ou `"gravura"`. `null` quando não se aplica (ex.: furo passante atravessa toda a espessura do casco). |
| `tolerance_mm`  | float            | mm      | Folga/tolerância dimensional do objeto. `0.0` quando não definida.                               |
| `anchor`        | string ou `null` | —       | Ponto de referência usado ao posicionar o objeto. Ver `objects/anchors.py` para a lista de âncoras conhecidas. Hoje é só um dado guardado — não tem efeito funcional (não existe solver de posicionamento relativo ainda). |
| `relative_to`   | string ou `null` | —       | Reservado para uma futura referência a outro objeto (por `uuid`) usado como base de posicionamento relativo. Ainda não tem efeito funcional. |
| `role_operation`| string           | —       | Operação geométrica sugerida pelo papel (`objects/roles.py`): `"furo_passante"`, `"rebaixo"`, `"solido"`, `"gravura"` ou `"nenhuma"`. Ajuda o motor 3D a decidir a operação booleana sem precisar de uma segunda tabela de consulta. Sempre presente — mesmo um `role` desconhecido cai no fallback `"personalizado"` (`operation: "nenhuma"`) de `objects/roles.py`. |

### Campos específicos de forma

Só aparecem quando fazem sentido para o `shape` do objeto —
nunca os dois grupos ao mesmo tempo.

**Quando `shape == "rectangle"`:**

| Campo              | Tipo  | Unidade | Descrição                                          |
|--------------------|-------|---------|------------------------------------------------------|
| `width_mm`         | float | mm      | Largura do retângulo.                                |
| `height_mm`        | float | mm      | Altura do retângulo.                                 |
| `corner_radius_mm` | float | mm      | Raio de canto do retângulo. Ausente se o objeto não tiver `raio_canto` definido. |

**Quando `shape == "circle"`:**

| Campo       | Tipo  | Unidade | Descrição              |
|-------------|-------|---------|--------------------------|
| `radius_mm` | float | mm      | Raio do círculo.          |

---

## Exemplo completo (reduzido)

```jsonc
{
  "format": "ucd_cad_export_v1",
  "device": {
    "altura_mm": 150.0,
    "largura_mm": 70.0,
    "espessura_mm": 8.0,
    "raio_canto_mm": 6.0
  },
  "faces": {
    "Traseira": [
      {
        "uuid": "b3f1c2b0-1234-4a5b-9c3d-0a1b2c3d4e5f",
        "name": "Câmera principal",
        "role": "camera",
        "face": "Traseira",
        "shape": "circle",
        "x_mm": 20.5,
        "y_mm": 15.0,
        "rotation": 0.0,
        "depth_mm": 1.0,
        "tolerance_mm": 0.1,
        "anchor": "device_top_right",
        "relative_to": null,
        "radius_mm": 6.0,
        "role_operation": "rebaixo"
      }
    ],
    "Inferior": [],
    "Superior": [],
    "Esquerda": [],
    "Direita": []
  }
}
```

---

## Estabilidade do contrato

* Novos campos podem ser adicionados no futuro (ex.: quando a
  rotação ou o posicionamento relativo por `anchor`/`relative_to`
  forem implementados) — um consumidor deste formato deve ignorar
  campos desconhecidos em vez de rejeitar o arquivo.
* Uma mudança que quebre compatibilidade (remover ou renomear um
  campo existente, mudar a unidade de um campo) deve vir acompanhada
  da troca do valor de `"format"` para `"ucd_cad_export_v2"` (ou
  superior), preservando o valor antigo como uma versão legível por
  ferramentas que ainda esperam o formato anterior.

---

## `ucd_cad_export_v2` — modelo 3D e exportação

A partir da versão 0.20.0, existe um segundo formato de exportação,
gerado por `geometry/cad_model.build_cad_export_v2()` e consumido
pelo motor 3D em Python (`engine/`). Ele
**não substitui** o formato acima (`ucd_cad_export_v1`, gerado por
`geometry/cad_export.build_cad_export()`) — os dois convivem e são
gerados por funções diferentes; nada que já dependa do v1 quebrou.

Principais diferenças em relação ao v1:

* Todo objeto tem posição em **mm no sistema de coordenadas CAD 3D**
  (origem no centro geométrico do aparelho, `+X` largura, `+Y`
  altura, `+Z` espessura/frente) em vez de só x/y em mm relativos ao
  canto onde a imagem foi solta na tela (o v1 nunca subtraía essa
  origem — ver `geometry/face_transform.py` para a explicação
  completa e a convenção de fotografia que cada face exige).
* Cada objeto vira uma "operação" 3D completa: posição, tamanho e
  profundidade nos 3 eixos (`position_x/y/z_mm`, `size_x/y/z_mm`),
  já com a tolerância aplicada quando o papel funcional representa
  um corte (furo passante ou rebaixo — ver
  `geometry/export_validation.calculate_effective_geometry`).
* Inclui os parâmetros de fabricação da capinha (`case_parameters`:
  espessura de parede/fundo, folga, lábio frontal, bevel — ver
  `geometry/case_parameters.py`), que não existiam no v1.

Estrutura (resumida):

```json
{
  "format": "ucd_cad_export_v2",
  "device": {
    "width_mm": 70.0, "height_mm": 150.0,
    "thickness_mm": 8.0, "corner_radius_mm": 6.0
  },
  "case_parameters": {
    "wall_thickness_mm": 1.5, "back_thickness_mm": 1.2,
    "clearance_mm": 0.2, "front_lip_height_mm": 0.8,
    "front_lip_thickness_mm": 1.2, "case_corner_radius_mm": null,
    "resolved_case_corner_radius_mm": 7.5,
    "outer_bevel_mm": 0.4, "inner_bevel_mm": 0.3, "edge_segments": 6,
    "cutter_margin_mm": 1.0,
    "include_reference_device": true, "include_cutters": true,
    "post_weld_close_vertices": true
  },
  "objects": {
    "Traseira": [
      {
        "uuid": "...", "name": "Câmera principal", "role": "camera",
        "role_operation": "rebaixo", "face": "Traseira", "shape": "circle",
        "position_x_mm": 20.5, "position_y_mm": 15.0, "position_z_mm": -4.0,
        "size_x_mm": 12.2, "size_y_mm": 12.2, "size_z_mm": 1.0,
        "normal": {"x": 0.0, "y": 0.0, "z": -1.0},
        "rotation_x_deg": 0.0, "rotation_y_deg": 0.0, "rotation_z_deg": 0.0,
        "radius_mm": 6.1, "corner_radius_mm": null,
        "depth_mm": 1.0, "tolerance_mm": 0.1,
        "anchor": null, "relative_to": null
      }
    ],
    "Inferior": [], "Superior": [], "Esquerda": [], "Direita": []
  }
}
```

Ver `geometry/face_transform.py` (docstring do módulo) para a
explicação completa do sistema de coordenadas e de como cada uma
das 5 faces mapeia para um plano 3D. Ver `engine/case_builder.py`
para como este JSON vira geometria real.

`resolved_case_corner_radius_mm` (adicionado após uma revisão) é o
raio de canto EFETIVO da capinha, já calculado (`case_corner_radius_mm`
explícito, ou `raio do aparelho + wall_thickness_mm` quando `null`).
O motor 3D sempre lê este campo — ele nunca reimplementa
a regra de resolução, para não haver duas versões da mesma conta que
possam divergir.

`cutter_margin_mm` (adicionado após relato de furos "não cortados"
na prática) é a margem de segurança que todo furo/rebaixo ganha além
da medida exata, para o Boolean do motor Python conseguir varar de
verdade o material em vez de deixar faces coincidentes (coplanares).
Configurável no painel de exportação — aumente se algum furo ainda
aparecer incompleto, diminua se cortes vizinhos muito próximos
começarem a se sobrepor.

## Campo opcional `cutter_scale` (0.25)

Em cada objeto de `objects[face]`, só quando diferente de 1: `{"x": 0.8, "y": 1.0, "z": 1.0}`.
É a escala (eixos do mundo) aplicada ao cutter DEPOIS de pronto, em torno do centro do furo.
Usada pelo microfone "ovulado" (opção Otimizar microfone). Ausente = sem deformação.
`case_parameters` ganhou `optimize_connectors`, `optimize_microphones` e
`microphone_compression_pct`; `inner_bevel_mm` e `outer_smoothing_radius_mm` agora são
sempre o "Raio borda Z" da base do aparelho.

## Campo opcional `cutout_bevel_mm` por objeto (0.24.3)

Em cada objeto de `objects[face]`, só quando o furo/rebaixo tem suavização PRÓPRIA (mm, >= 0):
substitui `case_parameters.cutout_bevel_mm` (a "Suavização dos furos" global) apenas naquele objeto.
`0` = boca reta, sem suavização. Ausente = segue o valor global. No projeto (`.ucdproj`) o mesmo valor
fica em `suavizacao_furo_mm` do objeto (ausente/`null` = segue o global).
`case_parameters` não mudou; `front_lip_thickness_mm` (espessura do lábio) agora também é editável
na base do aparelho, além do diálogo de exportação.
