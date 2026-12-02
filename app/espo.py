"""Tools the voice agent uses to operate EspoCRM, plus how they read the screen.

The model never sends selectors or coordinates. It calls tools in CRM terms
("fill lastName", "save") and every tool answers with what is on screen
afterwards, read from the DOM. The agent is told to report only what a tool
result confirms, so "saved" always means the record page was opened and read.

This module is the core: what to read, what to type, how to judge the result.
It touches the page only through a Driver (app/driver_api.py), so the same logic
can run through a remote Playwright browser or, later, from inside the page.

Selectors rely on EspoCRM's own data attributes (`.cell[data-name]`,
`button[data-action]`), which are stable across its themes and versions.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import date, datetime

from app import pace
from app.driver_api import Driver

# What the model may write -> selector inside the edit form. Text inputs here; choices
# and links below.
FIELDS: dict[str, str] = {
    "firstName": 'input[data-name="firstName"]',
    "lastName": 'input[data-name="lastName"]',
    "email": '.cell[data-name="emailAddress"] input.email-address',
    "phone": '.cell[data-name="phoneNumber"] input.phone-number',  # the other text input is the type picker
    "street": '[data-name="addressStreet"]',
    "city": '[data-name="addressCity"]',
    "state": '[data-name="addressState"]',
    "postalCode": '[data-name="addressPostalCode"]',
    "country": '[data-name="addressCountry"]',
    "birthday": 'input[data-name="birthday"]',  # typed in the format the field itself uses
    "description": 'textarea[data-name="description"]',
}
DEFAULT_PHONE_TYPE = "Mobile"


@dataclass(frozen=True)
class Choice:
    """A list to pick one option from, by its text on screen."""
    label: str
    box: str                   # CSS of the part of the form that holds this one list


CHOICES: dict[str, Choice] = {
    "salutation": Choice("Salutation", '.record .cell[data-name="name"]'),
    "phoneType": Choice("Phone type", '.record .cell[data-name="phoneNumber"] .phone-number-block:first-child'),
}


@dataclass(frozen=True)
class Link:
    """A field that holds existing records, found by the CRM's autocomplete."""
    label: str
    cell: str                  # data-name of its cell
    noun: str                  # what it links to, for the notes
    many: bool                 # a list of chips beside the input; otherwise the input shows the one record
    replaces: bool = False     # a new value is the whole list: other chips are removed (but see `keep`)

    @property
    def input(self) -> str:
        return f'.cell[data-name="{self.cell}"] input.main-element'

    @property
    def chips(self) -> str:
        return f'.cell[data-name="{self.cell}"] .link-container .list-group-item'


LINKS: dict[str, Link] = {
    "account": Link("Account", "accounts", "account", many=True, replaces=True),
    "assignedUser": Link("Assigned User", "assignedUser", "user", many=False),
    "teams": Link("Teams", "teams", "team", many=True, replaces=True),
}
# Every field the user can see -> its cell (label + value) on the form and the
# record page. Pointing at the cell works in view and edit mode alike.
FIELD_CELLS: dict[str, str] = {
    "salutation": "name", "firstName": "name", "lastName": "name", "account": "accounts",
    "email": "emailAddress", "phone": "phoneNumber", "phoneType": "phoneNumber",
    "street": "address", "city": "address", "state": "address", "postalCode": "address", "country": "address",
    "birthday": "birthday", "description": "description", "assignedUser": "assignedUser", "teams": "teams",
    "portalUser": "portalUser", "created": "complexCreated", "modified": "complexModified", "followers": "followers",
}
# Left-menu sections -> their menu item (same on the stand and the public demo).
SECTION_LINKS: dict[str, str] = {
    "Home": '#navbar a.nav-link[href="#"]:not(.navbar-brand)',
    **{name: f'#navbar a[href="#{entity}"]' for name, entity in (
        ("Contacts", "Contact"), ("Accounts", "Account"), ("Leads", "Lead"), ("Opportunities", "Opportunity"),
        ("Emails", "Email"), ("Meetings", "Meeting"), ("Calls", "Call"), ("Tasks", "Task"),
        ("Calendar", "Calendar"), ("Cases", "Case"))},
}
SUGGESTIONS = ".autocomplete-suggestions"
SUGGESTION = f"{SUGGESTIONS} .autocomplete-suggestion"
SUGGESTIONS_TTL_MS = 60000        # the frame goes with the list, which stays open until the user answers
DIALOG_BUTTON = ".modal .modal-footer button, .modal .modal-header button"
DISMISS_BUTTONS = ("cancel", "close", "no")     # buttons that close a dialog without saving
CLOSE_BUTTONS = ("cancel", "close")             # those that mean "get this dialog out of the way"

