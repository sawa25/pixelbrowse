#!/usr/bin/env python3
"""pixelbrowse-design-qa — rendered UI/WCAG 2.2 AA audit over CDP (or offline snapshot).

Captures actual rendered DOM geometry, alpha-composited text contrast, accessible names,
target sizes, clipping/reflow, and real CDP keyboard Tab focus indicators directly from
any already-open authenticated tab in Chrome:9223 / Yandex:9222 / Yandex:9224.

Adapted from alirezarezvani/claude-skills (product-team/design-qa) and wired natively
to pixelbrowse CDP (no separate Playwright launch or login required).

Findings (WCAG 2.2 Level AA):
  TEXT_CONTRAST         text below 4.5:1, or 3:1 for large text (1.4.3)                       BLOCKER
  NO_FOCUS_INDICATOR    focused control shows no visible change (2.4.7)                        BLOCKER
  FOCUS_OBSCURED        focused control entirely hidden by other content (2.4.11)              BLOCKER
  REFLOW_SCROLL         horizontal scrolling at a 320 CSS px viewport (1.4.10)                 BLOCKER
  NO_ACCESSIBLE_NAME    control with an empty computed name (4.1.2)                            BLOCKER
  TARGET_TOO_SMALL      pointer target under 24x24 CSS px without spacing exception (2.5.8)    BLOCKER
  NOT_KEYBOARD_REACHED  control never reached by a full Tab pass (2.1.1)                       HIGH
  TEXT_CLIPPED          text cut off by overflow hidden with no ellipsis                       HIGH
  PAGE_SCROLLS_X        horizontal scrolling at a wider viewport                               HIGH
  CONTRAST_UNVERIFIED   text on an image or gradient                                           WARN
  FOCUS_UNVERIFIED      focus not proven (script focus only, or Tab budget reached)            WARN
  TRUNCATED             text truncated with an ellipsis                                        WARN

Exit codes: 0 CLEAN, 2 FINDINGS (HIGH/WARN only), 3 invalid input/error, 4 BLOCKED (BLOCKERs present).

Examples:
    pixelbrowse-design-qa --browser chrome --tab 127.0.0.1:8001
    pixelbrowse-design-qa --browser chrome --tab 127.0.0.1:8001 --reflow --json
    pixelbrowse-design-qa --browser chrome --tab 127.0.0.1:8001 --no-tab-pass --save-snapshot /tmp/snap.json
    pixelbrowse-design-qa --snapshot /tmp/snap.json --waivers waivers.csv
    pixelbrowse-design-qa --sample
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import re
import sys
import urllib.request
from pathlib import Path

from pixelbrowse_browsers import CDP_URLS, cdp_url, resolve_browser

SEV_ORDER = {"BLOCKER": 0, "HIGH": 1, "WARN": 2}
EXIT = {"BLOCKED": 4, "FINDINGS": 2, "CLEAN": 0}
MIN_TARGET = 24.0
FOCUS_PROPS = [
    "outlineStyle",
    "outlineWidth",
    "outlineColor",
    "boxShadow",
    "borderColor",
    "backgroundColor",
    "textDecorationLine",
    "color",
]

COLLECTOR_PATH = Path(__file__).resolve().parent / "design_qa_collect.js"


# ─── Pure WCAG 2.2 AA Audit Engine (stdlib only, offline-testable) ───────────


def _rgb(s: str | None) -> tuple[float, float, float] | None:
    m = re.match(r"rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)", s or "")
    if not m:
        m2 = re.match(r"#([0-9a-fA-F]{6})$", s or "")
        if not m2:
            return None
        h = m2.group(1)
        return tuple(float(int(h[i : i + 2], 16)) for i in (0, 2, 4))
    return tuple(float(x) for x in m.groups())


def luminance(c: tuple[float, float, float]) -> float:
    def ch(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (ch(x) for x in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def is_large(px: float, weight: int) -> bool:
    # 18pt = 24 CSS px; 14pt bold = 18.67 CSS px (WCAG "large scale").
    return px >= 24 or (px >= 18.66 and weight >= 700)


def _dist_point_rect(px: float, py: float, r: dict) -> float:
    dx = max(r["x"] - px, 0, px - (r["x"] + r["w"]))
    dy = max(r["y"] - py, 0, py - (r["y"] + r["h"]))
    return math.hypot(dx, dy)


def spacing_ok(t: dict, targets: list[dict]) -> bool:
    """WCAG 2.5.8 spacing exception: a 24 px circle centred on the target's box
    must not intersect another target, or the circle of another undersized target."""
    cx = t["rect"]["x"] + t["rect"]["w"] / 2
    cy = t["rect"]["y"] + t["rect"]["h"] / 2
    for o in targets:
        if o is t:
            continue
        r = o["rect"]
        undersized = r["w"] < MIN_TARGET or r["h"] < MIN_TARGET
        if undersized:
            ox, oy = r["x"] + r["w"] / 2, r["y"] + r["h"] / 2
            if math.hypot(cx - ox, cy - oy) < MIN_TARGET:
                return False
        elif _dist_point_rect(cx, cy, r) < MIN_TARGET / 2:
            return False
    return True


def pattern_of(el_id: str) -> str:
    """Group repeated components (table rows, list items) differing only in :nth-of-type."""
    return re.sub(r":nth-of-type\(\d+\)", "", el_id)


def load_waivers(path: str) -> dict[tuple[str, str], str]:
    out: dict[tuple[str, str], str] = {}
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for i, r in enumerate(csv.DictReader(fh), 2):
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            if not r.get("id") or not r.get("code"):
                raise ValueError(f"waivers row {i}: needs id and code")
            if not r.get("reason"):
                raise ValueError(f"waivers row {i}: a waiver needs a reason (which WCAG exception applies?)")
            out[(r["id"], r["code"].upper())] = r["reason"]
    return out


def analyse(snap: dict, waivers: dict[tuple[str, str], str] | None = None) -> dict:
    if not isinstance(snap, dict) or not isinstance(snap.get("elements"), list):
        raise ValueError("not a design-qa snapshot (no 'elements' list)")
    els = snap["elements"]
    if not els:
        raise ValueError("snapshot has no elements; was the page rendered when captured?")
    vw = (snap.get("viewport") or {}).get("width")
    waivers = waivers or {}
    findings: list[dict] = []
    used: set[tuple[str, str]] = set()

    def add(el_id: str, code: str, sev: str, msg: str, fix: str) -> None:
        key = (el_id, code)
        if key in waivers:
            used.add(key)
            return
        findings.append({"id": el_id, "code": code, "severity": sev, "message": msg, "fix": fix})

    page = snap.get("page") or {}
    if page.get("scrollWidth") and page.get("clientWidth") and page["scrollWidth"] > page["clientWidth"] + 1:
        over = page["scrollWidth"] - page["clientWidth"]
        code = "REFLOW_SCROLL" if vw and vw <= 320 else "PAGE_SCROLLS_X"
        wide = [e for e in els if e["rect"]["x"] + e["rect"]["w"] > page["clientWidth"] + 1]
        waived = [e for e in wide if (e["id"], code) in waivers]
        used.update((e["id"], code) for e in waived)
        wide = sorted((e for e in wide if e not in waived), key=lambda e: -(e["rect"]["x"] + e["rect"]["w"]))[:3]
        culprits = ", ".join(e["id"] for e in wide) or "unknown"
        if waived and not wide:
            pass
        elif code == "REFLOW_SCROLL":
            add(
                "page",
                "REFLOW_SCROLL",
                "BLOCKER",
                f"page scrolls horizontally by {over}px at {vw}px wide; widest: {culprits}",
                "Let the widest elements wrap or shrink (max-width:100%, min-width:0 on flex children, overflow-wrap:anywhere).",
            )
        else:
            add(
                "page",
                "PAGE_SCROLLS_X",
                "HIGH",
                f"page scrolls horizontally by {over}px at {vw}px wide; widest: {culprits}",
                "Find the overflowing element; it usually has a fixed width or an unbreakable string.",
            )

    targets = [e for e in els if e.get("interactive") and not e.get("disabled")]
    pass_info = snap.get("keyboard_pass") or {}

    for e in els:
        eid = e.get("id", "?")
        if e.get("text"):
            fg, bg = _rgb(e.get("color")), _rgb(e.get("bg"))
            if e.get("bg_unknown") or not bg:
                add(
                    eid,
                    "CONTRAST_UNVERIFIED",
                    "WARN",
                    f"text '{e['text'][:40]}' sits on {e.get('bg_unknown') or 'an unknown background'}",
                    "Check the lightest and darkest point under the text with a color picker; add a scrim if below threshold.",
                )
            elif fg and not e.get("disabled"):
                ratio = contrast(fg, bg)
                need = 3.0 if is_large(e.get("fontSize", 16), e.get("fontWeight", 400)) else 4.5
                if ratio + 1e-9 < need:
                    add(
                        eid,
                        "TEXT_CONTRAST",
                        "BLOCKER",
                        f"'{e['text'][:40]}' is {ratio:.2f}:1 ({e.get('color')} on {e.get('bg')}, {e.get('fontSize')}px/{e.get('fontWeight')}); needs {need}:1",
                        "Darken the text or lighten the background until it passes; check the design token.",
                    )
        if e.get("clipped"):
            if e.get("ellipsis"):
                add(
                    eid,
                    "TRUNCATED",
                    "WARN",
                    f"'{e.get('text', '')[:40]}' is truncated with an ellipsis",
                    "Make sure the full value is reachable (title, tooltip or detail view).",
                )
            else:
                add(
                    eid,
                    "TEXT_CLIPPED",
                    "HIGH",
                    f"'{e.get('text', '')[:40]}' is cut off by overflow hidden",
                    "Let it wrap, give the box room, or truncate deliberately with an ellipsis and a way to read the rest.",
                )
        if not (e.get("interactive") and not e.get("disabled")):
            continue
        if not (e.get("name") or "").strip():
            add(
                eid,
                "NO_ACCESSIBLE_NAME",
                "BLOCKER",
                f"<{e.get('tag')}> has no accessible name in the rendered page",
                "Give it visible text, aria-label or aria-labelledby; icon-only buttons need a label.",
            )
        r = e["rect"]
        if (r["w"] < MIN_TARGET or r["h"] < MIN_TARGET) and not e.get("inline") and not spacing_ok(e, targets):
            add(
                eid,
                "TARGET_TOO_SMALL",
                "BLOCKER",
                f"target is {r['w']:g}x{r['h']:g} CSS px and too close to its neighbours",
                "Make the hit area at least 24x24 (padding or pseudo-element), or space targets so 24px circles do not overlap.",
            )
        f = e.get("focus")
        if f is None:
            add(
                eid,
                "FOCUS_UNVERIFIED",
                "WARN",
                "no focus data in the snapshot",
                "Run without --no-tab-pass to perform a real CDP keyboard Tab pass.",
            )
            continue
        if f.get("how") == "not reached by Tab":
            if pass_info.get("wrapped"):
                add(
                    eid,
                    "NOT_KEYBOARD_REACHED",
                    "HIGH",
                    "a full Tab pass never reached this control",
                    "Remove tabindex=-1 or use a native interactive control; mouse-only controls fail WCAG 2.1.1.",
                )
            else:
                add(
                    eid,
                    "FOCUS_UNVERIFIED",
                    "WARN",
                    "the Tab pass stopped before reaching this control",
                    "Re-run with a higher --tabs limit.",
                )
            continue
        if f.get("indicator") is False:
            add(
                eid,
                "NO_FOCUS_INDICATOR",
                "BLOCKER",
                f"focused <{e.get('tag')}> '{(e.get('name') or '')[:30]}' shows no visible change",
                "Add a :focus-visible outline or ring with at least 3:1 contrast against its surroundings.",
            )
        elif f.get("indicator") is None:
            add(
                eid,
                "FOCUS_UNVERIFIED",
                "WARN",
                f"focus indicator not proven ({f.get('how', 'unknown')})",
                "Run without --no-tab-pass for a real CDP keyboard Tab pass.",
            )
        if f.get("obscured") is True:
            add(
                eid,
                "FOCUS_OBSCURED",
                "BLOCKER",
                "when focused, this control is entirely covered by other content",
                "Check sticky headers, cookie banners and overlays; add scroll-padding-top matching sticky header height.",
            )

    unused = [f"{k[0]}:{k[1]}" for k in waivers if k not in used]
    groups: dict[tuple[str, str], dict] = {}
    for f in findings:
        g = groups.setdefault(
            (f["code"], pattern_of(f["id"])),
            {
                "code": f["code"],
                "severity": f["severity"],
                "pattern": pattern_of(f["id"]),
                "count": 0,
                "examples": [],
                "message": f["message"],
                "fix": f["fix"],
            },
        )
        g["count"] += 1
        if len(g["examples"]) < 3:
            g["examples"].append(f["id"])
    findings.sort(key=lambda x: (SEV_ORDER[x["severity"]], x["code"], x["id"]))
    counts = {k: sum(1 for x in findings if x["severity"] == k) for k in SEV_ORDER}
    verdict = "BLOCKED" if counts["BLOCKER"] else ("FINDINGS" if findings else "CLEAN")
    return {
        "verdict": verdict,
        "url": snap.get("url"),
        "viewport": snap.get("viewport"),
        "elements": len(els),
        "interactive": len(targets),
        "keyboard_pass": "keyboard" if pass_info else "script-or-none",
        "keyboard_pass_stats": pass_info or None,
        "counts": counts,
        "waived": len(used),
        "unused_waivers": unused,
        "groups": sorted(groups.values(), key=lambda g: (SEV_ORDER[g["severity"]], -g["count"], g["code"])),
        "findings": findings,
    }


def render(out: dict) -> str:
    vp = out.get("viewport") or {}
    lines = [
        f"design-qa rendered audit: {out['verdict']}  ({out.get('url')}, {vp.get('width')}x{vp.get('height')}; "
        f"{out['elements']} elements, {out['interactive']} interactive; focus: {out['keyboard_pass']}; "
        f"{out['counts']['BLOCKER']} blocker, {out['counts']['HIGH']} high, {out['counts']['WARN']} warn; {out['waived']} waived)",
        "",
    ]
    for g in out["groups"]:
        if g["count"] == 1:
            lines.append(f"[{g['severity']}] {g['code']}  {g['examples'][0]}")
            lines.append(f"    {g['message']}")
        else:
            lines.append(f"[{g['severity']}] {g['code']}  x{g['count']}  {g['pattern']}")
            lines.append(f"    e.g. {g['examples'][0]}: {g['message']}")
        lines.append(f"    fix: {g['fix']}")
    for w in out["unused_waivers"]:
        lines.append(f"[note] waiver {w} matched nothing; remove it")
    return "\n".join(lines)


# ─── CDP Live Snapshot + Real Keyboard Tab Pass ──────────────────────────────


async def _cdp_send(ws, mid_ref: list[int], method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
    mid_ref[0] += 1
    mid = mid_ref[0]
    msg: dict = {"id": mid, "method": method}
    if params:
        msg["params"] = params
    await ws.send(json.dumps(msg))
    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        rem = deadline - asyncio.get_event_loop().time()
        if rem <= 0:
            raise TimeoutError(f"CDP {method} timed out after {timeout}s")
        raw = await asyncio.wait_for(ws.recv(), timeout=rem)
        resp = json.loads(raw)
        if resp.get("id") == mid:
            if "error" in resp:
                raise RuntimeError(f"CDP error in {method}: {resp['error']}")
            return resp.get("result", {})


async def _cdp_eval(ws, mid_ref: list[int], expression: str, timeout: float = 30.0):
    res = await _cdp_send(
        ws,
        mid_ref,
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True, "awaitPromise": True},
        timeout=timeout,
    )
    if "exceptionDetails" in res:
        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


def find_tab(cdp_base: str, tab_pattern: str | None) -> dict:
    data = urllib.request.urlopen(f"{cdp_base}/json", timeout=5).read()
    targets = json.loads(data)
    pages = [t for t in targets if t.get("type") == "page"]
    if tab_pattern:
        pat = tab_pattern.lower()
        for p in pages:
            if pat in p.get("url", "").lower() or pat in p.get("title", "").lower():
                return p
        avail = "\n".join(f"  {p.get('title', '?')[:60]} — {p.get('url', '?')[:90]}" for p in pages)
        raise RuntimeError(f"No tab matching '{tab_pattern}'. Available tabs:\n{avail}")
    if not pages:
        raise RuntimeError("No page tabs found in the browser.")
    return pages[0]


async def capture_cdp_snapshot(
    ws_url: str,
    *,
    tab_pass: bool = True,
    max_tabs: int = 150,
    max_text: int = 400,
    scope: str | None = None,
    width: int | None = None,
    height: int | None = None,
    bring_to_front: bool | None = None,
) -> dict:
    """Inject design_qa_collect.js into an open tab and run an optional real CDP Tab focus pass."""
    import websockets

    collector_js = COLLECTOR_PATH.read_text(encoding="utf-8")
    # Real keyboard Tab events require an active/focused tab in Chromium (brief F1/J5).
    do_front = tab_pass if bring_to_front is None else bring_to_front

    async with websockets.connect(ws_url, max_size=50 * 1024 * 1024) as ws:
        mid = [0]
        if do_front:
            await _cdp_send(ws, mid, "Page.bringToFront")
            await asyncio.sleep(0.15)

        saved_scroll = await _cdp_eval(ws, mid, "({x: window.scrollX, y: window.scrollY})") or {"x": 0, "y": 0}
        emulated = False
        try:
            if width is not None:
                eff_h = height if height is not None else (await _cdp_eval(ws, mid, "window.innerHeight") or 900)
                await _cdp_send(
                    ws,
                    mid,
                    "Emulation.setDeviceMetricsOverride",
                    {"width": width, "height": int(eff_h), "deviceScaleFactor": 1, "mobile": width <= 480},
                )
                emulated = True
                await asyncio.sleep(0.35)

            await _cdp_eval(ws, mid, collector_js)
            opts = json.dumps({"focus": not tab_pass, "maxText": max_text, "scope": scope})
            snap = await _cdp_eval(ws, mid, f"window.designQaSnapshot({opts})")
            if not isinstance(snap, dict):
                raise RuntimeError("designQaSnapshot returned empty result")
            if snap.get("error"):
                raise ValueError(snap["error"])

            if tab_pass:
                by_id = {e["id"]: e for e in snap["elements"]}
                # Reset focus to document start so Tab traversal starts cleanly from top.
                await _cdp_eval(
                    ws,
                    mid,
                    "(() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); window.scrollTo(0, 0); })()",
                )
                # Neutral mouse move to clear any accidental hover state.
                await _cdp_send(ws, mid, "Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 0, "y": 0})

                seen: set[str] = set()
                wrapped = False
                for _ in range(max_tabs):
                    await _cdp_send(
                        ws,
                        mid,
                        "Input.dispatchKeyEvent",
                        {"type": "rawKeyDown", "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9},
                    )
                    await _cdp_send(
                        ws,
                        mid,
                        "Input.dispatchKeyEvent",
                        {"type": "keyUp", "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9},
                    )
                    await asyncio.sleep(0.025)
                    probe = await _cdp_eval(ws, mid, "window.designQaFocusProbe()")
                    if not probe:
                        continue
                    pid = probe["id"]
                    if pid in seen:
                        wrapped = True
                        break
                    seen.add(pid)
                    el = by_id.get(pid)
                    if not el:
                        continue
                    rest = el.get("rest") or {}
                    after = probe.get("styles") or {}
                    changed = [k for k in FOCUS_PROPS if rest.get(k) != after.get(k)]
                    el["focus"] = {
                        "indicator": bool(probe.get("outlineOn") or probe.get("shadowOn") or changed),
                        "obscured": probe.get("obscured"),
                        "how": "keyboard",
                        "changed": changed,
                    }

                for e in snap["elements"]:
                    if e.get("interactive") and not e.get("disabled") and not e.get("focus"):
                        e["focus"] = {"indicator": None, "obscured": None, "how": "not reached by Tab"}
                snap["keyboard_pass"] = {"reached": len(seen), "wrapped": wrapped, "max_tabs": max_tabs}

            return snap
        finally:
            try:
                await _cdp_eval(
                    ws,
                    mid,
                    f"(() => {{ if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); window.scrollTo({int(saved_scroll.get('x', 0))}, {int(saved_scroll.get('y', 0))}); }})()",
                )
            except Exception:
                pass
            if emulated:
                try:
                    await _cdp_send(ws, mid, "Emulation.clearDeviceMetricsOverride")
                except Exception:
                    pass


SAMPLE = {
    "tool": "pixelbrowse/design_qa_collect.js",
    "version": 1,
    "url": "http://localhost:3000/invoices",
    "viewport": {"width": 320, "height": 640},
    "page": {"scrollWidth": 412, "clientWidth": 320},
    "keyboard_pass": {"reached": 3, "wrapped": True},
    "elements": [
        {
            "id": "h1",
            "tag": "h1",
            "interactive": False,
            "text": "Invoices",
            "rect": {"x": 16, "y": 20, "w": 288, "h": 32},
            "color": "rgb(17, 24, 39)",
            "bg": "rgb(255, 255, 255)",
            "fontSize": 28,
            "fontWeight": 700,
        },
        {
            "id": "p.hint",
            "tag": "p",
            "interactive": False,
            "text": "Showing invoices from the last 30 days",
            "rect": {"x": 16, "y": 60, "w": 288, "h": 18},
            "color": "rgb(156, 163, 175)",
            "bg": "rgb(255, 255, 255)",
            "fontSize": 14,
            "fontWeight": 400,
        },
        {
            "id": "table.invoices",
            "tag": "table",
            "interactive": False,
            "text": "INV-2026-0042",
            "rect": {"x": 16, "y": 100, "w": 396, "h": 300},
            "color": "rgb(17, 24, 39)",
            "bg": "rgb(255, 255, 255)",
            "fontSize": 14,
            "fontWeight": 400,
        },
        {
            "id": "td.customer",
            "tag": "td",
            "interactive": False,
            "text": "Northwind Traders Internatio",
            "clipped": True,
            "ellipsis": False,
            "rect": {"x": 120, "y": 140, "w": 90, "h": 20},
            "color": "rgb(17, 24, 39)",
            "bg": "rgb(255, 255, 255)",
            "fontSize": 14,
            "fontWeight": 400,
        },
        {
            "id": "button.send",
            "tag": "button",
            "interactive": True,
            "name": "Send",
            "text": "Send",
            "rect": {"x": 16, "y": 420, "w": 80, "h": 36},
            "color": "rgb(255, 255, 255)",
            "bg": "rgb(37, 99, 235)",
            "fontSize": 14,
            "fontWeight": 600,
            "focus": {"indicator": False, "obscured": False, "how": "keyboard"},
        },
        {
            "id": "button.more",
            "tag": "button",
            "interactive": True,
            "name": "",
            "text": "",
            "rect": {"x": 97, "y": 426, "w": 20, "h": 20},
            "color": "rgb(75, 85, 99)",
            "bg": "rgb(255, 255, 255)",
            "fontSize": 14,
            "fontWeight": 400,
            "focus": {"indicator": True, "obscured": False, "how": "keyboard"},
        },
        {
            "id": "a.export",
            "tag": "a",
            "interactive": True,
            "name": "Export",
            "text": "Export",
            "rect": {"x": 124, "y": 426, "w": 44, "h": 20},
            "color": "rgb(37, 99, 235)",
            "bg": "rgb(255, 255, 255)",
            "fontSize": 14,
            "fontWeight": 400,
            "focus": {"indicator": True, "obscured": True, "how": "keyboard"},
        },
        {
            "id": "div.row-menu",
            "tag": "div",
            "role": "button",
            "interactive": True,
            "name": "Row actions",
            "text": "",
            "rect": {"x": 280, "y": 140, "w": 24, "h": 24},
            "focus": {"indicator": None, "obscured": None, "how": "not reached by Tab"},
        },
        {
            "id": "section.hero > p",
            "tag": "p",
            "interactive": False,
            "text": "Paid on time, every time",
            "bg_unknown": "background image or gradient",
            "rect": {"x": 16, "y": 480, "w": 288, "h": 20},
            "color": "rgb(255, 255, 255)",
            "bg": None,
            "fontSize": 16,
            "fontWeight": 400,
        },
    ],
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Rendered UI/WCAG 2.2 AA audit directly over pixelbrowse CDP or offline JSON snapshot.",
        epilog="Exit codes: 0 CLEAN, 2 FINDINGS (HIGH/WARN), 3 error/invalid input, 4 BLOCKED (BLOCKERs).",
    )
    src = ap.add_argument_group("input source (choose one)")
    src.add_argument(
        "--browser",
        type=resolve_browser,
        choices=sorted(CDP_URLS),
        help="Live CDP browser (chrome=:9223, yandex=:9222, yandex9224=:9224)",
    )
    src.add_argument("--tab", default=None, help="URL or title substring to select open tab")
    src.add_argument("--snapshot", help="Offline snapshot JSON file to audit")
    src.add_argument("--sample", action="store_true", help="Run on built-in sample snapshot")

    cap = ap.add_argument_group("live capture options")
    cap.add_argument("--no-tab-pass", action="store_true", help="Skip real CDP Tab focus traversal (faster, read-only)")
    cap.add_argument("--tabs", type=int, default=150, help="Max Tab presses during keyboard pass (default: 150)")
    cap.add_argument("--max-text", type=int, default=400, help="Max text elements to inspect (default: 400)")
    cap.add_argument("--scope", default=None, help="Optional CSS selector to scope audit to a subtree")
    cap.add_argument("--width", type=int, default=None, help="Emulate viewport width CSS px (e.g. 320 for reflow)")
    cap.add_argument("--height", type=int, default=None, help="Emulate viewport height CSS px (with --width)")
    cap.add_argument(
        "--reflow",
        action="store_true",
        help="Also run a 320px viewport reflow pass (WCAG 1.4.10) alongside the main viewport pass",
    )
    cap.add_argument("--no-front", action="store_true", help="Do not call Page.bringToFront before capture")
    cap.add_argument("--save-snapshot", default=None, help="Save captured raw snapshot JSON to file")

    out_grp = ap.add_argument_group("audit & output")
    out_grp.add_argument("--waivers", default=None, help="CSV of allowed exceptions: id,code,reason")
    out_grp.add_argument("--output", choices=["text", "json"], default="text")
    out_grp.add_argument("--json", action="store_true", help="Shorthand for --output json")
    a = ap.parse_args(argv)

    if a.json:
        a.output = "json"

    try:
        waivers = load_waivers(a.waivers) if a.waivers else None
        if a.sample:
            results = [analyse(SAMPLE, waivers)]
        elif a.snapshot:
            with open(a.snapshot, encoding="utf-8") as fh:
                snap = json.load(fh)
            results = [analyse(snap, waivers)]
        elif a.browser:
            cdp_base = cdp_url(a.browser)
            tab = find_tab(cdp_base, a.tab)
            ws_url = tab["webSocketDebuggerUrl"]
            bring = False if a.no_front else None
            snap = asyncio.run(
                capture_cdp_snapshot(
                    ws_url,
                    tab_pass=not a.no_tab_pass,
                    max_tabs=a.tabs,
                    max_text=a.max_text,
                    scope=a.scope,
                    width=a.width,
                    height=a.height,
                    bring_to_front=bring,
                )
            )
            if a.save_snapshot:
                Path(a.save_snapshot).parent.mkdir(parents=True, exist_ok=True)
                Path(a.save_snapshot).write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
            results = [analyse(snap, waivers)]

            if a.reflow and a.width != 320:
                reflow_snap = asyncio.run(
                    capture_cdp_snapshot(
                        ws_url,
                        tab_pass=False,
                        max_tabs=0,
                        max_text=a.max_text,
                        scope=a.scope,
                        width=320,
                        height=640,
                        bring_to_front=False,
                    )
                )
                results.append(analyse(reflow_snap, waivers))
        else:
            ap.print_usage(sys.stderr)
            print("error: specify --browser, --snapshot FILE, or --sample", file=sys.stderr)
            return 3
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, TimeoutError) as e:
        msg = f"{type(e).__name__}: {e}" if isinstance(e, (KeyError, TypeError)) else str(e)
        if a.output == "json":
            print(json.dumps({"verdict": "INVALID_INPUT", "errors": [msg]}, indent=2, ensure_ascii=False))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return 3

    if len(results) == 1:
        res = results[0]
        if a.output == "json":
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(render(res))
        return EXIT[res["verdict"]]

    # Combined main + 320px reflow output
    worst = max(results, key=lambda r: EXIT[r["verdict"]])["verdict"]
    if a.output == "json":
        print(
            json.dumps(
                {"verdict": worst, "passes": results},
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"\n{'=' * 72}\n".join(render(r) for r in results))
    return EXIT[worst]


if __name__ == "__main__":
    sys.exit(main())
