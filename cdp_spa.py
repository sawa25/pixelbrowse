#!/usr/bin/env python3
"""Универсальная CDP-обёртка для автоматизации чужих SPA (Chrome на 9223).

Проектонезависима: паттерн вкладки задаётся аргументом. Умеет то, что нужно
для живых React-приложений (см. doc/instr/refac_FULL_TEST2.md §13):

  - trusted-клики мышью (React-делегирование), eval, навигация, скриншот
  - poll по DOM-флагу вместо sleep
  - lazy-дропдаун с поиском: открыть -> ввести текст -> выбрать пункт
  - blur-коммит: клик по нейтральной области после выбора

Использование (CLI):
  python3 cdp_spa.py --tab <url-substr> eval '<js>'
  python3 cdp_spa.py --tab <url-substr> nav <url>
  python3 cdp_spa.py --tab <url-substr> shot out.png
  python3 cdp_spa.py --tab <url-substr> click-text 'Текст кнопки'
  python3 cdp_spa.py --tab <url-substr> click-xy 320 240
  python3 cdp_spa.py --tab <url-substr> wait '<js>' [timeout]
  python3 cdp_spa.py --tab <url-substr> pick <trigger_text> <search> <item_text>

Импорт из python:
  from cdp_spa import Conn
  c = Conn(tab_substr='demo-yaga.lukit.ru')
  c.eval("document.title")
"""
import base64
import json
import os
import sys
import time
import urllib.request

import websocket

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pixelbrowse_browsers import CDP_URLS, cdp_url, resolve_browser

# Браузер выбирается переменной окружения PIXELBROWSE_BROWSER (по умолчанию chrome → 9223,
# поведение прежнее). Яндекс 9222 (`yandex9222`): PIXELBROWSE_BROWSER=yandex;
# Яндекс 9224 (`yandex9224`): PIXELBROWSE_BROWSER=yandex9224.
_BROWSER_PORTS = {k: int(v.rsplit(':', 1)[1]) for k, v in CDP_URLS.items()}
_RAW_BROWSER = os.environ.get('PIXELBROWSE_BROWSER', 'chrome').strip().lower()
try:
    _BROWSER = resolve_browser(_RAW_BROWSER)
except ValueError as exc:
    raise SystemExit(f'PIXELBROWSE_BROWSER={_RAW_BROWSER!r}: {exc}') from exc
CDP = cdp_url(_BROWSER)
_req_id = [0]


def find_tab(substr):
    tabs = json.load(urllib.request.urlopen(f'{CDP}/json'))
    for t in tabs:
        if t.get('type') == 'page' and substr in t.get('url', ''):
            return t
    raise SystemExit(f'Вкладка с "{substr}" не найдена в {_BROWSER} ({CDP})')


