# Histórico de versões

## 1.2.2

- A página da Release fica organizada: um único `SHA256SUMS.txt` no lugar de um `.sha256` por download.

## 1.2.1

**Verificação de atualização**
- Quando o GitHub recusa a consulta por excesso de pedidos, o programa descobre a versão pela página de Releases.
- Com o limite estourado, espera o horário de renovação em vez de insistir a cada 3 minutos.
- O aviso mostra o motivo real da falha, em vez de sempre perguntar se há internet.
- Botão do aviso legível no tema escuro.
- A Release passa a trazer um arquivo `.sha256` para cada download.

## 1.2.0

**Conjuntos e formas rápidas padrão**
- O programa já vem com 2 conjuntos (3 Cameras, Volume + Power) e 6 formas rápidas (Câmera, Flash, Microfone,
  Conector P2, Botão de power, Botão de volume).
- Eles se somam aos itens que você salvou. A atualização não apaga nada da sua biblioteca.
- Padrão excluído continua excluído; o botão **Restaurar padrões**, em cada aba, traz de volta.

**Versão única e servidor**
- Programa e servidor passam a ter a mesma versão e sair na mesma Release; o servidor é recompilado em toda versão nova.
- Painel do servidor embutido no UCD-Servidor: fica na mesma pasta, com atalho no Menu Iniciar.
- Abrir um UCD-Servidor novo substitui o que já estava instalado.

**Downloads**
- A versão portátil passa a se chamar `UniversalCaseDesigner-Portatil-…`.
- A Release deixa de anexar `UniversalCaseDesigner-source.zip` (use o "Source code" do GitHub).

**Atenção:** quem tem o UCD-Servidor 1.1.1 ou anterior precisa baixar o novo e abrir uma vez. O antigo não se
atualiza sozinho para esta versão; a configuração e os dados são mantidos.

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
