"""Checks: small functions "session + screen -> warnings", and the task summary.

A new micro-mechanic is a new check here, not a new paragraph in the prompt.
Register with @check; each returns a list of warnings:
    {"code": "...", "field": "...", "say": "plain words for the model"}

The summary goes into every tool result, so the model always sees the same
picture: workflow, stage, fields, what is missing, warnings and a `next` hint.
`next` is a hint, not an order: the user may lead elsewhere.

A hint about a task is good only on the screen it is about. RULES says for each
situation where it lives and what to say, once, if that screen is left.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto

from app.espo import compare_form
from app.state import Field, Session, Task, screen_name

Check = Callable[[Session, dict], list[dict]]
CHECKS: list[Check] = []

# EspoCRM cell names on screen -> our field names
SCREEN_FIELD = {"name": "lastName", "emailAddress": "email", "phoneNumber": "phone", "accounts": "account"}


def check(fn: Check) -> Check:
    CHECKS.append(fn)
    return fn


def run_checks(session: Session, screen: dict) -> list[dict]:
    return [w for fn in CHECKS for w in fn(session, screen)]


# ---------------------------------------------------------------------------
# built-in checks
# ---------------------------------------------------------------------------

FLAG_SAY = {
    "country_code_unconfirmed": "the CRM added a country code the user has not confirmed; ask which country",
    "changed_on_screen": "this value changed on the form (edited by hand or by the CRM); confirm it with the user",
    "spell_it": "ask the user to spell it letter by letter, then type exactly those letters",
    "unlikely_date": "this birthday is in the future or over 120 years ago: unless the user already confirmed "
                     "it, ask whether it is right (if they confirm, keep it)",
}


@check
def field_flags(session: Session, screen: dict) -> list[dict]:
    task = session.task
    if task and task.readback_matches():        # the read-back already carried them to the user
        return []
    fields = task.fields if task else {}
    return [{"code": flag, "field": name, "say": FLAG_SAY[flag]}
            for name, f in fields.items() for flag in sorted(f.flags) if flag in FLAG_SAY]


@check
def crm_rejected(session: Session, screen: dict) -> list[dict]:
    errors = screen.get("errors") or []
    if not errors:
        return []
    detail = "; ".join(screen.get("messages") or []) or "the field is marked as invalid"
    return [{"code": "crm_rejected", "field": SCREEN_FIELD.get(e, e), "say": f"the CRM rejected it: {detail}"}
            for e in errors]


def duplicate_status(task: Task | None, dialog: dict | None) -> tuple[str, list[dict]]:
    """Where the duplicate question stands, and the matches still to ask about.

    With the CRM's dialog open (`dialog` is not None):
      "all_other" - every listed record was already called someone else;
      "ask"       - the user has to decide, about the matches returned.
    Without it:
      "cancelled" - the user cancelled it, and the values are still the same;
      "none"      - there is nothing to decide.
    """
    if dialog is None:
        cancelled = task.duplicates.cancelled_at if task else None
        if cancelled and not compare_form(cancelled.values, task.values()):
            return "cancelled", []
        return "none", []
    listed = dialog.get("matches") or []
    other = task.duplicates.other if task else set()
    new = [m for m in listed if m["id"] not in other]
    if listed and not new:
        return "all_other", []
    return "ask", new


# Offered aloud: open, create anyway, back to the form. Dropping the contact is not offered:
# the user says so if they want it, and then one tool does it from where we are.
_DROP = "If the user wants to drop the new contact altogether, cancel_form closes the dialog and the form"


@check
def duplicate_warning(session: Session, screen: dict) -> list[dict]:
    dialog = screen.get("dialog")
    if not session.maps.is_duplicate_dialog(dialog):
        return []
    status, matches = duplicate_status(session.task, dialog)
    if status == "all_other":                    # asked about by hand: name them all again
        matches = dialog["matches"]
    if len(matches) <= 1:
        who = f"an existing contact, {_describe_match(matches[0])}" if matches else "a similar contact"
        return [{"code": "duplicate_warning", "field": None,
                 "say": f"the CRM found {who}; tell the user softly and offer to open it (open_match) to see if "
                        f"it is the same person, to create anyway, or to go back to the form and change something "
                        f"(answer_dialog Cancel). {_DROP}"}]
    rows = "; ".join(f"{i + 1}) {_describe_match(m)}" for i, m in enumerate(matches))
    return [{"code": "duplicate_warning", "field": None, "matches": _match_differences(session.task, matches),
             "say": f"the CRM found {len(matches)} similar contacts: {rows}. Tell the user how they differ "
                    f"(see matches) and ask which one to open, to create anyway, or to go back to the form and "
                    f"change something (answer_dialog Cancel). {_DROP}"}]


def _describe_match(m: dict) -> str:
    """The record the CRM found, saying whose details these are: they are not the user's."""
    theirs = ", ".join(f"{k} {m[k]}" for k in ("account", "email") if m.get(k))
    return f"{m.get('name')}" + (f" (that existing record has: {theirs})" if theirs else "")


