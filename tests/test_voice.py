"""Voice without a network or a microphone: where a spoken message begins."""

from app.live import GeminiLive
from tests.fake_driver import FakeDriver
from tests.helpers import SAVE, goes_to_record
from tests.helpers import journal, model_call as call, talk, until


def voice(tmp_path, driver=None):
    return talk(tmp_path, driver, voice=True)


def heard(c):
    return c.ctx.session.user_turn, c.ctx.session.heard


async def says(c, model, text):
    """A piece of the input transcription reaches the runtime."""
    done = len(journal(c, "heard"))
    model.emit("user_transcript", text=text)
    await until(lambda: len(journal(c, "heard")) > done)


async def answers(c, model, end="turn_complete"):
    """The model answers the latest message; `end` finishes or cuts off the answer."""
    done = len(journal(c, "response"))
    model.emit("response_started")
    model.emit("text", text="Sure.")
    if end:
        model.emit(end)
    await until(lambda: len(journal(c, "response")) > done and (end is None or model.queue.empty()))


async def test_the_first_transcript_after_the_models_turn_begins_a_message(tmp_path):
    c, model = voice(tmp_path)
    await says(c, model, "Create a ")
    await says(c, model, "contact")
    assert heard(c) == (1, "Create a contact")
    await answers(c, model)
    await says(c, model, "Her name is Ann")
    assert heard(c) == (2, "Her name is Ann")
    assert [e["turn"] for e in journal(c, "user")] == [1, 2]
    await c.close()


async def test_an_interruption_begins_a_message_and_takes_what_was_heard_over_the_answer(tmp_path):
    c, model = voice(tmp_path)
    await says(c, model, "Show me the form")
    await answers(c, model, end=None)
    await says(c, model, "wait ")                      # spoken over the answer, before the model notices
    model.emit("interrupted")
    model.emit("turn_complete")                        # the end of the answer that was cut off
    await until(lambda: journal(c, "interrupted") and model.queue.empty())
    assert heard(c) == (2, "wait ")
    await says(c, model, "a second")                   # still the same message
    assert heard(c) == (2, "wait a second")
    await c.close()


async def test_an_interruption_without_words_is_a_message_with_nothing_heard(tmp_path):
    c, model = voice(tmp_path)
    await says(c, model, "Hello")
    await answers(c, model, end=None)
    model.emit("interrupted")
    await until(lambda: journal(c, "interrupted"))
    assert heard(c) == (2, "")
    await says(c, model, "stop")
    assert heard(c) == (2, "stop")
    await c.close()


async def test_a_spoken_yes_saves_and_the_gate_follows_the_spoken_messages(tmp_path):
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c, model = voice(tmp_path, d)
    await says(c, model, "Create Liam Byrne, that's all")
    model.emit("response_started")
    await call(model, "start_new_contact")
    await call(model, "fill_fields", values={"firstName": "Liam", "lastName": "Byrne"})
    assert (await call(model, "read_back"))["ok"]
    assert (await call(model, "save", user_said="that's all"))["ok"] is False
    model.emit("turn_complete")
    assert await c.wait_reply() == "ok"
    await says(c, model, "Yes.")
    model.emit("response_started")
    assert (await call(model, "save", user_said="Yes."))["ok"] and d.clicked(SAVE)
    await c.close()


async def test_audio_goes_to_the_model_and_the_microphone_off_is_told(tmp_path):
    c, model = voice(tmp_path)
    sent = []

    async def send_audio(pcm):
        sent.append(pcm)

    async def audio_end():
        sent.append("end")

    model.send_audio, model.audio_end = send_audio, audio_end
    await c.user_audio(b"\x00\x01")
    await c.audio_stop()
    assert sent == [b"\x00\x01", "end"]
    await c.close()


async def test_the_microphone_off_message_is_the_protocols():
    model, sent = GeminiLive("key"), []

    async def send(message):
        sent.append(message)

    model._send = send
    await model.audio_end()
    assert sent == [{"realtimeInput": {"audioStreamEnd": True}}]
