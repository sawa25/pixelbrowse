#!/bin/bash
# Ставит глобальные команды pixelbrowse в ~/.local/bin как СИМЛИНКИ на bin/ этого каталога.
# Идемпотентно (можно запускать сколько угодно). Существующий ОБЫЧНЫЙ файл с таким же именем
# не удаляется, а переименовывается в <имя>.bak-<дата>. Симлинк просто перезаписывается.
#
# Использование:  bash install.sh        (каталог назначения: $PIXELBROWSE_BIN_DIR или ~/.local/bin)
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
BIN_DIR="${PIXELBROWSE_BIN_DIR:-$HOME/.local/bin}"
mkdir -p "$BIN_DIR"

# имя в ~/.local/bin : файл в bin/ (mcp-* — одна реализация, режим выбирается по имени вызова)
LINKS=(
    "chrome9223:chrome9223"
    "yandex9222:yandex9222"
    "yandex9224:yandex9224"
    "mcp-playwright-attach:mcp-attach"
    "mcp-devtools-attach:mcp-attach"
    "mcp-playwright-attach-yandex:mcp-attach"
    "mcp-devtools-attach-yandex:mcp-attach"
    "mcp-playwright-attach-yandex9224:mcp-attach"
    "mcp-devtools-attach-yandex9224:mcp-attach"
    "pixelbrowse-eyes:pixelbrowse-eyes"
    "pixelbrowse-design-qa:pixelbrowse-design-qa"
)

chmod +x "$ROOT"/bin/* "$ROOT"/start-*-cdp.sh "$ROOT"/*.py

for pair in "${LINKS[@]}"; do
    name="${pair%%:*}"; target="$ROOT/bin/${pair##*:}"; dest="$BIN_DIR/$name"
    if [ -e "$dest" ] && [ ! -L "$dest" ]; then
        mv "$dest" "$dest.bak-$(date +%F)"
        echo "backup: $dest -> $dest.bak-$(date +%F)"
    fi
    ln -sfn "$target" "$dest"
    echo "link:   $dest -> $target"
done

echo ""
echo "PIXELBROWSE_ROOT=$ROOT"
echo "Готово. Проверка: chrome9223 / yandex9222 / yandex9224 (идемпотентны, повторный запуск безопасен)."