# Things the agent can point at while explaining.
LANDMARKS: dict[str, str] = {
    "contacts_menu": '#navbar a[href="#Contact"]',
    "quick_create": '#nav-quick-create-dropdown',
    "quick_create_contact": '.quick-create-container a[href="#Contact/create"]',
    "create_contact_button": '.page-header a[data-action="create"]',
    "save_button": 'button[data-action="save"]',
    "cancel_button": 'button[data-action="cancel"], button[data-action="cancelEdit"]',
    "edit_button": 'button[data-action="edit"]',
    "search_box": 'input[data-name="textFilter"]',
    "search_clear": 'button[data-action="reset"]',        # the cross; the CRM hides it while the box is empty
    **{f"field:{k}": f'.record .cell[data-name="{cell}"]' for k, cell in FIELD_CELLS.items()},
    **{f"section:{k}": v for k, v in SECTION_LINKS.items()},
}

# Page predicates the core waits on; plain JS, so any driver can evaluate them.
# The list is there when it is drawn: the address changes before the rows do.
_ON_CONTACT_LIST = (
    "() => /^#Contact\\/?$|^#Contact\\?/.test(location.hash)"
    " && [...document.querySelectorAll('.list-container tbody tr[data-id] a.link[href^=\"#Contact/view/\"],"
    " .list-container .no-data')].some(e => e.getClientRects().length > 0)"
)
_ON_CONTACT_RECORD = "() => /^#Contact\\/view\\//.test(location.hash)"
_SAVE_SETTLED = (
    "() => /^#Contact\\/view\\//.test(location.hash)"
    " && !document.querySelector('.record input[data-name=\"lastName\"]:not([type=hidden])')"
    " || [...document.querySelectorAll('.modal')].some(m => m.getClientRects().length > 0)"
    " || !!document.querySelector('.cell.has-error')"
)
# After a button that dismisses a dialog: nothing more happens than the dialog closing.
_DIALOG_CLOSED = "() => ![...document.querySelectorAll('.modal')].some(m => m.getClientRects().length > 0)"
def _answering(text: str) -> str:
    """The autocomplete surely shows its answer to this text: every suggestion has it. A list
    left from the text typed before may still be up when the typing ends."""
    return (
        f"() => {{ const q = {json.dumps(text.lower())};"
        f" const r = [...document.querySelectorAll({json.dumps(SUGGESTION)})]"
        ".filter(e => e.getClientRects().length > 0);"
        " return r.length > 0 && r.every(e => e.innerText.toLowerCase().includes(q)); }"
    )


# Search: mark what the list shows now, then wait until it has been redrawn.
_MARK_RESULTS = (
    "() => { document.querySelectorAll('.list-container .list, .list-container .no-data')"
    ".forEach(e => e.__agentOld = true); return true; }"
)
_NEW_RESULTS = (
    "() => { const r = [...document.querySelectorAll('.list-container .list, .list-container .no-data')];"
    " return r.length > 0 && !r.some(e => e.__agentOld); }"
)
# After Cancel or leaving a form: the CRM asks "leave without saving?", or the form is gone.
_ASKED_OR_FORM_CLOSED = (
    "() => { const vis = e => e.getClientRects().length > 0;"
    " return [...document.querySelectorAll('.modal button')].some(b => vis(b) && b.innerText.trim() === 'Yes')"
    " || ![...document.querySelectorAll('.record input[data-name=\"lastName\"]')].some(vis); }"
)
_ASKED_OR_RECORD = (
    "() => { const vis = e => e.getClientRects().length > 0;"
    " return [...document.querySelectorAll('.modal button')].some(b => vis(b) && b.innerText.trim() === 'Yes')"
    " || /^#Contact\\/view\\//.test(location.hash); }"
)


class ToolError(Exception):
    """A failure the agent should hear about in plain words. `result` is what the
    agent gets along with the refusal to put things right."""

    def __init__(self, message: str, result: dict | None = None) -> None:
        super().__init__(message)
        self.result = result


# ---------------------------------------------------------------------------
# reading the screen
# ---------------------------------------------------------------------------

