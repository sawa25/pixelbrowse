#!/bin/bash
# Запуск ОТДЕЛЬНОГО экземпляра Яндекс Браузера (клон штатного профиля) с CDP на порту 9224.
# Основной Яндекс (~/.config/yandex-browser), yandex9222 и Chrome:9223 не затрагиваются.
#
# Использование: bash start-yandex9224-cdp.sh (или глобально: yandex9224)
# Агент: --browser yandex9224 (или PIXELBROWSE_BROWSER=yandex9224)
set -euo pipefail

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

export YANDEX_CDP_PORT="9224"
export YANDEX_CDP_PROFILE="$HOME/.config/yandex9224-cdp"
export YANDEX_CDP_CLASS="yandex-cdp-9224"
export YANDEX_CDP_LOG="/tmp/yandex9224-cdp.log"
export YANDEX_CDP_LOCK="/tmp/pixelrag-yandex9224-cdp.lock"
export YANDEX_CDP_BROWSER_NAME="yandex9224"
export YANDEX_CDP_LABEL="клон штатного профиля"

exec bash "$ROOT/start-yandex-cdp.sh" "$@"
