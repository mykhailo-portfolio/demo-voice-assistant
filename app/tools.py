"""The tools the model can call: registry, state wiring, one result shape.

Every call returns the same envelope, so the model always reads the same thing:

    {"ok": true|false,
     "result": {...},          # what this tool did or found
     "error": "...",           # only when ok is false, in plain words
     "screen": {...},          # what is on the screen now (read after the action)
     "task": {...}}            # summary: workflow, stage, fields, missing, warnings, next

Adding a tool = one decorated function here. The core (app/espo.py) is not
touched; the state (app/state.py) and checks (app/checks.py) are reused.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from app import checks, maps, readback
from app.espo import DISMISS_BUTTONS, LANDMARKS, LINKS, EspoTools, ToolError, compare_form, read_screen, split_names
from app.state import PENDING, Session, Snapshot, Suggested, Task, record_id


@dataclass
class ToolContext:
    espo: EspoTools
    session: Session = field(default_factory=lambda: Session(maps.default()))
    answers: int = -1            # in a call: the user turn answered by the response that made it
    # With voice: waits until the user has been silent for a moment, raises ToolError if
    # they speak instead. Set by the runtime; a typed conversation has no such thing.
    quiet: Callable[[], Awaitable[None]] | None = None

    # Runtime signals: called by the voice/text loop, never by the model.

    def user_turn_started(self) -> None:
        """The user began a message (voice: speech started; text: it arrived)."""
        self.session.new_user_turn()

    def user_text(self, chunk: str) -> None:
        """A piece of what the user said (voice: input transcription as it arrives)."""
        self.session.hear(chunk)

    def model_response_started(self) -> int:
        """A new response of the model began: it answers the latest user message. The runtime
        keeps the returned number with the calls of that response and passes it to `call`, since
        a call may run after the user has started to speak again."""
        return self.session.user_turn

    def user_message(self, text: str = "") -> None:
        """A whole message at once."""
        self.user_turn_started()
        self.user_text(text)


Handler = Callable[[ToolContext, dict], Awaitable[dict]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Handler

    def schema(self) -> dict:
        return {"type": "function", "name": self.name, "description": self.description, "parameters": self.parameters}


REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, properties: dict | None = None, required: list[str] | None = None):
    def wrap(fn: Handler) -> Handler:
        REGISTRY[name] = Tool(name, description, {
            "type": "object", "properties": properties or {}, "required": required or [],
            "additionalProperties": False}, fn)
        return fn
    return wrap


def schemas() -> list[dict]:
    return [t.schema() for t in REGISTRY.values()]


async def call(ctx: ToolContext, name: str, args: dict | None = None, *, answers: int) -> dict:
    """Run one tool and wrap its outcome with the fresh screen and task summary.

    `answers` is the user turn answered by the response that made the call (what
    model_response_started returned for it): the save gate depends on it.
    """
    ctx = replace(ctx, answers=answers)          # this call's view of the shared session
    t = REGISTRY.get(name)
    out: dict = {"ok": True}
    if t is None:
        out = {"ok": False, "error": f"no tool named {name}; tools: {sorted(REGISTRY)}"}
    else:
        try:
            out["result"] = await t.handler(ctx, args or {})
        except ToolError as e:
            out = {"ok": False, "error": str(e), **({"result": e.result} if e.result else {})}
    screen = await read_screen(ctx.espo.driver)
    checks.observe(ctx.session, screen)
    out["screen"] = _compact(screen)
    out["task"], marks = checks.summary(ctx.session, screen)
    ctx.session.apply(marks)                 # offered and invited: told once
    cut: dict[str, int] = {}
    out = _cap(out, "", cut)
    if cut:
        out["cut"] = cut          # these values are shown only in part; the number is the full length
    return out


def _compact(screen: dict) -> dict:
    """The screen without what the task summary already says."""
    return {k: v for k, v in screen.items() if k not in ("form", "title", "date_format")}


MAX_TEXT = 1000   # what the model gets of one value; a long field is a page to look at, not to read


def _cap(obj, path: str, cut: dict[str, int]):
    """Cut long strings for the model and note where. The state and the page keep the full value."""
    if isinstance(obj, str) and len(obj) > MAX_TEXT:
        cut[path] = len(obj)
        return obj[:MAX_TEXT] + " …"
    if isinstance(obj, dict):
        return {k: _cap(v, f"{path}.{k}" if path else k, cut) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_cap(v, f"{path}[{i}]", cut) for i, v in enumerate(obj)]
    return obj


# ---------------------------------------------------------------------------
# fields of fill_fields
# ---------------------------------------------------------------------------

_FIELD_PROPS: dict[str, dict] = {name: {"type": "string"} for name in (
    "salutation", "firstName", "lastName", "email", "phone", "phoneType", "account",
    "street", "city", "state", "postalCode", "country", "birthday", "description", "assignedUser")}
_FIELD_PROPS["salutation"]["description"] = "As the list writes it: Mr., Ms., Mrs. or Dr."
_FIELD_PROPS["phoneType"]["description"] = "Type of the phone number: Mobile, Office, Home, Fax or Other."
_FIELD_PROPS["account"]["description"] = "Existing company (account) name to link."
_FIELD_PROPS["birthday"]["description"] = "Date of birth as YYYY-MM-DD, e.g. 1953-09-14."
_FIELD_PROPS["assignedUser"]["description"] = "Name of an existing CRM user."
_FIELD_PROPS["teams"] = {"type": "array", "items": {"type": "string"},
                         "description": "Names of existing teams: the whole list the contact should have."}
_VALUES = {"type": "object", "properties": _FIELD_PROPS, "additionalProperties": False}


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------

@tool("read_screen", "Look at the screen: page, form values, saved record, list, dialogs, errors.")
async def _read(ctx: ToolContext, args: dict) -> dict:
    return {}


@tool("go_home", "Go to the home page through the left menu (for example to walk a path again from the start).")
async def _go_home(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.go_home()
    return {"path": s["path"]}


@tool("open_contacts", "Open the Contacts list from the left menu.")
async def _open_contacts(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.open_contacts()
    return {"path": s["path"]}


@tool("start_new_contact", "Open the form for a new contact, the usual way the user would (the result gives the "
      "path taken). Opening it does not mean the user wants to create one: the task starts when they give details or say so.")
async def _start_new_contact(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.start_new_contact()
    return {"path": s["path"], **({"note": s["note"]} if s.get("note") else {})}


async def _goal_from_idea(ctx: ToolContext) -> Task:
    """The user showed intent on this screen: its idea becomes the task."""
    session = ctx.session
    session.see(await read_screen(ctx.espo.driver))
    if not session.idea:
        raise ToolError("nothing to start on this screen; open the new contact form or edit a contact first")
    if not session.task or session.task.stage == "done":   # a finished task does not carry over
        session.start(Task(session.maps, session.idea))
    return session.task


@tool("begin_task", "The user said they want to do what this screen is for (e.g. 'yes, let's create one') "
      "but gave no details yet. Starts the task.")
async def _begin_task(ctx: ToolContext, args: dict) -> dict:
    return {"started": (await _goal_from_idea(ctx)).workflow}


@tool("user_not_now", "The user said they are only looking around and do not want to start the task now. "
      "Stops invitations until they ask.")
async def _user_not_now(ctx: ToolContext, args: dict) -> dict:
    ctx.session.see(await read_screen(ctx.espo.driver))
    if ctx.session.idea:
        ctx.session.declined_ideas.add(ctx.session.idea)
    return {}


@tool("fill_fields", "Type values the user gave into the open form. Only given fields change; '' clears one.",
      {"values": _VALUES}, ["values"])
async def _fill_fields(ctx: ToolContext, args: dict) -> dict:
    values = args.get("values") or {}
    task = await _goal_from_idea(ctx)                  # giving details is intent: the idea becomes the task
    if readback.objection([ctx.session.heard], ctx.session.maps.process["save_gate"]["stop_words"]):
        await _drop_answered(ctx, task, keep=set(values))
    declined = [n for n in LINKS if values.get(n) == "" and n in task.suggested]
    if declined:                                       # none of those shown: what was linked before stays
        await _drop_answered(ctx, task, keep=set(task.suggested) - set(declined))
        values = {n: v for n, v in values.items() if n not in declined}
    if not values:
        return {"filled": [], "notes": [f"none was chosen for {n}; its list is closed" for n in declined]}
    notes, suggested = await _type_into(ctx, task, values)
    return {"filled": sorted(values), **({"notes": notes} if notes else {}),
            **({"suggested": suggested} if suggested else {})}


async def _drop_answered(ctx: ToolContext, task: Task, keep: set[str] = frozenset()) -> bool:
    """Close the lists the user has spoken about since and picked nothing from; a list that nobody
    wants must not stay on the screen. Returns whether there was one."""
    over = [n for n, shown in task.suggested.items() if n not in keep and ctx.answers > shown.turn]
    for name in over:
        await ctx.espo.drop_suggestions(name)
        task.suggested.pop(name)
    return bool(over)


async def _type_into(ctx: ToolContext, task: Task, values: dict, restoring: bool = False) -> tuple[list[str], dict]:
    """Fill the open form and record in the task what the user said. Returns the core's notes and the
    records offered for names that wait for the user.

    A record is linked only from the list shown for it, in an answer to a later message of the user's
    that holds no refusal; the model picks the option they chose. `restoring`: the names are those
    that were linked before."""
    stop_words = ctx.session.maps.process["save_gate"]["stop_words"]
    answered = not readback.objection([ctx.session.heard], stop_words)
    confirmed = {}
    for name in LINKS:
        if name in values:
            shown = task.suggested.get(name)
            if restoring:
                confirmed[name] = split_names(values[name])
            elif shown and ctx.answers > shown.turn and answered:
                confirmed[name] = shown.options
    s = await ctx.espo.fill_fields(values, keep={"account": split_names(task.before.get("account"))},
                                   confirmed=confirmed)
    suggested = s.get("suggested") or {}
    chosen = s.get("chosen") or {}
    for name in LINKS:
        if name in suggested:
            task.suggested[name] = Suggested(suggested[name], ctx.answers)
        elif name in values:
            task.suggested.pop(name, None)                   # linked, or nothing to choose from
    for name, value in values.items():
        if name in chosen:                              # as the CRM holds what was picked
            value = chosen[name]
        elif isinstance(value, list):
            value = ", ".join(value)
        task.set_by_user(name, value, ctx.session.user_turn,
                         spelled=readback.has_spelled_letters(ctx.session.heard))
    return s.get("notes") or [], suggested


def _gate_current_response(ctx: ToolContext) -> None:
    """A response begins only after the user's message has ended. A call from an older response,
    arriving while the user is already speaking, would act on the first words of that message."""
    if ctx.answers != ctx.session.user_turn:
        raise ToolError("the user is still speaking or has not been answered yet: listen to the end")


def _gate_objection(ctx: ToolContext, *texts: str) -> None:
    """Refuse when the user's answer was not heard, or asks to wait or for something else."""
    session = ctx.session
    stop_words = session.maps.process["save_gate"]["stop_words"]
    if not session.heard.strip():
        raise ToolError("you did not hear an answer from the user: ask")
    found = readback.objection([session.heard, *texts], stop_words)
    if found:
        raise ToolError(f"the user asked to wait or for something else ('{found}'): do that first")


