# Histórico de versões

## 1.1.1

- Windows: atalhos usam um arquivo de ícone próprio (ucd.ico) e o Explorer recarrega os ícones ao instalar.
- Instalador/atualizador (Setup.exe) com ícone próprio.

## 1.1.0

- Novo painel gráfico do servidor (UCD-Painel): estado, pares, log e configurações.
- Releases do servidor passam a incluir o painel.
- Ícones novos para o programa, o servidor e o painel.

## 1.0.2
- Linux: tema escuro e ícones corrigidos.
- Servidor (Windows): inicia no arranque, pedindo administrador só uma vez.

## 1.0.1
- Contato para revisão de banimento: lucassaschiefferdecker@gmail.com.
- A Release deixa de anexar os arquivos `.sha256` (o GitHub já informa o SHA-256 de cada arquivo).

## 1.0.0
Primeira versão pública.

- Linux: inicialização da rede com a sessão, aviso de erro sem tkinter e pasta de dados alternativa quando a do
  programa é só de leitura.
- Compilação x64 e x86 (em 32 bits, apenas o servidor).
- Atualizador escolhe o arquivo pelo sistema e pela arquitetura e recusa executável de outra arquitetura.
- Correção: os processos auxiliares criavam uma pasta de dados dentro de `engine/`.
- O servidor compilado tem versão e Releases próprias (`server-v*`).
- Documentação reorganizada; notas anteriores em `docs/historico/`.
