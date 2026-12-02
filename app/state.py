"""What the screen cannot show: the conversation and the task in it.

Two objects:
- `Session`, one per conversation: the user's messages, the idea of the current
  screen, the current task, a task set aside as a draft;
- `Task`, one per job (a new contact, a correction): what was entered and what
  the code remembers about it. A new job is a new object, so nothing is reset by
  hand.

The screen is the source of truth for values. Tools bring the state in line with
it through `Session.observe` and record what the user said through
`Task.set_by_user`. The stage of a task is computed, never stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from app.espo import compare_form
from app.maps import Maps
from app.readback import NAME_FIELDS

PENDING = "pending"                      # Save pressed, no result on screen yet


@dataclass
class Field:
    value: str = ""
    source: str = ""                     # "user" (typed what the user said) | "screen" | "record" (saved before)
    typed: str = ""                      # exactly what the agent typed, to tell CRM reformatting from edits
    flags: set[str] = field(default_factory=set)
    changed_turn: int = -1               # user turn in which the value last changed
    edits: int = 0                       # changes in this task; a saved record's values start at 0


@dataclass
class Snapshot:
    """The form's values at a moment, and the user turn it was taken in."""
    values: dict[str, str]
    turn: int
    read: dict = field(default_factory=dict)         # of a read-back: what the user was to be told


@dataclass
class Suggested:
    """What the CRM's autocomplete offered for a link field, and in which answer it was shown."""
    options: list[str]
    turn: int


@dataclass
class DuplicateDecisions:
    """What the user has said about the CRM's duplicate warning in this task."""
    other: set[str] = field(default_factory=set)     # records that are "someone else"
    cancelled_at: Snapshot | None = None             # the dialog was cancelled with these values


