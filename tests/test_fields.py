"""The rest of the contact form: choices, a date and links to other records."""

import pytest

from app import espo, readback
from app.espo import CHOICES, FIELDS, LINKS, SUGGESTION, compare_form
from tests.fake_driver import FakeDriver
from tests.helpers import SAVE, call, ctx_on, goes_to_record, read_back, save

OPTIONS = {"salutation": ["", "Mr.", "Ms.", "Mrs.", "Dr."], "phoneType": ["Mobile", "Office", "Home", "Fax", "Other"]}
RECORDS = {"account": ["Acme", "Acme Corp"], "assignedUser": ["Admin", "Ann Baker", "Ann Brown"],
           "teams": ["Sales", "Support", "Management"]}
SCREEN_KEY = {"account": "accounts", "teams": "teams", "assignedUser": "assignedUser"}


class FormDriver(FakeDriver):
    """A form whose lists open, whose link fields suggest and whose chips can be removed."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.screen.setdefault("teams", [])
        self.screen.setdefault("dateFormat", "mm/dd/yyyy")
        self.typed: tuple[str, str] = ("", "")          # link field, what is in its input
        self.stale: set[str] = set()                     # texts whose suggestions never replace the old list

    async def type_text(self, css, text, instant=False):
        await super().type_text(css, text, instant)
        for name, link in LINKS.items():
            if css == link.input:
                self.typed = (name, text)
                if not text and not link.many:
                    self.screen[SCREEN_KEY[name]] = ""

    def _suggested(self) -> list[str]:
        name, text = self.typed
        if text.lower() in self.stale:                       # the list of the text typed before
            return [r for r in RECORDS[name] if text.lower() not in r.lower()][:1]
        return [r for r in RECORDS.get(name, []) if text and text.lower() in r.lower()]

    async def wait_js(self, predicate_js, timeout_ms=10000):
        await super().wait_js(predicate_js, timeout_ms)
        if "autocomplete-suggestion" not in predicate_js:
            return True
        return bool(self._suggested()) and self.typed[1].lower() not in self.stale

    async def visible_texts(self, css):
        if css == SUGGESTION:
            return self._suggested()
        for name, choice in CHOICES.items():
            if css.startswith(choice.box):
                return OPTIONS[name]
        for name, link in LINKS.items():
            if css == link.chips:
                return list(self.screen[SCREEN_KEY[name]])
        return []

    async def click(self, css, text=None, index=0):
        await super().click(css, text, index)
        for name, choice in CHOICES.items():
            if css == f"{choice.box} .selectize-dropdown .option":
                self.screen[name] = OPTIONS[name][index]
        if css == SUGGESTION:
            name = self.typed[0]
            if text is not None:
                index = self._suggested().index(text)
            got, key = self._suggested()[index], SCREEN_KEY[name]
            self.screen[key] = [*self.screen.get(key, []), got] if LINKS[name].many else got
            self.typed = (name, "")
        for name, link in LINKS.items():
            if css == f"{link.chips} [data-action=clearLink]":
                key = SCREEN_KEY[name]
                self.screen[key] = [v for i, v in enumerate(self.screen[key]) if i != index]


async def filled(values: dict, **screen):
    d = FormDriver(screen=screen or None)
    c = ctx_on(d)
    await call(c, "start_new_contact")
    c.user_message("here are the details")
    return d, c, await call(c, "fill_fields", {"values": {"lastName": "Doyle", **values}})


def fields(r: dict) -> dict:
    return {name: f["value"] for name, f in r["task"]["fields"].items()}


# -- choices ---------------------------------------------------------------

@pytest.mark.parametrize("name, said, shown", [("salutation", "dr.", "Dr."), ("phoneType", "office", "Office")])
async def test_a_choice_is_picked_by_its_text(name, said, shown):
    d, _, r = await filled({name: said})
    assert r["ok"] and d.screen[name] == shown
    assert fields(r)[name] == shown and not r["task"]["warnings"]


@pytest.mark.parametrize("name, said", [("salutation", "Sir"), ("phoneType", "Pager")])
async def test_a_choice_that_is_not_there_lists_what_is_and_types_nothing(name, said):
    d, _, r = await filled({name: said})
    assert r["ok"] is False and f"has no option '{said}'" in r["error"] and OPTIONS[name][-1] in r["error"]
    assert not d.form.get("lastName") and not d.screen.get(name)


async def test_the_default_phone_type_is_nobodys_entry_but_may_be_said():
    d, c, r = await filled({"phone": "+353 87 555 0142"}, phoneType="Mobile")
    assert "phoneType" not in fields(r)
    r = await call(c, "fill_fields", {"values": {"phoneType": "Mobile"}})
    assert fields(r)["phoneType"] == "Mobile" and not r["task"]["warnings"]
    d.on_click[SAVE] = goes_to_record("abc123def456")
    assert (await read_back(c))["result"]["values"]["phoneType"] == "Mobile"
    c.user_message("yes")
    assert (await save(c, "yes"))["result"]["saved"] is True


# -- the date --------------------------------------------------------------

async def test_a_date_is_typed_as_the_field_shows_it_and_read_back_in_words():
    d, c, r = await filled({"birthday": "1953-9-14"})
    assert d.form["birthday"] == "09/14/1953"
    assert fields(r)["birthday"] == "1953-09-14" and not r["task"]["warnings"]
    assert "date_format" not in r["screen"]
    back = (await read_back(c))["result"]
    assert back["say_as"]["birthday"] == "14 September 1953"
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c.user_message("yes")
    assert (await save(c, "yes"))["result"]["saved"] is True


@pytest.mark.parametrize("day", ["2077-11-01", "1000-01-01"])
async def test_an_unlikely_birthday_is_asked_about_but_allowed(day):
    d, c, r = await filled({"birthday": day})
    assert [w["code"] for w in r["task"]["warnings"]] == ["unlikely_date"]
    back = (await read_back(c))["result"]
    assert "over 120 years ago" in back["check"]["birthday"] and not (await call(c, "read_screen"))["task"]["warnings"]
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c.user_message("yes, that's right")
    assert (await save(c, "yes, that's right"))["result"]["saved"] is True


async def test_the_format_comes_from_the_field_not_from_a_guess():
    d, _, r = await filled({"birthday": "1953-04-03"}, dateFormat="dd.mm.yyyy")
    assert d.form["birthday"] == "03.04.1953" and fields(r)["birthday"] == "1953-04-03"


@pytest.mark.parametrize("said", ["14/09/1953", "September 14", "1953-02-30"])
async def test_a_date_not_written_as_iso_is_refused_before_typing(said):
    d, _, r = await filled({"birthday": said})
    assert r["ok"] is False and "YYYY-MM-DD" in r["error"] and not d.form.get("lastName")


async def test_a_date_changed_on_the_form_holds_the_save():
    d, c, _ = await filled({"birthday": "1953-09-14"})
    await read_back(c)
    c.user_message("yes")
    d.form["birthday"] = "09/15/1953"
    r = await save(c, "yes")
    assert r["ok"] is False and "birthday" in r["error"] and not d.clicked(SAVE)


def test_dates_are_compared_as_dates_and_said_in_words():
    assert compare_form({"birthday": "1953-9-14"}, {"birthday": "1953-09-14"}) == {}
    assert compare_form({"birthday": "1953-09-14"}, {"birthday": "1953-09-15"})
    assert espo.iso_date("09/14/1953", "mm/dd/yyyy") == "1953-09-14"
    assert espo.iso_date("soon", "mm/dd/yyyy") == "soon"
    assert readback.spoken_date("2001-03-04") == "4 March 2001"


# -- links: shown first, linked after the user's answer ---------------------

def clicks_on_suggestions(d: FakeDriver) -> list:
    return [a for a in d.actions if a[0] == "click" and a[1] == SUGGESTION]


async def link_all(c, values: dict, d=None, said: str = "that one"):
    """The model offers, the user answers in a message of their own, the model links; until all are."""
    r = await call(c, "fill_fields", {"values": values})
    for _ in range(6):
        if not r["result"].get("suggested"):
            return r
        c.user_message(said)
        r = await call(c, "fill_fields", {"values": values})
    raise AssertionError(r)


@pytest.mark.parametrize("name, said, shown", [("assignedUser", "admin", "Admin"), ("account", "acme corp", "Acme Corp")])
async def test_a_match_is_shown_never_clicked_and_linked_only_after_the_users_answer(name, said, shown):
    d, c, r = await filled({name: said})
    assert r["result"]["suggested"] == {name: [shown]} and not clicks_on_suggestions(d)
    assert "even if there is only one" in r["result"]["notes"][0] and shown in r["result"]["notes"][0]
    assert ("show", [(espo.SUGGESTIONS, f"{LINKS[name].label}: choose one")]) in d.actions   # framed, left open
    assert name not in fields(r) and not d.screen.get(SCREEN_KEY[name])
    c.user_message(f"yes, {shown}")
    r = await call(c, "fill_fields", {"values": {name: shown}})
    assert fields(r)[name] == shown and "suggested" not in r["result"] and not r["task"]["warnings"]
    assert clicks_on_suggestions(d) == [("click", espo.SUGGESTION, shown)]


async def test_without_a_message_from_the_user_the_same_name_is_shown_again():
    d, c, _ = await filled({"assignedUser": "Admin"})
    r = await call(c, "fill_fields", {"values": {"assignedUser": "Admin"}})      # the same answer of the model
    assert r["result"]["suggested"] == {"assignedUser": ["Admin"]} and not clicks_on_suggestions(d)


@pytest.mark.parametrize("said", ["No, not that one", "Wait", "Never mind the company"])
async def test_a_refusal_is_not_a_choice(said):
    d, c, _ = await filled({"account": "acme corp"})
    c.user_message(said)
    r = await call(c, "fill_fields", {"values": {"account": "Acme Corp"}})       # the model picks anyway
    assert r["result"]["suggested"] == {"account": ["Acme Corp"]} and not clicks_on_suggestions(d)


def closed(d: FormDriver, name: str) -> bool:
    return d.typed == (name, "") and ("commit", LINKS[name].input) in d.actions


async def test_declining_and_asking_to_save_closes_the_list():
    d, c, _ = await filled({"account": "acme corp"})
    c.user_message("I guess no. Let's just save it.")
    r = await call(c, "read_back")
    assert r["ok"] and closed(d, "account") and "account" not in r["result"]["values"]
    assert not c.session.task.suggested and not clicks_on_suggestions(d)


async def test_the_list_stays_open_until_the_user_has_answered():
    d, c, _ = await filled({"account": "acme corp"})
    await call(c, "read_back")                                     # the same answer of the model
    assert d.typed == ("account", "acme corp") and "account" in c.session.task.suggested


async def test_an_empty_value_declines_what_was_offered():
    d, c, _ = await filled({"account": "acme corp"})
    c.user_message("none of these")
    r = await call(c, "fill_fields", {"values": {"account": ""}})
    assert r["ok"] and closed(d, "account") and not c.session.task.suggested and "account" not in fields(r)


async def test_declining_keeps_what_was_linked_before():
    d, c, _ = await filled({})
    await link_all(c, {"teams": ["Support"]})
    await call(c, "fill_fields", {"values": {"teams": ["Sales"]}})
    c.user_message("no, leave it")
    r = await call(c, "fill_fields", {"values": {"teams": ""}})
    assert r["ok"] and d.screen["teams"] == ["Support"] and closed(d, "teams")


async def test_declining_while_giving_something_else_closes_the_list():
    d, c, _ = await filled({"account": "acme corp"})
    c.user_message("no, but the city is Boston")
    r = await call(c, "fill_fields", {"values": {"city": "Boston"}})
    assert r["ok"] and closed(d, "account") and not c.session.task.suggested


async def test_a_name_that_was_not_among_those_shown_is_shown_not_picked():
    d, c, r = await filled({"assignedUser": "Baker"})
    assert r["result"]["suggested"] == {"assignedUser": ["Ann Baker"]}
    c.user_message("Ann")                                          # something else than what was offered
    r = await call(c, "fill_fields", {"values": {"assignedUser": "Ann"}})
    assert r["result"]["suggested"] == {"assignedUser": ["Ann Baker", "Ann Brown"]} and not clicks_on_suggestions(d)
    c.user_message("Ann Brown")
    r = await call(c, "fill_fields", {"values": {"assignedUser": "Ann Brown"}})
    assert fields(r)["assignedUser"] == "Ann Brown" and len(clicks_on_suggestions(d)) == 1


async def test_what_was_shown_for_one_field_does_not_confirm_another():
    d, c, _ = await filled({"assignedUser": "Admin"})
    c.user_message("yes")
    r = await call(c, "fill_fields", {"values": {"account": "Admin"}})   # a name from another list
    assert not clicks_on_suggestions(d) and "suggested" not in r["result"]
    assert "no existing account matches" in r["result"]["notes"][0]


@pytest.mark.parametrize("said, note", [("Zed", "no existing user matches")])
async def test_without_a_candidate_the_user_field_is_left_as_it_was(said, note):
    d, c, _ = await filled({})
    await link_all(c, {"assignedUser": "Admin"})
    r = await call(c, "fill_fields", {"values": {"assignedUser": said}})
    assert note in r["result"]["notes"][0] and d.screen["assignedUser"] == "Admin"
    assert fields(r)["assignedUser"] == "Admin" and not r["task"]["warnings"] and "suggested" not in r["result"]


async def test_a_single_link_can_be_cleared():
    d, c, _ = await filled({})
    await link_all(c, {"assignedUser": "Admin"})
    r = await call(c, "fill_fields", {"values": {"assignedUser": ""}})
    assert d.screen["assignedUser"] == "" and "assignedUser" not in fields(r)


async def test_teams_are_confirmed_one_name_at_a_time():
    d, c, r = await filled({"teams": ["support", "Sales"]})
    assert r["result"]["suggested"] == {"teams": ["Support"]} and "then the same for Sales" not in str(r)
    assert "the same for Sales afterwards" in r["result"]["notes"][-1] and not clicks_on_suggestions(d)
    c.user_message("Support")
    r = await call(c, "fill_fields", {"values": {"teams": ["Support", "Sales"]}})
    assert d.screen["teams"] == ["Support"] and r["result"]["suggested"] == {"teams": ["Sales"]}
    c.user_message("Sales")
    r = await call(c, "fill_fields", {"values": {"teams": ["Support", "Sales"]}})
    assert d.screen["teams"] == ["Support", "Sales"] and fields(r)["teams"] == "Support, Sales"
    assert not r["task"]["warnings"] and "suggested" not in r["result"]
    assert compare_form({"teams": "Sales, Support"}, {"teams": "Support, Sales"}) == {}


async def test_a_new_list_of_teams_replaces_the_old_and_empty_clears_it():
    d, c, _ = await filled({})
    await link_all(c, {"teams": ["Sales", "Support"]})
    r = await link_all(c, {"teams": ["Support", "Management"]})
    assert d.screen["teams"] == ["Support", "Management"] and fields(r)["teams"] == "Support, Management"
    r = await call(c, "fill_fields", {"values": {"teams": []}})
    assert d.screen["teams"] == [] and "teams" not in fields(r)


async def test_a_team_that_does_not_exist_is_said_and_removes_nothing():
    d, c, _ = await filled({})
    await link_all(c, {"teams": ["Sales"]})
    r = await link_all(c, {"teams": ["Support", "Pirates"]})
    assert "no existing team matches 'Pirates'" in r["result"]["notes"][0]
    assert d.screen["teams"] == ["Sales", "Support"] and fields(r)["teams"] == "Sales, Support"


async def edited(accounts: list[str]):
    """A saved contact open for correction, with these companies already on it."""
    d = FormDriver(screen={"view": "contact_record", "hash": "#Contact/view/abc123def456", "editing": False,
                           "accounts": accounts}, form={"lastName": "Doyle"})
    d.on_click['button[data-action="edit"]'] = lambda d: d.screen.update(editing=True)
    c = ctx_on(d)
    await call(c, "edit_current_contact")
    c.user_message("change the company")
    return d, c


async def test_a_company_entered_in_this_task_is_replaced_by_the_next():
    d, c, _ = await filled({})
    await link_all(c, {"account": "Acme"})
    assert d.screen["accounts"] == ["Acme"]
    r = await link_all(c, {"account": "Acme Corp"})
    assert d.screen["accounts"] == ["Acme Corp"] and fields(r)["account"] == "Acme Corp"
    assert not r["task"]["warnings"]


async def test_the_companies_the_record_had_before_are_left_alone():
    d, c = await edited(["Old Co"])
    await link_all(c, {"account": "Acme"})
    assert d.screen["accounts"] == ["Old Co", "Acme"]
    r = await link_all(c, {"account": "Acme Corp"})                            # our own is replaced
    assert d.screen["accounts"] == ["Old Co", "Acme Corp"] and fields(r)["account"] == "Old Co, Acme Corp"


async def test_a_company_that_is_not_found_replaces_nothing():
    d, c, _ = await filled({})
    await link_all(c, {"account": "Acme"})
    r = await call(c, "fill_fields", {"values": {"account": "Nowhere Ltd"}})
    assert d.screen["accounts"] == ["Acme"] and "no existing account matches" in r["result"]["notes"][0]


async def test_a_list_left_from_the_text_before_is_not_picked_from():
    d, c, _ = await filled({})
    await link_all(c, {"teams": ["Sales"]})
    d.stale = {"support"}                                # seen on the public demo: "Sales" still listed
    r = await call(c, "fill_fields", {"values": {"teams": ["Sales", "Support"]}})
    assert d.screen["teams"] == ["Sales"] and "ask which one" in r["result"]["notes"][0]     # shown, not picked
    assert espo._answering("Support") in [js for js, _ in d.waits]


async def test_a_draft_with_every_kind_of_field_is_filled_again_without_asking_twice():
    d, c, _ = await filled({"salutation": "Dr.", "birthday": "1953-09-14"})
    await link_all(c, {"teams": ["Sales", "Support"], "assignedUser": "Admin"})
    d.screen.update(view="home", hash="#", editing=False)
    await call(c, "read_screen")
    d.screen.update(view="contact_create", hash="#Contact/create", editing=True, salutation="", teams=[],
                    assignedUser="")
    d.form = {}
    before = len(clicks_on_suggestions(d))
    r = await call(c, "restore_draft")
    assert r["ok"] and "suggested" not in r["result"] and d.form["birthday"] == "09/14/1953"
    assert d.screen["teams"] == ["Sales", "Support"] and len(clicks_on_suggestions(d)) == before + 3
    assert (d.screen["salutation"], d.screen["assignedUser"]) == ("Dr.", "Admin")


def test_every_new_field_has_a_way_in():
    assert {"salutation", "phoneType"} == set(CHOICES) and "birthday" in FIELDS
    assert {"account", "assignedUser", "teams"} == set(LINKS)