def _gate_earlier_objection(ctx: ToolContext, task: Task, form: dict[str, str]) -> None:
    """A "wait, that's wrong" said since the read-back is not undone by the "okay" after it: the values
    are read back anew. The refusal is that read-back: told only to repeat it, the model says the values
    without calling read_back, and no "yes" would ever count."""
    session = ctx.session
    found = readback.objection(session.said_after(task.readback.turn),
                               session.maps.process["save_gate"]["stop_words"])
    if found:
        raise ToolError(f"since the read-back the user asked to wait or for something else ('{found}'): if it is "
                        f"not done yet, do it and read back; otherwise {_ASK_FIRST}",
                        _take_snapshot(ctx, task, form))


@tool("read_back", "Get what is about to be saved, to read it back to the user: `values` exactly as the page "
      "shows them, `say_as` for the ones to pronounce that way and `check` for what to point out. Say them "
      "naturally, never change a value, "
      "ask whether to save and wait for the answer. Required before save.")
async def _read_back(ctx: ToolContext, args: dict) -> dict:
    task = ctx.session.task
    if not task or task.stage == "done":
        raise ToolError("no task is open: there is nothing to read back")
    s = await read_screen(ctx.espo.driver)
    if not s.get("editing"):
        raise ToolError("no contact form is open")
    if await _drop_answered(ctx, task):
        s = await read_screen(ctx.espo.driver)
    return _take_snapshot(ctx, task, s.get("form", {}))


