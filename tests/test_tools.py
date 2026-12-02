"""Tools end to end on the fake page: state wiring, guards, the result envelope."""

import pytest

from app import espo, pace, tools
from tests.fake_driver import FakeDriver
from tests.helpers import call, EDIT, SAVE, ctx_on, dup_dialog, goes_to_record, read_back, save


async def approve(c: tools.ToolContext, said: str = "yes") -> dict:
    """Read back, the user answers in a new message, the model saves."""
    await read_back(c)
    c.user_message(said)
    return await save(c, said)


async def test_every_result_has_the_same_envelope():
    r = await call(ctx_on(FakeDriver()), "read_screen")
    assert set(r) == {"ok", "result", "screen", "task"}
    r = await call(ctx_on(FakeDriver()), "no_such_tool")
    assert r["ok"] is False and "no tool named" in r["error"] and "screen" in r and "task" in r


async def test_create_contact_happy_path_with_a_correction():
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c = ctx_on(d)

    r = await call(c, "start_new_contact")
    assert r["task"]["workflow"] is None and r["task"]["idea"] == "create_contact"   # a form is not a goal

    r = await call(c, "fill_fields", {"values": {"firstName": "Jon", "lastName": "Smith"}})
    assert r["task"]["workflow"] == "create_contact" and r["task"]["stage"] == "ready"

    r = await save(c)                                                   # nothing was read back
    assert r["ok"] is False and "not read back yet" in r["error"] and not d.clicked(SAVE)

    await read_back(c)
    c.user_message("it's John")
    await call(c, "fill_fields", {"values": {"firstName": "John"}})
    r = await save(c, "it's John")
    assert r["ok"] is False and "firstName" in r["error"]                # the change needs a new read-back

    r = await approve(c)
    assert r["ok"] and r["result"]["saved"] is True
    assert r["task"]["stage"] == "done" and r["task"]["saved_record"]["name"] == "John Smith"
    assert c.session.last_record["id"] == "abc123def456"


async def test_save_refuses_while_the_last_name_is_missing():
    c = ctx_on(FakeDriver())
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"firstName": "Ann"}})
    r = await save(c)
    assert r["ok"] is False and "missing: lastName" in r["error"]
    assert "missing: lastName" in (await read_back(c))["error"]


async def test_a_hand_edit_on_the_form_shows_up_as_a_warning():
    d = FakeDriver()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Smith"}})
    await read_back(c)
    d.form["lastName"] = "Smyth"                                      # the user typed over it
    r = await call(c, "read_screen")
    assert r["task"]["warnings"][0]["code"] == "changed_on_screen"
    assert r["task"]["stage"] == "ready"


async def test_duplicate_dialog_after_save_is_a_warning_not_a_success():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(
        dialog={"text": "The record you are creating might already exist", "buttons": ["Create", "Cancel"]})
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Smith"}})
    r = await approve(c)
    assert r["result"]["saved"] is False
    assert r["task"]["warnings"][0]["code"] == "duplicate_warning"
    assert r["task"]["stage"] != "done"


async def test_edit_starts_a_correction_with_saved_values_confirmed():
    d = FakeDriver(screen={"view": "contact_record", "hash": "#Contact/view/abc123def456", "editing": False},
                   form={"firstName": "John", "lastName": "Smith", "email": "j@x.com"})
    d.on_click[EDIT] = lambda d: d.screen.update(editing=True)
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c = ctx_on(d)
    r = await call(c, "edit_current_contact")
    assert r["task"]["workflow"] == "correct_contact" and r["task"]["stage"] == "collecting"
    await call(c, "fill_fields", {"values": {"email": "john@x.com"}})
    r = await save(c)
    assert r["ok"] is False and "not read back yet" in r["error"]
    r = await approve(c)
    assert r["result"]["saved"] is True


async def test_point_at_shows_everything_named_with_numbers_and_descriptions():
    d = FakeDriver()
    r = await call(ctx_on(d), "point_at",
                         {"targets": ["field:account", "field:portalUser", "field:teams"]})
    items = r["result"]["items"]
    assert [i["pointed"] for i in items] == [True, True, True]
    assert [label for _, label in d.actions[-1][1]] == ["1 Accounts", "2 Portal User", "3 Teams"]
    assert items[1]["agent"] == "not_supported" and "isn't implemented here yet" in items[1]["say"]
    assert "company" in items[0]["what"]


