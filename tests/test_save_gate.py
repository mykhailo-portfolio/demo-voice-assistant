"""The save gate: the code, not the model, decides when Save is pressed."""

import pytest

from app import maps, readback, tools
from app.state import Task
from tests.fake_driver import FakeDriver
from tests.helpers import (call, EDIT, SAVE, create, ctx_on, dup_dialog, goes_to_record, read_back, save)

STOP = maps.default().process["save_gate"]["stop_words"]


async def read_to_the_user(values=None):
    """A filled form that has just been read back; the user has not answered."""
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c = ctx_on(d)
    c.user_message("create a contact")
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": values or {"firstName": "Mark", "lastName": "Doyle"}})
    c.user_message("that's all, save it")
    await read_back(c)
    return c, d


def refused(r, d, reason):
    assert r["ok"] is False and reason in r["error"], r
    assert not d.clicked(SAVE)


async def test_no_save_without_a_read_back():
    d = FakeDriver()
    d.on_click[SAVE] = goes_to_record("abc123def456")
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Doyle"}})
    c.user_message("save it")
    r = await save(c, "save it")
    refused(r, d, "not read back yet")
    assert r["result"]["values"] == {"name": "Doyle"}      # the refusal says what to ask about
    refused(await save(c, "save it"), d, "has not answered yet")
    c.user_message("yes")
    r = await save(c, "yes")
    assert r["ok"] and r["result"]["saved"] is True and d.clicked(SAVE), r


async def test_a_changed_form_is_asked_about_again_by_the_refusal_itself():
    c, d = await read_to_the_user()
    c.user_message("Marc with a c")
    await call(c, "fill_fields", {"values": {"firstName": "Marc"}})
    r = await save(c, "Marc with a c")
    refused(r, d, "changed since the read-back (firstName)")
    assert r["result"]["values"] == {"name": "Marc Doyle"}
    c.user_message("yes")
    assert (await save(c, "yes"))["result"]["saved"] is True


async def test_no_save_before_the_user_answers_the_read_back():
    c, d = await read_to_the_user()                       # the model reads back and saves at once
    refused(await save(c, "that's all, save it"), d, "has not answered yet")


@pytest.mark.parametrize("answer", [
    "Yes.", "Yes, save it.", "Sure, go ahead, quickly, it's all correct",
    "Yep, just save", "I know, that's correct now",
])
async def test_an_answer_that_holds_nothing_saves(answer):
    c, d = await read_to_the_user()
    c.user_message(answer)
    r = await save(c, answer)
    assert r["ok"] and r["result"]["saved"] is True and d.clicked(SAVE), r


@pytest.mark.parametrize("answer", [
    "Hold on a second.", "Also the email", "No, Mark with a k, don't mix it up.", "That's wrong.",
    "It's Marc with a c. Save it.", "Please do not save it", "Don't!", "Never mind", "Cancel that",
    "Nope", "Not now", "Hang on", "Let me think", "Go ahead, don't read it, just save",
])
async def test_waiting_or_asking_for_something_else_holds_the_save(answer):
    c, d = await read_to_the_user()
    c.user_message(answer)
    refused(await save(c, answer), d, "do that first")


async def test_a_stop_word_in_either_the_transcript_or_the_quote_holds_the_save():
    c, d = await read_to_the_user()
    c.user_message("hold on")
    refused(await save(c, "yes"), d, "do that first")      # the model misquotes
    c.user_message("yes")
    refused(await save(c, "wait"), d, "do that first")     # the transcription missed it


async def test_a_call_from_an_older_response_cannot_act_on_a_message_still_being_spoken():
    c, d = await read_to_the_user()
    older = c.model_response_started()                     # still reading back...
    c.user_turn_started()
    c.user_text("Yes")                                     # ...while the user begins "Yes... wait"
    r = await call(c, "save", {"user_said": "Yes"}, answers=older)
    refused(r, d, "still speaking or has not been answered")
    assert (await save(c, "Yes"))["result"]["saved"] is True    # a response to the finished message


async def test_create_from_an_older_response_is_refused_even_for_declined_matches():
    c, d = await saved_into_the_dialog()
    c.session.task.duplicates.other = {"m1"}
    older = c.model_response_started()
    c.user_message("wait")
    r = await call(c, "answer_dialog", {"button": "Create"}, answers=older)
    assert r["ok"] is False and "still speaking" in r["error"] and not create_pressed(d)