def _take_snapshot(ctx: ToolContext, task: Task, form: dict[str, str]) -> dict:
    """Remember the form as what the user is being asked about; returns what to tell them."""
    task.observe_form(form, ctx.session.user_turn)
    if task.missing()["required"]:
        raise ToolError(f"cannot save yet, missing: {', '.join(task.missing()['required'])}")
    if checks.country_unasked(task):                  # once: asking is required, the answer is not
        task.country_asked = True
        raise ToolError(checks.COUNTRY_READBACK)
    order = [n for n in task.maps.app["screens"]["contact_create"]["shows"] if n in task.fields]
    if task.workflow == "correct_contact":              # only what changed, plus the name to say whose
        if not any(task.fields[n].edits for n in order):
            raise ToolError("nothing has been changed yet: ask the user what to change")
        order = [n for n in order if task.fields[n].edits or n in readback.NAME_FIELDS and task.fields[n].value]
    else:
        order = [n for n in order if task.fields[n].value]
    values, say_as = readback.present(
        {n: task.fields[n].value for n in order},
        spell={n for n in order if n in readback.NAME_FIELDS and task.fields[n].edits > 1})
    notes = {n: "; ".join(checks.FLAG_SAY[flag] for flag in sorted(task.fields[n].flags))
             for n in order if task.fields[n].flags}
    spelled = {n: readback.spelled(task.fields[n].value) for n in order
               if n in readback.NAME_FIELDS and task.fields[n].value}
    task.readback = Snapshot(dict(form), ctx.session.user_turn,
                             read={"values": values, "say_as": say_as, "spelled": spelled})
    return {"values": values, "say_as": say_as, **({"check": notes} if notes else {})}