async def test_point_at_one_by_one_and_admits_what_is_not_on_screen():
    from app.espo import LANDMARKS
    d = FakeDriver()
    d.hidden = {LANDMARKS["quick_create"]}
    r = await call(ctx_on(d), "point_at",
                         {"targets": ["quick_create", "contacts_menu"], "mode": "one_by_one"})
    items = r["result"]["items"]
    assert [(i["target"], i["pointed"]) for i in items] == [("quick_create", False), ("contacts_menu", True)]
    assert items[0]["where"] == "the plus button at the top right"
    assert [a for a in d.actions if a[0] == "show"] == [
        ("show", [(LANDMARKS["quick_create"], "quick create")]),
        ("show", [(LANDMARKS["contacts_menu"], "contacts menu")]),
    ]


async def test_a_new_tool_plugs_in_without_touching_the_core():
    @tools.tool("ping", "test tool")
    async def ping(ctx, args):
        return {"pong": True}
    try:
        r = await call(ctx_on(FakeDriver()), "ping")
        assert r["result"] == {"pong": True}
        assert "ping" in [s["name"] for s in tools.schemas()]
    finally:
        tools.REGISTRY.pop("ping")


async def test_a_slow_save_is_no_result_yet_not_a_failure_and_is_not_pressed_twice():
    d = FakeDriver()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Smith"}})
    r = await approve(c)                                 # the CRM has not answered yet
    assert r["result"]["saved"] is None and "never press Save again" in r["task"]["next"]
    r = await save(c)
    assert r["ok"] is False and "already pressed" in r["error"]
    goes_to_record("abc123def456")(d)                    # the record page shows up later
    r = await call(c, "read_screen")
    assert r["task"]["stage"] == "done" and r["task"]["saved_record"]["id"] == "abc123def456"


async def test_cancel_in_the_duplicate_dialog_is_a_plain_not_saved():
    d = FakeDriver(screen={"dialog": {"text": "might already exist", "buttons": ["Create", "Cancel"]}})
    d.on_click[".modal"] = lambda d: d.screen.update(dialog=None)
    r = await call(ctx_on(d), "answer_dialog", {"button": "Cancel"})
    assert r["result"]["saved"] is False and "nothing saved" in r["result"]["reason"]


async def test_cancel_waits_for_the_dialog_to_close_not_for_a_save():
    d = FakeDriver(screen={"dialog": {"text": "might already exist", "buttons": ["Create", "Cancel"]}})
    d.on_click[".modal"] = lambda d: d.screen.update(dialog=None)
    r = await call(ctx_on(d), "answer_dialog", {"button": "Cancel"})
    assert r["result"]["saved"] is False
    assert "the dialog is closed; the form is still open" in r["result"]["reason"]
    assert d.waits == [(espo._DIALOG_CLOSED, pace.LEAVE_MS)]
    d = FakeDriver(screen={"dialog": {"text": "might already exist", "buttons": ["Create", "Cancel"]}})
    d.on_click[".modal"] = goes_to_record("abc123def456")
    await espo.EspoTools(d, "http://crm/").answer_dialog("Create")
    assert d.waits == [(espo._SAVE_SETTLED, pace.SAVE_MS)]


async def test_declining_the_duplicate_does_not_loop_back_to_save():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(
        dialog={"text": "The record you are creating might already exist", "buttons": ["Create", "Cancel"]})
    d.on_click[".modal"] = lambda d: d.screen.update(dialog=None)
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Smith"}})
    await approve(c)
    r = await call(c, "answer_dialog", {"button": "Cancel"})
    assert "open the existing one" in r["task"]["next"] and "do not save again" in r["task"]["next"]
    r = await call(c, "fill_fields", {"values": {"firstName": "Ann"}})   # something changed
    assert "open the existing one" not in r["task"]["next"]


COUNTRY = "the phone has no country code: ask which country"


async def filled_phone(number: str, **screen) -> tuple[list[str], tools.ToolContext]:
    """The hints after a name and a phone are typed, and after the next look."""
    c = ctx_on(FakeDriver(screen=screen))
    await call(c, "start_new_contact")
    first = await call(c, "fill_fields", {"values": {"lastName": "Smith", "phone": number}})
    second = await call(c, "read_screen")
    return [first["task"]["next"], second["task"]["next"]], c


