"""One headless browser, one isolated context per demo session.

The viewer sees the browser through a CDP screencast: Chromium pushes a JPEG
only when the page changes, the server forwards it over the session websocket.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from playwright.async_api import Browser, BrowserContext, CDPSession, Page, Playwright, async_playwright

from app.driver import PlaywrightDriver
from app.espo import EspoTools

log = logging.getLogger(__name__)

VIEWPORT = {"width": 1280, "height": 800}
FrameSink = Callable[[str], Awaitable[None]]


class BrowserPool:
    def __init__(self) -> None:
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._lock = asyncio.Lock()

    async def browser(self) -> Browser:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                if self._pw is None:
                    self._pw = await async_playwright().start()
                self._browser = await self._pw.chromium.launch(args=["--disable-dev-shm-usage"])
            return self._browser

    async def close(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._pw:
            await self._pw.stop()


class BrowserSession:
    """A logged-in EspoCRM tab plus its screencast."""

    def __init__(self, context: BrowserContext, page: Page, base_url: str,
                 username: str | None = None, password: str | None = None) -> None:
        self.context = context
        self.page = page
        self.tools = EspoTools(PlaywrightDriver(page), base_url, username, password)
        self.lock = asyncio.Lock()          # one tool at a time, in call order
        self._cdp: CDPSession | None = None
        self._sink: FrameSink | None = None
        self._last_frame: str | None = None

    @classmethod
    async def open(cls, pool: BrowserPool, base_url: str,
                   username: str | None = None, password: str | None = None) -> BrowserSession:
        browser = await pool.browser()
        context = await browser.new_context(viewport=VIEWPORT, locale="en-US")
        page = await context.new_page()
        s = cls(context, page, base_url, username, password)
        try:
            await s.tools.login()
        except Exception:
            await context.close()
            raise
        return s

    async def start_screencast(self, sink: FrameSink) -> None:
        self._sink = sink
        if self._last_frame:
            await sink(self._last_frame)
        if self._cdp:
            return
        self._cdp = await self.context.new_cdp_session(self.page)
        self._cdp.on("Page.screencastFrame", self._on_frame)
        await self._cdp.send("Page.startScreencast", {
            "format": "jpeg", "quality": 60,
            "maxWidth": VIEWPORT["width"], "maxHeight": VIEWPORT["height"],
        })

    def detach_sink(self) -> None:
        self._sink = None

    def _on_frame(self, params: dict) -> None:
        self._last_frame = params["data"]
        asyncio.create_task(self._forward(params))

    async def _forward(self, params: dict) -> None:
        try:
            if self._cdp:
                await self._cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]})
            if self._sink:
                await self._sink(params["data"])
        except Exception as e:  # a closed socket or page must not kill the loop
            log.debug("frame dropped: %s", e)

    async def close(self) -> None:
        self._sink = None
        try:
            await self.context.close()
        except Exception:
            pass
