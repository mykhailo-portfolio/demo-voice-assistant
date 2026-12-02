"""One visitor's session: a browser on the CRM, the voice conversation and their socket.

Knows nothing about the web framework or Playwright: it gets a channel to the page,
a way to open the browser and a way to connect the model (app/server.py and
scripts/serve.py wire the real ones).

To the page: binary messages are the agent's voice (16-bit PCM at live.OUT_RATE),
text messages are JSON with a `type`: status, ready, frame, response, agent_text,
user_text, tool_start, tool, readback, holding, highlight, flush, note, closed.
From the page: binary messages are the microphone (PCM at live.IN_RATE), JSON is
`mic` (on / off), `played` (how much of an answer was heard), `end`.

If the connection to the model is lost while the voice is off, the session stays:
switching the voice on makes a new connection (without the memory of the talk),
at no cost to the access code.
"""

from __future__ import annotations

import asyncio
import logging
import wave
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol

from app import live, pace, tools
from app.espo import EspoTools
from app.runtime import Conversation, Journal

log = logging.getLogger(__name__)

CRM_DOWN = "The CRM is unavailable right now. Please try again later."
MODEL_DOWN = "The voice model is unavailable right now. Please try again later."
OUT_OF_CREDIT = ("The demo has run out of its model credit. Nothing is wrong on your side: please email me, "
                 "and I will top it up.")
# The documented refusal is 402 payment_required, "Your Prepay credit balance is depleted"; a rate
# limit (429) is not one. "billing": the older wording of an exhausted plan.
_CREDIT = ("credit", "prepay", "payment_required", "payment required", "http 402", "billing")
ENDED = "You ended the session."
PAUSED_DROP = "The voice connection closed during the pause. Press Start voice to continue."
BACK = "The voice is back. It does not remember the conversation so far; the screen and your entries are as you left them."


def out_of_credit(reason: str) -> bool:
    """The provider refused because the budget is spent, judged by the words of its refusal."""
    return any(word in reason.lower() for word in _CREDIT)


def model_down(error: Exception) -> str:
    return OUT_OF_CREDIT if out_of_credit(str(error)) else MODEL_DOWN


class Channel(Protocol):
    """The socket to the page."""

    async def receive(self) -> bytes | dict | None: ...       # None: the page is gone
    async def send(self, message: bytes | dict) -> None: ...


class Browser(Protocol):
    tools: EspoTools

    async def start_screencast(self, sink: Callable[[str], Awaitable[None]]) -> None: ...
    async def close(self) -> None: ...


class Outbox:
    """What goes to the page. Audio and events keep their order and go first; of the
    screen only the latest frame is kept and frames are spaced out, so pictures
    neither pile up nor crowd out the voice."""

    def __init__(self) -> None:
        self._queue: deque[bytes | dict] = deque()
        self._frame: str | None = None
        self._wake = asyncio.Event()
        self._finishing = False
        self._next_frame = 0.0                      # loop time before which no frame goes out

    def audio(self, pcm: bytes) -> None:
        self._queue.append(pcm)
        self._wake.set()

    def event(self, kind: str, **data) -> None:
        self._queue.append({"type": kind, **data})
        self._wake.set()

    async def frame(self, jpeg_base64: str) -> None:
        self._frame = jpeg_base64
        self._wake.set()

    def finish(self) -> None:
        """Send what is queued and stop."""
        self._finishing = True
        self._wake.set()

    async def pump(self, channel: Channel) -> None:
        clock = asyncio.get_running_loop().time
        try:
            while True:
                if self._queue:
                    await channel.send(self._queue.popleft())
                    continue
                wait = self._next_frame - clock()
                if self._frame is not None and (wait <= 0 or self._finishing):
                    frame, self._frame = self._frame, None
                    self._next_frame = clock() + pace.FRAME_MIN_S
                    await channel.send({"type": "frame", "data": frame})
                    continue
                if self._finishing:
                    return
                self._wake.clear()
                try:                                # something new, or the held frame's turn
                    await asyncio.wait_for(self._wake.wait(), wait if self._frame is not None else None)
                except TimeoutError:
                    pass
        except Exception as e:                      # the page is gone: the receiving side ends the session
            log.debug("sending to the page stopped: %s", e)


class Recording:
    """Development only: what went to the model and what came back, as two wav files next to
    the journal. The pieces are joined as they pass; silences between answers are not kept."""

    def __init__(self, journal: Path) -> None:
        self.heard, self.said = (self._open(journal.with_suffix(f".{name}.wav"), rate)
                                 for name, rate in (("mic", live.IN_RATE), ("agent", live.OUT_RATE)))

    @staticmethod
    def _open(path: Path, rate: int) -> wave.Wave_write:
        path.parent.mkdir(parents=True, exist_ok=True)
        out = wave.open(str(path), "wb")
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        return out

    def close(self) -> None:
        self.heard.close()
        self.said.close()