async def test_a_phone_without_a_country_code_must_be_asked_about_before_the_read_back():
    (first, second), c = await filled_phone("087 555 0142")
    assert first.startswith("deal with the warnings first: " + COUNTRY)
    assert COUNTRY in second                               # required until asked: it does not fade
    r = await call(c, "read_back")                         # the model went on without asking
    assert not r["ok"] and "if they declined, call read_back again" in r["error"]
    assert COUNTRY not in r["task"]["next"]                # the hold itself was the asking
    r = await call(c, "read_back")                         # the user declined: left without a code
    assert r["ok"] and r["result"]["values"]["phone"] == "087 555 0142"


async def test_a_country_given_releases_the_phone_at_once():
    (first, _), c = await filled_phone("087 555 0142")
    assert COUNTRY in first
    r = await call(c, "fill_fields", {"values": {"phone": "+353 87 555 0142"}})
    assert COUNTRY not in r["task"]["next"]
    assert (await call(c, "read_back"))["ok"]


async def test_a_phone_with_its_country_code_is_not_asked_about():
    (first, _), c = await filled_phone("+353 87 555 0142")
    assert COUNTRY not in first
    assert (await call(c, "read_back"))["ok"]


async def test_a_code_the_crm_widget_added_is_not_asked_about_twice():
    (first, _), c = await filled_phone("617 555 0142", phoneDialCode="+1")        # the stand
    assert c.session.task.fields["phone"].value == "+1 617 555 0142"
    assert "confirmed; ask which country" in first and COUNTRY not in first


async def test_a_correction_does_not_ask_for_a_country_code():
    d = FakeDriver(screen={"view": "contact_record", "hash": "#Contact/view/abc123def456", "editing": False},
                   form={"lastName": "Smith"})
    d.on_click[EDIT] = lambda d: d.screen.update(editing=True)
    c = ctx_on(d)
    await call(c, "edit_current_contact")
    r = await call(c, "fill_fields", {"values": {"phone": "087 555 0142"}})
    assert COUNTRY not in r["task"]["next"]


async def test_cancel_form_under_a_dialog_closes_it_first_and_creates_nothing():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(dialog=dup_dialog(("m1", "Ann Smith")))
    d.on_click["Cancel"] = lambda d: d.screen.update(dialog=None)             # the dialog's own button
    d.on_click['data-action="cancel"'] = lambda d: d.screen.update(view="contact_list", hash="#Contact",
                                                                   editing=False)
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Smith"}})
    await approve(c)
    d.actions.clear()
    r = await call(c, "cancel_form")
    clicks = [(css, text) for kind, css, text in (a for a in d.actions if a[0] == "click")]
    assert clicks[0] == (espo.DIALOG_BUTTON, "Cancel") and 'data-action="cancel"' in clicks[1][0]
    assert not d.clicked(SAVE) and "Create" not in [text for _, text in clicks]
    assert (espo._DIALOG_CLOSED, pace.LEAVE_MS) in d.waits
    assert r["ok"] and r["screen"]["view"] == "contact_list" and r["task"]["workflow"] is None


async def test_cancel_form_under_a_dialog_that_cannot_be_closed_says_so():
    d = FakeDriver(screen={"dialog": {"text": "Are you sure?", "buttons": ["Yes"]}})
    r = await call(ctx_on(d), "cancel_form")
    assert r["ok"] is False and "no Cancel or Close" in r["error"] and not [a for a in d.actions if a[0] == "click"]


@pytest.mark.parametrize("matches", [[("m1", "Ann Smith")], [("m1", "Ann Smith"), ("m2", "Ann Smith")]])
async def test_the_open_duplicate_dialog_offers_back_to_the_form_and_knows_how_to_drop(matches):
    d = FakeDriver(screen={"dialog": dup_dialog(*matches)})
    d.form = {"lastName": "Smith"}
    c = ctx_on(d)
    r = await call(c, "fill_fields", {"values": {"lastName": "Smith"}})
    said = r["task"]["warnings"][0]["say"]
    assert "create anyway" in said and "go back to the form and change something (answer_dialog Cancel)" in said
    assert "If the user wants to drop the new contact altogether, cancel_form" in said


