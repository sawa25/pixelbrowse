#!/usr/bin/env python3
"""Navigate and screenshot a browser tab via CDP.

Usage:
    python3 mt_navigate.py --browser yandex|yandex9224|chrome [--tab PATTERN] [--out DIR] <action> [args...]

Actions:
    screenshot [--scroll-y N]
    click <css_selector>
    click-text <visible_text>
    goto <url>
    eval <js_expression>
    scroll <y_px>
    info

Options:
    --browser NAME  Required. yandex = Yandex:9222, yandex9224 = Yandex:9224, chrome = Chrome:9223
    --tab PATTERN   URL substring to match tab (default: first page tab)
    --out DIR       Output directory for screenshots (default: /tmp/mt_nav)

Examples:
    python3 mt_navigate.py --browser yandex --tab tracker.my.com screenshot
    python3 mt_navigate.py --browser chrome --tab 127.0.0.1 eval "document.title"
"""

import asyncio
import base64
import json
import os
import sys
import urllib.request

import websockets
from pixelbrowse_browsers import cdp_url

TAB_PATTERN = None
OUT_DIR = "/tmp/mt_nav"


def find_tab(cdp_base, tab_pattern):
    data = urllib.request.urlopen(f"{cdp_base}/json", timeout=5).read()
    targets = json.loads(data)
    pages = [t for t in targets if t.get("type") == "page"]
    if tab_pattern:
        for t in pages:
            if tab_pattern.lower() in t.get("url", "").lower():
                return t
        print(f"No tab matching '{tab_pattern}'. Available tabs:", file=sys.stderr)
        for t in pages:
            print(f"  {t.get('title', '?')[:60]}  —  {t.get('url', '?')[:80]}", file=sys.stderr)
        sys.exit(1)
    if pages:
        return pages[0]
    print("No tabs found", file=sys.stderr)
    sys.exit(1)


