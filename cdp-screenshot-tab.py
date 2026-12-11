#!/usr/bin/env python3
"""Screenshot an already-open browser tab via CDP without disturbing it.

No new tabs, no focus stealing, no closing — just a silent screenshot
of whichever tab matches the URL pattern (or the first page tab).

Usage:
    python3 cdp-screenshot-tab.py [url_substring] --browser yandex|yandex9224|chrome [--out DIR] [--tile-height H]

Examples:
    python3 cdp-screenshot-tab.py tracker.my.com --browser yandex
    python3 cdp-screenshot-tab.py 127.0.0.1:8080 --browser chrome --out /tmp/shots --tile-height 1568
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
import urllib.request

import websockets
from pixelbrowse_browsers import CDP_URLS, cdp_url, resolve_browser


async def _send(ws, msg_id_ref, method, params=None):
    msg_id_ref[0] += 1
    mid = msg_id_ref[0]
    msg = {"id": mid, "method": method}
    if params:
        msg["params"] = params
    await ws.send(json.dumps(msg))
    deadline = asyncio.get_event_loop().time() + 120
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            raise TimeoutError(f"CDP {method} timed out after 120s")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        r = json.loads(raw)
        if r.get("id") == mid:
            if "error" in r:
                raise RuntimeError(f"CDP error in {method}: {r['error']}")
            return r.get("result", {})


def find_tab(cdp_base: str, url_pattern: str | None):
    data = urllib.request.urlopen(f"{cdp_base}/json", timeout=5).read()
    targets = json.loads(data)
    pages = [t for t in targets if t.get("type") == "page"]

    if url_pattern:
        for p in pages:
            if url_pattern.lower() in p.get("url", "").lower():
                return p
        print(f"No tab matching '{url_pattern}'. Available tabs:", file=sys.stderr)
        for p in pages:
            print(f"  {p.get('title', '?')[:60]}  —  {p.get('url', '?')[:80]}", file=sys.stderr)
        sys.exit(1)

    if pages:
        return pages[0]
    print("No page tabs found in the browser.", file=sys.stderr)
    sys.exit(1)


async def screenshot_tab(ws_url, out_dir, tile_height):
    os.makedirs(out_dir, exist_ok=True)

    async with websockets.connect(ws_url, max_size=100 * 1024 * 1024) as ws:
        mid = [0]

        layout = await _send(ws, mid, "Page.getLayoutMetrics")
        cw = int(layout["contentSize"]["width"])
        ch = int(layout["contentSize"]["height"])

        y, idx, paths = 0, 0, []
        while y < ch:
            clip_h = min(tile_height, ch - y)
            result = await _send(
                ws,
                mid,
                "Page.captureScreenshot",
                {
                    "format": "jpeg",
                    "quality": 90,
                    "clip": {"x": 0, "y": y, "width": cw, "height": clip_h, "scale": 1},
                },
            )
            img_bytes = base64.b64decode(result["data"])
            path = os.path.join(out_dir, f"tile_{idx:04d}.jpg")
            with open(path, "wb") as f:
                f.write(img_bytes)
            paths.append(path)
            idx += 1
            y += tile_height

        return paths


def main():
    ap = argparse.ArgumentParser(description="Screenshot an open tab silently via CDP")
    ap.add_argument("pattern", nargs="?", default=None, help="URL substring to match")
    ap.add_argument(
        "--browser",
        required=True,
        type=resolve_browser,
        choices=sorted(CDP_URLS),
        help="Browser to attach to (yandex=:9222, yandex9224=:9224, chrome=:9223)",
    )
    ap.add_argument("--out", default="/tmp/cdp_screenshot", help="Output directory")
    ap.add_argument("--tile-height", type=int, default=1568, help="Tile height px")
    args = ap.parse_args()

    cdp_base = cdp_url(args.browser)
    tab = find_tab(cdp_base, args.pattern)
    ws_url = tab["webSocketDebuggerUrl"]
    print(f"Browser: {args.browser}")
    print(f"CDP: {cdp_base}")
    print(f"Tab: {tab.get('title', '?')}")
    print(f"URL: {tab.get('url', '?')[:120]}")

    paths = asyncio.run(screenshot_tab(ws_url, args.out, args.tile_height))
    for p in paths:
        print(p)


if __name__ == "__main__":
    main()
