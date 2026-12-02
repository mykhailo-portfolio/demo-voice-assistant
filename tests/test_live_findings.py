"""Voice-conversation behaviour: Save waits for the end of speech, a name corrected by ear
is to be spelled, the read-back is on the page, the sound can be recorded."""

import asyncio
import math
import struct
import wave

import pytest

from app import pace, readback
from app.demo import Recording
from app.loudness import SpeechLevel
from app.runtime import STILL_SPEAKING
from tests.fake_driver import FakeDriver
from tests.helpers import SAVE, call, create, ctx_on, dup_dialog, goes_to_record
from tests.helpers import journal, model_call, talk, until


def pcm(amplitude: int, samples: int = 640) -> bytes:
    return struct.pack(f"<{samples}h", *(int(amplitude * math.sin(i / 3)) for i in range(samples)))


QUIET, SPEECH = pcm(60), pcm(6000)


@pytest.fixture
def short_quiet(monkeypatch):
    monkeypatch.setattr(pace, "SAVE_QUIET_S", 0.3)


async def ready_to_save(tmp_path, shown: list):
    """A spoken conversation: the form is filled and read back, the user has said "Yes"."""
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c, model = talk(tmp_path, d, voice=True, show=lambda kind, data: shown.append((kind, data)))

    async def send_audio(chunk):
        pass

    model.send_audio = send_audio

    async def says(text):
        done = len(journal(c, "heard"))
        model.emit("user_transcript", text=text)
        await until(lambda: len(journal(c, "heard")) > done)

    await says("Create Liam Byrne, that's all")
    model.emit("response_started")
    await model_call(model, "start_new_contact")
    await model_call(model, "fill_fields", values={"firstName": "Liam", "lastName": "Byrne"})
    await model_call(model, "read_back")
    model.emit("turn_complete")
    await c.wait_reply()
    await says("Yes.")
    model.emit("response_started")
    return c, model, d, says


async def test_save_waits_for_a_moment_of_silence(tmp_path, short_quiet):
    shown: list = []
    c, model, d, _ = await ready_to_save(tmp_path, shown)
    started = asyncio.get_running_loop().time()
    r = await model_call(model, "save", user_said="Yes.")
    assert r["ok"] and d.clicked(SAVE) and asyncio.get_running_loop().time() - started >= 0.2
    assert [data["on"] for kind, data in shown if kind == "holding"] == [True, False]
    await c.close()


async def test_words_after_the_yes_hold_the_save_and_stay_in_the_message(tmp_path, short_quiet):
    c, model, d, says = await ready_to_save(tmp_path, [])
    model.emit("tool_call", id="s", name="save", args={"user_said": "Yes."})
    await asyncio.sleep(0.1)
    await says(" wait, the email")                          # before the moment is over
    await until(lambda: any(s[1] == "s" for s in model.responses()))
    r = model.responses()[-1][3]
    assert r["ok"] is False and r["error"] == STILL_SPEAKING and not d.clicked(SAVE)
    r = await model_call(model, "save", user_said="Yes.")   # the tail is now among the stop words
    assert r["ok"] is False and "wait" in r["error"] and not d.clicked(SAVE)
    await c.close()


async def test_a_voice_without_words_yet_holds_the_save_too(tmp_path, short_quiet):
    c, model, d, _ = await ready_to_save(tmp_path, [])
    await c.user_audio(QUIET)
    model.emit("tool_call", id="s", name="save", args={"user_said": "Yes."})
    await asyncio.sleep(0.1)
    for _ in range(pace.SPEECH_CHUNKS):                     # the user goes on, no transcript yet
        await c.user_audio(SPEECH)
    await until(lambda: any(s[1] == "s" for s in model.responses()))
    assert model.responses()[-1][3]["error"] == STILL_SPEAKING and not d.clicked(SAVE)
    await c.close()


async def test_create_in_the_duplicate_dialog_waits_too():
    d = FakeDriver(screen={"dialog": dup_dialog(("m1", "Liam Byrne", "", ""))})
    c = ctx_on(d)
    waited = []

    async def quiet():
        waited.append(True)
        c.session.hear(" no, wait")

    c.quiet = quiet
    c.user_message("")
    await call(c, "read_screen")
    c.user_message("yes, create it")
    r = await create(c)
    assert waited and r["ok"] is False and "do that first" in r["error"]


