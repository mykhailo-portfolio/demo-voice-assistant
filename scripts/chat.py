"""Text chat with the agent: the real Gemini Live model, the real tools, a visible browser.

Start the stand, then run this and type as the user:

    docker compose -f stand/docker-compose.yml up -d
    .venv\\Scripts\\python scripts\\chat.py

    --public       the public EspoCRM demo instead of the local stand
    --headless     no browser window
    --model 3.1    the fallback model (default 3.8)
    --limit 0.30   close a conversation past this cost, USD
    --wav          also save the agent's speech next to the journal

Commands in the chat: /reset (new conversation, browser to the home page), /cost,
/quit. The key is GEMINI_API_KEY in .env. Journal: logs/chat-<time>.jsonl, read it
with scripts/play_log.py. The agent's audio is not played: its words are printed,
and the prompt returns when the model's turn ends (about when the speech would).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import dotenv_values  # noqa: E402
from playwright.async_api import async_playwright  # noqa: E402

from app import agent, live, tools  # noqa: E402
from app.config import espo_from_env  # noqa: E402
from app.runtime import DEFAULT_LIMIT_USD, Conversation, Journal  # noqa: E402

def show(kind: str, data: dict) -> None:
    if kind == "agent":
        print(f"agent> {data['text']}", flush=True)
    elif kind == "tool":
        args = json.dumps(data["args"], ensure_ascii=False) if data["args"] else ""
        seconds = f"{data['ms'] / 1000:.1f}s"
        if data["ok"]:
            print(f"   → {data['name']} {args} ok {seconds}", flush=True)
        else:
            word = "REFUSED" if data["refused"] else "ERROR"
            print(f"   ✗ {data['name']} {args} {word} {seconds}: {data['error']}", flush=True)
    elif kind == "highlight":
        print(f"   ▢ {', '.join(data['targets'])}", flush=True)
    elif kind == "interrupted":
        print("   (interrupted)", flush=True)
    elif kind == "note":
        print(f"   ({data['text']})", flush=True)
    elif kind == "closed":
        print(f"   [session closed: {data['reason']}]", flush=True)


class Chat:
    """The browser and the journal live for the whole run; a conversation until /reset."""

    def __init__(self, args) -> None:
        self.args = args
        self.spent = 0.0                       # finished conversations
        self.conversation: Conversation | None = None
        self.journal = Journal.new(ROOT / "logs")
        self.audio = None

    async def __aenter__(self) -> "Chat":
        self.key = (dotenv_values(ROOT / ".env").get("GEMINI_API_KEY") or "").strip()
        if not self.key:
            raise SystemExit("GEMINI_API_KEY is not set in .env")
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(headless=self.args.headless, args=["--window-size=1300,900"])
        page = await self.browser.new_page(viewport={"width": 1280, "height": 800})
        self.espo = espo_from_env(page, self.args.public)
        await self.espo.login()
        if self.args.wav:
            self.audio = wave.open(str(self.journal.path.with_suffix(".wav")), "wb")
            self.audio.setnchannels(1)
            self.audio.setsampwidth(2)
            self.audio.setframerate(live.OUT_RATE)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.end()
        if self.audio:
            self.audio.close()
        await self.browser.close()
        await self.pw.stop()

    async def new_conversation(self) -> None:
        await self.end()
        await self.espo.driver.goto(self.espo.base_url)
        await self.espo.driver.settle()
        model = live.MODELS[self.args.model]
        session = live.GeminiLive(self.key)
        await session.connect(model, agent.instructions(), live.declarations(tools.schemas()))
        self.journal.write("start", model=model, stand=self.espo.base_url)
        self.conversation = Conversation(
            tools.ToolContext(self.espo), session, self.journal, self.args.limit, show=show,
            on_audio=self.audio.writeframes if self.audio else None)
        self.conversation.start()

    async def end(self) -> None:
        if self.conversation:
            self.conversation.show = lambda kind, data: None      # closed on purpose: nothing to report
            await self.conversation.close()
            self.spent += self.conversation.usd
            self.conversation = None

    def total(self) -> float:
        return self.spent + (self.conversation.usd if self.conversation else 0.0)

    async def say(self, text: str) -> str:
        c = self.conversation
        if c is None or c.closed:
            print("   the session is over: /reset starts a new one")
            return "closed"
        before = c.usd
        try:
            await c.user_message(text)
        except Exception as e:
            await c.close(f"could not send: {type(e).__name__}")
            return "closed"
        status = await c.wait_reply()
        if status == "timeout":
            print("   (no complete reply in time; you can type on)")
        print(f"   [${c.usd - before:.4f} this turn, ${c.usd:.4f} this conversation]", flush=True)
        return status


async def run(args) -> int:
    async with Chat(args) as chat:
        await chat.new_conversation()
        print(f"model {live.MODELS[args.model]}, journal {chat.journal.path}\n"
              "type as the user; /reset, /cost, /quit")
        while True:
            try:
                line = (await asyncio.to_thread(input, "\nyou> ")).strip()
            except EOFError:
                break
            if line == "/quit":
                break
            if line == "/cost":
                current = chat.conversation.usd if chat.conversation else 0.0
                print(f"   this conversation ${current:.4f}, this run ${chat.total():.4f}")
            elif line == "/reset":
                chat.journal.write("reset")
                await chat.new_conversation()
                print("   new conversation")
            elif line.startswith("/"):
                print("   commands: /reset, /cost, /quit")
            elif line:
                await chat.say(line)
        print(f"total this run: ${chat.total():.4f}; journal {chat.journal.path}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--public", action="store_true")
    p.add_argument("--headless", action="store_true")
    p.add_argument("--model", choices=sorted(live.MODELS), default="3.8")
    p.add_argument("--limit", type=float, default=DEFAULT_LIMIT_USD)
    p.add_argument("--wav", action="store_true")
    return p


def utf8_console() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not (stream is sys.stdin and stream.isatty()):
            stream.reconfigure(encoding="utf-8", errors="replace")   # a real console is Unicode already


if __name__ == "__main__":
    utf8_console()
    try:
        sys.exit(asyncio.run(run(parser().parse_args())))
    except KeyboardInterrupt:
        sys.exit(130)
    except live.LiveError as e:
        print(e)
        sys.exit(1)