READ_JS = r"""
() => {
  const vis = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const txt = el => (el ? el.innerText : '').replace(/\s+/g, ' ').trim();
  const hash = location.hash || '#';
  let view = 'other';
  if (hash === '#' || hash === '') view = 'home';
  else if (/^#Contact\/create/.test(hash)) view = 'contact_create';
  else if (/^#Contact\/view\//.test(hash)) view = 'contact_record';
  else if (/^#Contact\/edit\//.test(hash)) view = 'contact_edit';
  else if (/^#Contact\/?$/.test(hash) || /^#Contact\?/.test(hash)) view = 'contact_list';

  const modal = [...document.querySelectorAll('.modal')].find(vis);
  const dialog = modal ? {
    text: txt(modal.querySelector('.modal-body') || modal).slice(0, 600),
    buttons: [...modal.querySelectorAll('.modal-footer button, .modal-header button')]
      .filter(vis).map(b => txt(b)).filter(Boolean),
    // rows the CRM lists in the dialog (the duplicate warning): what the user sees, nothing more
    matches: [...modal.querySelectorAll('.modal-body tbody tr[data-id]')].map(r => {
      const cell = n => txt(r.querySelector(`td[data-name="${n}"]`));
      return { id: r.dataset.id, name: cell('name'), account: cell('account'), email: cell('emailAddress') };
    }),
  } : null;

  const record = document.querySelector('.record');
  const lastName = record && record.querySelector('input[data-name="lastName"]');
  const editing = !!lastName && vis(lastName);

  const errors = [...document.querySelectorAll('.cell.has-error')].filter(vis)
    .map(c => c.dataset.name);
  const messages = [...document.querySelectorAll('.alert-danger, .alert-warning, .popover')]
    .filter(vis).map(txt).filter(Boolean).slice(0, 3);

  let shown = null;
  if (record && !editing) {
    shown = {};
    for (const c of record.querySelectorAll('.cell[data-name]')) {
      // related panels (deals, cases…) sit in .bottom as lists with their own "name" cells
      if (!vis(c) || c.closest('.bottom, .list')) continue;
      const f = c.querySelector('.field');
      const v = txt(f || c);
      if (v && v !== 'None') shown[c.dataset.name] = v;
    }
  }

  let rows = null, list = null;
  if (view === 'contact_list') {
    const all = [...document.querySelectorAll('.list table tbody tr[data-id]')].filter(vis);
    rows = all.slice(0, 8).map(r => ({ id: r.dataset.id, text: txt(r).slice(0, 120) }));
    // The rows above are only what is on screen. The pager says how many exist:
    // "1–20 / 96", or "1–20" plus a "Show more" button when the total count is off.
    const pager = [...document.querySelectorAll('.list-buttons-container')].find(vis);
    const m = pager && txt(pager).match(/(\d+)\s*[–-]\s*(\d+)(?:\s*\/\s*(\d+))?/);
    const showMore = [...document.querySelectorAll('.show-more')].some(e => vis(e) && !e.classList.contains('hidden'));
    const box = document.querySelector('input[data-name="textFilter"]');
    list = {
      search: box && vis(box) ? box.value : '',
      on_screen: all.length,
      total: m && m[3] ? +m[3] : null,
      more: m && m[3] ? +m[2] < +m[3] : showMore,
    };
  }
  const linked = cell => [...document.querySelectorAll(
    `.cell[data-name="${cell}"] .link-container .link-item, .cell[data-name="${cell}"] .list-group-item`)]
    .map(e => e.innerText.trim()).filter(Boolean);
  const accounts = linked('accounts'), teams = linked('teams');
  const held = css => (record && record.querySelector(css) || {}).value || '';
  const salutation = held('select[data-name="salutationName"]');
  const phoneType = held('.cell[data-name="phoneNumber"] select[data-property-type="type"]');
  // a name typed into the input without a record behind it links nothing
  const assignedUser = held('input[data-name="assignedUserId"]') ? held('input[data-name="assignedUserName"]') : '';
  const birth = record && record.querySelector('input[data-name="birthday"]');
  const picker = birth && window.jQuery && window.jQuery(birth).data('datepicker');
  const dateFormat = picker && typeof picker.o.format === 'string' ? picker.o.format : '';
  // EspoCRM 9 shows the country code apart from the number (intl-tel-input).
  const dial = document.querySelector('.cell[data-name="phoneNumber"] .iti__selected-dial-code');
  const phoneDialCode = dial && vis(dial) ? dial.innerText.trim() : '';
  return { view, hash, title: document.title, editing, dialog, errors, messages, shown, rows, list, accounts,
           teams, salutation, phoneType, assignedUser, dateFormat, phoneDialCode };
}
"""


async def read_screen(d: Driver) -> dict:
    """Compact description of what the user currently sees."""
    s = await d.evaluate(READ_JS)
    # what is not a text input: linked records and chosen options
    picked = {k: s.pop(k, None) for k in ("accounts", "teams", "salutation", "phoneType", "assignedUser")}
    dial = s.pop("phoneDialCode", "") or ""
    date_format = s.pop("dateFormat", "") or ""
    if s["editing"]:
        s["form"] = await form_values(d, picked, dial, date_format)
        if date_format:
            s["date_format"] = date_format
    return {k: v for k, v in s.items() if v not in (None, [], {}, False) or k == "view"}


