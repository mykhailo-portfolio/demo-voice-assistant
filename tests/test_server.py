"""The demo server with a scripted model and a fake browser: from the code to `closed`."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import pace
from app.access import AccessControl
from app.demo import Outbox, out_of_credit
from app.espo import EspoTools
from app.live import Event
from app.server import TOKEN_TTL_S, create_app
from tests.fake_driver import FakeDriver


class Browser:
    def __init__(self) -> None:
        self.tools = EspoTools(FakeDriver(), "http://stand/")
        self.closed = False

    async def start_screencast(self, sink):
        await sink("ZnJhbWU=")

    async def close(self):
        self.closed = True


class Model:
    """Answers the first piece of audio with one spoken turn and a tool call."""

    def __init__(self, ending: str = "") -> None:
        self.queue: asyncio.Queue[Event] = asyncio.Queue()
        self.audio: list[bytes] = []
        self.mic_off = self.closed = False
        self.ending = ending
        self.drop_when_off = False

    async def send_audio(self, pcm):
        self.audio.append(pcm)
        if len(self.audio) > 1:
            return
        for event in (Event("user_transcript", text="Hello"), Event("response_started"),
                      Event("audio", audio=b"\x01\x02"), Event("text", text="Hi there."),
                      Event("tool_call", id="1", name="read_screen")):
            self.queue.put_nowait(event)

    async def tool_response(self, call_id, name, result):
        self.queue.put_nowait(Event("turn_complete"))
        if self.ending:
            self.queue.put_nowait(Event("closed", text=self.ending))

    async def audio_end(self):
        self.mic_off = True
        if self.drop_when_off:
            self.queue.put_nowait(Event("closed", text="closed 1011 idle"))

    def drop_on_mic_off(self):
        """The server closes the connection while the voice is off."""
        self.queue.put_nowait(Event("closed", text="closed 1011 idle"))

    async def events(self):
        while True:
            yield await self.queue.get()

    async def close(self):
        self.closed = True


class Demo:
    def __init__(self, tmp_path, browser_error: bool = False, ending: str = "", clock=None,
                 model_error: str = "") -> None:
        self.browser, self.model = Browser(), Model(ending)
        self.access = AccessControl({"dev": 3}, tmp_path / "usage.json", max_concurrent=1)

        async def open_browser():
            if browser_error:
                raise TimeoutError("login timed out")
            return self.browser

        async def connect_model():
            if model_error:
                raise RuntimeError(model_error)
            return self.model

        options = {"clock": clock} if clock else {}
        self.client = TestClient(create_app(self.access, open_browser, connect_model, tmp_path, 1.0, **options))

    def token(self, code: str = "dev"):
        return self.client.post("/session", json={"code": code})


def until(ws, kind: str) -> list:
    """Messages up to and including the first of this type."""
    seen = []
    while True:
        message = ws.receive()
        if message.get("bytes") is not None:
            seen.append(message["bytes"])
            continue
        seen.append(json.loads(message["text"]))
        if seen[-1]["type"] == kind:
            return seen


def events(messages: list) -> list[dict]:
    return [m for m in messages if isinstance(m, dict)]


async def test_frames_are_spaced_out_the_latest_one_wins_and_the_voice_goes_first(monkeypatch):
    monkeypatch.setattr(pace, "FRAME_MIN_S", 0.05)
    sent: list = []

    class Page:
        async def send(self, message):
            sent.append(message)

    box = Outbox()
    pump = asyncio.create_task(box.pump(Page()))
    await box.frame("1")
    await asyncio.sleep(0.01)
    await box.frame("2")
    await box.frame("3")
    box.audio(b"voice")
    await asyncio.sleep(0.01)
    assert sent == [{"type": "frame", "data": "1"}, b"voice"]        # the next frame is not due yet
    await asyncio.sleep(0.08)
    assert sent[2:] == [{"type": "frame", "data": "3"}]
    box.finish()
    await asyncio.wait_for(pump, 1)


def test_the_page_and_its_files_are_served(tmp_path):
    client = Demo(tmp_path).client
    assert "Access code" in client.get("/").text
    for name in ("app.js", "audio-worklets.js", "style.css"):
        assert client.get(f"/static/{name}").status_code == 200


def test_a_wrong_code_gets_no_ticket(tmp_path):
    demo = Demo(tmp_path)
    r = demo.token("nope")
    assert r.status_code == 401 and "Wrong" in r.json()["error"]
    assert demo.client.post("/session", content=b"not json").status_code == 400
    with pytest.raises(WebSocketDisconnect), demo.client.websocket_connect("/ws?token=made-up") as ws:
        ws.receive_text()


def test_a_session_from_the_code_to_closed(tmp_path):
    demo = Demo(tmp_path)
    token = demo.token().json()["token"]
    with demo.client.websocket_connect(f"/ws?token={token}") as ws:
        started = events(until(ws, "ready"))
        assert [m["type"] for m in started if m["type"] != "frame"] == ["status", "status", "ready"]
        ws.send_bytes(b"\x10\x00" * 640)
        ws.send_text(json.dumps({"type": "input", "x": 1}))          # reserved: ignored
        answer = until(ws, "tool")
        assert b"\x01\x02" in answer
        by_type = {m["type"]: m for m in events(answer)}
        assert by_type["user_text"] == {"type": "user_text", "text": "Hello", "turn": 1}
        assert by_type["agent_text"]["text"] == "Hi there."
        assert by_type["tool"]["record"]["name"] == "read_screen" and by_type["tool"]["record"]["ok"]
        assert [m["type"] for m in events(answer)].index("response") < len(events(answer)) - 1
        ws.send_text(json.dumps({"type": "mic", "on": False}))
        ws.send_text(json.dumps({"type": "end"}))
        closed = until(ws, "closed")[-1]
        assert closed["reason"] == "You ended the session." and closed["by_user"] is True
    assert demo.model.mic_off and demo.model.closed and demo.browser.closed
    assert not demo.access.active and demo.access.remaining("dev") == 2
    assert demo.token().status_code == 200                           # the slot is free again


def test_the_frame_of_the_screen_reaches_the_page(tmp_path):
    demo = Demo(tmp_path)
    with demo.client.websocket_connect(f"/ws?token={demo.token().json()['token']}") as ws:
        assert until(ws, "frame")[-1]["data"] == "ZnJhbWU="
        ws.send_text(json.dumps({"type": "end"}))
        until(ws, "closed")


def test_a_ticket_works_once_and_only_one_session_runs(tmp_path):
    demo = Demo(tmp_path)
    token = demo.token().json()["token"]
    assert demo.token().status_code == 503
    with demo.client.websocket_connect(f"/ws?token={token}") as ws:
        until(ws, "ready")
        with pytest.raises(WebSocketDisconnect), demo.client.websocket_connect(f"/ws?token={token}") as again:
            again.receive_text()
        ws.send_text(json.dumps({"type": "end"}))
        until(ws, "closed")


def test_a_crm_that_does_not_open_gives_the_session_back(tmp_path):
    demo = Demo(tmp_path, browser_error=True)
    with demo.client.websocket_connect(f"/ws?token={demo.token().json()['token']}") as ws:
        assert "CRM is unavailable" in until(ws, "closed")[-1]["reason"]
    assert not demo.access.active and demo.access.remaining("dev") == 3


def test_a_conversation_closed_by_the_model_ends_the_session(tmp_path):
    demo = Demo(tmp_path, ending="closed 1011 deadline")
    with demo.client.websocket_connect(f"/ws?token={demo.token().json()['token']}") as ws:
        until(ws, "ready")
        ws.send_bytes(b"\x00\x00")
        closed = until(ws, "closed")[-1]
        assert "closed 1011 deadline" in closed["reason"] and closed["by_user"] is False
    assert demo.browser.closed and not demo.access.active
    assert demo.access.remaining("dev") == 2                         # it had answered: not given back


def test_the_visitor_behind_cloudflare_is_blocked_by_their_own_address(tmp_path):
    demo = Demo(tmp_path)

    def ask(code, address):
        headers = {"CF-Connecting-IP": address} if address else {}
        return demo.client.post("/session", json={"code": code}, headers=headers).status_code

    assert [ask("nope", "203.0.113.7") for _ in range(3)] == [401, 401, 429]
    assert ask("dev", "203.0.113.7") == 429
    assert ask("nope", "198.51.100.2") == 401                # another visitor through the same proxy
    assert ask("dev", None) == 200                           # no header: the socket's address
    assert demo.access.blocked == {"203.0.113.7"}


def test_a_drop_during_a_pause_is_mended_by_switching_the_voice_on(tmp_path):
    demo = Demo(tmp_path)
    first = demo.model
    with demo.client.websocket_connect(f"/ws?token={demo.token().json()['token']}") as ws:
        until(ws, "ready")
        ws.send_bytes(b"\x00\x00")
        until(ws, "tool")
        ws.send_text(json.dumps({"type": "mic", "on": False}))
        first.drop_on_mic_off()
        assert "during the pause" in until(ws, "note")[-1]["text"]
        demo.model = second = Model()
        ws.send_text(json.dumps({"type": "mic", "on": True}))
        assert "voice is back" in until(ws, "note")[-1]["text"]
        ws.send_bytes(b"\x00\x00")
        answer = events(until(ws, "tool"))
        assert [m["id"] for m in answer if m["type"] == "response"] == [2]      # the page counts on
        ws.send_text(json.dumps({"type": "end"}))
        until(ws, "closed")
    assert first.closed and second.closed and len(second.audio) == 1
    assert demo.access.remaining("dev") == 2                 # one session, one code use


def test_a_ticket_never_used_expires_and_frees_the_slot(tmp_path):
    now = [0.0]
    demo = Demo(tmp_path, clock=lambda: now[0])
    old = demo.token().json()["token"]
    now[0] = TOKEN_TTL_S + 1
    assert demo.token().status_code == 200 and demo.access.remaining("dev") == 2
    with pytest.raises(WebSocketDisconnect), demo.client.websocket_connect(f"/ws?token={old}") as ws:
        ws.receive_text()


def test_notes_are_served_only_by_their_own_name(tmp_path):
    folder = tmp_path / "data" / "notes"
    folder.mkdir(parents=True)
    (folder / "notes-x1.pdf").write_bytes(b"%PDF-1.4")
    (folder.parent / "usage.json").write_text("{}")

    async def none():
        raise AssertionError
    app = create_app(AccessControl({}, tmp_path / "u.json", 1), none, none, tmp_path, 1.0, notes=folder)
    client = TestClient(app)
    found = client.get("/notes/notes-x1.pdf")
    assert found.content == b"%PDF-1.4" and found.headers["content-type"] == "application/pdf"
    assert "noindex" in found.headers["x-robots-tag"] and client.head("/notes/notes-x1.pdf").status_code == 200
    for name in ("", "other.pdf", "..%2Fusage.json", "%2e%2e/usage.json", "usage.json"):
        assert client.get(f"/notes/{name}").status_code == 404
    without = TestClient(create_app(AccessControl({}, tmp_path / "u.json", 1), none, none, tmp_path, 1.0))
    assert without.get("/notes/notes-x1.pdf").status_code == 404


SPENT = "received 1011 (internal error) You exceeded your current quota, please check your plan and billing details"


def test_no_credit_at_the_start_is_said_plainly_and_the_code_is_given_back(tmp_path):
    demo = Demo(tmp_path, model_error=f"could not connect: ConnectionClosedError: {SPENT}")
    with demo.client.websocket_connect(f"/ws?token={demo.token().json()['token']}") as ws:
        assert "run out of its model credit" in until(ws, "closed")[-1]["reason"]
    assert demo.access.remaining("dev") == 3


def test_no_credit_in_the_middle_is_said_plainly(tmp_path):
    demo = Demo(tmp_path, ending=SPENT)
    with demo.client.websocket_connect(f"/ws?token={demo.token().json()['token']}") as ws:
        ws.send_bytes(bytes(2))
        assert "run out of its model credit" in until(ws, "closed")[-1]["reason"]


def test_the_documented_refusals_are_told_apart():
    for spent in ("Your Prepay credit balance is depleted.", "payment_required",
                  "server rejected WebSocket connection: HTTP 402"):
        assert out_of_credit(spent)
    for busy in ("rate_limit_exceeded: You have exceeded the per-minute or per-second request or token limit.",
                 "quota_exceeded: You have exceeded your daily quota.", "HTTP 429"):
        assert not out_of_credit(busy)


def test_our_own_cost_limit_is_not_taken_for_an_empty_balance():
    assert not out_of_credit("cost limit: $1.429 spent, the limit is $1.00") and not out_of_credit("closed 1011 idle")
