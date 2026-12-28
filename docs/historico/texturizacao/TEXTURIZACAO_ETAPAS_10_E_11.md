# Texturização — Etapas 10 e 11 (0_37_0): persistência completa e borda dos furos/lábio

## Etapa 10 — persistência no .ucdproj
Tudo o que a texturização configura fica em `texture.settings` (bloco opcional; projetos antigos abrem normalmente):

| Chave | Etapa | Padrão |
|---|---|---|
| `depth_mm`, `invert_relief` | 3 | 0,30 / falso |
| `test_width_mm`, `test_base_mm` | 4 | 30 / 1,5 |
| `tile_mm` | 5 | 20 |
| `regions` | 7 | tampa, paredes e lábio externos |
| `quality`, `detail_mm`, `max_triangles` | 6 | média, 0,15 mm, 3 milhões |
| `smoothing` | 8 | desligada |
| `holes_margin_mm` | 11 | 0,6 |

Chaves ausentes recebem o padrão; valores inválidos são saneados (números presos ao intervalo, textos
desconhecidos voltam ao padrão). Erro encontrado e corrigido nesta etapa: uma qualidade salva como lista
quebrava o carregamento (`quality` agora só aceita texto conhecido).
A imagem final continua não sendo gravada: é recalculada da escala de cinza + edições.

## Etapa 11 — furos e lábio (`rim_fade` em `texture_engine/apply.py`)
Aba Profundidade > **Proteger borda dos furos/recortes** (0 a 10 mm; 0 = "desligado"; padrão 0,6 mm).
O relevo é **apagado gradualmente** (suave, 0 colado na borda → pleno a essa distância) perto de:
- paredes dos **furos** (câmera, botões, entradas) e de qualquer recorte;
- a **abertura do lábio**.
Borda = vértice de região texturizada que também pertence a um triângulo fora de qualquer superfície (parede de corte).
Resultado: o diâmetro e o acabamento dos furos ficam como o projeto definiu, com ou sem textura, e não há "dentes" na
borda. A suavização (Etapa 8) não consegue vazar relevo para a borda.

Escolha de projeto: em vez de texturizar "antes" ou "depois" dos recortes (o "antes" exigiria refazer as booleanas
com a malha texturizada, pesado e arriscado sem poder testar aqui), a textura é aplicada sobre a malha FINAL e
recuada da borda. Se preferir o modo "antes dos recortes" de verdade, é uma etapa à parte.

## Testes
`tests/test_texture_phase5.py` (35): fade da borda (0 na borda, 0,3 mm longe, sem a proteção chega até a borda),
configurações de ida e volta (JSON + validação), arquivo antigo com padrões, lixo saneado.
O teste de ida e volta com o objeto `Project` (arquivo e "sujo/limpo") só roda onde há PySide6: aqui foi PULADO.
Interface só compilada.

## Estado da texturização
Etapas 1 a 11 do documento prontas. Pendências: botão "Aplicar à capinha" (a aplicação é automática na exportação STL),
validação de espessura mínima como aviso próprio na janela.
Depois disso: itens 1 a 12 do documento (nada feito).