@dataclass
class Task:
    maps: Maps
    workflow: str
    fields: dict[str, Field] = field(default_factory=dict)
    readback: Snapshot | None = None                 # what was read back to the user (the save gate)
    save: str | dict | None = None                   # None | PENDING | {"id", "name"} of the saved record
    offered: set[str] = field(default_factory=set)   # what was offered once (checks.summary)
    country_asked: bool = False                      # read_back held for the phone's country code once
    duplicates: DuplicateDecisions = field(default_factory=DuplicateDecisions)
    matches: list[str] = field(default_factory=list)  # a draft: the records listed when it was set aside
    record_id: str | None = None                     # a correction: the contact being corrected
    before: dict[str, str] = field(default_factory=dict)  # a correction: the record as it was
    suggested: dict[str, Suggested] = field(default_factory=dict)  # per link field: waiting for the user's pick

    def __post_init__(self) -> None:
        self.maps.workflow(self.workflow)            # KeyError on an unknown workflow

    @classmethod
    def from_record(cls, maps: Maps, form: dict[str, str], record_id: str | None = None) -> "Task":
        """A correction of a saved contact: nothing changed yet."""
        return cls(maps, "correct_contact", {
            name: Field(value=value, source="record") for name, value in form.items() if value},
            record_id=record_id, before={n: v for n, v in form.items() if v})

    # -- its screens -----------------------------------------------------

    def on_form(self, screen: dict) -> bool:
        """The screen is this task's form (which one that is, the app map says: the screen's idea)."""
        if not screen.get("editing") or self.maps.idea(screen_name(screen)) != self.workflow:
            return False
        shown = record_id(screen.get("hash", ""))
        return not (self.record_id and shown and shown != self.record_id)

    def shows_saved(self, screen: dict) -> bool:
        """The screen is the page of the record this task saved."""
        if screen.get("view") != "contact_record" or screen.get("editing") or not self.saved_record:
            return False
        saved, shown = self.saved_record["id"], record_id(screen.get("hash", ""))
        return not (saved and shown and shown != saved)

    # -- values ----------------------------------------------------------

    def set_by_user(self, name: str, value: str, turn: int = 0, spelled: bool = False) -> None:
        """`spelled`: the user's message dictated letters, so a name needs no further check."""
        f = self.fields.setdefault(name, Field())
        value = (value or "").strip()
        changed = not _same(name, f.value, value)
        f.value, f.typed, f.source = value, value, "user"
        f.flags.discard("changed_on_screen")
        if changed:
            f.changed_turn = turn
            f.edits += 1
        if changed or not value:
            f.flags.discard("country_code_unconfirmed")
            f.flags.discard("unlikely_date")
        if changed and name == "birthday" and _unlikely_birthday(value):
            f.flags.add("unlikely_date")             # allowed, but a person would ask once
        if spelled or not value:
            f.flags.discard("spell_it")
        elif changed and f.edits > 1 and name in NAME_FIELDS:
            f.flags.add("spell_it")                  # changed again by ear: do not guess twice

    def observe_form(self, form: dict[str, str], turn: int = 0) -> None:
        """Bring the task in line with what the form shows."""
        for name in set(self.fields) | set(form):
            shown = form.get(name, "")
            f = self.fields.setdefault(name, Field())
            if name == "phone" and f.typed and _crm_added_country_code(f.typed, shown):
                if f.value != shown:
                    f.value = shown                      # "+1 617-555-0142" for a typed "617 555 0142"
                    f.flags.add("country_code_unconfirmed")
                    f.changed_turn = turn
                continue
            if _same(name, f.value, shown):
                f.value = shown or f.value               # keep the CRM's formatting
                continue
            if f.typed or f.source == "record":
                f.flags.add("changed_on_screen")         # someone else edited it: the user or the CRM
            f.value = shown
            f.source = "screen"
            f.changed_turn = turn
            f.edits += 1

    def values(self) -> dict[str, str]:
        return {n: f.value for n, f in self.fields.items() if f.value}

    # -- derived ---------------------------------------------------------

    def changed(self) -> list[str]:
        """Fields that differ from where the task started (cleared ones too)."""
        return [n for n, f in self.fields.items() if f.edits]

    def to_save(self) -> bool:
        """A new contact: anything entered. A correction: anything changed."""
        return bool(self.changed() if self.workflow == "correct_contact" else self.values())

    def readback_matches(self) -> bool:
        """What was read back is still what is on the form."""
        return bool(self.readback) and not compare_form(self.readback.values, self.values())

    def missing(self) -> dict[str, list[str]]:
        out = {"required": [], "recommended": []}
        for name in self.maps.workflow(self.workflow).get("fields") or []:
            need = self.maps.field_rules(name)["need"]
            if need == "optional":
                continue
            if not any(self.fields.get(f, Field()).value for f in self.maps.form_fields(name)):
                out[need].append(name)
        return out

    @property
    def saved_record(self) -> dict | None:
        return self.save if isinstance(self.save, dict) else None

    @property
    def stage(self) -> str:
        """collecting -> ready -> done; "saving" while a pressed Save has no result."""
        if self.saved_record:
            return "done"
        if self.save == PENDING:
            return "saving"
        if self.missing()["required"] or not self.to_save():
            return "collecting"
        return "ready"

    def as_draft(self) -> dict:
        """A set-aside task as the model sees it."""
        return {"workflow": self.workflow, "values": self.values(), "offered": sorted(self.offered),
                "matches": list(self.matches)}