# A phone without its country code: the code is required until it has been asked about. The
# warning says so; read_back holds once for it, and that releases it, so a refusal is possible.
COUNTRY_ASK = ("the phone has no country code: ask which country it is from, unless the user already answered "
               "or declined (a refusal is fine); with an answer, write the number with the code, "
               "e.g. +353 87 555 0142")
COUNTRY_READBACK = ("the phone has no country code: if the user has not answered about it yet, ask which country "
                    "(a refusal is fine); if they declined, call read_back again")


def country_unasked(task: Task | None) -> bool:
    return bool(task) and not task.country_asked and _phone_without_country(task)         and task.maps.workflow(task.workflow).get("recommended_policy") == "offer_once"


@check
def phone_country(session: Session, screen: dict) -> list[dict]:
    if not country_unasked(session.task):
        return []
    return [{"code": "phone_country", "field": "phone", "say": COUNTRY_ASK}]


def _match_differences(task: Task | None, matches: list[dict]) -> list[dict]:
    """For each listed match: what differs from the values on the form (only what the dialog shows)."""
    fields = task.fields if task else {}
    mine = {"account": fields.get("account"), "email": fields.get("email")}
    my_name = " ".join(fields[n].value for n in ("firstName", "lastName") if n in fields and fields[n].value)
    out = []
    for m in matches:
        diff = {}
        if my_name and m.get("name") and m["name"].lower() != my_name.lower():
            diff["name"] = {"listed": m["name"], "on_form": my_name}
        for key in ("account", "email"):
            have = mine[key].value if mine[key] else ""
            if m.get(key) and have and m[key].lower() != have.lower():
                diff[key] = {"listed": m[key], "on_form": have}
            elif m.get(key) and not have:
                diff[key] = {"listed": m[key], "on_form": ""}
        out.append({"id": m["id"], "name": m["name"], "differs": diff})
    return out


# ---------------------------------------------------------------------------
# summary
# ---------------------------------------------------------------------------

class Situation(Enum):
    """What is going on, in the order of precedence."""
    # no task
    LEFT = auto()                  # the first look after a task's screen was left
    DRAFT_DECIDING = auto()        # a found contact is open next to a set-aside draft
    NO_TASK = auto()
    IDEA_DECLINED = auto()
    IDEA_INVITED = auto()
    IDEA_INVITE = auto()
    # a task
    DONE = auto()
    SAVING = auto()
    DUPLICATE_CANCELLED = auto()
    WARNING = auto()
    MISSING_REQUIRED = auto()
    READBACK_ANSWERED = auto()
    READBACK_WAITING = auto()
    READY_UNCHANGED = auto()
    READY_WHEN_ASKED = auto()      # ready, by the workflow's `readback` policy
    READY_AFTER_CHANGE = auto()