async def test_an_unheard_answer_is_not_an_answer():
    c, d = await read_to_the_user()
    c.user_turn_started()                                  # speech began, no transcript yet
    refused(await save(c, "yes"), d, "did not hear")
    c.user_text("Yes, ")
    c.user_text("save it.")                                # it arrives in pieces
    assert (await save(c, "yes"))["result"]["saved"] is True


async def test_a_change_after_the_read_back_needs_a_new_one():
    c, d = await read_to_the_user({"firstName": "Jon", "lastName": "Doyle"})
    c.user_message("make it John")
    await call(c, "fill_fields", {"values": {"firstName": "John"}})
    c.user_message("yes")
    refused(await save(c), d, "changed since the read-back (firstName)")


async def test_a_hand_edit_after_the_read_back_needs_a_new_one():
    c, d = await read_to_the_user()
    d.form["email"] = "typed@by.hand"
    c.user_message("yes")
    refused(await save(c), d, "email")


async def test_a_refusal_holds_until_the_values_are_read_back_again():
    c, d = await read_to_the_user()
    c.user_message("wait, the last name is wrong")         # the model does not call save here
    c.user_message("okay")
    r = await save(c, "okay")
    refused(r, d, "since the read-back")
    assert r["result"]["values"] == {"name": "Mark Doyle"}  # the refusal is the new read-back
    refused(await save(c, "okay"), d, "has not answered yet")
    c.user_message("ok, yes, save")
    assert (await save(c, "ok, yes, save"))["result"]["saved"] is True


async def test_a_question_with_a_negation_does_not_block_the_save_for_good():
    c, d = await read_to_the_user()                        # live: the model answered, but read nothing back
    c.user_message("Hey, wait. Is everything fine? Account is not assigned.")
    c.user_message("Yes, continue to save it.")
    refused(await save(c, "yes"), d, "since the read-back")
    c.user_message("Yes, everything's fine.")
    assert (await save(c, "Yes, everything's fine."))["result"]["saved"] is True


async def test_a_new_objection_to_the_second_read_back_holds_again():
    c, d = await read_to_the_user()
    c.user_message("wait")
    c.user_message("okay")
    refused(await save(c, "okay"), d, "since the read-back")
    c.user_message("no, that's wrong")
    refused(await save(c, "no, that's wrong"), d, "do that first")
    c.user_message("okay")
    refused(await save(c, "okay"), d, "since the read-back")


async def test_read_back_says_what_to_point_out():
    d = FakeDriver()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"lastName": "Doyle", "phone": "617 555 0142"}})
    d.form["phone"] = "+1 617-555-0142"                          # the CRM added the country code
    r = await call(c, "read_screen")
    assert r["task"]["warnings"][0]["code"] == "country_code_unconfirmed"
    r = await read_back(c)
    assert "country code" in r["result"]["check"]["phone"] and not r["task"]["warnings"]


async def test_the_next_hint_walks_through_the_gate():
    c, _ = await read_to_the_user()
    assert "wait for the user's answer" in (await call(c, "read_screen"))["task"]["next"]
    c.user_message("yes")
    assert "call save with their words" in (await call(c, "read_screen"))["task"]["next"]


# -- what is read back ----------------------------------------------------------

def test_email_in_parts_and_spelled_names():
    assert readback.spoken_email("n.nguyen_19-87@example.com") == \
        "n dot nguyen underscore 19 dash 87 at example dot com"
    assert readback.spelled("O'Connor") == "O-apostrophe-C-O-N-N-O-R"


async def test_a_corrected_name_is_spelled_and_a_first_entry_is_not():
    c, _ = await read_to_the_user({"firstName": "Mark", "lastName": "Doyle", "email": "mark@example.com"})
    first = (await read_back(c))["result"]
    assert first["values"] == {"name": "Mark Doyle", "email": "mark@example.com"}   # as on the page
    assert first["say_as"] == {"email": "mark at example dot com"}
    await call(c, "fill_fields", {"values": {"firstName": "Marc"}})
    again = (await read_back(c))["result"]
    assert again["values"]["name"] == "Marc Doyle"
    assert again["say_as"]["firstName"] == "M-A-R-C" and "lastName" not in again["say_as"]