async def test_questions_on_the_form_get_one_invitation_not_three():
    c = ctx_on(FakeDriver())
    nexts = [(await call(c, "start_new_contact"))["task"]["next"]]
    nexts += [(await call(c, "point_at", {"targets": [t]}))["task"]["next"]
              for t in ("field:account", "field:assignedUser", "field:teams")]
    assert sum("one short invitation" in n for n in nexts) == 1
    assert "already invited" in nexts[-1]
    assert "ask for lastName" not in " ".join(nexts)              # no funnel without a goal


async def test_not_now_stops_invitations_and_yes_starts_the_task():
    c = ctx_on(FakeDriver())
    await call(c, "start_new_contact")
    r = await call(c, "user_not_now")
    assert "no invitations" in r["task"]["next"]
    r = await call(c, "begin_task")                          # later: "ok, let's create one"
    assert r["result"]["started"] == "create_contact"
    assert r["task"]["workflow"] == "create_contact" and r["task"]["next"].startswith("ask for lastName")


async def test_leaving_the_form_and_coming_back_allows_one_new_invitation():
    d = FakeDriver()
    c = ctx_on(d)
    first = (await call(c, "read_screen"))["task"]["next"]
    d.screen.update(view="contact_list", hash="#Contact", editing=False)
    await call(c, "read_screen")
    d.screen.update(view="contact_create", hash="#Contact/create", editing=True)
    back = (await call(c, "read_screen"))["task"]["next"]
    assert "one short invitation" in first and "one short invitation" in back


async def test_nothing_to_begin_outside_a_form():
    d = FakeDriver(screen={"view": "contact_list", "hash": "#Contact", "editing": False})
    r = await call(ctx_on(d), "begin_task")
    assert r["ok"] is False and "nothing to start" in r["error"]


async def filled(c, values):
    """A filled form, read back and answered: the next save goes through."""
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": values})
    await read_back(c)
    c.user_message("yes, save it")


async def test_one_match_is_opened_on_screen_and_the_draft_restored_on_request():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(dialog=dup_dialog(("m1", "Ihor Jackson", "", "")))
    d.on_click['tr[data-id="m1"]'] = lambda d: d.screen.update(
        dialog=None, view="contact_record", hash="#Contact/view/m1", editing=False,
        shown={"name": "Ihor Jackson", "address": "Dublin"})
    c = ctx_on(d)
    await filled(c, {"firstName": "Ihor", "lastName": "Jackson", "city": "Dublin"})
    r = await save(c, "yes, save it")
    w = r["task"]["warnings"][0]
    assert "Ihor Jackson" in w["say"] and "open_match" in w["say"] and "matches" not in w

    c.user_message()                                                     # "let's check"
    r = await call(c, "open_match", {"record_id": "m1"})
    assert r["screen"]["view"] == "contact_record" and d.clicked('tr[data-id="m1"]')
    assert r["result"]["draft_kept"] == {"firstName": "Ihor", "lastName": "Jackson", "city": "Dublin"}
    assert r["task"]["draft"]["workflow"] == "create_contact" and "restore_draft" in r["task"]["next"]
    assert "tells this person apart" in r["task"]["next"]

    c.user_message()                                                     # "no, it's someone else"
    d.screen.update(view="contact_create", hash="#Contact/create", editing=True, shown=None)
    r = await call(c, "restore_draft")
    assert r["task"]["workflow"] == "create_contact" and r["task"]["stage"] == "ready"   # needs a fresh yes
    assert d.form == {"firstName": "Ihor", "lastName": "Jackson", "city": "Dublin"}


async def draft_next_to_the_found_contact():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(dialog=dup_dialog(("m1", "Ihor Jackson", "", "")))
    d.on_click['tr[data-id="m1"]'] = lambda d: d.screen.update(
        dialog=None, view="contact_record", hash="#Contact/view/m1", editing=False, shown={"name": "Ihor Jackson"})
    c = ctx_on(d)
    await filled(c, {"firstName": "Ihor", "lastName": "Jackson"})
    await save(c, "yes, save it")
    c.user_message("let's check")
    r = await call(c, "open_match", {"record_id": "m1"})
    assert "same person" in r["task"]["next"]
    return c, d


