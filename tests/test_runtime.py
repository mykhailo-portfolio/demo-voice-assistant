"""The live layer without a network: a scripted model, the real runtime, tools and gate."""

import asyncio
import json

from app import live, tools
from app.live import Event
from app.runtime import Conversation, Journal
from tests.fake_driver import FakeDriver
from tests.helpers import SAVE, FakeLive, ctx_on, goes_to_record, journal, model_call, talk, until


async def test_the_state_knows_the_message_before_the_model_gets_it(tmp_path):
    c, model = talk(tmp_path)
    await c.user_message("Héllo, create a contact")
    assert model.sent == [("text", "Héllo, create a contact", 1, "Héllo, create a contact")]
    assert journal(c, "user")[0]["turn"] == 1
    await c.close()


async def test_calls_carry_their_response_and_an_old_one_cannot_save(tmp_path):
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c, model = talk(tmp_path, d)
    await c.user_message("create Liam Byrne")
    model.emit("response_started")
    await model_call(model, "start_new_contact")
    await model_call(model, "fill_fields", values={"firstName": "Liam", "lastName": "Byrne"})
    model.emit("turn_complete")
    assert await c.wait_reply() == "ok"

    await c.user_message("That's all.")
    model.emit("response_started")
    assert (await model_call(model, "read_back"))["ok"]
    await c.user_message("Yes.")                                  # the old response is still running
    r = await model_call(model, "save", user_said="Yes.")
    assert r["ok"] is False and "still speaking" in r["error"] and not d.clicked(SAVE)

    model.emit("interrupted")
    model.emit("response_started")                                # the answer to "Yes."
    r = await model_call(model, "save", user_said="Yes.")
    assert r["ok"] and r["result"]["saved"] is True and d.clicked(SAVE)
    saves = [e for e in journal(c, "tool") if e["name"] == "save"]
    assert [(e["answers"], e["ok"], e["refused"]) for e in saves] == [(2, False, True), (3, True, False)]
    await c.close()


async def test_a_call_is_in_the_journal_before_it_returns(tmp_path):
    release = asyncio.Event()

    class Slow(FakeDriver):
        async def click(self, *args, **kwargs):
            await release.wait()

    c, model = talk(tmp_path, Slow(screen={"view": "home", "hash": "#", "editing": False}))
    model.emit("tool_call", id="c0", name="cancel_form", args={})
    await until(lambda: journal(c, "call"))
    assert journal(c, "call")[0]["name"] == "cancel_form" and not journal(c, "tool")
    release.set()
    await until(lambda: journal(c, "tool"))
    assert len(journal(c, "call")) == 1
    await c.close()


async def test_what_is_said_while_a_tool_works_is_not_played(tmp_path):
    """A guess at a result that has not come ("I couldn't find…", "I've saved…") never reaches
    the user; the model answers again once the result is in."""
    release, played = asyncio.Event(), []

    class Slow(FakeDriver):
        async def click(self, *args, **kwargs):
            await release.wait()

    c, model = talk(tmp_path, Slow(screen={"view": "home", "hash": "#", "editing": False}),
                    on_audio=played.append)
    model.emit("response_started")
    model.emit("text", text="Let me check. ")
    model.emit("audio", audio=b"\x01\x00" * 10)                   # before the call: played
    model.emit("tool_call", id="c0", name="cancel_form", args={})
    await until(lambda: journal(c, "call"))
    model.emit("text", text="I've cancelled it.")
    model.emit("audio", audio=b"\x02\x00" * 10)                   # a guess: held
    model.emit("generation_complete")
    await until(lambda: journal(c, "held"))
    release.set()
    await until(lambda: model.responses())
    model.emit("response_started")
    model.emit("text", text="The form is closed.")
    model.emit("audio", audio=b"\x03\x00" * 10)
    model.emit("turn_complete")
    await until(lambda: len(journal(c, "agent")) == 2)
    assert played == [b"\x01\x00" * 10, b"\x03\x00" * 10]
    assert [e["text"] for e in journal(c, "held")] == ["I've cancelled it."]
    assert [e["text"] for e in journal(c, "agent")] == ["Let me check.", "The form is closed."]
    await c.close()


async def test_a_failing_tool_is_told_to_the_model_and_the_talk_goes_on(tmp_path):
    class Broken(FakeDriver):
        async def click(self, *args, **kwargs):
            raise TimeoutError("the page did not respond")

    c, model = talk(tmp_path, Broken(screen={"view": "home", "hash": "#", "editing": False}))
    await c.user_message("open contacts")
    model.emit("response_started")
    r = await model_call(model, "open_contacts")
    assert r["ok"] is False and "the page did not respond" in r["error"]
    r = await model_call(model, "no_such_tool")
    assert r["ok"] is False
    model.emit("text", text="I could not open it.")
    model.emit("turn_complete")
    assert await c.wait_reply() == "ok" and c.closed is None
    assert journal(c, "agent")[0]["text"] == "I could not open it."
    await c.close()


