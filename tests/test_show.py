"""Frames for what the agent names: while its sentence is said, never in a tool's way."""

import asyncio
import time

import pytest

from app import maps, pace
from app.espo import LANDMARKS, SECTION_LINKS
from app.mentions import Mentions
from app.show import Frame, SpeechFrames
from tests.fake_driver import FakeDriver
from tests.helpers import journal, talk, until


def heard(*chunks: str) -> list[list[str]]:
    """What is named, sentence by sentence."""
    m = Mentions(maps.default())
    sentences = [s for chunk in chunks for s in m.feed(chunk)] + m.flush()
    return [[x.target for x in s.mentions] for s in sentences]


def test_names_come_sentence_by_sentence_in_the_order_they_are_said():
    assert heard("The left menu organizes your work: Home shows your activities, ",
                 "Accounts and Contacts manage peo", "ple. Opportunities track deals.") == [
        ["section:Home", "section:Accounts", "section:Contacts"], ["section:Opportunities"]]


def test_a_sentence_is_reported_once_it_is_over_with_its_place_in_the_answer():
    m = Mentions(maps.default())
    text = "Sure thing. Open Opportunities. Then"
    assert m.feed(text[:20]) == []
    [sentence] = m.feed(text[20:])
    assert text[sentence.start:sentence.end] == "Open Opportunities."
    m.start()                                               # the next answer counts from zero
    assert [(s.start, s.end) for s in m.feed("Contacts are here. ")] == [(0, 18)]


@pytest.mark.parametrize("said", [
    "I can help you create a contact or find your contacts.",
    "Shall I save it now?",
    "Save your changes?",
    "Email added. Anything else?",
    "I have entered the last name and the phone number.",
    "I've created the account for you.",
])
def test_ordinary_words_are_not_framed(said):
    assert heard(said) == []


@pytest.mark.parametrize("said, targets", [
    ("Go to the contacts section in the left menu.", [["section:Contacts"]]),
    ("Then click Create Contact at the top right.", [["create_contact_button"]]),
    ("You can also use the plus button.", [["quick_create"]]),
    ("When you are done, press Save.", [["save_button"]]),
    ("Fill in the Last Name first.", [["field:lastName"]]),
    ("Type it into the email field.", [["field:email"]]),
    ("The Accounts field links a company.", [["field:account"]]),
])
def test_known_names_and_phrases_are_framed(said, targets):
    assert heard(said) == targets


def test_every_mention_has_a_selector_and_a_short_label():
    for rule in Mentions(maps.default()).rules:
        assert rule.mention.target in LANDMARKS and len(rule.mention.label) <= 40, rule.mention


