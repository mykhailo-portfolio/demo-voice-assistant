"""What several test modules need: a context over the fake page, the steps of a save, a scripted model.

The tests run on a scripted page (`FakeDriver`) and a scripted model (`FakeLive`), so they
need no browser, no network and no API key.
"""

import asyncio
import json

from app import tools
from app.espo import EspoTools
from app.live import Event
from app.runtime import Conversation, Journal
from tests.fake_driver import FakeDriver

SAVE = 'button[data-action="save"]'
EDIT = 'button[data-action="edit"]'
DUP_TEXT = "The record you are creating might already exist"


def ctx_on(d: FakeDriver) -> tools.ToolContext:
    return tools.ToolContext(EspoTools(d, "http://stand/"))


def goes_to_record(record_id: str):
    def handler(d: FakeDriver) -> None:
        d.screen.update(view="contact_record", hash=f"#Contact/view/{record_id}", editing=False,
                        shown={"name": f"{d.form.get('firstName', '')} {d.form.get('lastName', '')}".strip()})
    return handler


def dup_dialog(*matches):
    return {"text": DUP_TEXT, "buttons": ["Create", "Cancel"],
            "matches": [dict(zip(("id", "name", "account", "email"), m)) for m in matches]}


async def call(c: tools.ToolContext, name: str, args: dict | None = None, answers: int | None = None) -> dict:
    """The model calls a tool in a response to the latest message (or an older one: `answers`)."""
    return await tools.call(c, name, args, answers=c.model_response_started() if answers is None else answers)


async def read_back(c: tools.ToolContext) -> dict:
    return await call(c, "read_back")


async def save(c: tools.ToolContext, said: str = "yes") -> dict:
    """The model answers the latest message with a save."""
    return await call(c, "save", {"user_said": said})


async def create(c: tools.ToolContext) -> dict:
    """The model answers the latest message by pressing Create in the dialog."""
    return await call(c, "answer_dialog", {"button": "Create"})


class FakeLive:
    """The test plays the model: it puts events in; what the runtime sends is recorded."""

    def __init__(self, ctx: tools.ToolContext | None = None) -> None:
        self.queue: asyncio.Queue[Event] = asyncio.Queue()
        self.sent: list[tuple] = []
        self.closed = False
        self.ctx = ctx

    def emit(self, kind: str, **data) -> None:
        self.queue.put_nowait(Event(kind, **data))

    async def events(self):
        while True:
            yield await self.queue.get()

    async def send_text(self, text):
        state = self.ctx.session if self.ctx else None
        self.sent.append(("text", text, state and state.user_turn, state and state.heard))

    async def tool_response(self, call_id, name, result):
        self.sent.append(("tool_response", call_id, name, result))

    async def close(self):
        self.closed = True

    def responses(self) -> list[tuple]:
        return [s for s in self.sent if s[0] == "tool_response"]


async def until(condition, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def talk(tmp_path, driver: FakeDriver | None = None, **options):
    ctx = ctx_on(driver or FakeDriver())
    model = FakeLive(ctx)
    c = Conversation(ctx, model, Journal(tmp_path / "chat.jsonl"), settle=0, **options)
    c.start()
    return c, model


def journal(c: Conversation, event: str) -> list[dict]:
    lines = c.journal.path.read_text(encoding="utf-8").splitlines() if c.journal.path.exists() else []
    return [e for e in map(json.loads, lines) if e["event"] == event]


async def model_call(model: FakeLive, name: str, **args) -> dict:
    """The model calls a tool in its current response and gets the result."""
    done = len(model.responses())
    model.emit("tool_call", id=f"c{done}", name=name, args=args)
    await until(lambda: len(model.responses()) > done)
    return model.responses()[-1][3]