async def test_a_draft_is_only_asked_about_on_the_found_contact():
    c, d = await draft_next_to_the_found_contact()
    d.screen.update(view="home", hash="#", shown=None)           # "same one, take me home"
    r = await call(c, "read_screen")
    assert "unless the user said it is the same person" in r["task"]["next"] and r["task"]["draft"]     # kept
    d.screen.update(view="contact_record", hash="#Contact/view/m1", shown={"name": "Ihor Jackson"})
    assert "same person" not in (await call(c, "read_screen"))["task"]["next"]     # no longer about the draft


async def test_a_new_task_or_cancel_drops_the_draft():
    c, d = await draft_next_to_the_found_contact()
    d.on_click[EDIT] = lambda d: d.screen.update(editing=True)
    await call(c, "edit_current_contact")                  # same person: add details here
    assert c.session.draft is None and c.session.task.workflow == "correct_contact"
    c, d = await draft_next_to_the_found_contact()
    await call(c, "cancel_form")
    r = await call(c, "read_screen")
    assert "draft" not in r["task"]
    assert (await call(c, "restore_draft"))["ok"] is False


async def test_several_matches_come_with_their_differences():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(dialog=dup_dialog(
        ("a1", "John Smith", "Acme", "john.smith@acme.example"),
        ("g1", "John Smith", "Globex", "jsmith@globex.example")))
    c = ctx_on(d)
    await filled(c, {"firstName": "John", "lastName": "Smith", "email": "jsmith@globex.example"})
    r = await save(c, "yes, save it")
    w = r["task"]["warnings"][0]
    assert "2 similar contacts" in w["say"] and "which one to open" in w["say"]
    by_id = {m["id"]: m["differs"] for m in w["matches"]}
    assert by_id["g1"] == {"account": {"listed": "Globex", "on_form": ""}}
    assert by_id["a1"]["email"] == {"listed": "john.smith@acme.example", "on_form": "jsmith@globex.example"}


async def test_open_match_refuses_a_record_that_is_not_listed():
    d = FakeDriver(screen={"dialog": dup_dialog(("m1", "Ihor Jackson", "", ""))})
    r = await call(ctx_on(d), "open_match", {"record_id": "zzz"})
    assert r["ok"] is False and "not in the dialog" in r["error"]


async def test_point_at_a_section_explains_it_from_the_map():
    d = FakeDriver(screen={"view": "home", "hash": "#", "editing": False})
    r = await call(ctx_on(d), "point_at", {"targets": ["section:Opportunities"]})
    item = r["result"]["items"][0]
    assert item["label"] == "Opportunities" and "deals" in item["what"] and item["agent"] == "explain_only"


def test_the_model_gets_the_app_map_with_its_instructions():
    from app import agent
    text = agent.instructions()
    assert "APP MAP" in text and "Opportunities: deals" in text and "Portal User (not supported)" in text


async def test_a_second_contact_after_a_save_is_a_new_task():
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("liam00000001")
    c = ctx_on(d)
    await filled(c, {"firstName": "Liam", "lastName": "Walsh"})
    assert (await save(c, "yes, save it"))["task"]["stage"] == "done"
    c.user_message()                                          # "now Emma Walsh, emma@example.com"
    d.screen.update(view="contact_create", hash="#Contact/create", editing=True, shown={})   # a fresh form
    d.form.clear()
    await call(c, "start_new_contact")
    r = await call(c, "fill_fields", {"values": {"firstName": "Emma", "lastName": "Walsh",
                                                       "email": "emma@example.com"}})
    assert r["task"]["stage"] == "ready"
    assert not r["task"]["next"].startswith("tell the user it is saved")
    assert (await save(c))["ok"] is False                 # Emma was not read back


async def test_a_long_field_reaches_the_model_only_in_part():
    d = FakeDriver(screen={"view": "contact_record", "hash": "#Contact/view/n1", "editing": False,
                           "shown": {"name": "Nora Blake", "description": "x" * 18000}})
    r = await call(ctx_on(d), "read_screen")
    assert len(r["screen"]["shown"]["description"]) <= tools.MAX_TEXT + 2
    assert r["cut"] == {"screen.shown.description": 18000}
    assert r["screen"]["shown"]["name"] == "Nora Blake"


# -- a task hint lives on its own screen ----------------------------------------


def at(d: FakeDriver, view: str, hash_: str, editing: bool = False) -> None:
    """The user (or the CRM) is now on another screen."""
    d.screen.update(view=view, hash=hash_, editing=editing, dialog=None)


