#!/bin/bash
# Запуск ОТДЕЛЬНОГО экземпляра Яндекс Браузера с CDP на порту 9222.
# Прямой аналог start-chrome-cdp.sh (Chrome:9223), порты не пересекаются.
#
# Ключевые свойства:
#   - Отдельный user-data-dir (~/.config/pixelrag-yandex-cdp) → основной Яндекс Браузер
#     пользователя (его вкладки/сессии/логины) НЕ трогается и работает параллельно.
#   - Это не прихоть, а требование Chromium: начиная с v136 флаг --remote-debugging-port
#     ИГНОРИРУЕТСЯ на профиле по умолчанию. Старая версия этого скрипта (pkill всех
#     yandex_browser + запуск на основном профиле) убивала рабочий браузер и больше
#     не поднимала бы CDP.
#   - Убиваются только процессы с нашим user-data-dir. Основной Яндекс и Chrome:9223 — никогда.
#   - Запуск бинарника напрямую (/opt/yandex/browser/yandex_browser), а не обёртки
#     yandex-browser: обёртка/фоновый процесс могут перехватить запуск и проглотить флаг.
#   - --ozone-platform-hint=auto — нативный Wayland (на XWayland окно «раздувается» при
#     перетаскивании между мониторами; тот же флаг у основного Яндекса, см. hypr session-commands).
#   - --class=yandex-cdp — отдельный класс окна (hyprctl clients), чтобы восстановление
#     сессии Hyprland (класс Yandex-browser → `yandex-browser ...`) не путало отладочное
#     окно с основным браузером.
#
# Использование:  bash start-yandex-cdp.sh   (или глобально: yandex9222)
# Дальше: залогиниться на нужных ресурсах в открывшемся окне; агент работает через
#   --browser yandex  (python3 mt_navigate.py --browser yandex ... / cdp-screenshot-tab.py ...)
#
set -euo pipefail

PORT="${YANDEX_CDP_PORT:-9222}"
PROFILE_DIR="${YANDEX_CDP_PROFILE:-$HOME/.config/pixelrag-yandex-cdp}"
YANDEX_BIN="/opt/yandex/browser/yandex_browser"
WM_CLASS="${YANDEX_CDP_CLASS:-yandex-cdp}"
LOG="${YANDEX_CDP_LOG:-/tmp/yandex-cdp.log}"
BROWSER_NAME="${YANDEX_CDP_BROWSER_NAME:-yandex}"
PROFILE_LABEL="${YANDEX_CDP_LABEL:-отдельный профиль}"

echo "=== PixelRAG: Yandex Browser CDP launcher ==="
echo "    Browser: Yandex Browser ($PROFILE_LABEL)"
echo "    Port: $PORT (browser key: $BROWSER_NAME)"
echo "    Profile: $PROFILE_DIR"
echo ""

if [ ! -x "$YANDEX_BIN" ]; then
    echo "[ERROR] $YANDEX_BIN не найден. Установлен ли yandex-browser-stable (.deb)?"
    echo "        Snap-версия не подходит: sandbox блокирует CDP."
    exit 1
fi

# --- 0. Замок: MCP-обёртки (playwright + devtools) стартуют одновременно вместе с Cursor и
#        обе вызывают этот скрипт. Без замка второй запуск увидел бы ещё не ответивший
#        браузер первого и убил бы его (шаг 3). Замок держится до выхода скрипта;
#        браузеру он НЕ передаётся (см. `9>&-` при запуске), иначе жил бы вечно. ---
LOCK="${YANDEX_CDP_LOCK:-/tmp/pixelrag-yandex-cdp.lock}"
exec 9>"$LOCK"
if ! flock -w 60 9; then
    echo "[ERROR] не удалось взять замок $LOCK за 60с (другой запуск завис?)"
    exit 1
fi

# --- 0. Гарантия видимого окна (нужна и идемпотентной ветке, и свежему запуску) ---
# Яндекс после холодного старта может самоперезапуститься в фон (в cmdline появляется
# --no-startup-window, добавленный самим Яндексом): CDP отвечает, а окон и page-вкладок
# нет (/json/list пуст). PUT /json/new открывает вкладку вместе с окном (Chromium >= 131
# принимает только PUT; старым сборкам подстрахуем GET-вариантом).
ensure_window_tab() {
    local tries="${1:-1}"
    for _ in $(seq 1 "$tries"); do
        if curl -s --connect-timeout 1 "http://localhost:$PORT/json/list" \
            | grep -q '"type":[[:space:]]*"page"'; then
            return 0
        fi
        echo "    -> page-вкладок нет: открываю вкладку/окно (PUT /json/new)"
        curl -s -X PUT "http://localhost:$PORT/json/new" > /dev/null 2>&1 \
            || curl -s "http://localhost:$PORT/json/new" > /dev/null 2>&1 || true
        sleep 2
    done
    return 0
}

