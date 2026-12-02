"""The demo's web server: the page, the access code and one socket per session.

    GET  /            the page (web/)
    POST /session     {"code": ...} -> {"token": ...}, a one-time ticket for the socket
    WS   /ws?token=   the session (app/demo.py)
    GET  /notes/NAME  a document put next to the demo by hand, if a folder for them is given

The parts that cost money or open a browser are passed in, so the tests run it
without either.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.access import AccessControl, Denied
from app.demo import Browser, DemoSession
from app.runtime import Journal

WEB = Path(__file__).resolve().parents[1] / "web"
NOTE = re.compile(r"[A-Za-z0-9-]+\.(?:pdf|html)")
TOKEN_TTL_S = 60                # from the code being accepted to the socket being opened


def visitor(request: Request) -> str:
    """Who is asking. Behind Cloudflare the socket's address is Cloudflare's, and the
    visitor's own is in the header it sets; run locally there is no header. The header
    is to be trusted only while the app cannot be reached except through the tunnel."""
    return (request.headers.get("cf-connecting-ip") or "").strip() or (
        request.client.host if request.client else "unknown")


class SocketChannel:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws

    async def receive(self) -> bytes | dict | None:
        try:
            while True:
                message = await self.ws.receive()
                if message["type"] == "websocket.disconnect":
                    return None
                if message.get("bytes") is not None:
                    return message["bytes"]
                try:
                    data = json.loads(message.get("text") or "")
                except ValueError:
                    continue
                if isinstance(data, dict):
                    return data
        except (WebSocketDisconnect, RuntimeError):
            return None

    async def send(self, message: bytes | dict) -> None:
        if isinstance(message, bytes):
            await self.ws.send_bytes(message)
        else:
            await self.ws.send_text(json.dumps(message, ensure_ascii=False))


def create_app(access: AccessControl, open_browser: Callable[[], Awaitable[Browser]],
               connect_model: Callable[[], Awaitable[object]], logs: Path, limit_usd: float,
               shutdown: Callable[[], Awaitable[None]] | None = None, clock=time.monotonic,
               record: bool = False, notes: Path | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if shutdown:
            await shutdown()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    pending: dict[str, tuple[str, str, float]] = {}      # token -> (session id, code, expires)

    def give_up_expired() -> None:
        """A code accepted and never used: free the slot and give the session back."""
        for token, (session_id, code, expires) in list(pending.items()):
            if expires < clock():
                del pending[token]
                access.release(session_id)
                access.refund(code)

    @app.get("/")
    async def page() -> FileResponse:
        return FileResponse(WEB / "index.html")

    @app.api_route("/notes/{name}", methods=["GET", "HEAD"])
    async def note(name: str):
        """Not listed anywhere: whoever has the address can open it."""
        if notes is None or not NOTE.fullmatch(name) or not (notes / name).is_file():
            return JSONResponse({"error": "Not found."}, status_code=404)
        return FileResponse(notes / name, headers={"X-Robots-Tag": "noindex, nofollow",
                                                   "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"})

    @app.post("/session")
    async def session(request: Request):
        try:
            body = await request.json()
            code = str(body.get("code") or "")
        except (ValueError, AttributeError):
            return JSONResponse({"error": "Send the access code."}, status_code=400)
        give_up_expired()
        session_id = secrets.token_hex(8)
        ip = visitor(request)
        try:
            matched = access.admit(code, ip, session_id)
        except Denied as e:
            return JSONResponse({"error": e.message}, status_code=e.status)
        token = secrets.token_urlsafe(24)
        pending[token] = (session_id, matched, clock() + TOKEN_TTL_S)
        return {"token": token}

    @app.websocket("/ws")
    async def socket(ws: WebSocket, token: str = ""):
        give_up_expired()
        ticket = pending.pop(token, None)
        if ticket is None:
            await ws.close(code=4401)
            return
        session_id, code, _ = ticket
        failed = True
        try:
            await ws.accept()
            demo = DemoSession(SocketChannel(ws), open_browser, connect_model,
                               Journal(logs / f"voice-{time.strftime('%Y%m%d-%H%M%S')}-{session_id[:4]}.jsonl"),
                               limit_usd, record=record)
            failed = await demo.run()
        finally:
            access.release(session_id)
            if failed:
                access.refund(code)
            try:
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):
                pass

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
