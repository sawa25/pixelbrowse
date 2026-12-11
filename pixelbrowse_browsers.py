#!/usr/bin/env python3
"""Canonical PixelBrowse browser names and fixed CDP endpoints."""

from __future__ import annotations

# Fixed mapping — do not make ports configurable in skills or agent prompts.
CDP_URLS: dict[str, str] = {
    "yandex": "http://localhost:9222",
    "yandex9224": "http://localhost:9224",
    "chrome": "http://localhost:9223",
}

ALIASES: dict[str, str] = {
    "yandex-browser": "yandex",
    "yandexbrowser": "yandex",
    "яндекс": "yandex",
    "yandex-9224": "yandex9224",
    "yandex_9224": "yandex9224",
    "яндекс9224": "yandex9224",
    "9224": "yandex9224",
    "google-chrome": "chrome",
    "googlechrome": "chrome",
    "хром": "chrome",
}


def resolve_browser(name: str) -> str:
    """Return canonical browser key: 'yandex', 'yandex9224', or 'chrome'."""
    key = name.lower().strip()
    key = ALIASES.get(key, key)
    if key not in CDP_URLS:
        allowed = ", ".join(sorted(CDP_URLS))
        raise ValueError(
            f"Unknown browser {name!r}. Use one of: {allowed} "
            f"(Yandex Browser:9222 -> yandex, Yandex Browser:9224 -> yandex9224, Google Chrome:9223 -> chrome)."
        )
    return key


def cdp_url(browser: str) -> str:
    """Return fixed CDP base URL for the given browser name.

    amd-серия 26.09: MT_CDP_URL env-override для мультистендовых прогонов
    (ssh-туннель к minis128, напр. MT_CDP_URL=http://localhost:19223).
    Фиксированные дефолты 9222/9223 не меняются — скилл-контракт цел.
    """
    import os

    override = os.environ.get("MT_CDP_URL")
    if override:
        return override.rstrip("/")
    return CDP_URLS[resolve_browser(browser)]


def main() -> None:
    import sys

    if len(sys.argv) != 2:
        print("Usage: python3 pixelbrowse_browsers.py yandex|yandex9224|chrome", file=sys.stderr)
        sys.exit(1)
    print(cdp_url(sys.argv[1]))


if __name__ == "__main__":
    main()
