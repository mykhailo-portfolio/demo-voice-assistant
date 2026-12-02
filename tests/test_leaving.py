"""One table binds every hint about a task to its screen."""

import pytest

from app import checks, maps
from app.checks import RULES, Situation, summary
from app.state import PENDING, Session, Snapshot, Task

FORM = {"view": "contact_create", "hash": "#Contact/create", "editing": True}
HOME = {"view": "home", "hash": "#"}
RECORD = {"view": "contact_record", "hash": "#Contact/view/abc123"}

NO_TASK_SITUATIONS = {Situation.LEFT, Situation.NO_TASK, Situation.IDEA_DECLINED, Situation.IDEA_INVITED,
                      Situation.IDEA_INVITE}


def on_form(values: dict) -> dict:
    return {**FORM, "form": values}


def in_situation(wanted: Situation) -> tuple[Session, dict]:
    """A session with a task in this situation, and the screen the situation is on."""
    s = Session(maps.default())
    workflow = "create_contact"
    if wanted in (Situation.READY_AFTER_CHANGE, Situation.READY_UNCHANGED):
        task = s.start(Task.from_record(s.maps, {"lastName": "Doyle"}, "abc123"))
        screen = {"view": "contact_record", "hash": "#Contact/view/abc123", "editing": True}
    else:
        task, screen = s.start(Task(s.maps, workflow)), dict(FORM)
    if wanted is Situation.READY_AFTER_CHANGE:
        task.set_by_user("email", "d@x.com")
    elif wanted not in (Situation.MISSING_REQUIRED, Situation.READY_UNCHANGED):
        task.set_by_user("lastName", "Doyle")
    if wanted is Situation.MISSING_REQUIRED:
        task.set_by_user("email", "d@x.com")
    if wanted is Situation.WARNING:
        task.fields["lastName"].flags.add("changed_on_screen")
    if wanted in (Situation.READBACK_WAITING, Situation.READBACK_ANSWERED):
        task.readback = Snapshot(task.values(), s.user_turn)
    if wanted is Situation.READBACK_ANSWERED:
        s.new_user_turn()
    if wanted is Situation.DUPLICATE_CANCELLED:
        task.duplicates.cancelled_at = Snapshot(task.values(), s.user_turn)
    if wanted is Situation.SAVING:
        task.save = PENDING
    if wanted is Situation.DONE:
        task.save, screen = {"id": "abc123", "name": "Doyle"}, dict(RECORD)
    return s, screen


def look(s: Session, screen: dict) -> str:
    """A tool result on this screen: observed, summarised, remembered. Returns `next`."""
    checks.observe(s, screen)
    out, marks = summary(s, screen)
    s.apply(marks)
    return out["next"]


TASK_SITUATIONS = [x for x in RULES if x is not Situation.DRAFT_DECIDING]


def test_every_situation_about_a_task_has_its_rule():
    assert set(RULES) == set(Situation) - NO_TASK_SITUATIONS


@pytest.mark.parametrize("wanted", TASK_SITUATIONS, ids=lambda x: x.name)
def test_away_from_its_screen_a_hint_gives_way_to_the_screens_own(wanted):
    s, screen = in_situation(wanted)
    assert checks.situation(s, screen, checks.run_checks(s, screen)) is wanted
    first = look(s, HOME)
    assert s.task is None
    on_leave = RULES[wanted].on_leave
    if on_leave == "unsaved":
        assert first.startswith("the form with unsaved changes was left") and s.draft
    elif on_leave == "save_unknown":
        assert first.startswith("Save was pressed but its result was not seen") and not s.draft
    else:
        assert first == "answer the user; there is no task" and not s.draft
    assert look(s, HOME) == "answer the user; there is no task"        # once, and no more


def test_leaving_with_nothing_entered_says_nothing():
    s = Session(maps.default())
    s.start(Task(s.maps, "create_contact"))
    assert look(s, HOME) == "answer the user; there is no task" and not s.draft


def test_back_on_the_form_with_its_entries_the_forms_hints_return():
    s, _ = in_situation(Situation.READY_WHEN_ASKED)
    look(s, HOME)
    assert "the form can be saved now" in look(s, on_form({"lastName": "Doyle"}))
    assert s.task and not s.draft


def test_a_save_seen_late_is_a_save_not_a_loss():
    s, _ = in_situation(Situation.SAVING)
    assert look(s, {**RECORD, "shown": {"name": "Doyle"}}).startswith("tell the user it is saved")


def test_a_page_turning_into_the_new_record_is_not_a_form_left():
    s, _ = in_situation(Situation.SAVING)
    turning = {**RECORD, "editing": True, "form": {"lastName": "Doyle"}}      # seen on the stand
    assert look(s, turning).startswith("Save has no result yet") and s.task
    assert look(s, RECORD).startswith("tell the user it is saved")


@pytest.mark.parametrize("end", ["new task", "cancel"])
def test_a_new_task_or_cancel_removes_the_draft_and_what_was_to_be_said(end):
    s, _ = in_situation(Situation.READY_WHEN_ASKED)
    checks.observe(s, HOME)                                             # left, not yet said
    s.start(Task(s.maps, "create_contact")) if end == "new task" else s.cancel()
    assert s.draft is None and s.left is None


def looking_at_a_match() -> Session:
    s, _ = in_situation(Situation.READY_WHEN_ASKED)
    s.park(["abc123"])
    s.last_record = {"id": "abc123", "name": "Doyle"}
    assert "if it is the same person" in look(s, RECORD)
    return s


@pytest.mark.parametrize("screen", [HOME, on_form({}), {"view": "contact_list", "hash": "#Contact"}],
                         ids=["home", "a new form", "the list"])
def test_leaving_a_match_without_deciding_is_mentioned_once(screen):
    s = looking_at_a_match()
    assert "the new one is not saved" in look(s, screen) and s.draft
    assert "not saved" not in look(s, screen)


def test_coming_back_later_is_not_an_answer_about_the_match():
    s = looking_at_a_match()
    look(s, HOME)
    assert s.restore().duplicates.other == set()


def test_going_back_from_the_match_says_it_is_someone_else():
    assert looking_at_a_match().restore().duplicates.other == {"abc123"}