# --- 1. CDP уже отвечает → идемпотентный выход; заодно чиним пропавшее окно ---
if curl -s --connect-timeout 2 "http://localhost:$PORT/json/version" > /dev/null 2>&1; then
    echo "[OK] CDP already active on port $PORT"
    ensure_window_tab 3
    curl -s "http://localhost:$PORT/json/version" | python3 -m json.tool 2>/dev/null || true
    exit 0
fi

# --- 2. Порт занят, но это не CDP (чужой процесс) → не продолжаем вслепую ---
if ss -tln 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$PORT\$"; then
    echo "[ERROR] Порт $PORT занят процессом, который не отвечает как CDP:"
    ss -tlnp 2>/dev/null | grep -E "[:.]$PORT " || true
    exit 1
fi

# --- 3. Зависший экземпляр НАШЕГО профиля (и только его) ---
if pgrep -f "user-data-dir=$PROFILE_DIR" > /dev/null 2>&1; then
    echo "[1/3] Stopping previous PixelRAG Yandex instance (profile $PROFILE_DIR)..."
    pkill -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true
    sleep 2
    if pgrep -f "user-data-dir=$PROFILE_DIR" > /dev/null 2>&1; then
        pkill -9 -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true
        sleep 1
    fi
else
    echo "[1/3] No previous PixelRAG Yandex instance found (основной Яндекс не трогаем)."
fi

mkdir -p "$PROFILE_DIR"

# --- 4. Запуск (setsid: переживает закрытие терминала; лог — в $LOG) ---
echo "[2/3] Starting Yandex Browser on CDP port $PORT..."
setsid "$YANDEX_BIN" \
    --remote-debugging-port="$PORT" \
    --user-data-dir="$PROFILE_DIR" \
    --class="$WM_CLASS" \
    --ozone-platform-hint=auto \
    --no-first-run \
    --no-default-browser-check \
    --disable-background-networking \
    --disable-sync \
    9>&- > "$LOG" 2>&1 &
BROWSER_PID=$!
disown "$BROWSER_PID" 2>/dev/null || true
echo "       PID: $BROWSER_PID (log: $LOG)"

# --- 5. Ждём CDP ---
echo "[3/3] Waiting for CDP endpoint..."
for i in $(seq 1 30); do
    if curl -s --connect-timeout 1 "http://localhost:$PORT/json/version" > /dev/null 2>&1; then
        echo ""
        echo "[OK] Yandex CDP ready on http://localhost:$PORT"
        curl -s "http://localhost:$PORT/json/version" | python3 -m json.tool 2>/dev/null || true
        echo ""
        echo "Next steps:"
        echo "  1. Залогиньтесь на нужных ресурсах в этом окне Яндекс Браузера (профиль отдельный,"
        echo "     логины основного Яндекса сюда не переносятся)."
        echo "  2. Агент: python3 mt_navigate.py --browser $BROWSER_NAME --tab <substr> info"
        echo "            python3 cdp-screenshot-tab.py <substr> --browser $BROWSER_NAME --out /tmp/shots"
        echo ""
        echo "Port mapping (canonical):"
        echo "  - Yandex Browser (yandex):     http://localhost:9222"
        echo "  - Yandex Browser (yandex9224): http://localhost:9224"
        echo "  - Google Chrome  (chrome):     http://localhost:9223"
        # Наблюдатель (~90с): если Яндекс самоперезапустится в фон (--no-startup-window)
        # и закроет окно через ~30с после старта — тихо вернуть вкладку/окно.
        # Важно: закрыть fd 9 (9>&-), чтобы наблюдатель не держал flock после выхода лаунчера.
        ( for _ in $(seq 1 18); do sleep 5; ensure_window_tab 1; done ) 9>&- & disown 2>/dev/null || true
        exit 0
    fi
    printf "."
    sleep 1
done

echo ""
echo "[ERROR] Yandex CDP not responding on port $PORT after 30s"
echo "  1. Процессы профиля:   pgrep -af 'user-data-dir=$PROFILE_DIR' | head"
echo "  2. Лог запуска:        tail -30 $LOG"
echo "  3. Порт:               ss -tlnp | grep $PORT"
echo "  4. Snap-версия Яндекса не подходит (sandbox блокирует CDP) — нужен .deb"
exit 1
