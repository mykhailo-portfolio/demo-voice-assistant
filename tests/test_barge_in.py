"""Barge-in: what the user heard of an interrupted answer, and frames in step with the voice."""

import asyncio

import pytest

from app import pace
from app.heard import Speech, audio_ms_at, heard_text
from tests.fake_driver import FakeDriver
from tests.helpers import journal, talk, until

SECOND = b"\x00\x00" * 24000          # one second of the agent's voice


def live_like(*pieces) -> Speech:
    """Pieces of (transcript, seconds of audio that follow it): each comes as its audio begins."""
    s = Speech()
    for text, seconds in pieces:
        s.add_text(text)
        s.add_audio(seconds * 1000)
    return s


ANSWER = live_like(("Accounts hold companies, ", 1), ("contacts are people.", 1))


@pytest.mark.parametrize("played, heard", [
    (0, ""),
    (900, ""),                                              # the piece still sounding is not heard
    (1000, "Accounts hold companies,"),
    (1850, "Accounts hold companies,"),
    (1960, "Accounts hold companies, contacts are people."),       # as good as the end
    (9000, "Accounts hold companies, contacts are people."),
])
def test_only_pieces_played_to_their_end_were_heard(played, heard):
    assert heard_text(ANSWER, played) == heard


def test_a_word_split_between_pieces_is_not_heard_and_an_empty_answer_is_nothing():
    split = live_like(("Open Opportu", 1), ("nities now.", 1))
    assert heard_text(split, 1200) == "Open"
    assert heard_text(Speech(), 500) == ""


def test_the_place_of_a_sentence_in_the_audio():
    s = Speech()                                    # as in a live run: each piece comes as its audio begins
    for ms, text in ((60, "a" * 30), (1040, "b" * 15), (1080, "c" * 15)):
        s.add_audio(ms)
        s.add_text(text)
    s.add_audio(920)
    assert [audio_ms_at(s, n) for n in (0, 30, 45, 60)] == [0, 1100, 2180, 3100]
    assert audio_ms_at(s, 15) == 580 and audio_ms_at(s, 99) == 3100
    assert audio_ms_at(Speech(), 10) == 0


class Page:
    """The model's side of a voice conversation with the page's reports."""

    def __init__(self, tmp_path, driver=None):
        self.shown: list = []
        self.told: list[str] = []
        self.c, self.model = talk(tmp_path, driver, voice=True, hold_s=0,
                                  show=lambda kind, data: self.shown.append((kind, data)))

        async def tell(text):
            self.told.append(text)

        self.model.tell = tell

    async def says(self, text):
        done = len(journal(self.c, "heard"))
        self.model.emit("user_transcript", text=text)
        await until(lambda: len(journal(self.c, "heard")) > done)

    async def answer(self, *pieces):
        self.model.emit("response_started")
        for text in pieces:                          # as live: a piece of text, then its audio
            self.model.emit("text", text=text)
            self.model.emit("audio", audio=SECOND)
        await until(self.model.queue.empty)

    async def interrupt(self):
        done = len(journal(self.c, "interrupted"))
        self.model.emit("interrupted")
        await until(lambda: len(journal(self.c, "interrupted")) > done)


async def test_an_interrupted_model_is_told_what_was_heard(tmp_path):
    p = Page(tmp_path)
    await p.says("What is here?")
    await p.answer("Accounts hold companies, ", "contacts are people.")
    await p.interrupt()
    assert not p.told                                       # the page has not said where it stopped
    await p.c.played(1, 1000, flushed=True)
    assert p.told == ["the user heard only: «Accounts hold companies,»"]
    cut = journal(p.c, "cut")[0]
    assert (cut["played_ms"], cut["audio_ms"], cut["said"]) == (1000, 2000, "Accounts hold companies, contacts are people.")
    assert [d["id"] for kind, d in p.shown if kind == "response"] == [1]
    await p.c.close()


async def test_every_answer_to_the_message_counts_and_later_ones_were_not_heard(tmp_path):
    p = Page(tmp_path)
    await p.says("Create a contact")
    await p.answer("Opening the form. ")
    p.model.emit("turn_complete")
    await p.answer("Done, tell me the name.")
    await p.interrupt()
    await p.c.played(1, 400, flushed=True)                  # the page is still in the first one
    assert p.told == ["the user heard nothing of your last answer"]
    await p.c.close()


async def test_nothing_is_told_when_all_of_it_was_played(tmp_path):
    p = Page(tmp_path)
    await p.says("Hi")
    await p.answer("Hello.")
    await p.interrupt()
    await p.c.played(1, 1000, flushed=True)
    assert journal(p.c, "cut") and not p.told
    await p.c.close()


async def test_without_the_last_report_the_latest_one_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(pace, "PLAYED_REPORT_S", 0.05)
    p = Page(tmp_path)
    await p.says("Hi")
    await p.answer("Hello there.")
    await p.interrupt()
    await until(lambda: p.told)
    assert p.told == ["the user heard nothing of your last answer"]
    await p.c.close()


def framed(p) -> list[list[str]]:
    return [d["targets"] for kind, d in p.shown if kind == "highlight"]


def at_home():
    return FakeDriver(screen={"view": "home", "hash": "#", "editing": False})


async def played(p, ms, answer=1):
    await p.c.played(answer, ms)
    await asyncio.sleep(0.03)
    return framed(p)


async def test_a_name_is_framed_while_its_sentence_is_played(tmp_path):
    p = Page(tmp_path, at_home())
    await p.says("What is here?")
    p.model.emit("response_started")
    for text in ("Accounts are companies. ", "Then Contacts. "):     # each piece comes as its audio begins
        p.model.emit("text", text=text)
        p.model.emit("audio", audio=SECOND)
    p.model.emit("turn_complete")
    await until(p.model.queue.empty)
    await asyncio.sleep(0.03)
    assert framed(p) == []                                  # received, not yet heard
    assert await played(p, 200) == [["section:Accounts"]]   # its beginning, not its end
    assert await played(p, 900) == [["section:Accounts"]]
    assert await played(p, 1200) == [["section:Accounts"], ["section:Contacts"]]
    await played(p, 2000)
    await asyncio.wait_for(p.c.display.wait_idle(), 1)
    speech = journal(p.c, "speech")[0]
    assert speech["audio_ms"] == 2000 and journal(p.c, "highlight")[0]["played_ms"] == 200
    await p.c.close()


async def test_a_tool_does_not_wait_for_the_speech(tmp_path):
    p = Page(tmp_path, at_home())
    await p.says("What is here?")
    await p.answer("Accounts are companies. ")
    p.model.emit("tool_call", id="t", name="read_screen", args={})   # nothing has been played at all
    await until(lambda: p.model.responses(), timeout=0.5)
    await p.c.close()


async def test_an_interruption_leaves_no_frames_for_what_was_not_said(tmp_path):
    p = Page(tmp_path, at_home())
    await p.says("What is here?")
    await p.answer("Accounts are companies. ")
    await p.interrupt()
    await p.c.played(1, 100, flushed=True)
    assert await played(p, 600) == []
    await asyncio.wait_for(p.c.display.wait_idle(), 1)
    await p.c.close()
