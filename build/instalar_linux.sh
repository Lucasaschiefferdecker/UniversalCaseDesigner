#!/bin/sh
# Instala/atualiza o Universal Case Designer no Linux, a partir da pasta descompactada do -linux.zip.
#   ./instalar_linux.sh             manual (pergunta a pasta)
#   ./instalar_linux.sh --silent    automático (usa --dir, a instalação anterior ou o padrão)
#   opções: --dir PASTA
set -eu
APP=UniversalCaseDesigner
ORIGEM=$(cd "$(dirname "$0")" && pwd)
MARCA="${XDG_CONFIG_HOME:-$HOME/.config}/ucd-install-dir"
SILENT=0
DIR=""
while [ $# -gt 0 ]; do
    case "$1" in
        --silent) SILENT=1 ;;
        --dir) DIR="$2"; shift ;;
        *) echo "opção desconhecida: $1" >&2; exit 2 ;;
    esac
    shift
done
if [ -z "$DIR" ]; then
    DIR="$HOME/.local/opt/$APP"
    [ -f "$MARCA" ] && DIR=$(cat "$MARCA")
    if [ "$SILENT" = 0 ]; then
        printf 'Pasta de instalação [%s]: ' "$DIR"
        read -r resposta
        [ -n "$resposta" ] && DIR="$resposta"
    fi
fi
[ -f "$ORIGEM/$APP" ] || { echo "executável $APP não encontrado em $ORIGEM" >&2; exit 1; }
# o programa é x86_64: confere o computador ANTES de remover a instalação atual
case "$(uname -m)" in
    x86_64|amd64) ;;
    *) echo "este pacote é de 64 bits (x86_64); este computador é $(uname -m)" >&2; exit 1 ;;
esac
mkdir -p "$DIR"
DIR=$(cd "$DIR" && pwd)
[ "$DIR" != "$ORIGEM" ] || { echo "a pasta de destino é a própria pasta de origem" >&2; exit 1; }
[ "$DIR" != "/" ] && [ "$DIR" != "$HOME" ] || { echo "escolha uma pasta só para o programa" >&2; exit 1; }

# encerra o programa instalado NESTA pasta
for p in /proc/[0-9]*; do
    [ "$(readlink "$p/exe" 2>/dev/null)" = "$DIR/$APP" ] && kill "${p#/proc/}" 2>/dev/null || true
done
sleep 2
for p in /proc/[0-9]*; do
    [ "$(readlink "$p/exe" 2>/dev/null)" = "$DIR/$APP" ] && kill -9 "${p#/proc/}" 2>/dev/null || true
done

# remove o programa antigo; data/ e configurações ficam
rm -rf "${DIR:?}/_internal" "${DIR:?}/${APP:?}"
for item in "$ORIGEM"/*; do
    nome=$(basename "$item")
    case "$nome" in
        data) continue ;;
        *.json) [ -e "$DIR/$nome" ] && continue ;;
    esac
    cp -a "$item" "$DIR/"
done
chmod +x "$DIR/$APP"

mkdir -p "$(dirname "$MARCA")" "$HOME/.local/share/applications"
printf '%s\n' "$DIR" > "$MARCA"
cat > "$HOME/.local/share/applications/universal-case-designer.desktop" <<FIM
[Desktop Entry]
Type=Application
Name=Universal Case Designer
Exec="$DIR/$APP"
Icon=$DIR/_internal/assets/icons/app.png
Terminal=false
Categories=Graphics;
FIM
echo "Instalado em $DIR"
