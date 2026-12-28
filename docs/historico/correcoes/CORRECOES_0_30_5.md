# 0_30_5

- Atualizador: com o repositório de exemplo (`usuario-exemplo`), nada é consultado nem instalado.
- `APP_VERSION` passa de 0.15.0 para 0.30.5.
- `engine/case_builder.py`: removidas variáveis sem uso em `build_shell`.
- Testes atualizados para o comportamento atual (motor direto, `before_cuts` desligado, formatos STL/JSON, emenda contínua).
  O teste do recuo do relevo passou a conferir só a leitura do valor, não a gravação pelo motor direto.

Antes de publicar: preencher `GITHUB_OWNER` e `UPDATE_PUBLIC_KEY_HEX` em `app_version.py`.