class DemoSession:
    def __init__(self, channel: Channel, open_browser: Callable[[], Awaitable[Browser]],
                 connect_model: Callable[[], Awaitable[object]], journal: Journal, limit_usd: float,
                 record: bool = False) -> None:
        self.channel = channel
        self.open_browser = open_browser
        self.connect_model = connect_model
        self.journal = journal
        self.limit_usd = limit_usd
        self.outbox = Outbox()
        self.record = record
        self.recording: Recording | None = None
        self.conversation: Conversation | None = None
        self.listening = True                       # the user's voice is switched on
        self.spent = 0.0                            # by connections that are gone

    async def run(self) -> bool:
        """The whole session. Returns True when it failed before the user got any answer,
        so the access code can be given back."""
        sender = asyncio.create_task(self.outbox.pump(self.channel))
        browser: Browser | None = None
        reason, failed = ENDED, True
        try:
            self.outbox.event("status", text="Opening the CRM…")
            try:
                browser = await self.open_browser()
                await browser.start_screencast(self.outbox.frame)
            except Exception as e:
                reason = CRM_DOWN
                self._failed("the CRM did not open", e)
                return True
            self.outbox.event("status", text="Connecting the voice…")
            try:
                model = await self.connect_model()
            except Exception as e:
                reason = model_down(e)
                self._failed("the model did not connect", e)
                return True
            self.journal.write("start", stand=browser.tools.base_url, voice=True)
            if self.record:
                self.recording = Recording(self.journal.path)
            self._converse(tools.ToolContext(browser.tools), model)
            self.outbox.event("ready")
            reason = await self._talk()
            failed = reason != ENDED and not (self.conversation.responded or self.spent)
            return failed
        finally:
            if self.conversation:
                await self.conversation.close(reason)
            if browser:
                await browser.close()
            if self.recording:
                self.recording.close()
            self.outbox.event("closed", reason=reason, by_user=reason == ENDED)
            self.outbox.finish()
            try:
                await asyncio.wait_for(sender, 5)
            except TimeoutError:
                pass

    def _converse(self, ctx: tools.ToolContext, model, answers_before: int = 0) -> None:
        """A conversation over a freshly connected model; the cost limit is the session's."""
        self.conversation = Conversation(
            ctx, model, self.journal, self.limit_usd - self.spent, show=self._show,
            on_audio=self._voice_out, voice=True, answers_before=answers_before)
        self.conversation.start()

    async def _talk(self) -> str:
        """Until the user ends it, the page goes away or the conversation is over for good."""
        message = over = None
        waiting = False                             # for the user to switch the voice on again
        try:
            while True:
                c = self.conversation
                if c.closed is not None and not waiting:
                    if not c.dropped or self.listening:
                        return OUT_OF_CREDIT if out_of_credit(c.closed) else f"The session ended: {c.closed}."
                    waiting = True
                    self.outbox.event("note", text=PAUSED_DROP)
                message = message or asyncio.create_task(self.channel.receive())
                tasks = {message}
                if not waiting:
                    over = asyncio.create_task(c.ended.wait())
                    tasks.add(over)
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if over:
                    over.cancel()
                    over = None
                if not message.done():
                    continue
                received, message = message.result(), None
                if received is None or isinstance(received, dict) and received.get("type") == "end":
                    return ENDED
                await self._take(received)
                if waiting and self.listening:
                    down = await self._reconnect()
                    if down:
                        return down
                    waiting = False
        finally:
            for task in (message, over):
                if task:
                    task.cancel()

    async def _take(self, message: bytes | dict) -> None:
        """One message from the page."""
        c = self.conversation
        if isinstance(message, bytes):
            if self.recording:
                self.recording.heard.writeframes(message)
            await c.user_audio(message)
            return
        kind = message.get("type")
        if kind == "mic":
            self.listening = bool(message.get("on"))
            if not self.listening:
                await c.audio_stop()
        elif kind == "played":
            answer, ms = message.get("answer"), message.get("ms")
            if isinstance(answer, int) and isinstance(ms, (int, float)):
                await c.played(answer, ms, flushed=bool(message.get("flushed")))

    async def _reconnect(self) -> str | None:
        """A new connection to the model over the same browser and the same task; or why there is none."""
        old = self.conversation
        self.outbox.event("status", text="Connecting the voice again…")
        await old.close()
        self.spent += old.usd
        try:
            model = await self.connect_model()
        except Exception as e:
            self._failed("the model did not connect again", e)
            return model_down(e)
        if old.ctx.session.task:
            old.ctx.session.task.readback = None    # the new model has read nothing to the user
        self.outbox.event("readback", card=None)
        self.journal.write("note", text="reconnected after a pause")
        self._converse(old.ctx, model, old.answers)
        self.outbox.event("note", text=BACK)
        return None

    def _voice_out(self, pcm: bytes) -> None:
        if self.recording:
            self.recording.said.writeframes(pcm)
        self.outbox.audio(pcm)

    def _show(self, kind: str, data: dict) -> None:
        """What the conversation reports, as messages to the page."""
        if kind == "agent_delta":
            self.outbox.event("agent_text", **data)
        elif kind == "user":
            self.outbox.event("user_text", **data)
        elif kind == "interrupted":
            self.outbox.event("flush")
        elif kind == "tool":
            self.outbox.event("tool", record=data)
        elif kind in ("response", "tool_start", "highlight", "note", "readback", "holding"):
            self.outbox.event(kind, **data)

    def _failed(self, what: str, error: Exception) -> None:
        log.warning("%s: %s: %s", what, type(error).__name__, error)
        self.journal.write("note", text=f"{what}: {type(error).__name__}: {str(error)[:300]}")