def test_speech_is_told_from_noise_and_clicks():
    level = SpeechLevel()
    assert not any(level.feed(QUIET) for _ in range(10))
    assert not level.feed(SPEECH) and not level.feed(QUIET)               # a click
    assert [level.feed(SPEECH) for _ in range(4)] == [False, False, True, True]
    noisy = SpeechLevel()
    assert not any(noisy.feed(pcm(2000)) for _ in range(20))              # loud from the start: a fan
    assert [noisy.feed(pcm(15000)) for _ in range(3)][-1]


@pytest.mark.parametrize("said, spelled", [
    ("b r e n n e n", True), ("It's B-R-E-N-N-E-N.", True), ("J, O, H, N", True), ("B r é n", True),
    ("there is a mistake in the surname at the end", False), ("I am a b c", True), ("a b", False),
    ("Plan A or B 1 2 3", False), ("it's O'Brien", False),
])
def test_dictated_letters_are_recognised(said, spelled):
    assert readback.has_spelled_letters(said) is spelled


async def test_a_name_changed_again_by_ear_is_to_be_spelled():
    c = ctx_on(FakeDriver())

    async def turn(said, **values):
        c.user_message(said)
        await call(c, "start_new_contact") if not c.session.task else None
        return (await call(c, "fill_fields", {"values": values}))["task"]

    task = await turn("John Brenner", firstName="John", lastName="Brenner")
    assert not task["warnings"]
    task = await turn("a mistake in the surname at the end", lastName="Brennerr")
    assert task["warnings"][0]["code"] == "spell_it" and task["warnings"][0]["field"] == "lastName"
    assert "letter by letter" in task["next"]
    task = await turn("b r e n n e n", lastName="Brennen")
    assert not task["warnings"] and "letter by letter" not in task["next"]


async def test_a_name_spelled_in_the_correction_and_other_fields_are_left_alone():
    c = ctx_on(FakeDriver())
    c.user_message("John Brenner, john@x.com")
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Brenner", "email": "john@x.com"}})
    c.user_message("no, B-R-E-N-N-A-N, and the email is jb@x.com")
    r = await call(c, "fill_fields", {"values": {"lastName": "Brennan", "email": "jb@x.com"}})
    assert not r["task"]["warnings"]
    c.user_message("another email, j@x.com")
    assert not (await call(c, "fill_fields", {"values": {"email": "j@x.com"}}))["task"]["warnings"]


async def test_the_read_back_stays_on_the_page_until_the_form_changes_or_is_saved(tmp_path, short_quiet):
    shown: list = []
    c, model, d, says = await ready_to_save(tmp_path, shown)
    cards = lambda: [data["card"] for kind, data in shown if kind == "readback"]  # noqa: E731
    assert cards() == [{"values": {"name": "Liam Byrne"}, "say_as": {},
                        "spelled": {"firstName": "L-I-A-M", "lastName": "B-Y-R-N-E"}}]
    await model_call(model, "read_screen")
    assert len(cards()) == 1                                    # nothing changed: it stays
    await model_call(model, "fill_fields", values={"lastName": "Burn"})
    assert cards()[-1] is None
    r = await model_call(model, "save", user_said="Yes.")       # the refusal reads back again
    assert not r["ok"] and cards()[-1]["values"] == {"name": "Liam Burn"}
    await says(" go ahead")
    model.emit("turn_complete")
    await c.wait_reply()
    await says("Yes.")
    model.emit("response_started")
    assert (await model_call(model, "save", user_said="Yes."))["ok"]
    assert cards()[-1] is None
    await c.close()


def test_the_recording_keeps_both_sides_at_their_rates(tmp_path):
    recording = Recording(tmp_path / "voice-1.jsonl")
    recording.heard.writeframes(b"\x01\x00" * 10)
    recording.said.writeframes(b"\x02\x00" * 20)
    recording.close()
    for name, rate, frames in (("mic", 16000, 10), ("agent", 24000, 20)):
        with wave.open(str(tmp_path / f"voice-1.{name}.wav")) as f:
            assert (f.getframerate(), f.getnframes()) == (rate, frames)