class Conn:
    def __init__(self, tab_substr=None, bring_front=True):
        if tab_substr is None:
            tab_substr = sys.argv[sys.argv.index('--tab') + 1] if '--tab' in sys.argv else ''
        self.tab_substr = tab_substr
        self.ws = websocket.create_connection(find_tab(tab_substr)['webSocketDebuggerUrl'],
                                              timeout=30, suppress_origin=True)
        if bring_front:
            # Фоновая вкладка = замёрзший композитор и не-кликабельные оверлеи.
            self.cmd('Page.bringToFront')

    # ---------- низкоуровневое ----------
    def cmd(self, method, **params):
        _req_id[0] += 1
        rid = _req_id[0]
        self.ws.send(json.dumps({'id': rid, 'method': method, 'params': params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get('id') == rid:
                return msg

    def eval(self, expr):
        res = self.cmd('Runtime.evaluate', expression=expr, returnByValue=True,
                       awaitPromise=True)
        outer = res.get('result', {})
        r = outer.get('result', {})
        if r.get('subtype') == 'error' or 'exceptionDetails' in res:
            detail = res.get('exceptionDetails', {}).get('exception', {}).get('description', '')
            return f'JS_ERROR: {r.get("description", "")} {detail}'
        return r.get('value')

    # ---------- базовые действия ----------
    def nav(self, url, settle=2.5):
        self.cmd('Page.navigate', url=url)
        time.sleep(settle)
        return self.eval('location.href')

    def shot(self, path):
        # ВНИМАНИЕ (§13.1): скриншот может быть «кадром-призраком» — не источник
        # истины для логики, только для человека/отчёта.
        data = self.cmd('Page.captureScreenshot', format='png')
        b64 = data.get('result', {}).get('data', '')
        with open(path, 'wb') as f:
            f.write(base64.b64decode(b64))
        return f'{path} ({len(b64) * 3 // 4 // 1024} KB)'

    def mouse_click(self, x, y, press_gap=0.3, settle=0.6):
        """Доверенный клик (React-делегирование слышит только настоящие события)."""
        common = {'x': x, 'y': y, 'button': 'left', 'clickCount': 1}
        self.cmd('Input.dispatchMouseEvent', type='mouseMoved', **common)
        self.cmd('Input.dispatchMouseEvent', type='mousePressed', **common)
        time.sleep(press_gap)
        r = self.cmd('Input.dispatchMouseEvent', type='mouseReleased', **common)
        time.sleep(settle)
        return r.get('result', {}).get('result', {}).get('value', 'ok')

    def type_text(self, text, char_delay=0.12):
        """Посимвольный ввод CDP-клавиатурой (controlled input теряет символы на скорости)."""
        for ch in text:
            code = f'Key{ch.upper()}' if ch.isalpha() and ch.isascii() else ''
            self.cmd('Input.dispatchKeyEvent', type='keyDown', key=ch, text=ch, code=code)
            self.cmd('Input.dispatchKeyEvent', type='keyUp', key=ch, code=code)
            time.sleep(char_delay)

    def click_text(self, text, nth=0):
        """Клик по элементу с видимым текстом (координаты из getBoundingClientRect)."""
        t = json.dumps(text)
        expr = f'''(()=>{{
            const els=[...document.querySelectorAll("button,a,[role=button],[class*=tab],[class*=Tab],div,span")]
              .filter(e=>e.children.length===0 ? e.textContent.trim()=={t}
                                              : [...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim()=={t}));
            const el=els[{nth}];
            if(!el) return "NOT_FOUND";
            el.scrollIntoView({{block:"center"}});
            const r=el.getBoundingClientRect();
            return JSON.stringify({{x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2), tag:el.tagName}});
        }})()'''
        res = self.eval(expr)
        if res == 'NOT_FOUND' or str(res).startswith('JS_ERROR'):
            return res
        pos = json.loads(res)
        return self.mouse_click(pos['x'], pos['y'])

    def poll(self, expr, timeout=15, interval=0.6):
        """Ждать truthy JS-выражение (флаг из DOM), вернёт значение или None."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                v = self.eval(expr)
                if v and v != 'null' and v != 'false' and not str(v).startswith('JS_ERROR'):
                    return v
            except Exception:
                pass
            time.sleep(interval)
        return None

    # ---------- составные приёмы (§13) ----------
    def pick(self, trigger_text, search, item_text):
        """§13.2: lazy-дропдаун с поиском. Клик-триггер (по тексту кнопки) ->
        ждать поисковый input -> ввести search -> кликнуть пункт item_text.

        Возвращает 'OK', 'NO_TRIGGER', 'NO_INPUT', 'NO_ITEM' или JS_ERROR.
        После выбора НЕ забыть blur-коммит (commit_blur), см. §13.3.
        """
        res = self.click_text(trigger_text)
        if res in ('NOT_FOUND',) or str(res).startswith('JS_ERROR'):
            return f'NO_TRIGGER: {res}'
        # ждать поисковый input в поповере (список ленивый, без ввода не грузится)
        got = self.poll('''(()=>{
            const pops=[...document.querySelectorAll('[class*=popover],[class*=Popover],[role=dialog]')]
              .filter(p=>p.offsetParent);
            return pops.some(p=>p.querySelector('input')) ? 'YES' : '';
        })()''', timeout=8)
        if not got:
            return 'NO_INPUT'
        self.eval('''(()=>{
            const pops=[...document.querySelectorAll('[class*=popover],[class*=Popover],[role=dialog]')]
              .filter(p=>p.offsetParent);
            for(const p of pops){const i=p.querySelector('input'); if(i){i.focus(); return;}}
        })()''')
        time.sleep(0.3)
        self.type_text(search)
        # ждать пункт
        s = json.dumps(item_text)
        got = self.poll(f'''(()=>{{
            const pops=[...document.querySelectorAll('[class*=popover],[class*=Popover],[role=dialog]')]
              .filter(p=>p.offsetParent);
            return pops.some(p=>p.textContent.includes({s})) ? 'YES' : '';
        }})()''', timeout=8)
        if not got:
            return 'NO_ITEM'
        # клик по пункту: CDP-мышью по data-testid меню или по листовому узлу с текстом
        pos_raw = self.eval(f'''(()=>{{
            const pops=[...document.querySelectorAll('[class*=popover],[class*=Popover],[role=dialog]')]
              .filter(p=>p.offsetParent);
            for(const p of pops){{
              const items=p.querySelectorAll('[data-testid="dropdownMenuItem"],[role=option],[role=menuitem]');
              for(const it of items){{
                if(it.textContent.includes({s})){{
                  const r=it.getBoundingClientRect();
                  return JSON.stringify({{x:Math.round(r.x+r.width/2), y:Math.round(r.y+r.height/2)}});
                }}
              }}
            }}
            // fallback: листовой узел с точным текстом
            const leaf=[...document.querySelectorAll('*')].find(e=>e.offsetParent&&e.children.length===0&&e.textContent.trim()==={s});
            if(!leaf) return null;
            const r=leaf.closest('[role]')||leaf.parentElement||leaf;
            const rr=r.getBoundingClientRect();
            return JSON.stringify({{x:Math.round(rr.x+rr.width/2), y:Math.round(rr.y+rr.height/2)}});
        }})()''')
        if not pos_raw or str(pos_raw).startswith('JS_ERROR'):
            return 'NO_ITEM'
        pos = json.loads(pos_raw)
        self.mouse_click(pos['x'], pos['y'])
        time.sleep(1.5)
        return 'OK'

    def commit_blur(self, container_sel):
        """§13.3: закоммитить выбор — клик по нейтральной области контейнера
        (верхняя кромка модалки/карточки). Без blur React-форма не отправит
        изменение, и оно откатится после закрытия."""
        s = json.dumps(container_sel)
        pos_raw = self.eval(f'''(()=>{{
            const m=document.querySelector({s});
            if(!m) return null;
            const r=m.getBoundingClientRect();
            return JSON.stringify({{x:Math.round(r.x+r.width/2), y:Math.round(r.y+40)}});
        }})()''')
        if not pos_raw:
            return 'NO_CONTAINER'
        pos = json.loads(pos_raw)
        self.mouse_click(pos['x'], pos['y'])
        time.sleep(2.5)
        return 'OK'

    def api(self, url_base, path, method='GET', body=None, token_expr=None):
        """§13.5: контрольный запрос из контекста страницы (куки/токен берутся
        там же, где их берёт SPA). token_expr — JS, возвращающий сам токен
        (строку), если API требует Bearer. Возвращает (status, text)."""
        tok = self.eval(token_expr) if token_expr else None
        auth = f"'Authorization': {json.dumps('Bearer ' + str(tok))}," if tok else ''
        m = json.dumps(method)
        b = json.dumps(body) if body is not None else 'null'
        expr = f'''(async ()=>{{
          const r=await fetch({json.dumps(url_base + path)}, {{
            method:{m},
            headers:{{'Content-Type':'application/json',{auth}}},
            body:{b}}});
          return JSON.stringify({{s:r.status, t:(await r.text()).slice(0,2000)}});
        }})()'''
        res = self.eval(expr)
        if not res or str(res).startswith('JS_ERROR'):
            return 0, str(res)
        d = json.loads(res)
        return d['s'], d['t']


def main():
    argv = sys.argv[1:]
    if '--tab' not in argv:
        raise SystemExit(__doc__)
    i = argv.index('--tab')
    tab = argv[i + 1]
    del argv[i:i + 2]
    if not argv:
        raise SystemExit(__doc__)
    cmd, args = argv[0], argv[1:]
    c = Conn(tab_substr=tab, bring_front=False)
    if cmd == 'eval':
        print(c.eval(args[0]))
    elif cmd == 'nav':
        print(c.nav(args[0]))
    elif cmd == 'shot':
        print(c.shot(args[0]))
    elif cmd == 'click-text':
        print(c.click_text(args[0], int(args[1]) if len(args) > 1 else 0))
    elif cmd == 'click-xy':
        print(c.mouse_click(float(args[0]), float(args[1])))
    elif cmd == 'wait':
        print(c.poll(args[0], int(args[1]) if len(args) > 1 else 15))
    elif cmd == 'pick':
        print(c.pick(args[0], args[1], args[2]))
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main()
