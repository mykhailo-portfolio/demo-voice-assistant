"""One conversation: the live model, the tools, the task state and the journal.

The runtime owns what the model must not: it tells the state when the user starts
a message and which message each response answers (the save gate depends on it),
runs the tool calls one after another, frames on the screen what the agent names,
counts the cost and writes the journal. With voice, what a sentence names is framed
while the page plays that sentence; a tool at work takes precedence (app/show.py).
When the user interrupts, the model is told how much of its answer was heard
(app/heard.py).

In a voice conversation nobody says where a user message begins: it is the first
piece of input transcription after the model's turn has ended, or the model being
interrupted, whichever comes first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path

from app import pace, tools
from app.espo import LANDMARKS, ToolError
from app.heard import Speech, audio_ms_at, heard_text
from app.live import OUT_RATE, Event, cost
from app.loudness import SpeechLevel
from app.mentions import Mentions, Sentence
from app.show import Frame, SpeechFrames

log = logging.getLogger(__name__)

DEFAULT_LIMIT_USD = 0.30
GATED = ("save", "answer_dialog")          # a failed call of these is the save gate saying no
STILL_SPEAKING = "the user is still speaking: listen to the end"


class Journal:
    """Append-only JSONL, one line per event (scripts/play_log.py prints it)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def new(cls, folder: Path, prefix: str = "chat") -> "Journal":
        return cls(folder / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}.jsonl")

    def write(self, event: str, **data) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": round(time.time(), 2), "event": event, **data}, ensure_ascii=False) + "\n")


