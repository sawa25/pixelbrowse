#!/usr/bin/env python3
"""Screenshot an already-open browser tab via CDP without disturbing it.

Default mode: silent tiled screenshot of whichever tab matches the URL pattern
(or the first page tab) — no new tabs, no focus stealing, no closing.

Optional SPA / full-page enhancements (adapted from full-page-screenshot patterns):
  --expand-scroll   expand inner SPA overflow-y:auto/scroll containers (+ clipping parents)
                    and trigger lazy-load inside them; restores original inline styles after
  --wait-stable     wait for readyState=complete + DOM element count stability + pending <img>
  --lazy-scroll     scroll viewport through page before capture to trigger IntersectionObserver
  --css CSS         temporarily inject custom CSS (e.g. hide sticky headers) and remove after
  --width PX        temporarily emulate viewport width via Emulation (cleared after)
  --stitch [PATH]   stitch tiles vertically into one image via Pillow (default: <out>/full.<ext>)
  --bring-to-front  call Page.bringToFront if tab compositor is frozen (brief A2/F1)

Usage:
    python3 cdp-screenshot-tab.py [url_substring] --browser yandex|yandex9224|chrome [options]

Examples:
    python3 cdp-screenshot-tab.py tracker.my.com --browser yandex
    python3 cdp-screenshot-tab.py 127.0.0.1:8080 --browser chrome --out /tmp/shots --tile-height 1568
    python3 cdp-screenshot-tab.py github.com --browser chrome --expand-scroll --wait-stable --stitch
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
import urllib.request

from pixelbrowse_browsers import CDP_URLS, cdp_url, resolve_browser

EXPAND_SCROLL_JS = r"""(async () => {
  const containers = [];
  for (const el of document.querySelectorAll('*')) {
    const style = getComputedStyle(el);
    const oy = style.overflowY;
    if ((oy === 'auto' || oy === 'scroll') &&
        el.scrollHeight > el.clientHeight + 50 &&
        el.clientHeight >= 100) {
      containers.push(el);
    }
  }
  if (containers.length === 0) return { found: 0, expanded: 0 };

  const saved = [];
  const saveEl = (el) => {
    if (el.__pbSaved) return;
    el.__pbSaved = true;
    saved.push({
      el,
      styleAttr: el.getAttribute('style'),
      scrollTop: el.scrollTop,
    });
  };

  for (const el of containers) {
    saveEl(el);
    for (let y = 0; y < el.scrollHeight; y += 800) {
      el.scrollTop = y;
      await new Promise(r => setTimeout(r, 120));
    }
    el.scrollTop = 0;
  }

  const expandEl = (el) => {
    saveEl(el);
    el.style.setProperty('overflow', 'visible', 'important');
    el.style.setProperty('overflow-y', 'visible', 'important');
    el.style.setProperty('max-height', 'none', 'important');
    const computedH = parseFloat(getComputedStyle(el).height);
    if (!Number.isNaN(computedH) && computedH < el.scrollHeight - 10) {
      el.style.setProperty('height', 'auto', 'important');
    }
  };

  let expanded = 0;
  for (const el of containers) {
    if (el.scrollHeight > el.clientHeight + 50) {
      expandEl(el);
      let parent = el.parentElement;
      for (let i = 0; i < 10 && parent && parent !== document.body && parent !== document.documentElement; i++) {
        const ps = getComputedStyle(parent);
        if (ps.overflow !== 'visible' || ps.overflowY !== 'visible' ||
            parseFloat(ps.height) < parent.scrollHeight - 10) {
          expandEl(parent);
        }
        parent = parent.parentElement;
      }
      expanded++;
    }
  }
  window.__pbShotSavedStyles = saved;
  return { found: containers.length, expanded };
})()"""

RESTORE_SCROLL_JS = r"""(() => {
  const saved = window.__pbShotSavedStyles || [];
  for (const item of saved) {
    if (item.styleAttr === null) {
      item.el.removeAttribute('style');
    } else {
      item.el.setAttribute('style', item.styleAttr);
    }
    item.el.scrollTop = item.scrollTop;
    delete item.el.__pbSaved;
  }
  delete window.__pbShotSavedStyles;
  return saved.length;
})()"""

LAZY_SCROLL_JS = r"""(async () => {
  const h = document.documentElement.scrollHeight;
  const step = 800;
  const maxSteps = Math.ceil(h / step);
  const deadline = Date.now() + 15000;
  for (let i = 0; i < maxSteps; i++) {
    if (Date.now() > deadline) break;
    window.scrollTo(0, i * step);
    await new Promise(r => setTimeout(r, 150));
  }
  window.scrollTo(0, document.documentElement.scrollHeight);
  await new Promise(r => setTimeout(r, 200));
  window.scrollTo(0, 0);
  return { height: h, steps: maxSteps };
})()"""

WAIT_IMAGES_JS = r"""(async () => {
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    const imgs = Array.from(document.querySelectorAll('img'));
    const pending = imgs.filter(i => !i.complete && i.src && !i.src.startsWith('data:'));
    if (pending.length === 0) return { total: imgs.length, pending: 0 };
    await new Promise(r => setTimeout(r, 250));
  }
  const imgs = Array.from(document.querySelectorAll('img'));
  const pending = imgs.filter(i => !i.complete && i.src && !i.src.startsWith('data:'));
  return { total: imgs.length, pending: pending.length };
})()"""


async def _send(ws, msg_id_ref, method, params=None, timeout=120.0):
    msg_id_ref[0] += 1
    mid = msg_id_ref[0]
    msg = {"id": mid, "method": method}
    if params:
        msg["params"] = params
    await ws.send(json.dumps(msg))
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_event_loop().time()
        if remaining <= 0:
            raise TimeoutError(f"CDP {method} timed out after {timeout}s")
        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
        r = json.loads(raw)
        if r.get("id") == mid:
            if "error" in r:
                raise RuntimeError(f"CDP error in {method}: {r['error']}")
            return r.get("result", {})


async def _eval(ws, msg_id_ref, expression, timeout=30.0):
    res = await _send(
        ws,
        msg_id_ref,
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True, "awaitPromise": True},
        timeout=timeout,
    )
    if "exceptionDetails" in res:
        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


async def _wait_dom_stable(ws, msg_id_ref, timeout_s=12.0, stable_rounds=3):
    """Wait until document.readyState == 'complete' and DOM node count stabilizes."""
    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        ready = await _eval(ws, msg_id_ref, "document.readyState")
        if ready == "complete":
            break
        await asyncio.sleep(0.3)

    last_count = -1
    stable = 0
    while asyncio.get_event_loop().time() < deadline:
        count = await _eval(ws, msg_id_ref, "document.querySelectorAll('*').length")
        if count == last_count and count > 0:
            stable += 1
            if stable >= stable_rounds:
                return {"stable": True, "elements": count}
        else:
            stable = 0
            last_count = count
        await asyncio.sleep(0.5)
    return {"stable": False, "elements": last_count}


def stitch_tiles(tile_paths: list[str], out_path: str) -> str:
    """Vertically stitch tile image files into a single output image using Pillow."""
    if not tile_paths:
        raise ValueError("No tiles to stitch")
    from PIL import Image

    imgs = [Image.open(p) for p in tile_paths]
    try:
        width = max(im.width for im in imgs)
        height = sum(im.height for im in imgs)
        mode = "RGBA" if any(im.mode == "RGBA" for im in imgs) else "RGB"
        canvas = Image.new(mode, (width, height))
        y = 0
        for im in imgs:
            canvas.paste(im if im.mode == mode else im.convert(mode), (0, y))
            y += im.height
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        canvas.save(out_path)
    finally:
        for im in imgs:
            im.close()
    return out_path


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


async def screenshot_tab(
    ws_url: str,
    out_dir: str,
    tile_height: int,
    *,
    img_format: str = "jpeg",
    expand_scroll: bool = False,
    wait_stable: bool = False,
    wait_timeout: float = 12.0,
    lazy_scroll: bool = False,
    css: str | None = None,
    width: int | None = None,
    bring_to_front: bool = False,
):
    import websockets

    os.makedirs(out_dir, exist_ok=True)
    ext = "png" if img_format == "png" else "jpg"

    async with websockets.connect(ws_url, max_size=100 * 1024 * 1024) as ws:
        mid = [0]
        if bring_to_front:
            await _send(ws, mid, "Page.bringToFront")
            await asyncio.sleep(0.15)

        saved_scroll = None
        emulated = False
        css_injected = False
        expanded = False

        try:
            if expand_scroll or lazy_scroll or css or width is not None:
                saved_scroll = await _eval(ws, mid, "({x: window.scrollX, y: window.scrollY})") or {"x": 0, "y": 0}

            if width is not None:
                cur_h = await _eval(ws, mid, "window.innerHeight") or 900
                await _send(
                    ws,
                    mid,
                    "Emulation.setDeviceMetricsOverride",
                    {"width": width, "height": int(cur_h), "deviceScaleFactor": 1, "mobile": width <= 480},
                )
                emulated = True
                await asyncio.sleep(0.4)

            if wait_stable:
                info = await _wait_dom_stable(ws, mid, timeout_s=wait_timeout)
                print(f"DOM stability: {info}", file=sys.stderr)

            if css:
                await _eval(
                    ws,
                    mid,
                    f"""(() => {{
                        const s = document.createElement('style');
                        s.id = '__pb_shot_css';
                        s.textContent = {json.dumps(css)};
                        document.head.appendChild(s);
                    }})()""",
                )
                css_injected = True
                await asyncio.sleep(0.2)

            if expand_scroll:
                exp = await _eval(ws, mid, EXPAND_SCROLL_JS, timeout=45.0)
                expanded = True
                print(f"SPA scroll containers: {exp}", file=sys.stderr)
                await asyncio.sleep(0.5)

            if lazy_scroll:
                await _eval(ws, mid, LAZY_SCROLL_JS, timeout=25.0)

            if wait_stable or expand_scroll or lazy_scroll:
                img_info = await _eval(ws, mid, WAIT_IMAGES_JS, timeout=15.0)
                print(f"Images: {img_info}", file=sys.stderr)

            layout = await _send(ws, mid, "Page.getLayoutMetrics")
            content = layout.get("cssContentSize") or layout["contentSize"]
            cw = int(content["width"])
            ch = int(content["height"])

            y, idx, paths = 0, 0, []
            while y < ch:
                clip_h = min(tile_height, ch - y)
                params = {
                    "format": img_format,
                    "clip": {"x": 0, "y": y, "width": cw, "height": clip_h, "scale": 1},
                    "captureBeyondViewport": True,
                }
                if img_format == "jpeg":
                    params["quality"] = 90
                result = await _send(ws, mid, "Page.captureScreenshot", params)
                img_bytes = base64.b64decode(result["data"])
                path = os.path.join(out_dir, f"tile_{idx:04d}.{ext}")
                with open(path, "wb") as f:
                    f.write(img_bytes)
                paths.append(path)
                idx += 1
                y += tile_height

            return paths
        finally:
            if expanded:
                try:
                    await _eval(ws, mid, RESTORE_SCROLL_JS)
                except Exception:
                    pass
            if css_injected:
                try:
                    await _eval(ws, mid, "(() => { const s = document.getElementById('__pb_shot_css'); if (s) s.remove(); })()")
                except Exception:
                    pass
            if saved_scroll is not None:
                try:
                    await _eval(ws, mid, f"window.scrollTo({int(saved_scroll.get('x', 0))}, {int(saved_scroll.get('y', 0))})")
                except Exception:
                    pass
            if emulated:
                try:
                    await _send(ws, mid, "Emulation.clearDeviceMetricsOverride")
                except Exception:
                    pass


def main():
    ap = argparse.ArgumentParser(description="Screenshot an open tab via CDP (tiled + optional SPA full-page capture)")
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
    ap.add_argument("--format", dest="img_format", choices=["jpeg", "png"], default="jpeg", help="Image format (default: jpeg)")
    ap.add_argument("--expand-scroll", action="store_true", help="Expand inner SPA overflow-y:auto/scroll containers before capture")
    ap.add_argument("--wait-stable", action="store_true", help="Wait for readyState=complete, DOM stability, and pending images")
    ap.add_argument("--wait-timeout", type=float, default=12.0, help="Max wait seconds for --wait-stable (default: 12)")
    ap.add_argument("--lazy-scroll", action="store_true", help="Scroll page incrementally to trigger IntersectionObserver lazy loads")
    ap.add_argument("--css", default=None, help="Temporary CSS injected during capture (e.g. hide sticky headers)")
    ap.add_argument("--width", type=int, default=None, help="Temporarily emulate viewport width in CSS px")
    ap.add_argument("--bring-to-front", action="store_true", help="Call Page.bringToFront before capture (fixes frozen compositor)")
    ap.add_argument(
        "--stitch",
        nargs="?",
        const="__AUTO__",
        default=None,
        help="Stitch all tiles into one image via Pillow (optional output path; default <out>/full.<ext>)",
    )
    args = ap.parse_args()

    cdp_base = cdp_url(args.browser)
    tab = find_tab(cdp_base, args.pattern)
    ws_url = tab["webSocketDebuggerUrl"]
    print(f"Browser: {args.browser}")
    print(f"CDP: {cdp_base}")
    print(f"Tab: {tab.get('title', '?')}")
    print(f"URL: {tab.get('url', '?')[:120]}")

    paths = asyncio.run(
        screenshot_tab(
            ws_url,
            args.out,
            args.tile_height,
            img_format=args.img_format,
            expand_scroll=args.expand_scroll,
            wait_stable=args.wait_stable,
            wait_timeout=args.wait_timeout,
            lazy_scroll=args.lazy_scroll,
            css=args.css,
            width=args.width,
            bring_to_front=args.bring_to_front,
        )
    )
    for p in paths:
        print(p)

    if args.stitch is not None and paths:
        ext = "png" if args.img_format == "png" else "jpg"
        out_path = os.path.join(args.out, f"full.{ext}") if args.stitch == "__AUTO__" else args.stitch
        stitched = stitch_tiles(paths, out_path)
        print(f"STITCHED: {stitched}")


if __name__ == "__main__":
    main()