async def form_values(d: Driver, picked: dict, dial_code: str = "", date_format: str = "") -> dict[str, str]:
    """The form as our field names; a birthday as an ISO date, whatever the screen's format."""
    out: dict[str, str] = {}
    for name, sel in FIELDS.items():
        v = (await d.value(sel)).strip()
        if v:
            out[name] = v
    if "phone" in out:
        out["phone"] = full_phone(out["phone"], dial_code)
    if "birthday" in out:
        out["birthday"] = iso_date(out["birthday"], date_format)
    if picked.get("accounts"):
        out["account"] = ", ".join(picked["accounts"])
    if picked.get("teams"):
        out["teams"] = ", ".join(picked["teams"])
    for name in ("salutation", "assignedUser"):
        if picked.get(name):
            out[name] = picked[name]
    kind = picked.get("phoneType") or ""
    if kind and kind != DEFAULT_PHONE_TYPE:       # the CRM's own default is nobody's entry
        out["phoneType"] = kind
    return out


def _strptime_format(date_format: str) -> str:
    """The date picker's "mm/dd/yyyy" as "%m/%d/%Y"."""
    codes = {"yyyy": "%Y", "mm": "%m", "dd": "%d"}
    shown = date_format.lower()
    if not all(code in shown for code in codes):
        raise ToolError(f"the date format of the field is not known ('{date_format}'); leave the date to the user")
    return re.sub("yyyy|mm|dd", lambda m: codes[m[0]], shown)


def iso_date(shown: str, date_format: str) -> str:
    """What the form shows as YYYY-MM-DD; as it is if it cannot be read as a date."""
    try:
        return datetime.strptime(shown, _strptime_format(date_format)).date().isoformat()
    except (ToolError, ValueError):
        return shown


def parse_iso(value: str) -> date | None:
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", value.strip())
    try:
        return date(int(m[1]), int(m[2]), int(m[3])) if m else None
    except ValueError:
        return None


