"""Linking a company: only a name the user confirmed from the shown list is clicked."""

import pytest

from app import pace
from app.espo import SUGGESTION, EspoTools
from tests.fake_driver import FakeDriver


class Suggesting(FakeDriver):
    def __init__(self, *options: str) -> None:
        super().__init__()
        self.options = list(options)
        self.picked: list[str] = []

    async def wait_js(self, predicate_js, timeout_ms=10000):
        return bool(self.options) if "autocomplete-suggestion" in predicate_js else True

    async def visible_texts(self, css):
        return self.options

    async def click(self, css, text=None, index=0):
        if css == SUGGESTION:
            self.picked.append(text)
        await super().click(css, text, index)


async def link(d: Suggesting, name: str, confirmed: bool) -> dict:
    return await EspoTools(d, "http://stand/").fill_fields({"account": name},
                                                           confirmed={"account": [name]} if confirmed else None)


async def test_an_unconfirmed_name_is_shown_with_its_options_and_not_clicked():
    d = Suggesting("Acme Corp", "Acme")
    out = await link(d, "acme", confirmed=False)
    assert d.picked == [] and out["suggested"] == {"account": ["Acme Corp", "Acme"]}
    assert "ask which one (even if there is only one)" in out["notes"][0]
    assert ("show", [(".autocomplete-suggestions", "Account: choose one")]) in d.actions


async def test_a_confirmed_exact_name_is_clicked_by_its_text_and_as_the_crm_writes_it():
    d = Suggesting("Acme Corp", "Acme")
    out = await link(d, "acme", confirmed=True)
    assert d.picked == ["Acme"] and "notes" not in out and "suggested" not in out
    assert (SUGGESTION, "Account", "Acme", pace.NAV_HIGHLIGHT_S) in d.highlights      # framed, held, then clicked
    assert out["chosen"] == {"account": ""}          # what the (fake) form holds; the click is what matters


async def test_a_confirmed_name_that_the_list_no_longer_has_is_shown_again():
    d = Suggesting("Acme Corp")
    out = await link(d, "Acme", confirmed=True)
    assert d.picked == [] and out["suggested"] == {"account": ["Acme Corp"]}


async def test_without_any_candidate_nothing_is_linked_and_it_is_said():
    d = Suggesting()
    out = await link(d, "Acme", confirmed=True)
    assert d.picked == [] and "no existing account matches" in out["notes"][0] and "suggested" not in out


async def test_a_suggestion_found_by_something_other_than_its_name_is_shown():
    d = Suggesting("AFP Supply")                     # what the public demo answers to "C"

    async def never(predicate_js, timeout_ms=10000):
        return "autocomplete-suggestion" not in predicate_js
    d.wait_js = never
    out = await link(d, "C", confirmed=False)
    assert d.picked == [] and out["suggested"] == {"account": ["AFP Supply"]}
