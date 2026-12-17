"""Playwright Chromium 啟動共用函式。

Playwright 套件已升級到 1.60，但本機沒有對應的內建瀏覽器（~/.cache/ms-playwright 不存在），
下載瀏覽器需要使用者同意；因此內建瀏覽器不存在時改用系統已安裝的 Chromium。
"""
from __future__ import annotations

import os
from typing import Any

SYSTEM_CHROMIUM = os.environ.get("WORLD_CHROMIUM_BIN", "/snap/bin/chromium")


def chromium_executable(p: Any) -> str | None:
    """None = 使用 Playwright 內建瀏覽器；否則回傳系統 Chromium 路徑。"""
    try:
        if os.path.isfile(p.chromium.executable_path):
            return None
    except Exception:
        pass
    return SYSTEM_CHROMIUM if os.path.isfile(SYSTEM_CHROMIUM) else None


def launch_chromium(p: Any, **kwargs: Any) -> Any:
    exe = chromium_executable(p)
    if exe:
        kwargs["executable_path"] = exe
        args = list(kwargs.get("args") or [])
        if "--no-sandbox" not in args:
            args.append("--no-sandbox")
        kwargs["args"] = args
    return p.chromium.launch(**kwargs)