_ASK_FIRST = ("tell the user what is in `result` (use say_as where given), ask whether to save, wait for the "
              "answer, then call save again")


@tool("save", "Press Save, after read_back and the user's answer to it. Pass that answer in their words. "
      "Refuses, with the reason, if they have not answered, asked to wait or for a change, or the form "
      "changed. On success returns the saved record as shown on screen.",
      {"user_said": {"type": "string", "description": "What the user answered, word for word."}}, ["user_said"])
async def _save(ctx: ToolContext, args: dict) -> dict:
    session, task = ctx.session, ctx.session.task
    if not task:
        raise ToolError("no task is open")
    if task.missing()["required"]:
        raise ToolError(f"cannot save yet, missing: {', '.join(task.missing()['required'])}")
    if task.save == PENDING:
        raise ToolError("Save was already pressed and has no result yet; read the screen, do not press it again")
    s = await read_screen(ctx.espo.driver)
    if not s.get("editing"):
        raise ToolError("no contact form is open")
    if await _drop_answered(ctx, task):
        s = await read_screen(ctx.espo.driver)
    # nothing read back, or no longer what is on the form: the refusal is the read-back
    diff = compare_form(task.readback.values, s.get("form", {})) if task.readback else None
    if not task.readback or diff:
        why = f"the form changed since the read-back ({', '.join(diff)})" if diff else "not read back yet"
        raise ToolError(f"{why}: {_ASK_FIRST}", _take_snapshot(ctx, task, s.get("form", {})))
    approved = task.readback.values
    if session.user_turn <= task.readback.turn:
        raise ToolError("the user has not answered yet: wait for the answer")
    _gate_current_response(ctx)
    _gate_objection(ctx, args.get("user_said") or "")
    _gate_earlier_objection(ctx, task, s.get("form", {}))
    if ctx.quiet:                                      # what is said meanwhile counts too
        await ctx.quiet()
        _gate_current_response(ctx)
        _gate_objection(ctx, args.get("user_said") or "")
    task.observe_form(s.get("form", {}), session.user_turn)
    task.readback = None
    r = await ctx.espo.save(approved)
    declined: list[str] = []
    dialog = r.get("dialog")
    if session.maps.is_duplicate_dialog(dialog) and checks.duplicate_status(task, dialog)[0] == "all_other":
        declined = [m["id"] for m in dialog["matches"]]   # "someone else" was said: nobody left to ask
        r = await ctx.espo.answer_dialog("Create")
    if r.get("saved"):
        session.note_saved(r)
    elif r.get("saved") is None:
        task.save = PENDING
    keep = ("saved", "record_id", "reason", "differences")
    out = {k: r[k] for k in keep if k in r}
    if declined:
        out["created_over_duplicate"] = declined
    return out


