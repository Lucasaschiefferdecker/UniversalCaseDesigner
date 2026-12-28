# EXE do servidor terminal (Windows)

## Compilar

1. Instale Python 3.11 ou mais recente, 64-bit, e marque **Add Python to PATH**.
2. Extraia o projeto para uma pasta gravável.
3. Execute `python build\build.py servidor` (veja build/LEIA-ME.txt).
4. O executável será criado em `dist/UCD-Servidor/UCD-Servidor.exe`.

O build usa PyInstaller e inclui somente o servidor sem interface gráfica; não inclui PySide6/Qt.

## Executar em segundo plano

Copie `dist/UCD-Servidor/UCD-Servidor.exe` e `dist/UCD-Servidor/server_config.json` para uma pasta permanente (por exemplo `C:\UCD-Servidor`). Dê dois cliques em `UCD-Servidor.exe`. Ele não abre terminal nem janela. Na primeira execução, o arquivo de configuração é criado se não existir; se você copiou o exemplo, ele será usado.

- Log do servidor: `server.log` (o caminho configurado em `logging.file`).
- Erros muito iniciais: `server-startup-error.log`.
- Dados e identidade: por padrão `server_data`, relativo à pasta do arquivo de configuração.
- Para encerrar: use o Gerenciador de Tarefas e finalize `UCD-Servidor.exe`. Para operação contínua/reinício automático, configure o Agendador de Tarefas do Windows ou use NSSM.

## Antes de usar publicamente

Abra `server_config.json` e ajuste `network.listen_port`, `network.advertise` (IP público fixo e porta, se este nó for semente), `network.seeds` e `relay.offer_relay`. Os nós de referência ficam no arquivo `reference_nodes.json`, ao lado do EXE (veja FASE27_ARQUIVO_DE_NOS_DE_REFERENCIA.md); `UCD-Servidor.exe --check` não existe no modo oculto, então valide com `python main_terminal.py --check -c server_config.json`. Autorize a porta TCP no firewall/roteador quando necessário. O exemplo vem com `advertise` vazio: o servidor pode iniciar, mas não gera convite público de semente sem configurar esse campo.

O programa não configura automaticamente o roteador nem garante que o Windows permita conexões de entrada. Teste com outro computador antes de depender dele como semente pública.
