#!/usr/bin/env python3
"""Inject a local file into a web page's <input type="file"> via CDP.

Bypasses Playwright's 50 MB set_input_files guard for a CDP-attached browser:
`DOM.setFileInputFiles` with a LOCAL file path is read by the browser from its
own disk, so there is no buffer transfer and no size limit. The browser then
dispatches the normal `change` event — identical to a manual file pick.

Use when an agent drives a page over CDP (e.g. the shared Chrome on 9223) and
needs to upload a large file into a real <input type=file> for UI testing, where
Playwright MCP's `browser_file_upload` / `set_input_files` refuse with
"Cannot transfer files larger than 50Mb to a browser not co-located with the server".

Usage:
    python3 cdp-set-input-file.py <file> [url_substring] --browser yandex|yandex9224|chrome [--selector #videoUpload]

Examples:
    python3 cdp-set-input-file.py /home/sawa/GitHub/vca-platform/video_for_test.mp4 127.0.0.1:8081 --browser chrome
    python3 cdp-set-input-file.py /tmp/big.mov my.site.com --browser yandex --selector input[type=file]
"""

from __future__ import annotations

import argparse
import asyncio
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
    deadline = asyncio.get_event_loop().time() + 60
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            raise TimeoutError(f"CDP {method} timed out after 60s")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        r = json.loads(raw)
        if r.get("id") == mid:
            if "error" in r:
                raise RuntimeError(f"CDP error in {method}: {r['error']}")
            return r.get("result", {})


def find_tab(cdp_base: str, url_pattern: str | None):
    data = urllib.request.urlopen(f"{cdp_base}/json", timeout=5).read()
    pages = [t for t in json.loads(data) if t.get("type") == "page"]
    if url_pattern:
        for p in pages:
            if url_pattern.lower() in p.get("url", "").lower():
                return p
        print(f"No tab matching '{url_pattern}'. Open tabs:", file=sys.stderr)
        for p in pages:
            print(f"  {p.get('title', '?')[:50]}  —  {p.get('url', '?')[:90]}", file=sys.stderr)
        sys.exit(1)
    if pages:
        return pages[0]
    print("No page tabs found in the browser.", file=sys.stderr)
    sys.exit(1)


async def set_file(ws_url: str, selector: str, abspath: str):
    async with websockets.connect(ws_url, max_size=64 * 1024 * 1024) as ws:
        mid = [0]
        await _send(ws, mid, "DOM.enable")
        root = (await _send(ws, mid, "DOM.getDocument", {"depth": 0}))["root"]["nodeId"]
        node = (
            await _send(ws, mid, "DOM.querySelector", {"nodeId": root, "selector": selector})
        ).get("nodeId", 0)
        if not node:
            raise RuntimeError(f"selector matched no element: {selector}")
        # Browser reads the file from its own local disk — no size limit.
        # CDP throws if the path is unreadable or the node is wrong, so reaching
        # this point with no exception == the file was set and `change` dispatched.
        await _send(ws, mid, "DOM.setFileInputFiles", {"nodeId": node, "files": [abspath]})
        return True


def main():
    ap = argparse.ArgumentParser(
        description="Inject a local file into <input type=file> via CDP (no 50MB limit)."
    )
    ap.add_argument("file", help="local file path — the browser reads it from its own disk")
    ap.add_argument(
        "pattern", nargs="?", default=None, help="URL substring to match the target tab"
    )
    ap.add_argument(
        "--browser",
        required=True,
        type=resolve_browser,
        choices=sorted(CDP_URLS),
        help="Browser to attach to (yandex=:9222, yandex9224=:9224, chrome=:9223)",
    )
    ap.add_argument(
        "--selector",
        default="#videoUpload",
        help="CSS selector of the file input (default #videoUpload)",
    )
    args = ap.parse_args()

    abspath = os.path.abspath(args.file)
    if not os.path.isfile(abspath):
        print(f"❌ file not found: {abspath}", file=sys.stderr)
        sys.exit(2)

    cdp_base = cdp_url(args.browser)
    tab = find_tab(cdp_base, args.pattern)
    ws_url = tab["webSocketDebuggerUrl"]
    print(f"Browser: {args.browser}   CDP: {cdp_base}")
    print(f"Tab:     {tab.get('title', '?')[:50]}   URL: {tab.get('url', '?')[:90]}")
    print(
        f"Injecting {abspath} ({os.path.getsize(abspath) / 1048576:.1f} MB) → {args.selector} ..."
    )

    ok = asyncio.run(set_file(ws_url, args.selector, abspath))
    if ok:
        print(
            "✅ file set + `change` dispatched. Confirm in the page via MCP "
            "(modal opens / <video> loads). NOTE: some apps clear input.value right "
            "after the change event, so input.files may read 0 — that is expected."
        )


if __name__ == "__main__":
    main()