def _gate_create(ctx: ToolContext) -> None:
    """'Create' in the duplicate dialog saves a record, so it passes a gate too."""
    session = ctx.session
    _gate_current_response(ctx)
    if checks.duplicate_status(session.task, session.dialog)[0] == "all_other":
        return                                    # "that is someone else" was already said
    if session.user_turn <= session.dialog["seen_turn"]:
        raise ToolError("tell the user about the dialog and wait for their answer")
    _gate_objection(ctx)


@tool("answer_dialog", "Press a button in the open dialog by its exact label (e.g. 'Create', 'Cancel'). "
      "Only after the user chose: 'Create' is refused until they answered about this dialog.", {"button": {"type": "string"}}, ["button"])
async def _answer_dialog(ctx: ToolContext, args: dict) -> dict:
    session = ctx.session
    session.see(await read_screen(ctx.espo.driver))
    duplicate = session.dialog is not None
    button = args.get("button", "")
    dismiss = button.strip().lower() in DISMISS_BUTTONS
    if duplicate and not dismiss:
        _gate_create(ctx)
        if ctx.quiet:                                  # Create makes a record: as final as Save
            await ctx.quiet()
            _gate_create(ctx)
    r = await ctx.espo.answer_dialog(button)
    task = session.task
    if duplicate and dismiss and task:
        task.duplicates.cancelled_at = Snapshot(task.values(), session.user_turn)
    if r.get("saved") and task:
        session.note_saved(r)
    return {k: r[k] for k in ("saved", "record_id", "reason") if k in r}


@tool("open_match", "Open a record listed in the CRM's dialog (e.g. 'might already exist') by clicking it, "
      "so the user can see it. What was entered on the form is kept as a draft.",
      {"record_id": {"type": "string"}}, ["record_id"])
async def _open_match(ctx: ToolContext, args: dict) -> dict:
    session = ctx.session
    dialog = (await read_screen(ctx.espo.driver)).get("dialog") or {}
    draft = session.park([m["id"] for m in dialog.get("matches") or []]) if session.task else None
    s = await ctx.espo.open_match(args.get("record_id", ""))
    session.last_record = {"id": args.get("record_id"), "name": (s.get("shown") or {}).get("name", "")}
    return {"draft_kept": draft.values()} if draft else {}


@tool("restore_draft", "Go back to the form that was left and fill it with what had been entered (the user "
      "wants to return to it, or said the found contact is someone else).")
async def _restore_draft(ctx: ToolContext, args: dict) -> dict:
    draft = ctx.session.draft
    if not draft:
        raise ToolError("there is no draft to restore")
    if draft.workflow == "correct_contact":            # back to that contact's page, in edit mode
        await ctx.espo.open_contact(draft.record_id or "")
        await ctx.espo.edit_current_contact()
        task = ctx.session.restore()
        values = {n: task.fields[n].value for n in task.changed()}
    else:
        await ctx.espo.start_new_contact()
        task = ctx.session.restore()
        values = task.values()
    notes, _ = await _type_into(ctx, task, values, restoring=True)
    return {"restored": sorted(values), **({"notes": notes} if notes else {})}


