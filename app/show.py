"""Frames for what the agent names, a layer of its own over what the tools do.

One rule: what the agent names is framed while it says that sentence. All the
names of a sentence appear together (numbered in the order they are said) when
its beginning is played, and go when the next sentence begins or the answer ends.

A tool at work comes first: speech frames are taken off, the action runs at once
and frames what it clicks. A sentence that sounded while a tool was working is
simply not framed. Nothing here ever makes a tool wait for the speech.

With voice "when" comes from what the page has played (each sentence brings its
window in the audio). A typed conversation has no sound: there each sentence
that names something takes `hold_s`, one after another.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from app import pace
from app.driver_api import Driver

T = TypeVar("T")

PLAYED_SLACK_MS = 80          # the page reports in steps: this close to a boundary counts as reached


@dataclass(frozen=True)
class Frame:
    target: str        # a landmark name (app/espo.py: LANDMARKS)
    css: str
    label: str


@dataclass(eq=False)
class _Sentence:
    frames: list[Frame]
    answer: int = 0
    window: Callable[[], tuple[float, float]] | None = None     # voice: (from, to) ms of its answer
    start: float = 0.0                                          # typed: loop time
    end: float = 0.0


class SpeechFrames:
    def __init__(self, driver: Driver, shown: Callable[[list[str]], None] | None = None,
                 position: Callable[[], tuple[int, float]] | None = None,
                 hold_s: float = pace.MENTION_HOLD_S) -> None:
        """`position`: (answer, ms of it played), for a spoken conversation."""
        self.driver = driver
        self.shown = shown or (lambda targets: None)       # told what was actually framed
        self.position = position
        self.hold_s = hold_s
        self._sentences: list[_Sentence] = []              # not over yet, in the order said
        self._current: _Sentence | None = None             # the one whose frames are up (or were tried)
        self._up = False                                   # something of ours may be on the screen
        self._acting = 0                                   # tools at work
        self._lock = asyncio.Lock()                        # one hand on the page's frames at a time
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._worker: asyncio.Task | None = None

    def start(self) -> None:
        self._worker = asyncio.create_task(self._run())

    async def close(self) -> None:
        if self._worker:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        self._sentences.clear()
        self._idle.set()

    def say(self, frames: list[Frame], answer: int = 0,
            window: Callable[[], tuple[float, float]] | None = None) -> None:
        """A sentence that names these. With voice, `window` places it in the audio of `answer`."""
        if not frames:
            return
        sentence = _Sentence(frames, answer, window)
        if self.position is None:
            now = asyncio.get_running_loop().time()
            sentence.start = max([now, *(s.end for s in self._sentences)])
            sentence.end = sentence.start + self.hold_s
        self._sentences.append(sentence)
        self._idle.clear()
        self._wake.set()

    def drop(self) -> None:
        """The talk has moved on: no more frames for what was being said."""
        self._sentences.clear()
        self._wake.set()

    def progress(self) -> None:
        """The page has played further."""
        self._wake.set()

    async def during(self, run: Callable[[], Awaitable[T]]) -> T:
        """Run something that acts on the page: our frames go, and stay away meanwhile."""
        async with self._lock:
            self._acting += 1
            await self._take_down()
        try:
            return await run()
        finally:
            self._acting -= 1
            self._wake.set()

    async def wait_idle(self) -> None:
        """Until no sentence is left to frame."""
        await self._idle.wait()

    # -- the layer ----------------------------------------------------------

    def _over(self, s: _Sentence) -> bool:
        if self.position is None:
            return asyncio.get_running_loop().time() >= s.end
        answer, ms = self.position()
        return answer > s.answer or answer == s.answer and ms >= s.window()[1] - PLAYED_SLACK_MS

    def _begun(self, s: _Sentence) -> bool:
        if self.position is None:
            return asyncio.get_running_loop().time() >= s.start
        answer, ms = self.position()
        return answer == s.answer and ms > 0 and ms >= s.window()[0] - PLAYED_SLACK_MS

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            try:
                async with self._lock:
                    await self._reconcile()
            except Exception:          # a frame is cosmetic: the layer goes on
                pass
            timeout = None
            if self.position is None and self._sentences:      # nothing reports the time: watch the clock
                timeout = max(0.01, self._sentences[0].end - asyncio.get_running_loop().time())
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except TimeoutError:
                pass

    async def _reconcile(self) -> None:
        """Put on the screen what belongs to this moment."""
        self._sentences = [s for s in self._sentences if not self._over(s)]
        if not self._acting:
            sounding = [s for s in self._sentences if self._begun(s)]
            due = sounding[-1] if sounding else None
            if due is not None and due is not self._current:
                await self._take_down()
                await self._put_up(due)
            elif due is None and self.position is not None:
                await self._take_down()          # its sentence is over (typed: the frame fades by itself)
        if not self._sentences:
            self._idle.set()

    async def _take_down(self) -> None:
        self._current = None
        if self._up:
            self._up = False
            await self.driver.clear_highlights()

    async def _put_up(self, sentence: _Sentence) -> None:
        self._current = sentence
        present = [f for f in sentence.frames if await self.driver.visible(f.css)]
        if not present:
            return
        numbered = len(present) > 1
        items = [{"css": f.css, "label": f"{i} {f.label}" if numbered else f.label}
                 for i, f in enumerate(present, 1)]
        ttl = pace.MENTION_TTL_MS if self.position is None else pace.SPEECH_FRAME_MAX_MS
        found = await self.driver.show(items, ttl_ms=ttl)
        targets = [f.target for f, ok in zip(present, found) if ok]
        if targets:
            self._up = True
            self.shown(targets)
