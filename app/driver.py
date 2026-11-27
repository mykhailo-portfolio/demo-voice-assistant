"""How the agent touches the page: the only part that depends on *where* it runs.

The core (app/espo.py) decides what to read, what to type and how to judge the
result. A driver only executes small, page-level primitives. Selectors are
plain CSS, so the same calls can later be executed from inside the CRM page
(an embedded mode over a websocket) without touching the core.

Today there is one driver: PlaywrightDriver, a remote headless browser with
real keystrokes and clicks.

Conventions for every driver:
- a selector means "the first *visible* element matching this CSS";
- `text` narrows it to elements whose visible text equals it, case-insensitive;
- reading is done with `evaluate`, which runs JS inside the page in any mode.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Protocol

from playwright.async_api import Locator, Page


class Driver(Protocol):
    async def goto(self, url: str) -> None: ...
    async def evaluate(self, js: str, arg: Any = None) -> Any: ...
    async def visible(self, css: str, text: str | None = None) -> bool: ...
    async def wait_visible(self, css: str, timeout_ms: int = 8000, text: str | None = None) -> bool: ...
    async def wait_js(self, predicate_js: str, timeout_ms: int = 10000) -> bool: ...
    async def click(self, css: str, text: str | None = None, index: int = 0) -> None: ...
    async def type_text(self, css: str, text: str, instant: bool = False) -> None: ...
    async def press(self, css: str, key: str) -> None: ...
    async def value(self, css: str) -> str: ...
    async def visible_texts(self, css: str) -> list[str]: ...
    async def highlight(self, css: str, label: str = "", text: str | None = None, pause: float = 0.45) -> None: ...
    async def settle(self, ms: int = 600) -> None: ...


# Orange frame drawn over the element the agent is about to touch, so the
# viewer can follow. It is plain DOM, so any driver can draw it.
POINTER_JS = r"""
([x, y, w, h, label]) => {
  let ring = document.getElementById('__agent_ring');
  if (!ring) {
    ring = document.createElement('div');
    ring.id = '__agent_ring';
    ring.style.cssText = 'position:fixed;z-index:2147483647;pointer-events:none;border:3px solid #f97316;'
      + 'border-radius:8px;box-shadow:0 0 0 4px rgba(249,115,22,.25);transition:all .35s ease;';
    const tag = document.createElement('div');
    tag.id = '__agent_tag';
    tag.style.cssText = 'position:absolute;left:0;top:-26px;background:#f97316;color:#fff;font:600 12px/1 sans-serif;'
      + 'padding:5px 8px;border-radius:6px;white-space:nowrap;';
    ring.appendChild(tag);
    document.body.appendChild(ring);
  }
  ring.style.opacity = '1';
  ring.style.left = (x - 4) + 'px'; ring.style.top = (y - 4) + 'px';
  ring.style.width = (w + 8) + 'px'; ring.style.height = (h + 8) + 'px';
  const tag = document.getElementById('__agent_tag');
  tag.textContent = label || '';
  tag.style.display = label ? 'block' : 'none';
  clearTimeout(window.__agentRingTimer);
  window.__agentRingTimer = setTimeout(() => { ring.style.opacity = '0'; }, 2500);
}
"""


class PlaywrightDriver:
    """Remote browser: real keyboard and mouse events through Playwright."""

    TYPE_DELAY_MS = 28  # slow enough for the viewer to see the typing

    def __init__(self, page: Page) -> None:
        self.page = page

    def _loc(self, css: str, text: str | None = None, index: int = 0) -> Locator:
        loc = self.page.locator(f":is({css}):visible")
        if text is not None:
            loc = loc.filter(has_text=re.compile(rf"^\s*{re.escape(text)}\s*$", re.I))
        return loc.nth(index)

    async def goto(self, url: str) -> None:
        await self.page.goto(url, wait_until="domcontentloaded")

    async def evaluate(self, js: str, arg: Any = None) -> Any:
        return await self.page.evaluate(js, arg)

    async def visible(self, css: str, text: str | None = None) -> bool:
        return await self._loc(css, text).count() > 0

    async def wait_visible(self, css: str, timeout_ms: int = 8000, text: str | None = None) -> bool:
        try:
            await self._loc(css, text).wait_for(state="visible", timeout=timeout_ms)
            return True
        except Exception:
            return False

    async def wait_js(self, predicate_js: str, timeout_ms: int = 10000) -> bool:
        try:
            await self.page.wait_for_function(predicate_js, timeout=timeout_ms)
            return True
        except Exception:
            return False

    async def click(self, css: str, text: str | None = None, index: int = 0) -> None:
        await self._loc(css, text, index).click()

    async def type_text(self, css: str, text: str, instant: bool = False) -> None:
        loc = self._loc(css)
        await loc.fill("")
        if not text:
            return
        if instant:
            await loc.fill(text)
        else:
            await loc.press_sequentially(text, delay=self.TYPE_DELAY_MS)

    async def press(self, css: str, key: str) -> None:
        await self._loc(css).press(key)

    async def value(self, css: str) -> str:
        loc = self._loc(css)
        if not await loc.count():
            return ""
        return await loc.input_value()

    async def visible_texts(self, css: str) -> list[str]:
        return [t.strip() for t in await self.page.locator(f":is({css}):visible").all_inner_texts()]

    async def highlight(self, css: str, label: str = "", text: str | None = None, pause: float = 0.45) -> None:
        loc = self._loc(css, text)
        try:
            await loc.scroll_into_view_if_needed(timeout=5000)
            box = await loc.bounding_box()
        except Exception:
            return  # pointing is cosmetic; never fail a tool because of it
        if box:
            await self.page.evaluate(POINTER_JS, [box["x"], box["y"], box["width"], box["height"], label])
            await asyncio.sleep(pause)

    async def settle(self, ms: int = 600) -> None:
        try:
            await self.page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        await self.page.wait_for_timeout(ms)