@tool("cancel_form", "Press Cancel on the open form and drop the current task.")
async def _cancel_form(ctx: ToolContext, args: dict) -> dict:
    await ctx.espo.cancel_form()
    ctx.session.cancel()
    return {}


NOTHING_FOUND = ("nothing matched; search by the last name alone or part of the name (the CRM matches from the "
                 "start of the name), or ask the user to spell it")


@tool("find_contact", "Search the Contacts list by name, email or phone. The search stays in the box until "
      "clear_search.", {"query": {"type": "string"}}, ["query"])
async def _find_contact(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.find_contact(args.get("query", ""))
    found = len(s.get("rows") or [])
    return {"found": found, **({} if found else {"hint": NOTHING_FOUND})}


@tool("clear_search", "Clear the search box of the Contacts list with its cross, so the whole list shows "
      "again. Opening Contacts does not clear it: the list remembers the search. `screen.list.search` is "
      "what the box holds.")
async def _clear_search(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.clear_search()
    return {"cleared": s["cleared"]}


@tool("open_contact", "Open a contact by its id from a list result.", {"contact_id": {"type": "string"}}, ["contact_id"])
async def _open_contact(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.open_contact(args.get("contact_id", ""))
    ctx.session.last_record = {"id": args.get("contact_id"), "name": (s.get("shown") or {}).get("name", "")}
    return {}


@tool("edit_current_contact", "Switch the open contact page to edit mode and start the correct-contact task.")
async def _edit_current_contact(ctx: ToolContext, args: dict) -> dict:
    s = await ctx.espo.edit_current_contact()
    ctx.session.start(Task.from_record(ctx.session.maps, s.get("form", {}), record_id(s.get("hash", ""))))
    return {}


@tool("point_at", "Show parts of the screen when the user asks to be shown. What you merely name is "
      "highlighted by itself.",
      {"targets": {"type": "array", "items": {"type": "string", "enum": sorted(LANDMARKS)}, "minItems": 1},
       "mode": {"type": "string", "enum": ["together", "one_by_one"],
                "description": "together: all at once with numbers (alternatives, a group); "
                               "one_by_one: in turn while you walk through a list"}},
      ["targets"])
async def _point_at(ctx: ToolContext, args: dict) -> dict:
    targets = list(dict.fromkeys(args.get("targets") or []))
    if not targets:
        raise ToolError("say what to point at")
    mode = args.get("mode") or "together"
    infos = [_describe(ctx.session.maps, t) for t in targets]
    numbered = mode == "together" and len(targets) > 1
    labels = [(t, f"{i + 1} {info['label']}" if numbered else info["label"])
              for i, (t, info) in enumerate(zip(targets, infos))]
    found = await ctx.espo.show(labels, one_by_one=(mode == "one_by_one"))
    # never claim "here it is" for something that is not on the screen
    return {"items": [{"target": t, "pointed": f, **info} for t, f, info in zip(targets, found, infos)]}


def _describe(m: maps.Maps, target: str) -> dict:
    if target.startswith("field:"):
        name = target.split(":", 1)[1]
        info = dict(m.field_info(name))
        if info.get("agent") == "not_supported":
            info["say"] = m.app["not_supported_say"]
        return info
    if target.startswith("section:"):
        name = target.split(":", 1)[1]
        sec = m.app["sections"][name]
        return {"label": name, "what": sec["what"], "where": f"{name} in the left menu",
                **({"agent": "explain_only"} if sec["agent"] == "explain" else {})}
    lm = m.landmarks().get(target, {})
    return {"label": target.replace("_", " "), "where": lm.get("where", "")}


__all__ = ["REGISTRY", "ToolContext", "call", "compare_form", "schemas", "tool"]
