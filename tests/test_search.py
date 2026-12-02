"""The search of the contact list: seen on the screen, cleared with its cross, said when empty-handed."""

from app import espo, pace
from app.espo import LANDMARKS
from tests.fake_driver import FakeDriver
from tests.helpers import call, ctx_on

CROSS = LANDMARKS["search_clear"]


class SearchPage(FakeDriver):
    """A list with a search in its box; the cross is there only while the box has text."""

    def __init__(self, search: str = "") -> None:
        super().__init__(screen={"view": "contact_list", "hash": "#Contact", "editing": False,
                                 "list": {"search": search, "on_screen": 0 if search else 20,
                                          "total": 0 if search else 150, "more": not search}})
        self.on_click[CROSS] = lambda d: d.screen["list"].update(search="", on_screen=20, total=150, more=True)

    async def visible(self, css, text=None):
        return bool(self.screen["list"]["search"]) if css == CROSS else True


async def test_the_screen_shows_what_the_search_box_holds():
    r = await call(ctx_on(SearchPage("Frederic")), "read_screen")
    assert r["screen"]["list"]["search"] == "Frederic" and r["screen"]["list"]["on_screen"] == 0


async def test_the_cross_clears_the_search_and_the_list_comes_back():
    d = SearchPage("Frederic")
    r = await call(ctx_on(d), "clear_search")
    assert r["ok"] and r["result"] == {"cleared": True}
    assert d.clicked(CROSS) and r["screen"]["list"] == {"search": "", "on_screen": 20, "total": 150, "more": True}
    assert (espo._MARK_RESULTS, 10000) in d.waits and (espo._NEW_RESULTS, pace.SEARCH_MS) in d.waits


async def test_an_empty_search_box_has_no_cross_to_press():
    d = SearchPage("")
    r = await call(ctx_on(d), "clear_search")
    assert r["ok"] and r["result"] == {"cleared": False} and not d.clicked(CROSS)
    assert r["screen"]["list"]["search"] == ""


async def test_a_search_that_will_not_clear_is_not_reported_as_cleared():
    d = SearchPage("Frederic")
    d.on_click[CROSS] = lambda d: None                       # the click did nothing
    r = await call(ctx_on(d), "clear_search")
    assert r["ok"] is False and "still has text" in r["error"]


async def test_opening_contacts_waits_for_the_rows_not_only_for_the_address():
    d = SearchPage("")
    await call(ctx_on(d), "open_contacts")
    waited = [js for js, _ in d.waits]
    assert espo._ON_CONTACT_LIST in waited


async def test_nothing_found_says_what_to_try():
    r = await call(ctx_on(SearchPage("")), "find_contact", {"query": "Frederic Devine"})
    assert r["result"]["found"] == 0
    hint = r["result"]["hint"]
    assert "nothing matched" in hint and "last name alone" in hint and "ask the user to spell it" in hint


async def test_something_found_needs_no_hint():
    d = SearchPage("")
    d.screen["rows"] = [{"id": "abc123def456", "text": "Frederick Devine"}]
    r = await call(ctx_on(d), "find_contact", {"query": "Devine"})
    assert r["result"] == {"found": 1}
