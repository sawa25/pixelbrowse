#!/usr/bin/env python3
"""dialog_guard.py — фоновый «страж» нативных JS-диалогов вкладки (alert/confirm/prompt/beforeunload).

ЗАЧЕМ. Нативный `prompt()/confirm()/alert()` блокирует JS-поток вкладки. Если в этот момент НЕТ
живой CDP-сессии с включённым доменом `Page` (короткие соединения `mt_navigate.py`/`cdp_spa.Conn`
каждый раз закрываются), диалог «невидим» для CDP: `Runtime.evaluate`/`captureScreenshot`
молчат до таймаута, а `Page.handleJavaScriptDialog` на свежем сокете отвечает «No dialog is
showing» (прогон uitest1, 03.12.2026: «Переименовать…» в списке «Видео» вешало вкладку).
Лечение «задним числом» — только `Page.reload` по сокету вкладки (теряет состояние страницы).
Надёжное решение — держать ОДНУ долгоживущую сессию с `Page.enable`, которая отвечает на
`Page.javascriptDialogOpening` сразу: страница не зависает ни при каком клике (проверено:
событие приходит, `handleJavaScriptDialog` снимает диалог за миллисекунды).

ИСПОЛЬЗОВАНИЕ (запускать В ФОНЕ ДО кликов, которые могут открыть диалог; один страж на вкладку):
  python3 $PIXELBROWSE_ROOT/dialog_guard.py --tab 192.168.2.50:8080 [--browser chrome]
        [--log /tmp/dialogs.jsonl] [--answer confirm=no|yes] [--prompt-text "новое имя"]
  # по умолчанию: confirm/alert/beforeunload → отказ/закрыть (accept=false), prompt → отмена.
  # Смена ответа «на лету» без перезапуска: файл-команда  --control /tmp/dialog_guard.ctl
  #   (строки: `confirm=yes`, `confirm=no`, `prompt=ТЕКСТ`, `prompt=` (= отмена)).
  nohup python3 dialog_guard.py --tab HOST:PORT --log /tmp/dialogs.jsonl >/tmp/dg.out 2>&1 &
  # проверка: tail /tmp/dialogs.jsonl  (каждое событие: время, тип, сообщение, ответ)

Страж переживает навигацию/перезагрузку вкладки (сокет вкладки остаётся тем же); если вкладка
закрыта/пересоздана — завершается с кодом 3 (запустите заново). Ключ API/токены не пишет: логирует
только тип и текст сообщения диалога.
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


def read_control(path: str | None, state: dict) -> None:
    if not path or not os.path.exists(path):
        return
    try:
        for ln in open(path, encoding="utf-8"):
            ln = ln.rstrip("\n")
            if ln.startswith("confirm="):
                state["confirm"] = ln.split("=", 1)[1].strip().lower() in ("yes", "y", "true", "1")
            elif ln.startswith("prompt="):
                state["prompt"] = ln.split("=", 1)[1]
    except OSError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tab", required=True, help="подстрока URL вкладки (host:port стенда)")
    ap.add_argument("--browser", default="chrome")
    ap.add_argument("--log", default=None, help="JSONL-журнал диалогов")
    ap.add_argument("--control", default=None, help="файл команд (confirm=yes|no, prompt=ТЕКСТ)")
    ap.add_argument("--answer", default="confirm=no", help="начальный ответ на confirm: confirm=no|yes")
    ap.add_argument("--prompt-text", default=None, help="ответ на prompt (по умолчанию — отмена)")
    a = ap.parse_args()

    base = cdp_url(a.browser)
    tab = find_tab(base, a.tab)
    state = {"confirm": a.answer.strip().lower() in ("confirm=yes", "yes"), "prompt": a.prompt_text}
    ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=30, suppress_origin=True)
    ws.send(json.dumps({"id": 1, "method": "Page.enable"}))
    seq = 100
    print(f"dialog_guard: вкладка {tab['id'][:8]} {tab['url'][:60]} — слежу", flush=True)
    log = open(a.log, "a", buffering=1, encoding="utf-8") if a.log else None
    while True:
        try:
            raw = ws.recv()
        except websocket.WebSocketTimeoutException:
            read_control(a.control, state)
            continue
        except (websocket.WebSocketConnectionClosedException, OSError):
            print("dialog_guard: сокет вкладки закрыт — завершаюсь", flush=True)
            return 3
        d = json.loads(raw)
        if d.get("method") != "Page.javascriptDialogOpening":
            continue
        read_control(a.control, state)
        p = d["params"]
        typ = p.get("type", "?")
        if typ == "prompt":
            text = state["prompt"]
            accept, params = (text is not None), {"accept": text is not None}
            if text is not None:
                params["promptText"] = text
        elif typ == "confirm":
            accept, params = state["confirm"], {"accept": state["confirm"]}
        else:  # alert / beforeunload
            accept, params = (typ == "alert"), {"accept": typ == "alert"}
        seq += 1
        ws.send(json.dumps({"id": seq, "method": "Page.handleJavaScriptDialog", "params": params}))
        rec = {"t": time.strftime("%H:%M:%S"), "type": typ, "message": (p.get("message") or "")[:200], "accept": accept}
        print("dialog_guard:", json.dumps(rec, ensure_ascii=False), flush=True)
        if log:
            log.write(json.dumps(rec, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    sys.exit(main())
