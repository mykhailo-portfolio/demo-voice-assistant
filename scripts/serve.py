"""Run the voice demo: the page, the CRM in a headless browser, Gemini Live.

Start the stand, then run this and open the printed address (headphones are best):

    docker compose -f stand/docker-compose.yml up -d
    .venv\\Scripts\\python scripts\\serve.py

    --public       the public EspoCRM demo instead of the local stand
    --port 8000
    --model 3.1    the fallback model (default 3.8)
    --limit 1.0    close a conversation past this cost, USD (or DEMO_LIMIT_USD)
    --wav          development: save what was sent to the model and what it said

From .env: GEMINI_API_KEY; ACCESS_CODES="code:sessions,..." (without it a code is
made up for this run and printed); LINK_CODE="code:sessions", the code that goes out
in a link: it has one of the two places to itself. Journals: logs/voice-*.jsonl, read them with
scripts/play_log.py. A live session spends money.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

from app import agent, live, tools  # noqa: E402
from app.access import AccessControl, parse_codes  # noqa: E402
from app.browser import BrowserPool, BrowserSession  # noqa: E402
from app.config import ENV_FILE, crm_from_env  # noqa: E402
from app.server import create_app  # noqa: E402

DEMO_LIMIT_USD = 1.0      # voice costs more than text
MAX_SESSIONS = 2          # one Chromium context each
LINK_SESSIONS = 20        # several people may have the link, and open it twice


def build(args, codes: dict[str, int], key: str, link: str | None = None):
    pool = BrowserPool()
    url, username, password = crm_from_env(args.public)

    async def open_browser() -> BrowserSession:
        return await BrowserSession.open(pool, url, username, password)

    async def connect_model() -> live.GeminiLive:
        model = live.GeminiLive(key)
        await model.connect(live.MODELS[args.model], agent.instructions(), live.declarations(tools.schemas()))
        return model

    access = AccessControl(codes, ROOT / "data" / "usage.json", MAX_SESSIONS, reserved=link)
    return create_app(access, open_browser, connect_model, ROOT / "logs", args.limit, shutdown=pool.close,
                      record=args.wav, notes=ROOT / "data" / "notes")


def main() -> int:
    load_dotenv(ENV_FILE)
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--public", action="store_true")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--model", choices=sorted(live.MODELS), default="3.8")
    p.add_argument("--limit", type=float, default=float(os.getenv("DEMO_LIMIT_USD") or DEMO_LIMIT_USD))
    p.add_argument("--wav", action="store_true")
    args = p.parse_args()

    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        print("GEMINI_API_KEY is not set in .env")
        return 1
    codes = parse_codes(os.getenv("ACCESS_CODES") or "")
    if not codes:
        code = secrets.token_urlsafe(6)
        codes = {code: 1000}
        print(f"ACCESS_CODES is not set; the code for this run: {code}")
    linked = parse_codes(os.getenv("LINK_CODE") or "", LINK_SESSIONS)
    if len(linked) > 1 or linked.keys() & codes.keys():
        print("LINK_CODE is one code, different from those in ACCESS_CODES")
        return 1
    link = next(iter(linked), None)
    print(f"open http://localhost:{args.port}/  (a conversation closes at ${args.limit:.2f})")
    config = uvicorn.Config(build(args, codes | linked, key, link), host=args.host, port=args.port, log_level="info",
                            ws_max_size=1 << 20)
    asyncio.run(uvicorn.Server(config).serve())     # our own loop: Playwright needs subprocesses on Windows
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