class Conversation:
    """`live` is a connected GeminiLive (or anything with its sending methods and events)."""

    def __init__(self, ctx: tools.ToolContext, live, journal: Journal, limit_usd: float = DEFAULT_LIMIT_USD,
                 show: Callable[[str, dict], None] | None = None,
                 on_audio: Callable[[bytes], None] | None = None, settle: float = 1.0,
                 hold_s: float | None = None, voice: bool = False, answers_before: int = 0) -> None:
        self.ctx, self.live, self.journal = ctx, live, journal
        self.limit_usd = limit_usd
        self.show = show or (lambda kind, data: None)
        self.on_audio = on_audio
        self.settle = settle
        self.mentions = Mentions(ctx.session.maps)
        self._spoken = voice                 # the answers are played aloud by the page
        self.display = SpeechFrames(ctx.espo.driver, self._framed,
                                    position=(lambda: self._played) if voice else None,
                                    **({} if hold_s is None else {"hold_s": hold_s}))
        self._pointed: set[str] = set()      # shown by point_at in this response: not framed again
        self.usd = 0.0
        self.closed: str | None = None       # why the session ended
        self.dropped = False                 # ...because the connection to the model was lost
        self._answers = -1                   # user turn answered by the current response
        self._voice = voice                  # the current user message is spoken
        self._open = False                   # a spoken message whose answer has not ended yet
        self._overlap: list[str] = []        # heard while the answer to that message was under way
        self.responded = False               # the model has answered something in this conversation
        self._level = SpeechLevel()
        self._sound_at = float("-inf")       # when the user was last heard: a word or a voice
        self._card: dict | None = None       # the read-back the page is showing
        if voice:
            ctx.quiet = self._wait_quiet
        self._speech: dict[int, Speech] = {}  # by answer number, counted from 1
        self._answer = answers_before        # the number of the latest answer: the page counts on
        self._played = (answers_before, 0)   # the page: (answer, ms of it played)
        self._cutting: int | None = None     # interrupted answers to this message await the last report
        self._cut_timer: asyncio.Task | None = None
        self.ended = asyncio.Event()         # the session is over
        self._said: list[str] = []
        self._calls: asyncio.Queue[tuple[Event, int]] = asyncio.Queue()
        self._cancelled: set[str] = set()
        self._pending = 0                    # tool calls received and not finished
        self._held: list[str] = []           # text said while a call was pending: not played
        self._answered = False               # a response started after the latest user message
        self._complete = False               # ...and its turn is complete
        self._done = asyncio.Event()         # the reply is over (or the session is): see _update_done
        self._tasks: list[asyncio.Task] = []

    @property
    def answers(self) -> int:
        """The number of the latest answer, counted from the first connection."""
        return self._answer

    def start(self) -> None:
        self.display.start()
        self._tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._run_tools())]

    async def close(self, reason: str = "closed by the user") -> None:
        if self.closed is None:
            self._end(reason)
        await self.live.close()
        if self._cut_timer:
            self._cut_timer.cancel()
        for task in self._tasks:
            if task is not asyncio.current_task():
                task.cancel()
        await self.display.close()

    # -- the user ---------------------------------------------------------

    async def user_message(self, text: str) -> None:
        """A typed message. The state learns of it before the model does."""
        self._new_message(voice=False)
        self.ctx.user_turn_started()
        self.ctx.user_text(text)
        self.journal.write("user", turn=self.ctx.session.user_turn, text=text)
        await self.live.send_text(text)

    def user_speech_started(self) -> None:
        """Voice: the user began to speak; the words follow as `user_transcript` events."""
        self._new_message(voice=True)
        self._open = True
        self._overlap.clear()
        self.ctx.user_turn_started()
        self.journal.write("user", turn=self.ctx.session.user_turn, text="", voice=True)

    async def user_audio(self, pcm: bytes) -> None:
        """A piece of the microphone: 16-bit mono PCM at live.IN_RATE."""
        if self.closed is None:
            if self._level.feed(pcm):
                self._sound_at = time.monotonic()
            try:
                await self.live.send_audio(pcm)
            except Exception as e:
                self._end(f"could not send audio: {type(e).__name__}", dropped=True)

    async def audio_stop(self) -> None:
        """The user switched the microphone off; the conversation stays."""
        if self.closed is None:
            self.journal.write("note", text="microphone off")
            try:
                await self.live.audio_end()
            except Exception as e:
                self._end(f"could not send audio: {type(e).__name__}", dropped=True)

    # -- what the user has heard -------------------------------------------

    async def played(self, answer: int, ms: float, flushed: bool = False) -> None:
        """The page's report: how much of an answer has been played. `flushed`: its last
        one after an interruption."""
        self._played = (answer, ms)
        self.display.progress()
        if flushed:
            await self._tell_what_was_heard()

    def _interrupted(self) -> None:
        """Wait for the page to say where it stopped, then tell the model."""
        if self._cut_timer:
            self._cut_timer.cancel()
        self._cutting = self._answers

        async def without_a_report() -> None:
            await asyncio.sleep(pace.PLAYED_REPORT_S)
            self._cut_timer = None
            await self._tell_what_was_heard()

        self._cut_timer = asyncio.create_task(without_a_report())

    async def _tell_what_was_heard(self) -> None:
        turn, self._cutting = self._cutting, None
        if turn is None or self.closed is not None:
            return
        if self._cut_timer:
            self._cut_timer.cancel()
            self._cut_timer = None
        answer, ms = self._played
        said, heard = [], []
        for number, speech in self._speech.items():          # every answer to that message, in order
            if speech.turn != turn:
                continue
            said.append(speech.text.strip())
            if number < answer:
                heard.append(speech.text.strip())
            elif number == answer:
                heard.append(heard_text(speech, ms))
        said, heard = " ".join(filter(None, said)), " ".join(filter(None, heard))
        current = self._speech.get(answer)
        self.journal.write("cut", answer=answer, played_ms=ms, heard=heard, said=said,
                           audio_ms=current and round(current.audio_ms),
                           points=current and [(round(at), n) for at, n in current.points])
        if heard == said:
            return
        note = f"the user heard only: «{heard}»" if heard else "the user heard nothing of your last answer"
        try:
            await self.live.tell(note)
        except Exception as e:
            self._end(f"could not tell the model: {type(e).__name__}", dropped=True)

    async def _wait_quiet(self) -> None:
        """Before what cannot be undone: the user has stopped speaking and stays silent."""
        started = time.monotonic()
        self.show("holding", {"on": True})
        try:
            while (left := self._sound_at + pace.SAVE_QUIET_S - time.monotonic()) > 0:
                await asyncio.sleep(min(left, 0.05))
                if self._sound_at > started:
                    self.journal.write("note", text="held back: the user went on speaking")
                    raise ToolError(STILL_SPEAKING)
        finally:
            self.show("holding", {"on": False})

    def _heard(self, text: str) -> None:
        """A piece of the input transcription."""
        self._sound_at = time.monotonic()
        if not self._open:
            self.user_speech_started()
        elif self._answered:                 # the tail of this message, or the start of the next
            self._overlap.append(text)
        self._add_heard(text)

    def _add_heard(self, text: str) -> None:
        self.ctx.user_text(text)
        self.journal.write("heard", text=text)
        self.show("user", {"text": text, "turn": self.ctx.session.user_turn})

    def _cut_off(self) -> None:
        """The model was interrupted. If it was answering the latest message, the user has
        started the next one; what was heard during the answer belongs to it too."""
        if self._voice and self._answers == self.ctx.session.user_turn:
            overlap = list(self._overlap)
            self.user_speech_started()
            for text in overlap:
                self.ctx.user_text(text)

    def _new_message(self, voice: bool) -> None:
        self._voice, self._answered, self._complete = voice, False, False
        self._drop_speech()
        self._update_done()

    def _update_done(self) -> None:
        """The reply is over when the answering turn is complete and no tool call is left."""
        if self.closed is not None or (self._complete and not self._pending):
            self._done.set()
        else:
            self._done.clear()

    async def wait_reply(self, timeout: float = 90) -> str:
        """Until the model has answered the latest message and run its tools: "ok",
        "closed" or "timeout". After the end, `settle` seconds more are allowed for a
        late piece of the transcript."""
        try:
            async with asyncio.timeout(timeout):
                while True:
                    await self._done.wait()
                    if self.closed is not None:
                        return "closed"
                    await asyncio.sleep(self.settle)
                    if self._done.is_set():          # nothing new began meanwhile
                        self._flush_said()
                        return "closed" if self.closed is not None else "ok"
        except TimeoutError:
            self.journal.write("note", text="no complete reply in time")
            return "timeout"

    # -- the model ----------------------------------------------------------

    async def _read(self) -> None:
        try:
            async for event in self.live.events():
                await self._handle(event)
                if self.closed is not None:
                    break
        except Exception as e:  # a broken session ends the conversation, it does not crash the program
            self._end(f"reading failed: {type(e).__name__}: {e}", dropped=True)

    async def _handle(self, e: Event) -> None:
        if e.kind == "response_started":
            self._answers = self.ctx.model_response_started()
            self._answered, self._complete = self._answers == self.ctx.session.user_turn, False
            self._pointed = set()
            self._overlap.clear()
            self.responded = True
            self._answer += 1
            self._speech[self._answer] = Speech(turn=self._answers)
            self.mentions.start()
            self._update_done()
            self.journal.write("response", answers=self._answers)
            self.show("response", {"answers": self._answers, "id": self._answer})
        elif e.kind in ("text", "audio") and self._pending:
            # Said while a tool is still working: a guess at its result, never played (the model
            # answers again once the result is in). Kept in the journal.
            if e.kind == "text":
                self._held.append(e.text)
        elif e.kind == "text":
            self._said.append(e.text)
            if speech := self._speech.get(self._answer):
                speech.add_text(e.text)
            self.show("agent_delta", {"text": e.text})
            self._frame(self.mentions.feed(e.text))
        elif e.kind == "audio":
            if speech := self._speech.get(self._answer):
                speech.add_audio(len(e.audio) / 2 / OUT_RATE * 1000)
            if self.on_audio:
                self.on_audio(e.audio)
        elif e.kind == "user_transcript":
            if self._voice:                  # a typed message is already known word for word
                self._heard(e.text)
        elif e.kind == "tool_call":
            self._flush_said()
            self._pending += 1
            self._complete = False
            self._update_done()
            self._calls.put_nowait((e, self._answers))
        elif e.kind == "tool_cancelled":
            self._cancelled.add(e.id)
        elif e.kind == "generation_complete":
            self._flush_said()
            self._frame(self.mentions.flush())
        elif e.kind in ("interrupted", "turn_complete"):
            self._flush_said()
            self._note_speech()
            if e.kind == "interrupted":
                self._drop_speech()
                self.journal.write("interrupted")
                self.show("interrupted", {})
                if self._voice:
                    self._interrupted()
                self._cut_off()
            else:
                self._frame(self.mentions.flush())
            if e.kind == "turn_complete" and self._answered:
                self._complete = True
                if not self._pending:
                    self._open = False       # whatever is heard next is a new message
                self._update_done()
        elif e.kind == "usage":
            await self._count(e.usage)
        elif e.kind == "go_away":
            self.journal.write("note", text=f"the server will disconnect soon ({e.text})")
            self.show("note", {"text": f"the server will disconnect soon ({e.text})"})
        elif e.kind == "closed":
            self._end(e.text, dropped=True)

    # -- what the agent names, on the screen -------------------------------

    def _frame(self, sentences: list[Sentence]) -> None:
        for sentence in sentences:
            frames = [Frame(m.target, LANDMARKS[m.target], m.label)
                      for m in sentence.mentions if m.target not in self._pointed]
            window = None
            if self._spoken:
                if self._answer not in self._speech:
                    continue
                window = partial(self._window, self._speech[self._answer], sentence.start, sentence.end)
            self.display.say(frames, self._answer, window)

    @staticmethod
    def _window(speech: Speech, start: int, end: int) -> tuple[float, float]:
        """From when to when a sentence sounds, ms of its answer: the last one to the end."""
        more = speech.text[end:].strip()
        return audio_ms_at(speech, start), audio_ms_at(speech, end) if more else speech.audio_ms

    def _note_speech(self) -> None:
        """For checking the timing of frames against the recording."""
        speech = self._speech.get(self._answer)
        if self._spoken and speech and speech.audio_ms:
            self.journal.write("speech", answer=self._answer, audio_ms=round(speech.audio_ms),
                               points=[(round(at), n) for at, n in speech.points])

    def _framed(self, targets: list[str]) -> None:
        where = dict(zip(("answer", "played_ms"), self._played)) if self._spoken else {}
        self.journal.write("highlight", targets=targets, **where)
        self.show("highlight", {"targets": targets})

    def _drop_speech(self) -> None:
        """The talk has moved on: names not yet framed are forgotten."""
        self.mentions.flush()
        self.display.drop()

    def _flush_said(self) -> None:
        text = "".join(self._said).strip()
        self._said.clear()
        if text:
            self.journal.write("agent", text=text, answers=self._answers)
            self.show("agent", {"text": text})
        held = "".join(self._held).strip()
        self._held.clear()
        if held:
            self.journal.write("held", text=held, answers=self._answers)

    async def _count(self, usage: dict) -> None:
        usd = cost([usage])["usd"]
        self.usd += usd
        self.journal.write("usage", usd=round(usd, 5), total=round(self.usd, 5), usage=usage)
        if self.usd > self.limit_usd:
            reason = f"cost limit: ${self.usd:.3f} spent, the limit is ${self.limit_usd:.2f}"
            self._end(reason)
            await self.live.close()

    def _end(self, reason: str, dropped: bool = False) -> None:
        if self.closed is not None:
            return
        self._flush_said()
        self.closed, self.dropped = reason, dropped
        self.ended.set()
        self._update_done()
        self.journal.write("closed", reason=reason, usd=round(self.usd, 5))
        self.show("closed", {"reason": reason})

    # -- tools ------------------------------------------------------------

    def _show_card(self) -> None:
        """What was read back, for the user to check by eye: shown while it is what the form holds."""
        task = self.ctx.session.task
        card = task.readback.read if task and task.stage != "done" and task.readback_matches() else None
        if card != self._card:
            self._card = card
            self.show("readback", {"card": card})

    async def _run_tools(self) -> None:
        while True:
            call, answers = await self._calls.get()
            try:
                if call.id in self._cancelled or self.closed is not None:
                    self.journal.write("note", text=f"{call.name} not run: cancelled or session closed")
                    continue
                await self._run_one(call, answers)
            except Exception as e:           # whatever breaks around a tool must not leave the model waiting
                await self._tool_broke(call, e)
            finally:
                self._pending -= 1
                self._update_done()

    async def _tool_broke(self, call: Event, e: Exception) -> None:
        log.error("%s: failed outside the tool", call.name, exc_info=e)
        if self.closed is not None:
            return
        self._complete = False
        try:
            await self.live.tool_response(call.id, call.name, {
                "ok": False, "error": f"the step failed ({type(e).__name__}) and may have been done or not: "
                                      "call read_screen before saying anything about it"})
        except Exception as lost:
            self._end(f"could not send a tool result: {type(lost).__name__}", dropped=True)

    async def _run_one(self, call: Event, answers: int) -> None:
        if call.name == "point_at":
            self._pointed.update(call.args.get("targets") or [])
        started = time.monotonic()
        self.show("tool_start", {"name": call.name})
        self.journal.write("call", name=call.name, args=call.args, answers=answers)   # a hung one is seen
        try:
            out = await self.display.during(
                lambda: tools.call(self.ctx, call.name, call.args, answers=answers))
        except Exception as e:  # the page or the browser failed: the model hears it, the talk goes on
            out = {"ok": False, "error": f"the tool failed: {type(e).__name__}: {str(e)[:300]}"}
        ms = int((time.monotonic() - started) * 1000)
        screen, task = out.get("screen") or {}, out.get("task") or {}
        record = {
            "name": call.name, "args": call.args, "answers": answers, "ok": out["ok"],
            "error": out.get("error"), "result": out.get("result"), "ms": ms,
            "refused": not out["ok"] and call.name in GATED,
            "screen": {k: screen.get(k) for k in ("view", "dialog", "errors", "list") if screen.get(k)},
            "task": {k: task.get(k) for k in ("workflow", "idea", "stage", "next") if task.get(k)},
            "warnings": [w.get("code") for w in task.get("warnings") or []],
        }
        self.journal.write("tool", **record)
        self.show("tool", record)
        self._show_card()
        if self.closed is None:
            self._complete = False           # the model still has to react to the result
            try:
                await self.live.tool_response(call.id, call.name, out)
            except Exception as e:
                self._end(f"could not send a tool result: {type(e).__name__}", dropped=True)
