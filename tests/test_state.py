"""The session, the task, checks and the summary the model sees. Pure Python, no browser."""

import pytest

from app import checks, maps
from app.checks import Situation, duplicate_status
from app.state import Session, Snapshot, Task

ON_FORM = {"view": "contact_create", "editing": True}


def summary(s: Session, screen: dict) -> dict:
    """What tools.call does: the summary is sent, then what it said is remembered."""
    view, marks = checks.summary(s, screen)
    s.apply(marks)
    return view


def new_session(workflow: str = "create_contact", **values) -> Session:
    s = Session(maps.default())
    s.start(Task(s.maps, workflow))
    for name, value in values.items():
        s.task.set_by_user(name, value, s.user_turn)
    return s


def codes(s: Session, screen: dict | None = None) -> list[str]:
    return [w["code"] for w in checks.run_checks(s, screen or {})]


def read_back(s: Session) -> None:
    s.task.readback = Snapshot(s.task.values(), s.user_turn)


def test_missing_follows_the_process_map():
    s = new_session()
    assert s.task.missing() == {"required": ["lastName"], "recommended": ["firstName", "email", "address"]}
    s.task.set_by_user("city", "Dublin")                      # any part of the address counts
    assert "address" not in s.task.missing()["recommended"]


def test_stages_from_collecting_to_done():
    s = new_session()
    assert s.task.stage == "collecting"
    s.task.set_by_user("lastName", "Smith")
    assert s.task.stage == "ready"
    s.task.save = "pending"
    assert s.task.stage == "saving" and "never press Save again" in summary(s, {})["next"]
    s.note_saved({"record_id": "abc123", "shown": {"name": "Smith"}})
    assert s.task.stage == "done" and s.last_record == {"id": "abc123", "name": "Smith"}


def test_a_new_task_remembers_nothing_of_the_old_one():
    s = new_session(lastName="Smith")
    s.task.offered.add("email")
    s.note_saved({"hash": "#Contact/view/abc123"})
    s.start(Task(s.maps, "create_contact"))
    assert not s.task.values() and not s.task.offered and s.task.saved_record is None
    assert s.last_record["id"] == "abc123"                     # the conversation remembers


def test_a_correction_starts_from_the_saved_values():
    s = Session(maps.default())
    s.start(Task.from_record(s.maps, {"firstName": "John", "lastName": "Brennan", "city": ""}))
    assert s.task.workflow == "correct_contact" and s.task.stage == "collecting"    # nothing to save
    assert {n: (f.source, f.edits) for n, f in s.task.fields.items()} == {
        "firstName": ("record", 0), "lastName": ("record", 0)}
    assert summary(s, {})["next"].startswith("nothing has been changed yet")


def test_a_task_set_aside_comes_back_with_what_it_remembers():
    s = new_session(lastName="Smith")
    s.task.offered.add("email")
    task = s.task
    s.park(["m1"])
    assert s.task is None and s.draft is task
    assert s.restore() is task and s.draft is None
    assert task.values() == {"lastName": "Smith"} and task.offered == {"email"}
    assert task.duplicates.other == {"m1"}


def test_a_change_to_a_saved_contact_is_read_back_at_once():
    s = Session(maps.default())
    s.start(Task.from_record(s.maps, {"firstName": "Jon", "lastName": "Brennan"}))
    s.task.set_by_user("firstName", "John", s.user_turn)
    out = summary(s, {})
    assert out["stage"] == "ready" and "not yet approved: firstName" in out["next"]


def test_a_read_back_holds_until_a_value_changes():
    s = new_session(firstName="Jon", lastName="Smith")
    s.task.offered.update({"email", "address"})
    read_back(s)
    assert "wait for the user's answer" in summary(s, {})["next"]
    s.new_user_turn()
    assert "call save with their words" in summary(s, {})["next"]
    s.task.set_by_user("firstName", "John", s.user_turn, spelled=True)    # corrected by letters
    assert not s.task.readback_matches()
    assert "wait until the user" in summary(s, {})["next"]
    s.task.set_by_user("firstName", "", s.user_turn)           # a cleared value is a change too
    read_back(s)
    s.task.set_by_user("firstName", "John", s.user_turn)
    assert not s.task.readback_matches()


def test_a_flag_is_a_warning_until_it_has_been_read_back():
    s = new_session(lastName="Smith", phone="617 555 0142")
    s.observe({**ON_FORM, "form": {"lastName": "Smith", "phone": "+1 617-555-0142"}})
    assert s.task.fields["phone"].value == "+1 617-555-0142"
    assert "country_code_unconfirmed" in codes(s)
    read_back(s)
    assert codes(s) == []
    s.task.set_by_user("lastName", "Smyth", s.user_turn)       # changed after the read-back: warn again
    assert "country_code_unconfirmed" in codes(s)


def test_crm_reformatting_alone_is_not_a_change():
    s = new_session(lastName="Smith", phone="+1 617 555 0142")
    s.task.observe_form({"lastName": "Smith", "phone": "+1 617-555-0142"})
    assert codes(s) == []
    f = s.task.fields["phone"]
    assert f.value == "+1 617-555-0142" and f.source == "user"


def test_manual_edit_on_the_form_is_noticed():
    s = new_session(lastName="Smith")
    s.task.observe_form({"lastName": "Smyth"})                # the user fixed it by hand
    f = s.task.fields["lastName"]
    assert (f.value, f.source) == ("Smyth", "screen")
    assert "changed_on_screen" in codes(s)


