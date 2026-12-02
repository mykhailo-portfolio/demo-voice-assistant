"""The Playwright driver: the only module that touches the page.

A remote browser with real keystrokes and clicks. It implements the Driver
protocol (app/driver_api.py), which is all the core knows about.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app import pace
from app.espo import ToolError

# Orange frames drawn over the elements the agent talks about, so the viewer
# can follow. Plain DOM, so any driver can draw them:
# - several at once, each with its own label ("1 Plus menu", "2 Contacts");
# - they follow their element on scroll or layout shifts (every frame);
# - small elements get a minimum frame and a short pulse, so a 16px icon is seen;
# - they stay until cleared or until the time-to-live runs out.
SHOW_JS = r"""
({items, ttl}) => {
  const vis = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const find = ({css, text}) => [...document.querySelectorAll(css)].filter(vis)
    .find(e => text == null || e.innerText.trim().toLowerCase() === String(text).toLowerCase());
  if (!document.getElementById('__agent_style')) {
    const st = document.createElement('style');
    st.id = '__agent_style';
    st.textContent = '@keyframes __agentPulse{0%{box-shadow:0 0 0 0 rgba(249,115,22,.7)}'
      + '100%{box-shadow:0 0 0 16px rgba(249,115,22,0)}}';
    document.head.appendChild(st);
  }
  let layer = document.getElementById('__agent_layer');
  if (!layer) {
    layer = document.createElement('div');
    layer.id = '__agent_layer';
    layer.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;';
    document.body.appendChild(layer);
  }
  cancelAnimationFrame(window.__agentRaf); clearTimeout(window.__agentTtl);
  layer.innerHTML = '';
  const found = items.map(it => ({el: find(it), label: it.label}));
  const first = found.find(f => f.el);
  if (first) {
    const b = first.el.getBoundingClientRect();
    if (b.top < 0 || b.bottom > innerHeight) first.el.scrollIntoView({block: 'center'});
  }
  const MIN = 28, PAD = 5;
  const rings = found.filter(f => f.el).map(f => {
    const r = document.createElement('div');
    r.style.cssText = 'position:fixed;border:3px solid #f97316;border-radius:8px;'
      + 'animation:__agentPulse 1.1s ease-out 2;';
    if (f.label) {
      const tag = document.createElement('div');
      tag.textContent = f.label;
      tag.style.cssText = 'position:absolute;left:-3px;top:-27px;background:#f97316;color:#fff;'
        + 'font:600 12px/1 sans-serif;padding:5px 8px;border-radius:6px;white-space:nowrap;';
      r.appendChild(tag);
    }
    layer.appendChild(r);
    return {el: f.el, r};
  });
  const tick = () => {
    for (const {el, r} of rings) {
      // The element went away (a click re-rendered the page): a detached element
      // reports a 0x0 box at 0,0, which would draw a ring in the top-left corner.
      if (!vis(el)) { r.style.display = 'none'; continue; }
      r.style.display = '';
      const b = el.getBoundingClientRect();
      const w = Math.max(b.width, MIN), h = Math.max(b.height, MIN);
      r.style.left = (b.left + b.width / 2 - w / 2 - PAD) + 'px';
      r.style.top = (b.top + b.height / 2 - h / 2 - PAD) + 'px';
      r.style.width = (w + 2 * PAD) + 'px';
      r.style.height = (h + 2 * PAD) + 'px';
      const tag = r.firstChild;
      if (tag) tag.style.top = (b.top - PAD < 32) ? (h + 2 * PAD + 2) + 'px' : '-27px';  // no room above: below
    }
    window.__agentRaf = requestAnimationFrame(tick);
  };
  tick();
  if (ttl) window.__agentTtl = setTimeout(() => { cancelAnimationFrame(window.__agentRaf); layer.innerHTML = ''; }, ttl);
  return found.map(f => !!f.el);
}
"""

CLEAR_JS = r"""
() => {
  cancelAnimationFrame(window.__agentRaf); clearTimeout(window.__agentTtl);
  const layer = document.getElementById('__agent_layer');
  if (layer) layer.innerHTML = '';
}
"""


class PlaywrightDriver:
    """Remote browser: real keyboard and mouse events through Playwright."""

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

    async def wait_visible(self, css: str, timeout_ms: int = pace.ELEMENT_MS, text: str | None = None) -> bool:
        try:
            await self._loc(css, text).wait_for(state="visible", timeout=timeout_ms)
            return True
        except PlaywrightTimeout:
            return False

    async def wait_js(self, predicate_js: str, timeout_ms: int = pace.NAVIGATION_MS) -> bool:
        try:
            await self.page.wait_for_function(predicate_js, timeout=timeout_ms)
            return True
        except PlaywrightTimeout:
            return False

    async def click(self, css: str, text: str | None = None, index: int = 0) -> None:
        try:       # without a limit a covered button holds the tool, and the talk, for half a minute
            await self._loc(css, text, index).click(timeout=pace.ELEMENT_MS)
        except PlaywrightTimeout:
            what = f"the '{text}' button" if text else f"the element {css}"
            raise ToolError(f"{what} is covered or not clickable") from None

    async def type_text(self, css: str, text: str, instant: bool = False) -> None:
        loc = self._loc(css)
        await loc.fill("")
        if not text:
            return
        if instant:
            await loc.fill(text)
        else:
            await loc.press_sequentially(text, delay=pace.TYPE_DELAY_MS)

    async def press(self, css: str, key: str) -> None:
        await self._loc(css).press(key)

    async def commit(self, css: str) -> None:
        """Make the app take the typed value: leave the field without moving focus elsewhere.

        Tab would also commit, but it focuses the next field and the browser
        selects its text, which looks as if the agent is about to edit it.
        """
        await self._loc(css).evaluate("el => el.blur()")

    async def value(self, css: str) -> str:
        loc = self._loc(css)
        if not await loc.count():
            return ""
        return await loc.input_value()

    async def visible_texts(self, css: str) -> list[str]:
        return [t.strip() for t in await self.page.locator(f":is({css}):visible").all_inner_texts()]

    async def highlight(self, css: str, label: str = "", text: str | None = None,
                        pause: float = pace.CLICK_HIGHLIGHT_S) -> None:
        """One frame before an action (click, typing): shown briefly, then the action."""
        await self.show([{"css": css, "label": label, "text": text}])
        await asyncio.sleep(pause)

    async def show(self, items: list[dict], ttl_ms: int = pace.FRAME_TTL_MS) -> list[bool]:
        """Frames over several elements at once; returns which ones were found on screen."""
        try:
            return await self.page.evaluate(SHOW_JS, {"items": items, "ttl": ttl_ms})
        except PlaywrightError:           # the page changed under the script
            return [False] * len(items)   # pointing is cosmetic; never fail a tool because of it

    async def clear_highlights(self) -> None:
        try:
            await self.page.evaluate(CLEAR_JS)
        except PlaywrightError:
            pass

    async def settle(self, ms: int = pace.SETTLE_MS) -> None:
        try:
            await self.page.wait_for_load_state("networkidle", timeout=pace.NETWORK_IDLE_MS)
        except PlaywrightTimeout:         # a page that keeps polling is settled enough
            pass
        await self.page.wait_for_timeout(ms)