async def test_a_finished_task_ends_when_its_record_is_left():
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Doyle"}})
    c.user_message("save it")
    await call(c, "read_back")
    c.user_message("yes")
    assert (await save(c, "yes"))["task"]["stage"] == "done"
    assert "it is saved" in (await call(c, "read_screen"))["task"]["next"]       # still on the record

    at(d, "home", "#")
    r = await call(c, "read_screen")
    assert r["task"] == {"workflow": None, "idea": None, "next": "answer the user; there is no task"}
    at(d, "contact_create", "#Contact/create", editing=True)
    d.form.clear()
    r = await call(c, "read_screen")
    assert "short invitation" in r["task"]["next"] and "saved" not in r["task"]["next"]
    at(d, "contact_record", "#Contact/view/abc123def456")            # back on it later: nothing to announce
    assert "saved" not in (await call(c, "read_screen"))["task"]["next"]


async def test_another_record_is_not_the_saved_one():
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Doyle"}})
    c.user_message("save it")
    await call(c, "read_back")
    c.user_message("yes")
    await save(c, "yes")
    at(d, "contact_record", "#Contact/view/ffff0000ffff")
    assert (await call(c, "read_screen"))["task"]["workflow"] is None


async def test_a_form_left_with_changes_asks_before_going_back_and_coming_back_resumes():
    d = FakeDriver()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Doyle", "email": "d@x.com"}})
    at(d, "home", "#")                                              # by hand
    r = await call(c, "read_screen")
    assert r["task"]["workflow"] is None and r["task"]["draft"]["values"]["lastName"] == "Doyle"
    assert r["task"]["next"].startswith(
        "the form with unsaved changes was left (values: lastName Doyle, email d@x.com): tell the user it is not saved")
    assert "do not go back on your own" in r["task"]["next"] and "read_back" not in r["task"]["next"]
    assert (await call(c, "read_back"))["ok"] is False

    r = await call(c, "read_screen")                                # said once: the draft waits silently
    assert r["task"]["next"] == "answer the user; there is no task" and r["task"]["draft"]

    at(d, "contact_create", "#Contact/create", editing=True)        # the entries are still on the form
    r = await call(c, "read_screen")
    assert r["task"]["workflow"] == "create_contact" and "left" not in r["task"]["next"]
    assert "draft" not in r["task"] and r["task"]["stage"] == "ready"


async def test_a_form_that_comes_back_empty_is_refilled_only_when_asked():
    d = FakeDriver()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Doyle"}})
    at(d, "home", "#")
    await call(c, "read_screen")
    d.form.clear()                                                  # the CRM dropped the entries
    at(d, "contact_create", "#Contact/create", editing=True)
    r = await call(c, "read_screen")                                # an empty form: an invitation again
    assert "short invitation" in r["task"]["next"] and c.session.draft.values() == {"lastName": "Doyle"}
    r = await call(c, "restore_draft")
    assert d.form["lastName"] == "Doyle" and r["task"]["stage"] == "ready" and not r["task"]["warnings"]


async def test_a_left_correction_goes_back_to_its_contact():
    d = FakeDriver(screen={"view": "contact_record", "hash": "#Contact/view/abc123def456", "editing": False},
                   form={"firstName": "Ann", "lastName": "Lee"})
    d.on_click[EDIT] = lambda d: d.screen.update(editing=True)
    c = ctx_on(d)
    await call(c, "edit_current_contact")
    await call(c, "fill_fields", {"values": {"email": "ann@x.com"}})
    at(d, "home", "#")
    d.form.pop("email")
    r = await call(c, "read_screen")
    assert "(values: email ann@x.com)" in r["task"]["next"]

    # the core finds the contact's link and clicks it
    d.on_click['tr[data-id="abc123def456"]'] = lambda d: at(d, "contact_record", "#Contact/view/abc123def456")
    r = await call(c, "restore_draft")
    assert r["ok"], r
    assert r["task"]["workflow"] == "correct_contact" and d.form["email"] == "ann@x.com"
    assert r["result"]["restored"] == ["email"]


async def test_an_empty_form_that_is_left_leaves_nothing_behind():
    d = FakeDriver()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "begin_task")
    at(d, "home", "#")
    r = await call(c, "read_screen")
    assert r["task"]["workflow"] is None and "draft" not in r["task"]