def test_a_field_filled_by_hand_is_taken_without_a_warning():
    s = new_session(lastName="Smith")
    s.task.observe_form({"lastName": "Smith", "city": "Cork"})
    assert s.task.fields["city"].value == "Cork" and s.task.fields["city"].source == "screen"
    assert codes(s) == []


def test_crm_validation_error_becomes_a_warning():
    s = new_session(lastName="Smith", email="not-an-email")
    w = checks.run_checks(s, {"errors": ["emailAddress"], "messages": ["Email is invalid"]})
    assert w == [{"code": "crm_rejected", "field": "email", "say": "the CRM rejected it: Email is invalid"}]


def test_duplicate_dialog_becomes_a_warning_and_comes_first_in_next():
    s = new_session(lastName="Smith")
    screen = {"dialog": {"text": "The record you are creating might already exist", "buttons": ["Create", "Cancel"]}}
    assert "duplicate_warning" in codes(s, screen)
    assert summary(s, screen)["next"].startswith("deal with the warnings first")


def test_the_duplicate_question_has_one_answer_for_everyone_who_asks():
    s = new_session(lastName="Smith")
    task, listed = s.task, {"matches": [{"id": "m1"}, {"id": "m2"}]}
    assert duplicate_status(task, None) == ("none", [])
    assert duplicate_status(task, listed) == ("ask", listed["matches"])
    task.duplicates.other = {"m1"}
    assert duplicate_status(task, listed) == ("ask", [{"id": "m2"}])
    task.duplicates.other = {"m1", "m2"}
    assert duplicate_status(task, listed) == ("all_other", [])
    assert duplicate_status(None, listed)[0] == "ask"                  # nobody has said anything
    assert duplicate_status(task, {"matches": []})[0] == "ask"


def test_a_cancelled_duplicate_holds_while_the_values_are_the_same():
    s = new_session(lastName="Smith")
    s.task.duplicates.cancelled_at = Snapshot(s.task.values(), s.user_turn)
    assert duplicate_status(s.task, None)[0] == "cancelled"
    s.task.set_by_user("lastName", "Smith")                            # typed again, the same
    hint = summary(s, {})["next"]
    assert "Unless the user already said" in hint and "nothing was created" in hint
    for option in ("keep editing", "find_contact", "cancel_form"):
        assert option in hint
    s.task.set_by_user("firstName", "Ann")
    assert duplicate_status(s.task, None)[0] == "none"
    s.task.set_by_user("firstName", "")                                # and back
    assert duplicate_status(s.task, None)[0] == "cancelled"


def test_recommended_fields_are_offered_once():
    s = new_session(lastName="Smith")
    first = summary(s, {})["next"]
    assert first.startswith("offer once") and "email" in first
    second = summary(s, {})
    assert second["missing"]["recommended"] == ["firstName", "email", "address"]   # still shown
    assert not second["next"].startswith("offer")                                  # but not pushed again


def test_asking_for_the_summary_twice_gives_the_same_and_changes_nothing():
    s = new_session(lastName="Smith")
    first = checks.summary(s, {})
    assert checks.summary(s, {}) == first and not s.task.offered
    assert first[1].offered == ("firstName", "email", "address")
    s = Session(maps.default())
    s.see({"view": "contact_create"})
    first = checks.summary(s, {})
    assert checks.summary(s, {}) == first and not s.invited
    assert first[1].invited == "create_contact"


def test_every_situation_has_a_hint():
    assert set(checks.HINTS) == set(Situation)


def test_summary_shape():
    s = new_session(lastName="Smith", phone="617 555 0142")
    s.task.observe_form({"lastName": "Smith", "phone": "+1 617-555-0142"})
    out = summary(s, {})
    assert out["workflow"] == "create_contact" and out["stage"] == "ready"
    assert out["fields"]["phone"] == {"value": "+1 617-555-0142", "flags": ["country_code_unconfirmed"]}
    assert out["warnings"][0]["code"] == "country_code_unconfirmed"


@pytest.fixture
def extra_check():
    @checks.check
    def no_example_emails(session, screen):
        email = session.task.fields.get("email")
        return [{"code": "example_email", "field": "email", "say": "looks like a placeholder"}] \
            if email and email.value.endswith("@example.com") else []
    yield
    checks.CHECKS.remove(no_example_emails)


def test_a_new_check_plugs_in_without_touching_the_core(extra_check):
    s = new_session(lastName="Smith", email="x@example.com")
    assert "example_email" in codes(s)


def test_offer_rides_along_with_a_warning_so_it_comes_before_the_yes():
    s = new_session(lastName="Smith", phone="617 555 0142")
    s.task.observe_form({"lastName": "Smith", "phone": "+1 617-555-0142"})
    nxt = summary(s, {})["next"]
    assert nxt.startswith("deal with the warnings first") and "offer once" in nxt and "email" in nxt


def test_a_correction_does_not_push_recommended_fields():
    s = new_session("correct_contact", lastName="Smith")
    assert not summary(s, {})["next"].startswith("offer")


def test_a_saveable_form_waits_for_the_user_to_ask():
    s = new_session(lastName="Novak")
    s.task.offered.update({"firstName", "email", "address"})     # already offered once
    nxt = summary(s, {})["next"]
    assert "wait until the user" in nxt and nxt.startswith("say in a few words")


def test_a_missing_required_value_is_asked_for_and_never_made_up():
    s = new_session(firstName="Michael")
    hint = summary(s, {})["next"]
    assert hint.startswith("ask for lastName")
    assert "offer `Unknown`" in hint and "Description" in hint and "never make up a value" in hint