async def test_the_cost_limit_closes_the_session_and_says_why(tmp_path):
    shown = []
    c, model = talk(tmp_path, limit_usd=0.01, show=lambda kind, data: shown.append((kind, data)))
    await c.user_message("hello")
    usage = {"promptTokenCount": 20000, "responseTokenCount": 0}      # $0.015
    model.emit("usage", usage=usage)
    await until(lambda: c.closed is not None)
    assert model.closed and "cost limit" in c.closed
    assert "cost limit" in journal(c, "closed")[0]["reason"] and shown[-1][0] == "closed"
    assert await c.wait_reply() == "closed"
    await c.close()


async def test_a_call_cancelled_before_it_runs_is_not_run(tmp_path):
    c, model = talk(tmp_path)
    await c.user_message("open contacts")
    model.emit("response_started")
    model.emit("tool_cancelled", id="x")
    model.emit("tool_call", id="x", name="open_contacts", args={})
    await until(lambda: journal(c, "note"))
    assert not model.responses() and not journal(c, "tool")
    await c.close()


async def test_a_spoken_message_is_filled_in_from_the_transcription(tmp_path):
    c, model = talk(tmp_path)
    c.user_speech_started()
    model.emit("user_transcript", text="Yes, ")
    model.emit("user_transcript", text="save it.")
    await until(lambda: c.ctx.session.heard == "Yes, save it.")
    await c.user_message("typed")
    model.emit("user_transcript", text="echo")
    await asyncio.sleep(0.05)
    assert c.ctx.session.heard == "typed"
    await c.close()


async def test_the_reply_is_over_only_when_the_turn_and_the_tools_are(tmp_path):
    c, model = talk(tmp_path)
    await c.user_message("open the form")
    waiting = asyncio.create_task(c.wait_reply(timeout=5))
    model.emit("response_started")
    model.emit("tool_call", id="a", name="start_new_contact", args={})
    await until(lambda: model.responses())
    await asyncio.sleep(0.05)
    assert not waiting.done()                       # the model has not reacted to the result yet
    model.emit("turn_complete")
    assert await waiting == "ok"
    await c.user_message("and then?")               # a new message: nothing is over any more
    assert await c.wait_reply(timeout=0.1) == "timeout"
    await c.close()


# -- the protocol client -------------------------------------------------------

class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send(self, raw):
        self.sent.append(json.loads(raw))


async def test_tell_is_context_that_does_not_ask_for_a_reply():
    client = live.GeminiLive("secret")
    client._ws = FakeSocket()
    await client.tell("[system event] saved")
    await client.send_text("hi")
    assert client._ws.sent[0] == {"clientContent": {
        "turns": [{"role": "user", "parts": [{"text": "[system event] saved"}]}], "turnComplete": False}}
    assert client._ws.sent[1] == {"realtimeInput": {"text": "hi"}}


def test_setup_asks_for_what_the_layer_relies_on():
    setup = live.setup_message("gemini-3.8-live", "prompt", live.declarations(tools.schemas()))["setup"]
    assert setup["realtimeInputConfig"]["automaticActivityDetection"]["silenceDurationMs"] == 800
    assert "inputAudioTranscription" in setup
    assert setup["generationConfig"]["speechConfig"]["languageCode"] == "en-US"
    assert setup["inputAudioTranscription"] == {"languageCodes": ["en-US"]}
    declared = setup["tools"][0]["functionDeclarations"]
    assert [d["name"] for d in declared] == list(tools.REGISTRY)
    assert "additionalProperties" not in json.dumps(declared)


def test_a_response_starts_once_and_ends_with_the_turn():
    client = live.GeminiLive("secret")
    kinds = lambda msg: [e.kind for e in client.parse(msg)]  # noqa: E731
    call_msg = {"toolCall": {"functionCalls": [{"id": "1", "name": "save", "args": {}}]}}
    said = {"serverContent": {"outputTranscription": {"text": "Done"}}}
    assert kinds(call_msg) == ["response_started", "tool_call"]
    assert kinds(said) == ["text"]                                       # the same response goes on
    assert kinds({"serverContent": {"turnComplete": True}}) == ["turn_complete"]
    assert kinds(said) == ["response_started", "text"]
    assert kinds({"serverContent": {"interrupted": True}}) == ["interrupted"]
    assert kinds({"serverContent": {"inputTranscription": {"text": "yes"}}, **call_msg}) == \
        ["user_transcript", "response_started", "tool_call"]


def test_the_key_never_shows_in_errors():
    assert live.GeminiLive("secret")._safe("bad url ?key=secret") == "bad url ?key=<key>"


async def test_a_failure_around_a_tool_is_told_to_the_model_and_the_talk_goes_on(tmp_path):
    c, model = talk(tmp_path)
    show, broken = c.show, [True]

    def breaks_once(kind, data):
        if kind == "tool" and broken:
            broken.pop()
            raise OSError("disk full")
        show(kind, data)
    c.show = breaks_once
    model.emit("tool_call", id="1", name="read_screen")
    await until(lambda: model.responses())
    assert "read_screen" in model.responses()[0][3]["error"] and c.closed is None
    model.emit("tool_call", id="2", name="read_screen")
    await until(lambda: len(model.responses()) == 2)
    assert model.responses()[1][3]["ok"] and c.closed is None
    await c.close()
