#!/bin/bash
# Launch a SEPARATE Google Chrome instance with CDP on port 9223.
#
# Key features:
#   - Uses a dedicated user-data-dir so it does NOT interfere with your
#     main Chrome session (VPN, profiles, extensions).
#   - Runs on port 9223 (Yandex Browser uses 9222).
#   - Both browsers can run simultaneously.
#
# Usage:
#   bash start-chrome-cdp.sh
#
# After starting:
#   1. Log in to sites in this Chrome window.
#   2. Screenshot a tab:
#      python3 cdp-screenshot-tab.py <pattern> --browser chrome --out /tmp/shots
#
set -euo pipefail

PORT="9223"
PROFILE_DIR="$HOME/.config/pixelrag-chrome-cdp"
CHROME_BIN="/usr/bin/google-chrome-stable"

echo "=== PixelRAG: Google Chrome CDP launcher ==="
echo "    Browser: Google Chrome"
echo "    Port: $PORT (fixed for Chrome)"
echo "    Profile: $PROFILE_DIR"
echo ""

# --- 1. Check if CDP is already responding on this port ---
if curl -s --connect-timeout 2 "http://localhost:$PORT/json/version" > /dev/null 2>&1; then
    echo "[OK] CDP already active on port $PORT"
    # Страховка: CDP жив, а page-вкладок нет (окно закрыто в фоне) → вернуть окно.
    if ! curl -s --connect-timeout 1 "http://localhost:$PORT/json/list" | grep -q '"type":[[:space:]]*"page"'; then
        echo "    -> page-вкладок нет: открываю вкладку/окно (PUT /json/new)"
        curl -s -X PUT "http://localhost:$PORT/json/new" > /dev/null 2>&1 \
            || curl -s "http://localhost:$PORT/json/new" > /dev/null 2>&1 || true
        sleep 2
    fi
    curl -s "http://localhost:$PORT/json/version" | python3 -m json.tool 2>/dev/null || true
    exit 0
fi

# --- 2. Make sure we don't kill the MAIN Chrome (different profile) ---
# Only kill Chrome processes that use OUR profile directory.
if pgrep -f "user-data-dir=$PROFILE_DIR" > /dev/null 2>&1; then
    echo "[1/3] Stopping previous PixelRAG Chrome instance..."
    pkill -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true
    sleep 2
    if pgrep -f "user-data-dir=$PROFILE_DIR" > /dev/null 2>&1; then
        pkill -9 -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true
        sleep 1
    fi
else
    echo "[1/3] No previous PixelRAG Chrome instance found."
fi

# --- 3. Create profile directory ---
mkdir -p "$PROFILE_DIR"

# --- 4. Launch Chrome ---
echo "[2/3] Starting Google Chrome on CDP port $PORT..."
"$CHROME_BIN" \
    --remote-debugging-port="$PORT" \
    --user-data-dir="$PROFILE_DIR" \
    --no-first-run \
    --no-default-browser-check \
    --disable-background-networking \
    --disable-sync \
    &

CHROME_PID=$!
echo "       PID: $CHROME_PID"

# --- 5. Wait for CDP endpoint ---
echo "[3/3] Waiting for CDP endpoint..."
for i in $(seq 1 30); do
    if curl -s --connect-timeout 1 "http://localhost:$PORT/json/version" > /dev/null 2>&1; then
        echo ""
        echo "[OK] Chrome CDP ready on http://localhost:$PORT"
        curl -s "http://localhost:$PORT/json/version" | python3 -m json.tool 2>/dev/null || true
        echo ""
        echo "Next steps:"
        echo "  1. Log in to the old MyTracker cabinet in this Chrome window"
        echo "  2. Screenshot the tab:"
        echo "     python3 cdp-screenshot-tab.py tracker.my.com --browser chrome --out /tmp/mt_old"
        echo ""
        echo "Port mapping (canonical):"
        echo "  - Yandex Browser: http://localhost:9222"
        echo "  - Google Chrome: http://localhost:9223"
        exit 0
    fi
    printf "."
    sleep 1
done

echo ""
echo "[ERROR] Chrome CDP not responding on port $PORT after 30s"
echo "  Check: ps aux | grep chrome | grep $PORT"
exit 1