@dataclass
class Session:
    maps: Maps
    user_turn: int = 0                   # +1 when the user starts a message (set by the runtime)
    heard: str = ""                      # transcript of that message, as far as it has arrived
    earlier: list[tuple[int, str]] = field(default_factory=list)   # the messages before it: (turn, text)
    # Idea = where the current screen naturally leads (from the app map); a task starts
    # only when the user shows intent. Invitations into an idea are rationed:
    idea: str | None = None
    invited: set[str] = field(default_factory=set)         # ideas invited during the current visit
    declined_ideas: set[str] = field(default_factory=set)  # ideas the user said "not now" to; until they ask
    dialog: dict | None = None       # an open CRM dialog: {"kind": "duplicate", "matches", "seen_turn"}
    task: Task | None = None
    draft: Task | None = None            # set aside: its form was left with unsaved changes
    left: str | None = None              # what to say once about the screen just left (checks.LEAVE_HINTS)
    last_record: dict | None = None      # last contact opened or saved

    # -- the user ----------------------------------------------------------

    def new_user_turn(self) -> None:
        """The user started a message. A "yes" counts only for what came before it."""
        if self.heard.strip():
            self.earlier = [*self.earlier[-19:], (self.user_turn, self.heard)]
        self.user_turn += 1
        self.heard = ""

    def said_after(self, turn: int) -> list[str]:
        """What the user said in the messages after `turn`, the current one included."""
        return [text for t, text in self.earlier if t > turn] + [self.heard]

    def hear(self, chunk: str) -> None:
        """A piece of the transcript of the current message."""
        self.heard += chunk

    # -- the screen --------------------------------------------------------

    def see(self, screen: dict) -> None:
        """The idea of the screen (leaving and coming back allows one new invitation) and its dialog."""
        dialog = screen.get("dialog")
        if not self.maps.is_duplicate_dialog(dialog):
            self.dialog = None
        else:
            seen = self.dialog["seen_turn"] if self.dialog else self.user_turn
            self.dialog = {"kind": "duplicate", "matches": dialog.get("matches") or [], "seen_turn": seen}
        idea = self.maps.idea(screen_name(screen))
        if idea != self.idea:
            if self.idea:
                self.invited.discard(self.idea)
            self.idea = idea

    def observe(self, screen: dict) -> None:
        """What a fresh read of the screen tells the state. Whether the task may stay on
        this screen is decided before (checks.observe)."""
        self.see(screen)
        task = self.task
        if not task:
            draft = self.draft                       # back on the form, with the entries still there
            if draft and draft.on_form(screen) and not compare_form(draft.values(), screen.get("form", {})):
                self.task, self.draft, self.left = draft, None, None
            return
        if task.save != PENDING and task.on_form(screen):
            task.observe_form(screen.get("form", {}), self.user_turn)

    def finish_pending(self, screen: dict) -> None:
        """A pressed Save whose result came after its own call: the record's page says it."""
        if self.task and self.task.save == PENDING and screen.get("view") == "contact_record" and not screen.get("editing"):
            self.note_saved(screen)

    # -- tasks -------------------------------------------------------------

    def start(self, task: Task) -> Task:
        """A new task. A draft set aside before it is dropped."""
        self.declined_ideas.discard(task.workflow)
        self.task, self.draft, self.left = task, None, None
        return task

    def cancel(self) -> None:
        self.task = self.draft = self.left = None

    def park(self, matches: list[str]) -> Task:
        """Leave the form without saving but keep the task, to come back to it."""
        self.draft, self.task = self.task, None
        self.draft.matches = matches
        return self.draft

    def leave(self, keep: bool) -> None:
        """The task's screen is gone. `keep`: set what was entered aside as a draft."""
        if keep:
            self.park([])
        else:
            self.task = None

    def restore(self) -> Task:
        """The draft is the task again. If it was set aside to look at records the CRM listed,
        going back says they are someone else."""
        task, self.draft = self.draft, None
        task.duplicates.other |= set(task.matches)
        task.readback, task.save = None, None       # refilled values need a fresh read-back
        return self.start(task)

    def apply(self, marks) -> None:
        """Remember what a summary (checks.Marks) has now told the model."""
        if self.task:
            self.task.offered.update(marks.offered)
        if marks.invited:
            self.invited.add(marks.invited)
        if marks.left:
            self.left = None                         # said once

    def note_saved(self, result: dict) -> None:
        """The task's record is saved: `result` is a screen, or a tool's result carrying one."""
        saved = result.get("record_id") or record_id(result.get("hash", ""))
        self.task.save = {"id": saved, "name": (result.get("shown") or {}).get("name", "")}
        self.last_record = dict(self.task.save)


def screen_name(screen: dict) -> str:
    """The screen's name in the app map: a contact page being edited is a screen of its own."""
    view = screen.get("view") or ""
    return "contact_record_edit" if view in ("contact_record", "contact_edit") and screen.get("editing") else view


def record_id(hash_: str) -> str | None:
    found = re.search(r"#Contact/(?:view|edit)/(\w+)", hash_)
    return found[1] if found else None


def _same(name: str, a: str, b: str) -> bool:
    return not compare_form({name: a or ""}, {name: b or ""})


OLDEST_AGE = 120     # years: an older birthday is more likely a mishearing than a person


def _unlikely_birthday(value: str) -> bool:
    """An ISO date in the future or more than OLDEST_AGE years ago; anything else is not judged."""
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return False
    today = date.today()
    return day > today or today.year - day.year > OLDEST_AGE


def _crm_added_country_code(typed: str, shown: str) -> bool:
    """The user gave a national number, the form shows it with a country code."""
    t, s = ("".join(ch for ch in text if ch.isdigit()) for text in (typed, shown))
    return (not typed.lstrip().startswith("+") and shown.lstrip().startswith("+")
            and len(t) >= 7 and s.endswith(t) and 0 < len(s) - len(t) <= 3)