class Watched(FakeDriver):
    """Records what is framed and clicked, and when; a highlight takes its pause."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.log: list[tuple[float, str, object]] = []

    async def show(self, items, ttl_ms=0):
        self.log.append((time.monotonic(), "frame", [i["label"] for i in items]))
        return await super().show(items, ttl_ms)

    async def highlight(self, css, label="", text=None, pause=0.45):
        self.log.append((time.monotonic(), "step", (label, pause)))
        await asyncio.sleep(pause)


def at_home() -> Watched:
    return Watched(screen={"view": "home", "hash": "#", "editing": False})


async def test_navigation_steps_play_at_a_persons_pace(tmp_path, monkeypatch):
    assert pace.NAV_HIGHLIGHT_S >= 1.0
    monkeypatch.setattr(pace, "NAV_HIGHLIGHT_S", 0.1)
    d = at_home()
    c, model = talk(tmp_path, d)
    await c.user_message("show me")
    model.emit("response_started")
    model.emit("tool_call", id="a", name="open_contacts", args={})
    model.emit("tool_call", id="b", name="go_home", args={})        # as fast as the model likes
    await until(lambda: len(model.responses()) == 2)
    steps = [(t, what) for t, kind, what in d.log if kind == "step"]
    assert [pause for _, (_, pause) in steps] == [0.1, 0.1]
    assert steps[1][0] - steps[0][0] >= 0.09
    await c.close()


async def test_typed_talk_frames_one_sentence_after_another_and_skips_what_is_not_there(tmp_path):
    d = at_home()

    async def visible(css, text=None):
        return css != SECTION_LINKS["Accounts"]
    d.visible = visible
    c, model = talk(tmp_path, d, hold_s=0.05)
    await c.user_message("what is here?")
    model.emit("response_started")
    for chunk in ("Opportunities are your deals. ", "Accounts and Contacts hold companies ", "and people."):
        model.emit("text", text=chunk)
    model.emit("turn_complete")
    assert await c.wait_reply() == "ok"
    await c.display.wait_idle()
    assert [e["targets"] for e in journal(c, "highlight")] == [["section:Opportunities"], ["section:Contacts"]]
    await c.close()


class Screen(FakeDriver):
    """Records what the speech layer puts up and takes down."""

    def __init__(self) -> None:
        super().__init__()
        self.log: list = []

    async def show(self, items, ttl_ms=0):
        self.log.append([i["label"] for i in items])
        return [True] * len(items)

    async def clear_highlights(self):
        self.log.append("clear")


def frames(*names: str) -> list[Frame]:
    return [Frame(name, name, name) for name in names]


class Voice:
    """A layer over a screen, with the playback position set by the test."""

    def __init__(self) -> None:
        self.screen, self.at = Screen(), (0, 0.0)
        self.layer = SpeechFrames(self.screen, position=lambda: self.at)
        self.layer.start()

    def say(self, names, window, answer=1):
        self.layer.say(frames(*names), answer, lambda: window)

    async def play(self, ms, answer=1):
        self.at = (answer, ms)
        self.layer.progress()
        await asyncio.sleep(0.02)
        return self.screen.log


async def test_frames_live_exactly_while_their_sentence_sounds():
    v = Voice()
    v.say(["Accounts", "Contacts"], (0, 1000))
    v.say(["Leads"], (1500, 2000))
    assert await v.play(0) == []                                    # nothing played yet
    assert await v.play(100) == [["1 Accounts", "2 Contacts"]]      # together, numbered as said
    assert await v.play(600) == [["1 Accounts", "2 Contacts"]]
    assert await v.play(1000) == [["1 Accounts", "2 Contacts"], "clear"]     # its sentence is over
    assert (await v.play(1600))[2:] == [["Leads"]]
    assert (await v.play(2000))[3:] == ["clear"]                    # the answer has ended
    await asyncio.wait_for(v.layer.wait_idle(), 1)
    await v.layer.close()


async def test_the_next_sentence_replaces_the_frames_of_the_one_before():
    v = Voice()
    v.say(["Home"], (0, 1000))
    v.say(["Leads"], (1000, 2000))
    await v.play(100)
    assert await v.play(1000) == [["Home"], "clear", ["Leads"]]
    assert (await v.play(0, answer=2))[3:] == ["clear"]             # the page is on the next answer
    await v.layer.close()


async def test_a_tool_runs_at_once_and_takes_the_speech_frames_off():
    v = Voice()
    v.say(["Accounts"], (0, 1000))
    v.say(["Contacts"], (1000, 2000))          # sounds while the tool works
    v.say(["Leads"], (2000, 3000))
    await v.play(100)
    release = asyncio.Event()

    async def tool():
        v.screen.log.append("tool")
        await release.wait()

    started = time.monotonic()
    running = asyncio.create_task(v.layer.during(tool))
    await asyncio.sleep(0.02)
    assert v.screen.log == [["Accounts"], "clear", "tool"] and time.monotonic() - started < 0.5
    await v.play(1200)
    await v.play(2100)
    assert v.screen.log[3:] == []                                   # nothing of speech over a tool
    release.set()
    await running
    await asyncio.sleep(0.02)
    assert v.screen.log[3:] == [["Leads"]]                          # what is sounding now, only
    await v.layer.close()


async def test_a_drop_takes_the_frames_off_and_forgets_the_rest():
    v = Voice()
    v.say(["Accounts"], (0, 1000))
    v.say(["Leads"], (1000, 2000))
    await v.play(100)
    v.layer.drop()
    assert await v.play(1200) == [["Accounts"], "clear"]
    await v.layer.close()


async def test_a_failing_action_is_reported_and_the_layer_goes_on():
    v = Voice()

    async def broken():
        raise TimeoutError("the page did not respond")

    with pytest.raises(TimeoutError):
        await v.layer.during(broken)
    v.say(["Home"], (0, 1000))
    assert await v.play(100) == [["Home"]]
    await v.layer.close()


async def test_a_new_message_forgets_what_was_not_shown_yet(tmp_path):
    d = at_home()
    c, model = talk(tmp_path, d, hold_s=0.2)
    await c.user_message("what is here?")
    model.emit("response_started")
    model.emit("text", text="Home first. Then Contacts. Then Leads. ")
    await until(lambda: d.log)
    await c.user_message("stop")
    await c.display.wait_idle()
    assert len([1 for _, kind, _ in d.log if kind == "frame"]) == 1
    await c.close()


async def test_what_point_at_showed_is_not_framed_again(tmp_path):
    c, model = talk(tmp_path, at_home(), hold_s=0.05)
    await c.user_message("show me the deals")
    model.emit("response_started")
    model.emit("tool_call", id="a", name="point_at", args={"targets": ["section:Opportunities"]})
    await until(lambda: model.responses())
    model.emit("text", text="Opportunities are here, next to Leads.")
    model.emit("turn_complete")
    await c.wait_reply()
    await c.display.wait_idle()
    assert [e["targets"] for e in journal(c, "highlight")] == [["section:Leads"]]
    await c.close()