# The `next` hint of each situation.
HINTS: dict[Situation, str] = {
    Situation.DRAFT_DECIDING: (
        "say in a few words what tells this person apart (one or two of: company, city, email, phone from the "
        "screen), then ask if it is the same person; a draft is kept from the form we left: if the same, nothing "
        "is created (new details can be added here), if not, restore_draft"),
    Situation.LEFT: "{left}",
    Situation.NO_TASK: "answer the user; there is no task",
    Situation.IDEA_DECLINED: "the user is just looking: answer the question, no invitations",
    Situation.IDEA_INVITED: (
        "answer the question; you already invited once, do not repeat it unless the user moves toward it "
        "(asks what is required, how to save, gives data)"),
    Situation.IDEA_INVITE: 'answer the question; you may end with one short invitation, once: "{invite}"',
    Situation.DONE: "tell the user it is saved and mention one or two values from the contact page",
    Situation.SAVING: "Save has no result yet: read the screen before anything else; never press Save again",
    Situation.DUPLICATE_CANCELLED: (
        "the duplicate dialog is closed and nothing was created; the form is still open. Unless the user "
        "already said which, ask one short question: keep editing this contact, open the existing one "
        "(find_contact), or drop the new contact (cancel_form); do not save again unless the user changes "
        "something"),
    Situation.WARNING: "deal with the warnings first: {warning}",
    Situation.MISSING_REQUIRED: (
        "ask for {missing}; if the user does not know it or says to put anything, offer `Unknown` and a short "
        "note in Description why (e.g. last name not known when the contact was created); never make up a value"),
    Situation.READBACK_ANSWERED: (
        "if the user agreed to what you read back, call save with their words; if they asked for something "
        "else, do that first"),
    Situation.READBACK_WAITING: "say the read-back, wait for the user's answer, then call save with their words",
    Situation.READY_UNCHANGED: "nothing has been changed yet: ask the user what to change",
    # The end of the task is the user's: the form can be saved, but the agent waits to be asked.
    Situation.READY_WHEN_ASKED: (
        "say in a few words only what you just entered; the form can be saved now: wait until the user says "
        "that's all or asks to save, then call read_back and say it"),
    Situation.READY_AFTER_CHANGE: (
        "call read_back and say it (not yet approved: {changed}), then wait for the answer before save"),
}
# Recommended fields are offered along with these hints, once.
OFFER_BEFORE = {Situation.READY_WHEN_ASKED: "offer once (a refusal is fine): {offer}; "}
OFFER_AFTER = {Situation.WARNING: "; in the same turn offer once (a refusal is fine): {offer}"}


@dataclass(frozen=True)
class Rule:
    screens: frozenset[str]        # the screens (as the app map names them) the situation lives on
    on_leave: str | None = None    # the LEAVE_HINTS entry to say once after leaving them


_FORM = frozenset({"contact_create", "contact_record_edit"})
_RECORD = frozenset({"contact_record"})

# One line per situation that is about a screen: a new situation is a new line here. Within
# these screens the screen must also be the task's own: its form, the record it saved.
# While a save has no result any form will do: the address turns to the new record's
# before the page does.
RULES: dict[Situation, Rule] = {
    Situation.MISSING_REQUIRED: Rule(_FORM, "unsaved"),
    Situation.WARNING: Rule(_FORM, "unsaved"),
    Situation.READY_WHEN_ASKED: Rule(_FORM, "unsaved"),
    Situation.READY_AFTER_CHANGE: Rule(_FORM, "unsaved"),
    Situation.READBACK_WAITING: Rule(_FORM, "unsaved"),
    Situation.READBACK_ANSWERED: Rule(_FORM, "unsaved"),
    Situation.DUPLICATE_CANCELLED: Rule(_FORM, "unsaved"),
    Situation.SAVING: Rule(_FORM, "save_unknown"),
    Situation.READY_UNCHANGED: Rule(_FORM),                 # nothing entered
    Situation.DONE: Rule(_RECORD),                          # the saved record
    Situation.DRAFT_DECIDING: Rule(_RECORD, "undecided"),     # a match from the dialog
}

LEAVE_HINTS: dict[str, str] = {
    "unsaved": (
        "the form with unsaved changes was left (values: {values}): tell the user it is not saved and ask whether "
        "to go back to it; do not go back on your own (if they say yes, restore_draft)"),
    "undecided": (
        "the existing contact was left without a decision, and the new one is not saved (values: {values}): unless "
        "the user said it is the same person, tell them it is not saved and ask whether to go back to it; do not go "
        "back on your own (if they say yes, restore_draft)"),
    "save_unknown": (
        "Save was pressed but its result was not seen: check the record (find_contact) before saying anything "
        "about it"),
}


def observe(session: Session, screen: dict) -> None:
    """Take in a fresh read of the screen: a task whose screen is gone ends here."""
    session.finish_pending(screen)
    task = session.task
    if task:
        was = situation(session, {}, run_checks(session, {}))      # as it stood on its own screen
        rule = RULES[was]
        if was is Situation.SAVING:
            own = True
        else:
            own = task.shows_saved(screen) if was is Situation.DONE else task.on_form(screen)
        if not (own and screen_name(screen) in rule.screens):
            entered = task.to_save()                    # nothing entered: nothing to say or keep
            session.leave(keep=rule.on_leave == "unsaved" and entered)
            if rule.on_leave and (entered or rule.on_leave != "unsaved"):
                session.left = rule.on_leave
    session.observe(screen)
    draft = session.draft
    if draft and draft.matches and not _deciding(session, screen):
        draft.matches = []               # left without an answer about the record: ask again on the next save
        session.left = "undecided"