async def run(action, args, cdp_base, tab_pattern=TAB_PATTERN, out_dir=OUT_DIR):
    tab = find_tab(cdp_base, tab_pattern)
    ws_url = tab["webSocketDebuggerUrl"]

    async with websockets.connect(ws_url, max_size=100 * 1024 * 1024) as ws:
        mid = [0]

        async def send(method, params=None):
            mid[0] += 1
            m = {"id": mid[0], "method": method}
            if params:
                m["params"] = params
            await ws.send(json.dumps(m))
            deadline = asyncio.get_event_loop().time() + 120
            while True:
                rem = deadline - asyncio.get_event_loop().time()
                if rem <= 0:
                    raise TimeoutError(f"{method} timed out")
                r = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                if r.get("id") == mid[0]:
                    if "error" in r:
                        raise RuntimeError(f"CDP error: {r['error']}")
                    return r.get("result", {})

        async def take_screenshot(suffix=""):
            os.makedirs(out_dir, exist_ok=True)
            layout = await send("Page.getLayoutMetrics")
            cw = int(layout["contentSize"]["width"])
            ch = int(layout["contentSize"]["height"])

            y, idx, paths = 0, 0, []
            tile_h = 1568
            while y < ch:
                clip_h = min(tile_h, ch - y)
                result = await send(
                    "Page.captureScreenshot",
                    {
                        "format": "jpeg",
                        "quality": 90,
                        "clip": {"x": 0, "y": y, "width": cw, "height": clip_h, "scale": 1},
                    },
                )
                fname = f"tile_{idx:04d}{suffix}.jpg"
                path = os.path.join(out_dir, fname)
                with open(path, "wb") as f:
                    f.write(base64.b64decode(result["data"]))
                paths.append(path)
                idx += 1
                y += tile_h
            return paths

        async def wait_for_load(timeout=8):
            await asyncio.sleep(timeout)

        if action == "screenshot":
            scroll_y = int(args[0]) if args else None
            if scroll_y is not None:
                await send("Runtime.evaluate", {"expression": f"window.scrollTo(0, {scroll_y})"})
                await asyncio.sleep(0.3)
            paths = await take_screenshot()
            for p in paths:
                print(p)

        elif action == "click":
            selector = args[0]
            js = f"""(() => {{
                const el = document.querySelector('{selector}');
                if (!el) return 'NOT_FOUND';
                el.click();
                return 'CLICKED: ' + el.textContent.trim().substring(0, 80);
            }})()"""
            r = await send("Runtime.evaluate", {"expression": js, "returnByValue": True})
            result_text = r["result"]["value"]
            print(result_text)
            if "CLICKED" in result_text:
                await wait_for_load()
                paths = await take_screenshot()
                for p in paths:
                    print(p)

        elif action == "click-text":
            text = args[0]
            js = f"""(() => {{
                const all = document.querySelectorAll('a, button, span, div, li, td, th, label, [role="button"], [role="tab"], [role="menuitem"]');
                for (const el of all) {{
                    const t = el.textContent.trim();
                    if (t === '{text}' || t.startsWith('{text}')) {{
                        el.click();
                        return 'CLICKED: ' + t.substring(0, 80);
                    }}
                }}
                return 'NOT_FOUND: {text}';
            }})()"""
            r = await send("Runtime.evaluate", {"expression": js, "returnByValue": True})
            result_text = r["result"]["value"]
            print(result_text)
            if "CLICKED" in result_text:
                await wait_for_load()
                paths = await take_screenshot()
                for p in paths:
                    print(p)

        elif action == "goto":
            url = args[0]
            await send("Page.navigate", {"url": url})
            await wait_for_load(10)
            paths = await take_screenshot()
            for p in paths:
                print(p)

        elif action == "eval":
            expr = args[0]
            # awaitPromise: `fetch(...).then(r => r.json())` и async-IIFE возвращают значение, а не `{}`
            # (прогон uitest1, 03.12.2026: без этого fetch в eval молча давал пустой объект)
            r = await send(
                "Runtime.evaluate",
                {"expression": expr, "returnByValue": True, "awaitPromise": True},
            )
            print(json.dumps(r.get("result", {}), ensure_ascii=False, indent=2))

        elif action == "scroll":
            y = int(args[0])
            await send("Runtime.evaluate", {"expression": f"window.scrollTo(0, {y})"})
            await asyncio.sleep(0.3)
            paths = await take_screenshot()
            for p in paths:
                print(p)

        elif action == "info":
            print(f"Tab: {tab.get('title', '?')}")
            print(f"URL: {tab.get('url', '?')}")
            r = await send(
                "Runtime.evaluate",
                {
                    "expression": "JSON.stringify({scrollH: document.documentElement.scrollHeight, clientH: window.innerHeight, scrollY: window.scrollY, title: document.title})",
                    "returnByValue": True,
                },
            )
            print(json.dumps(json.loads(r["result"]["value"]), indent=2))


def main():
    argv = sys.argv[1:]
    browser = None
    tab_pattern = TAB_PATTERN
    out_dir = OUT_DIR

    while argv and argv[0].startswith("--"):
        if argv[0] == "--browser" and len(argv) > 1:
            browser = argv[1]
            argv = argv[2:]
        elif argv[0] == "--tab" and len(argv) > 1:
            tab_pattern = argv[1]
            argv = argv[2:]
        elif argv[0] == "--out" and len(argv) > 1:
            out_dir = argv[1]
            argv = argv[2:]
        elif argv[0] == "--cdp" and len(argv) > 1:
            print(
                "ERROR: --cdp is deprecated. Use --browser yandex|yandex9224|chrome instead.",
                file=sys.stderr,
            )
            sys.exit(1)
        else:
            break

    if not browser:
        print("ERROR: --browser yandex|yandex9224|chrome is required.", file=sys.stderr)
        print(__doc__)
        sys.exit(1)

    if not argv:
        print(__doc__)
        sys.exit(1)

    cdp_base = cdp_url(browser)
    action = argv[0]
    args = argv[1:]
    asyncio.run(run(action, args, cdp_base=cdp_base, tab_pattern=tab_pattern, out_dir=out_dir))


if __name__ == "__main__":
    main()
