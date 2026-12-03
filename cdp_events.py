#!/usr/bin/env python3
"""cdp_events.py — фоновый сборщик консоли и сети вкладки (замена MCP chrome-devtools, когда его нет).

Одна долгоживущая CDP-сессия (Runtime/Log/Network.enable) пишет в JSONL ТОЛЬКО значимое:
  console  — `console.error/warn/assert` (тип + текст);
  exception — необработанные исключения (`Uncaught`/`TypeError`…);
  log      — записи браузерного Log (level error|warning: CSP, mixed content, a11y-issues…);
  net      — ответы со статусом ≥ 400 (метод, URL, статус);
  netfail  — оборванные запросы (`net::ERR_*`, с URL).
Ключи/заголовки/тела не пишутся. Перед чтением итога классифицируйте записи по списку «нормы» стенда
(для VCA — `doc/instr/refac_FULL_TEST2.md` §14.5): «норма» / «новая находка».

ИСПОЛЬЗОВАНИЕ (в фоне, ДО действий; один сборщик на вкладку; переживает навигацию/reload):
  nohup python3 $PIXELBROWSE_ROOT/cdp_events.py --tab 192.168.2.50:8080 --log /tmp/cdp_events.jsonl \
        >/tmp/cdp_events.out 2>&1 &
  tail -n 30 /tmp/cdp_events.jsonl      # смотреть после каждого значимого блока
Завершается кодом 3, если сокет вкладки закрыт (вкладка закрыта/пересоздана) — запустите заново.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

try:
    import websocket  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    print("нужен пакет websocket-client (pip install websocket-client)", file=sys.stderr)
    sys.exit(2)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pixelbrowse_browsers import cdp_url  # noqa: E402


def find_tab(base: str, substr: str) -> dict:
    tabs = json.loads(urllib.request.urlopen(base + "/json/list", timeout=5).read())
    for t in tabs:
        if t.get("type") == "page" and substr in (t.get("url") or ""):
            return t
    raise SystemExit(f"вкладка с «{substr}» в URL не найдена среди {base}/json/list")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tab", required=True, help="подстрока URL вкладки (host:port стенда)")
    ap.add_argument("--browser", default="chrome")
    ap.add_argument("--log", required=True, help="JSONL-журнал событий")
    a = ap.parse_args()

    tab = find_tab(cdp_url(a.browser), a.tab)
    ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=60, suppress_origin=True)
    for i, m in enumerate(("Runtime.enable", "Log.enable", "Network.enable"), start=1):
        ws.send(json.dumps({"id": i, "method": m}))
    out = open(a.log, "a", buffering=1, encoding="utf-8")
    reqs: dict[str, tuple[str, str]] = {}  # requestId → (method, url)

    def w(rec: dict) -> None:
        out.write(json.dumps({"t": time.strftime("%H:%M:%S"), **rec}, ensure_ascii=False) + "\n")

    print(f"cdp_events: вкладка {tab['id'][:8]} {tab['url'][:60]} — пишу в {a.log}", flush=True)
    while True:
        try:
            d = json.loads(ws.recv())
        except websocket.WebSocketTimeoutException:
            continue
        except (websocket.WebSocketConnectionClosedException, OSError):
            w({"k": "listener-exit"})
            return 3
        meth, p = d.get("method", ""), d.get("params", {})
        if meth == "Runtime.consoleAPICalled" and p.get("type") in ("error", "warning", "assert"):
            text = " ".join(str(x.get("value", x.get("description", ""))) for x in p.get("args", []))
            w({"k": "console", "type": p["type"], "text": text[:300]})
        elif meth == "Runtime.exceptionThrown":
            ex = p.get("exceptionDetails", {})
            w({"k": "exception", "text": (ex.get("exception", {}).get("description") or ex.get("text", ""))[:400]})
        elif meth == "Log.entryAdded" and p["entry"].get("level") in ("error", "warning"):
            e = p["entry"]
            w({"k": "log", "level": e["level"], "src": e.get("source"), "text": e.get("text", "")[:300], "url": (e.get("url") or "")[:140]})
        elif meth == "Network.requestWillBeSent":
            reqs[p["requestId"]] = (p["request"]["method"], p["request"]["url"][:150])
            if len(reqs) > 5000:
                reqs.clear()
        elif meth == "Network.responseReceived":
            r = p.get("response", {})
            if r.get("status", 0) >= 400 or r.get("status", 0) == 0:
                w({"k": "net", "status": r.get("status"), "method": reqs.get(p["requestId"], ("?", ""))[0], "url": (r.get("url") or "")[:150]})
        elif meth == "Network.loadingFailed":
            m_, u_ = reqs.get(p["requestId"], ("?", "?"))
            w({"k": "netfail", "err": p.get("errorText"), "method": m_, "url": u_})


if __name__ == "__main__":
    sys.exit(main())