def _deciding(session: Session, screen: dict) -> bool:
    """A record from the CRM's dialog is open, and the form it was about is set aside."""
    draft, last = session.draft, session.last_record or {}
    return bool(draft and screen_name(screen) in RULES[Situation.DRAFT_DECIDING].screens
                and last.get("id") in draft.matches)


def situation(session: Session, screen: dict, warnings: list[dict]) -> Situation:
    """Which of the situations this is. Changes nothing."""
    task = session.task
    if not task:
        if session.left:
            return Situation.LEFT
        if _deciding(session, screen):
            return Situation.DRAFT_DECIDING
        if not session.idea:
            return Situation.NO_TASK
        if session.idea in session.declined_ideas:
            return Situation.IDEA_DECLINED
        return Situation.IDEA_INVITED if session.idea in session.invited else Situation.IDEA_INVITE
    if task.stage == "done":
        return Situation.DONE
    if task.stage == "saving":
        return Situation.SAVING
    if duplicate_status(task, None)[0] == "cancelled":
        return Situation.DUPLICATE_CANCELLED
    if warnings:
        return Situation.WARNING
    if task.missing()["required"]:
        return Situation.MISSING_REQUIRED
    if task.readback_matches():
        answered = session.user_turn > task.readback.turn
        return Situation.READBACK_ANSWERED if answered else Situation.READBACK_WAITING
    if task.stage != "ready":                     # everything required is there, nothing to save
        return Situation.READY_UNCHANGED
    policy = task.maps.workflow(task.workflow)["readback"]
    return Situation.READY_AFTER_CHANGE if policy == "after_change" else Situation.READY_WHEN_ASKED


@dataclass(frozen=True)
class Marks:
    """What a summary is about to tell the model for the first time (see Session.apply)."""
    offered: tuple[str, ...] = ()
    invited: str | None = None
    left: bool = False


def summary(session: Session, screen: dict) -> tuple[dict, Marks]:
    """The task as the model sees it, and what to remember once it has been sent."""
    task = session.task
    warnings = run_checks(session, screen) if task else []
    now = situation(session, screen, warnings)
    if not task:
        out: dict = {"workflow": None, "idea": session.idea}
        if session.draft:
            out["draft"] = session.draft.as_draft()
        invite = session.maps.workflow(session.idea).get("invite", "") if session.idea else ""
        left = ""
        if now is Situation.LEFT:
            left = LEAVE_HINTS[session.left].format(values=_entered(session.draft) if session.draft else "")
        out["next"] = HINTS[now].format(invite=invite, left=left)
        return out, Marks(invited=session.idea if now is Situation.IDEA_INVITE else None,
                          left=now is Situation.LEFT)

    missing = task.missing()
    offers_on = task.maps.workflow(task.workflow).get("recommended_policy") == "offer_once"
    offer: tuple[str, ...] = ()
    if offers_on and now in OFFER_BEFORE.keys() | OFFER_AFTER.keys() and not missing["required"]:
        offer = tuple(m for m in missing["recommended"] if m not in task.offered)
    hint = HINTS[now].format(warning=warnings[0]["say"] if warnings else "",
                             missing=", ".join(missing["required"]), changed=", ".join(task.changed()))
    if offer:
        listed = ", ".join(offer)
        hint = OFFER_BEFORE.get(now, "").format(offer=listed) + hint + OFFER_AFTER.get(now, "").format(offer=listed)
    out = {
        "workflow": task.workflow,
        "stage": task.stage,
        "fields": {n: _field_view(f) for n, f in task.fields.items() if f.value or f.flags},
        "missing": missing,
        "warnings": [{k: v for k, v in w.items() if v is not None} for w in warnings],
        "next": hint,
    }
    if task.saved_record:
        out["saved_record"] = task.saved_record
    return out, Marks(offered=offer)


def _phone_without_country(task: Task) -> bool:
    """The number as the CRM will store it (the form's value, with the widget's code if there is
    one) has no country code. Which country it is, is never guessed from the digits."""
    phone = task.fields.get("phone")
    return bool(phone and phone.value) and not phone.value.lstrip().startswith("+")


def _entered(task: Task) -> str:
    """What would be lost: a new contact's values, a correction's changes."""
    names = task.changed() if task.workflow == "correct_contact" else task.values()
    return ", ".join(f"{n} {task.fields[n].value or '(cleared)'}" for n in names)


def _field_view(f: Field) -> dict:
    v = {"value": f.value}
    if f.source == "screen":
        v["source"] = "screen"
    if f.flags:
        v["flags"] = sorted(f.flags)
    return v