async def test_a_correction_of_a_saved_contact_reads_only_the_change_and_the_name():
    d = FakeDriver(screen={"view": "contact_record", "hash": "#Contact/view/abc123def456", "editing": False},
                   form={"firstName": "John", "lastName": "Smith", "email": "j@x.com", "city": "Cork"})
    d.on_click[EDIT] = lambda d: d.screen.update(editing=True)
    c = ctx_on(d)
    await call(c, "edit_current_contact")
    r = await read_back(c)
    assert r["ok"] is False and "nothing has been changed" in r["error"]
    await call(c, "fill_fields", {"values": {"email": "john@x.com", "city": ""}})
    r = (await read_back(c))["result"]
    assert r["values"] == {"name": "John Smith", "email": "john@x.com", "city": ""}
    assert r["say_as"] == {"email": "john at x dot com", "city": "removed"}


# -- 'Create' in the duplicate dialog -------------------------------------------

MATCH = ("m1", "Ihor Jackson", "", "")


def with_dialog():
    d = FakeDriver()
    d.on_click[SAVE] = lambda d: d.screen.update(dialog=dup_dialog(MATCH))

    def pressed(d):
        d.screen.update(dialog=None)
        goes_to_record("new123456789")(d)
    d.on_click[".modal"] = pressed
    return d


async def saved_into_the_dialog():
    d = with_dialog()
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"firstName": "Ihor", "lastName": "Jackson"}})
    await read_back(c)
    c.user_message("yes")
    await save(c)
    return c, d


def create_pressed(d):
    return any(a[0] == "click" and ".modal" in a[1] for a in d.actions)


async def test_create_needs_an_answer_about_the_dialog():
    c, d = await saved_into_the_dialog()
    r = await create(c)
    assert r["ok"] is False and "wait for their answer" in r["error"] and not create_pressed(d)
    c.user_message("hold on")
    r = await create(c)
    assert r["ok"] is False and "do that first" in r["error"] and not create_pressed(d)
    c.user_message("create it")
    assert (await create(c))["ok"] and create_pressed(d)


async def test_a_declined_duplicate_is_created_by_save_without_asking_again():
    c, d = await saved_into_the_dialog()
    d.on_click['tr[data-id="m1"]'] = lambda d: d.screen.update(
        dialog=None, view="contact_record", hash="#Contact/view/m1", editing=False, shown={})
    c.user_message("let's look")
    await call(c, "open_match", {"record_id": "m1"})
    c.user_message("no, someone else")
    d.screen.update(view="contact_create", hash="#Contact/create", editing=True, shown=None)
    await call(c, "restore_draft")
    await read_back(c)
    c.user_message("save it")
    r = await save(c, "save it")                           # the same warning comes back
    assert r["ok"] and r["result"]["saved"] is True and create_pressed(d), r
    assert r["result"]["created_over_duplicate"] == ["m1"]
    assert r["screen"].get("dialog") is None and r["task"]["stage"] == "done"     # the model sees no dialog
    assert not r["task"]["warnings"]


async def test_a_new_match_next_to_a_declined_one_is_asked_about_and_only_it_is_named():
    d = with_dialog()
    d.on_click[SAVE] = lambda d: d.screen.update(dialog=dup_dialog(MATCH, ("m2", "Ihor Jackson", "Acme", "")))
    c = ctx_on(d)
    await call(c, "start_new_contact")
    await call(c, "fill_fields", {"values": {"firstName": "Ihor", "lastName": "Jackson"}})
    c.session.task.duplicates.other = {"m1"}
    await read_back(c)
    c.user_message("save it")
    r = await save(c, "save it")
    assert r["result"]["saved"] is False and not create_pressed(d)
    warning = r["task"]["warnings"][0]["say"]
    assert "Acme" in warning and "2 similar" not in warning


async def test_what_was_declined_does_not_carry_to_the_next_contact():
    c, _ = await saved_into_the_dialog()
    c.session.task.duplicates.other = {"m1"}
    c.session.start(Task(c.session.maps, "create_contact"))
    assert c.session.task.duplicates.other == set()


def test_only_whole_words_are_stop_words():
    assert readback.objection(["I know it now"], STOP) is None
    assert readback.objection(["No."], STOP) == "no"
    assert readback.objection(["Don’t save"], STOP) == "don't"
    assert readback.objection(["Notice it"], STOP) is None