def split_names(value: str | list | None) -> list[str]:
    """Several linked records: a list, or "A, B" as the state keeps it."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    return [str(v).strip() for v in items if str(v).strip()]


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------

@dataclass
class EspoTools:
    driver: Driver
    base_url: str
    username: str | None = None   # the public demo needs none: its login form is pre-filled
    password: str | None = None

    async def _need(self, css: str, what: str, timeout_ms: int = pace.ELEMENT_MS, text: str | None = None) -> None:
        if not await self.driver.wait_visible(css, timeout_ms, text):
            raise ToolError(f"{what} is not on the screen")

    async def _touch(self, css: str, label: str, text: str | None = None, pause: float | None = None) -> None:
        """Point at an element, then click it, so the viewer sees what happens."""
        await self.driver.highlight(css, label, text, pace.CLICK_HIGHLIGHT_S if pause is None else pause)
        await self.driver.click(css, text)

    async def _step(self, css: str, label: str) -> None:
        """A step of a path through the app: slow enough to be followed."""
        await self._touch(css, label, pause=pace.NAV_HIGHLIGHT_S)

    async def read_screen(self) -> dict:
        return await read_screen(self.driver)

    async def login(self) -> None:
        d = self.driver
        await d.goto(self.base_url)
        await self._need("#btn-login", "The login button", timeout_ms=pace.LOGIN_MS)
        if self.password:
            await d.type_text("#field-userName", self.username or "admin", instant=True)
            await d.type_text("#field-password", self.password, instant=True)
        await d.click("#btn-login")
        if not await d.wait_js("() => !!document.querySelector('a[href=\"#Contact\"]')", pace.LOGIN_MS):
            raise ToolError("login did not finish")
        await d.settle()

    # -- navigation -------------------------------------------------------

    async def go_home(self) -> dict:
        await self._leave_form_if_clean()
        await self._need(SECTION_LINKS["Home"], "The Home menu item")
        await self._step(SECTION_LINKS["Home"], "Home")
        if not await self.driver.wait_js("() => location.hash === '' || location.hash === '#'"):
            raise ToolError("the home page did not open")
        await self.driver.settle()
        return {"path": ["Home in the left menu"], **await self.read_screen()}

    async def open_contacts(self) -> dict:
        await self._leave_form_if_clean()
        await self._need(LANDMARKS["contacts_menu"], "The Contacts menu item")
        await self._step(LANDMARKS["contacts_menu"], "Contacts")
        if not await self.driver.wait_js(_ON_CONTACT_LIST):
            raise ToolError("the Contacts list did not open")
        await self.driver.settle()
        return {"path": ["Contacts in the left menu"], **await self.read_screen()}

    async def start_new_contact(self) -> dict:
        s = await self.read_screen()
        if s["view"] == "contact_create":
            return {"note": "the create form is already open", "path": [], **s}
        path = []
        if s["view"] != "contact_list":
            path += (await self.open_contacts())["path"]
        path.append("Create Contact at the top right of the list")
        await self._need(LANDMARKS["create_contact_button"], "The Create Contact button")
        await self._step(LANDMARKS["create_contact_button"], "Create Contact")
        await self._need(FIELDS["lastName"], "The new contact form", timeout_ms=pace.NEW_FORM_MS)
        await self.driver.settle(pace.SHORT_SETTLE_MS)
        return {"path": path, **await self.read_screen()}

    async def find_contact(self, query: str) -> dict:
        s = await self.read_screen()
        if s["view"] != "contact_list":
            await self.open_contacts()
        box = LANDMARKS["search_box"]
        await self._need(box, "The search box")
        await self.driver.highlight(box, "Search")
        await self.driver.type_text(box, query)
        await self.driver.wait_js(_MARK_RESULTS)
        await self.driver.press(box, "Enter")
        if not await self.driver.wait_js(_NEW_RESULTS, pace.SEARCH_MS):
            raise ToolError("the search results did not come up")
        await self.driver.settle(pace.TYPED_SETTLE_MS)
        return await self.read_screen()

    async def clear_search(self) -> dict:
        """Press the cross of the search box. With an empty box there is nothing to press."""
        s = await self.read_screen()
        if s["view"] != "contact_list":
            s = await self.open_contacts()
        cross = LANDMARKS["search_clear"]
        if not await self.driver.visible(cross):
            if (s.get("list") or {}).get("search"):
                raise ToolError("the search box has text, but its cross is not on the screen")
            return {"cleared": False, **s}
        await self.driver.wait_js(_MARK_RESULTS)
        await self._touch(cross, "Clear the search")
        await self.driver.wait_js(_NEW_RESULTS, pace.SEARCH_MS)      # text never searched redraws nothing
        await self.driver.settle(pace.TYPED_SETTLE_MS)
        s = await self.read_screen()
        if (s.get("list") or {}).get("search"):
            raise ToolError("the search box still has text")
        return {"cleared": True, **s}

    async def open_contact(self, contact_id: str) -> dict:
        if not re.fullmatch(r"[0-9a-f]{8,24}", contact_id or ""):
            raise ToolError("that is not a contact id from the list")
        link = f'.list tr[data-id="{contact_id}"] a.link'
        if await self.driver.visible(link):
            await self._step(link, "Open")
        else:
            await self.driver.goto(f"{self.base_url}#Contact/view/{contact_id}")
        if not await self.driver.wait_js(_ON_CONTACT_RECORD):
            raise ToolError("the contact did not open")
        await self.driver.settle()
        return await self.read_screen()

    async def edit_current_contact(self) -> dict:
        s = await self.read_screen()
        if s["view"] != "contact_record":
            raise ToolError("no contact record is open")
        if s.get("editing"):
            return s
        await self._need(LANDMARKS["edit_button"], "The Edit button")
        await self._step(LANDMARKS["edit_button"], "Edit")
        await self._need(FIELDS["lastName"], "The edit form")
        return await self.read_screen()

    # -- form -------------------------------------------------------------

    async def fill_fields(self, values: dict, keep: dict[str, list[str]] | None = None,
                          confirmed: dict[str, list[str]] | None = None) -> dict:
        """Put the values into the open form. Besides the screen, returns `notes` to tell the
        user, `chosen`: how the CRM holds a value that was picked from it, and `suggested`: the
        records its autocomplete offered for a name that was not confirmed (the list is left
        open on the screen). `keep`: links per field that were on the record before the task and
        stay when the field is set anew. `confirmed`: the names per field that the user has
        approved from such a list; only these are ever clicked."""
        s = await self.read_screen()
        if not s.get("editing"):
            raise ToolError("no contact form is open; start a new contact or edit one first")
        allowed = [*FIELDS, *CHOICES, *LINKS]
        unknown = [k for k in values if k not in allowed]
        if unknown:
            raise ToolError(f"unknown fields {unknown}; allowed: {allowed}")
        birthday = str(values.get("birthday") or "").strip()
        if birthday and not parse_iso(birthday):          # refused before anything is typed
            raise ToolError(f"birthday must be a real date written as YYYY-MM-DD, not '{birthday}'")
        notes, chosen, suggested = [], {}, {}
        # choices first: one that does not exist is refused before anything else is typed
        for name in sorted(values, key=lambda k: k not in CHOICES):
            value = values[name]
            if name in LINKS:
                said, options, held = await self._set_link(
                    name, value, (keep or {}).get(name, []), (confirmed or {}).get(name, []))
                notes += said
                chosen[name] = held
                if options:
                    suggested[name] = options
                continue
            value = str(value or "").strip()
            if name in CHOICES:
                chosen[name] = await self._choose(CHOICES[name], value)
                continue
            sel = FIELDS[name]
            await self._need(sel, f"The {name} field")
            if name == "birthday" and value:
                day = parse_iso(value)
                chosen[name] = day.isoformat()
                value = day.strftime(_strptime_format(s.get("date_format", "")))
            await self.driver.highlight(sel, name, pause=pace.FIELD_HIGHLIGHT_S)
            await self.driver.type_text(sel, value)
            await self.driver.commit(sel)
        await self.driver.settle(pace.TYPED_SETTLE_MS)
        out = await self.read_screen()
        if notes:
            out["notes"] = notes
        if chosen:
            out["chosen"] = chosen
        if suggested:
            out["suggested"] = suggested
        return out

    async def _choose(self, choice: Choice, value: str) -> str:
        """Pick an option of a list by its text; '' picks the empty one. Returns it as written."""
        d = self.driver
        box = f"{choice.box} .selectize-input"
        option = f"{choice.box} .selectize-dropdown .option"
        await self._need(box, f"The {choice.label} list")
        await self._touch(box, choice.label, pause=pace.FIELD_HIGHLIGHT_S)
        await self._need(option, f"The {choice.label} options")
        options = await d.visible_texts(option)
        found = next((i for i, text in enumerate(options) if text.lower() == value.lower()), None)
        if found is None:
            await d.commit(f"{box} input")                  # close the list, nothing chosen
            raise ToolError(f"{choice.label} has no option '{value}'; options: {[o for o in options if o]}")
        await d.click(option, index=found)
        await d.settle(pace.SHORT_SETTLE_MS)
        return options[found]

    async def _linked(self, name: str) -> list[str]:
        """The records a link field of the open form holds."""
        return split_names((await self.read_screen()).get("form", {}).get(name))

    async def _set_link(self, name: str, value: str | list, keep: list[str] = (),
                        confirmed: list[str] = ()) -> tuple[list[str], list[str], str]:
        """Link the record(s) called so, but only names the user has confirmed; for any other the
        autocomplete is shown and left open. Returns what to tell the user, the options shown (if
        a name waits for the user) and what the field now holds."""
        link = LINKS[name]
        wanted = split_names(value if link.many else [value or ""])
        await self._need(link.input, f"The {link.label} field")
        await self.driver.highlight(link.input, link.label, pause=pace.FIELD_HIGHLIGHT_S)
        if not wanted:                                       # '' clears the field
            if link.many:
                await self._unlink(link, keep=[])
                await self.driver.type_text(link.input, "")
            else:
                await self.driver.type_text(link.input, "")
                await self.driver.commit(link.input)
                await self.driver.settle(pace.SHORT_SETTLE_MS)
            return [], [], ", ".join(await self._linked(name))
        notes, picked, options = [], [], []
        for i, one in enumerate(wanted):
            already = [have for have in await self._linked(name) if have.lower() == one.lower()]
            if already:
                picked += already[:1]
                continue
            note, got, options = await self._pick(link, one, one.lower() in {c.lower() for c in confirmed})
            notes.append(note) if note else None
            if got:
                picked.append(got)
            if options:                                      # one list on the screen at a time
                if wanted[i + 1:]:
                    notes.append(f"the same for {', '.join(wanted[i + 1:])} afterwards")
                break
            if note:                                         # nothing matched: the rest goes on
                continue
        if link.replaces and len(picked) == len(wanted):     # all linked: they are the whole list
            await self._unlink(link, keep=[*picked, *keep])
        return notes, options, ", ".join(await self._linked(name))

    async def _pick(self, link: Link, name: str, confirmed: bool) -> tuple[str, str, list[str]]:
        """One record through the autocomplete: (what to tell, the name linked or '', the options
        shown). A name is clicked only if the user confirmed it from a list shown before."""
        d = self.driver
        await d.type_text(link.input, name)
        # The CRM also matches by other things than the name, so its answer may not have the text:
        # by the end of the wait whatever is shown is the answer.
        await d.wait_js(_answering(name), pace.SUGGESTION_MS)
        options = await d.visible_texts(SUGGESTION)
        exact = [i for i, t in enumerate(options) if t.lower() == name.lower()]
        if not options:
            if link.many:
                await d.type_text(link.input, "")
            else:
                await d.commit(link.input)                   # leaving it brings back what was linked,
                await d.settle(pace.SHORT_SETTLE_MS)         # a moment later
            left = "account left empty" if link.cell == "accounts" else f"nothing linked for it in {link.label}"
            return f"no existing {link.noun} matches '{name}'; {left}", "", []
        if not (confirmed and exact):                        # leave the list open and frame it
            await d.show([{"css": SUGGESTIONS, "label": f"{link.label}: choose one"}], ttl_ms=SUGGESTIONS_TTL_MS)
            shown = options[:5]
            return (f"the CRM suggests for {link.label} '{name}': {shown}; read them to the user and ask "
                    f"which one (even if there is only one); then call fill_fields again with the chosen name, or with '' if they want none of them",
                    "", shown)
        await self._touch(SUGGESTION, link.label, text=options[exact[0]], pause=pace.NAV_HIGHLIGHT_S)
        await d.settle(pace.SHORT_SETTLE_MS)
        return "", options[exact[0]], []

    async def drop_suggestions(self, name: str) -> None:
        """Close the list left open for a link field and take out the text typed to get it; what was
        linked before stays."""
        link = LINKS[name]
        await self._need(link.input, f"The {link.label} field")
        if link.many:
            await self.driver.type_text(link.input, "")
        await self.driver.commit(link.input)                 # a single link comes back by itself
        await self.driver.settle(pace.SHORT_SETTLE_MS)

    async def _unlink(self, link: Link, keep: list[str]) -> None:
        """Remove the chips that are not to be kept."""
        names = await self.driver.visible_texts(link.chips)
        kept = {k.lower() for k in keep}
        for i in reversed(range(len(names))):
            if names[i].lower() not in kept:
                await self.driver.click(f"{link.chips} [data-action=clearLink]", index=i)
        await self.driver.settle(pace.SHORT_SETTLE_MS)

    async def save(self, expected: dict[str, str]) -> dict:
        """Save only if the form holds exactly what the user confirmed."""
        s = await self.read_screen()
        if not s.get("editing"):
            raise ToolError("no contact form is open")
        diff = compare_form(expected, s.get("form", {}))
        if diff:
            return {"saved": False, "reason": "form differs from the confirmed values", "differences": diff, **s}
        await self._need(LANDMARKS["save_button"], "The Save button")
        await self._touch(LANDMARKS["save_button"], "Save")
        return await self._after_save()

    async def answer_dialog(self, choice: str) -> dict:
        """Press a button in the open dialog, e.g. the duplicate warning."""
        s = await self.read_screen()
        if not s.get("dialog"):
            raise ToolError("no dialog is open")
        if not await self.driver.visible(DIALOG_BUTTON, text=choice):
            raise ToolError(f"the dialog has no '{choice}' button; it has {s['dialog'].get('buttons')}")
        await self._touch(DIALOG_BUTTON, choice, text=choice)
        if choice.strip().lower() not in DISMISS_BUTTONS:
            return await self._after_save()
        await self.driver.wait_js(_DIALOG_CLOSED, pace.LEAVE_MS)   # a timeout is judged from the screen below
        await self.driver.settle()
        return judge_save(await self.read_screen(), pressed_save=False)

    async def open_match(self, record_id: str) -> dict:
        """Open a record listed in the dialog by clicking its name (leaves the form unsaved)."""
        s = await self.read_screen()
        ids = [m["id"] for m in ((s.get("dialog") or {}).get("matches") or [])]
        if record_id not in ids:
            raise ToolError(f"that record is not in the dialog; it lists {ids}")
        link = f'.modal tr[data-id="{record_id}"] a.link'
        await self._step(link, "Open")
        await self.driver.wait_js(_ASKED_OR_RECORD, pace.LEAVE_MS)
        if await self.driver.visible(DIALOG_BUTTON, text="Yes"):   # "leave the unsaved form?"
            await self.driver.click(DIALOG_BUTTON, text="Yes")
        if not await self.driver.wait_js(_ON_CONTACT_RECORD, pace.RECORD_MS):
            raise ToolError("the contact did not open")
        await self.driver.settle()
        return await self.read_screen()

    async def cancel_form(self) -> dict:
        """Cancel the form from wherever we are: a dialog standing over it is closed first."""
        await self._close_dialog()
        await self._need(LANDMARKS["cancel_button"], "The Cancel button")
        await self._touch(LANDMARKS["cancel_button"], "Cancel")
        await self.driver.wait_js(_ASKED_OR_FORM_CLOSED, pace.LEAVE_MS)
        if await self.driver.visible(DIALOG_BUTTON, text="Yes"):  # "discard changes?"
            await self.driver.click(DIALOG_BUTTON, text="Yes")
        await self.driver.settle()
        return await self.read_screen()

    async def _close_dialog(self) -> None:
        dialog = (await self.read_screen()).get("dialog")
        if not dialog:
            return
        buttons = dialog.get("buttons") or []
        close = next((b for b in buttons if b.strip().lower() in CLOSE_BUTTONS), None)
        if close is None:
            raise ToolError(f"a dialog is open and has no Cancel or Close button; it has {buttons}")
        await self._touch(DIALOG_BUTTON, close, text=close)
        if not await self.driver.wait_js(_DIALOG_CLOSED, pace.LEAVE_MS):
            raise ToolError("the dialog did not close")
        await self.driver.settle()

    async def show(self, targets: list[tuple[str, str]], one_by_one: bool = False,
                   hold_s: float = pace.POINT_HOLD_S) -> list[bool]:
        """Frame several landmarks: (name, label) pairs. Returns which were on screen.

        Together: all frames at once (alternatives, "these three fields").
        One by one: each frame in turn, for walking through a list while talking.
        """
        unknown = [t for t, _ in targets if t not in LANDMARKS]
        if unknown:
            raise ToolError(f"unknown targets {unknown}")
        items = [{"css": LANDMARKS[t], "label": label} for t, label in targets]
        if not one_by_one:
            return await self.driver.show(items, ttl_ms=int(hold_s * 1000) + pace.POINT_TOGETHER_EXTRA_MS)
        found = []
        for it in items:
            found += await self.driver.show([it], ttl_ms=int(hold_s * 1000) + pace.POINT_EXTRA_MS)
            await asyncio.sleep(hold_s if found[-1] else 0)
        return found

    # -- helpers ----------------------------------------------------------

    async def _after_save(self) -> dict:
        await self.driver.wait_js(_SAVE_SETTLED, pace.SAVE_MS)  # a timeout is judged from the screen below
        await self.driver.settle()
        return judge_save(await self.read_screen())

    async def _leave_form_if_clean(self) -> None:
        s = await self.read_screen()
        if s.get("editing") and s.get("form"):
            raise ToolError("a contact form with unsaved values is open; save it or cancel it first")


def judge_save(s: dict, pressed_save: bool = True) -> dict:
    """Decide from the screen alone whether a save happened.

    A form that is still open with no error and no dialog after Save is not
    "not saved": the CRM may still be working (the first save loads the record
    layout). Then the answer is "no result yet" (saved: None), so the agent
    looks again instead of pressing Save twice and creating a duplicate.
    """
    if s.get("dialog"):
        return {"saved": False, "reason": "a dialog appeared", **s}
    if s["view"] == "contact_record" and not s.get("editing"):
        m = re.search(r"#Contact/view/(\w+)", s.get("hash", ""))
        return {"saved": True, "record_id": m.group(1) if m else None, **s}
    if s.get("errors") or s.get("messages"):
        return {"saved": False, "reason": "the CRM did not accept the form", **s}
    if not pressed_save:
        return {"saved": False, "reason": "the dialog is closed; the form is still open, nothing saved", **s}
    return {"saved": None, "reason": "no result yet: the form is still open and shows no error", **s}


def full_phone(number: str, dial_code: str) -> str:
    """The whole number as the CRM will store it: "+380" + "44 123 4567"."""
    number = number.strip()
    if number.startswith("+") or not dial_code:
        return number
    return f"{dial_code} {number}"


def compare_form(expected: dict[str, str], actual: dict[str, str]) -> dict[str, dict]:
    """Fields where the form differs from what the user confirmed.

    Whitespace and letter case in emails are ignored, phone numbers are
    compared as whole numbers (country code included) by digits, dates as
    dates, teams in any order, and the CRM's default phone type is the same as
    none said; everything else must match exactly, so a corrected spelling that
    never reached the form blocks the save.
    """
    def norm(k: str, v: str | None) -> str:
        v = re.sub(r"\s+", " ", (v or "").strip())
        if k == "email":
            v = v.lower()
        if k == "phone":
            v = re.sub(r"\D", "", v)
        if k == "birthday" and parse_iso(v):
            v = parse_iso(v).isoformat()
        if k == "teams":
            v = ", ".join(sorted(split_names(v)))
        if k == "phoneType" and v == DEFAULT_PHONE_TYPE:
            v = ""
        return v

    out = {}
    for k in sorted(set(expected) | set(actual)):
        conf, shown = expected.get(k, ""), actual.get(k, "")
        if norm(k, conf) == norm(k, shown):
            continue
        d = {"confirmed": conf, "on_screen": shown}
        if k == "phone" and not conf.strip().startswith("+") and norm(k, shown).endswith(norm(k, conf)):
            d["hint"] = "the CRM adds a country code the user has not confirmed; ask which country"
        out[k] = d
    return out
