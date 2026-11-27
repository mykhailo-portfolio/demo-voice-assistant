"""Tools the voice agent uses to operate EspoCRM, plus how they read the screen.

The model never sends selectors or coordinates. It calls tools in CRM terms
("fill lastName", "save") and every tool answers with what is on screen
afterwards, read from the DOM. The agent is told to report only what a tool
result confirms, so "saved" always means the record page was opened and read.

This module is the core: what to read, what to type, how to judge the result.
It touches the page only through a Driver (app/driver.py), so the same logic
can run through a remote Playwright browser or, later, from inside the page.

Selectors rely on EspoCRM's own data attributes (`.cell[data-name]`,
`button[data-action]`), which are stable across its themes and versions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.driver import Driver

# What the model may write -> selector inside the edit form.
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
    "description": 'textarea[data-name="description"]',
}
# The account is a link field with autocomplete, handled separately.
ACCOUNT_INPUT = '.cell[data-name="accounts"] input.main-element'
SUGGESTION = ".autocomplete-suggestions .autocomplete-suggestion"
DIALOG_BUTTON = ".modal .modal-footer button, .modal .modal-header button"

# Things the agent can point at while explaining.
LANDMARKS: dict[str, str] = {
    "contacts_menu": '#navbar a[href="#Contact"]',
    "create_contact_button": '.page-header a[data-action="create"]',
    "save_button": 'button[data-action="save"]',
    "cancel_button": 'button[data-action="cancel"], button[data-action="cancelEdit"]',
    "edit_button": 'button[data-action="edit"]',
    "search_box": 'input[data-name="textFilter"]',
    **{f"field:{k}": v for k, v in FIELDS.items()},
    "field:account": ACCOUNT_INPUT,
}

# Page predicates the core waits on; plain JS, so any driver can evaluate them.
_ON_CONTACT_LIST = "() => /^#Contact\\/?$|^#Contact\\?/.test(location.hash)"
_ON_CONTACT_RECORD = "() => /^#Contact\\/view\\//.test(location.hash)"
_SAVE_SETTLED = (
    "() => /^#Contact\\/view\\//.test(location.hash)"
    " && !document.querySelector('.record input[data-name=\"lastName\"]:not([type=hidden])')"
    " || [...document.querySelectorAll('.modal')].some(m => m.getClientRects().length > 0)"
    " || !!document.querySelector('.cell.has-error')"
)


class ToolError(Exception):
    """A failure the agent should hear about in plain words."""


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
      if (!vis(c)) continue;
      const f = c.querySelector('.field');
      const v = txt(f || c);
      if (v && v !== 'None') shown[c.dataset.name] = v;
    }
  }

  let rows = null;
  if (view === 'contact_list') {
    rows = [...document.querySelectorAll('.list table tbody tr[data-id]')].slice(0, 8).map(r => ({
      id: r.dataset.id,
      text: txt(r).slice(0, 120),
    }));
  }
  const accounts = [...document.querySelectorAll(
    '.cell[data-name="accounts"] .link-container .link-item, .cell[data-name="accounts"] .list-group-item')]
    .map(e => e.innerText.trim()).filter(Boolean);
  // EspoCRM 9 shows the country code apart from the number (intl-tel-input).
  const dial = document.querySelector('.cell[data-name="phoneNumber"] .iti__selected-dial-code');
  const phoneDialCode = dial && vis(dial) ? dial.innerText.trim() : '';
  return { view, hash, title: document.title, editing, dialog, errors, messages, shown, rows, accounts,
           phoneDialCode };
}
"""


async def read_screen(d: Driver) -> dict:
    """Compact description of what the user currently sees."""
    s = await d.evaluate(READ_JS)
    accounts = s.pop("accounts", None) or []
    dial = s.pop("phoneDialCode", "") or ""
    if s["editing"]:
        s["form"] = await form_values(d, accounts, dial)
    return {k: v for k, v in s.items() if v not in (None, [], {}, False) or k == "view"}


async def form_values(d: Driver, accounts: list[str] | None = None, dial_code: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for name, sel in FIELDS.items():
        v = (await d.value(sel)).strip()
        if v:
            out[name] = v
    if "phone" in out:
        out["phone"] = full_phone(out["phone"], dial_code)
    if accounts:
        out["account"] = ", ".join(accounts)
    return out


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------

@dataclass
class EspoTools:
    driver: Driver
    base_url: str
    username: str | None = None   # the public demo needs none: its login form is pre-filled
    password: str | None = None

    async def _need(self, css: str, what: str, timeout_ms: int = 8000, text: str | None = None) -> None:
        if not await self.driver.wait_visible(css, timeout_ms, text):
            raise ToolError(f"{what} is not on the screen")

    async def _touch(self, css: str, label: str, text: str | None = None) -> None:
        """Point at an element, then click it, so the viewer sees what happens."""
        await self.driver.highlight(css, label, text)
        await self.driver.click(css, text)

    async def read_screen(self) -> dict:
        return await read_screen(self.driver)

    async def login(self) -> None:
        d = self.driver
        await d.goto(self.base_url)
        await self._need("#btn-login", "The login button", timeout_ms=30000)
        if self.password:
            await d.type_text("#field-userName", self.username or "admin", instant=True)
            await d.type_text("#field-password", self.password, instant=True)
        await d.click("#btn-login")
        if not await d.wait_js("() => !!document.querySelector('a[href=\"#Contact\"]')", 30000):
            raise ToolError("login did not finish")
        await d.settle()

    # -- navigation -------------------------------------------------------

    async def open_contacts(self) -> dict:
        await self._leave_form_if_clean()
        await self._need(LANDMARKS["contacts_menu"], "The Contacts menu item")
        await self._touch(LANDMARKS["contacts_menu"], "Contacts")
        if not await self.driver.wait_js(_ON_CONTACT_LIST):
            raise ToolError("the Contacts list did not open")
        await self.driver.settle()
        return await self.read_screen()

    async def start_new_contact(self) -> dict:
        s = await self.read_screen()
        if s["view"] == "contact_create":
            return {"note": "the create form is already open", **s}
        if s["view"] != "contact_list":
            await self.open_contacts()
        await self._need(LANDMARKS["create_contact_button"], "The Create Contact button")
        await self._touch(LANDMARKS["create_contact_button"], "Create Contact")
        await self._need(FIELDS["lastName"], "The new contact form", timeout_ms=10000)
        await self.driver.settle(300)
        return await self.read_screen()

    async def find_contact(self, query: str) -> dict:
        s = await self.read_screen()
        if s["view"] != "contact_list":
            await self.open_contacts()
        box = LANDMARKS["search_box"]
        await self._need(box, "The search box")
        await self.driver.highlight(box, "Search")
        await self.driver.type_text(box, query)
        await self.driver.press(box, "Enter")
        await self.driver.settle(900)
        return await self.read_screen()

    async def open_contact(self, contact_id: str) -> dict:
        if not re.fullmatch(r"[0-9a-f]{8,24}", contact_id or ""):
            raise ToolError("that is not a contact id from the list")
        link = f'.list tr[data-id="{contact_id}"] a.link'
        if await self.driver.visible(link):
            await self._touch(link, "Open")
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
        await self._touch(LANDMARKS["edit_button"], "Edit")
        await self._need(FIELDS["lastName"], "The edit form")
        return await self.read_screen()

    # -- form -------------------------------------------------------------

    async def fill_fields(self, values: dict[str, str]) -> dict:
        s = await self.read_screen()
        if not s.get("editing"):
            raise ToolError("no contact form is open; start a new contact or edit one first")
        unknown = [k for k in values if k not in FIELDS and k != "account"]
        if unknown:
            raise ToolError(f"unknown fields {unknown}; allowed: {[*FIELDS, 'account']}")
        notes = []
        for name, value in values.items():
            value = (value or "").strip()
            if name == "account":
                notes.append(await self._set_account(value))
                continue
            sel = FIELDS[name]
            await self._need(sel, f"The {name} field")
            await self.driver.highlight(sel, name, pause=0.25)
            await self.driver.type_text(sel, value)
            await self.driver.press(sel, "Tab")
        await self.driver.settle(250)
        out = await self.read_screen()
        notes = [n for n in notes if n]
        if notes:
            out["notes"] = notes
        return out

    async def _set_account(self, name: str) -> str:
        d = self.driver
        await self._need(ACCOUNT_INPUT, "The account field")
        await d.highlight(ACCOUNT_INPUT, "Account", pause=0.25)
        if not name:
            await d.type_text(ACCOUNT_INPUT, "")
            return ""
        await d.type_text(ACCOUNT_INPUT, name)
        if not await d.wait_visible(SUGGESTION, 4000):
            await d.type_text(ACCOUNT_INPUT, "")
            return f"no existing account matches '{name}'; account left empty"
        options = await d.visible_texts(SUGGESTION)
        exact = [i for i, t in enumerate(options) if t.lower() == name.lower()]
        if not exact and len(options) > 1:
            await d.type_text(ACCOUNT_INPUT, "")
            return f"several accounts match '{name}': {options[:5]}; ask which one"
        await d.click(SUGGESTION, index=exact[0] if exact else 0)
        await d.settle(300)
        return ""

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
        return await self._after_save()

    async def cancel_form(self) -> dict:
        await self._need(LANDMARKS["cancel_button"], "The Cancel button")
        await self._touch(LANDMARKS["cancel_button"], "Cancel")
        await self.driver.settle(600)
        if await self.driver.visible(DIALOG_BUTTON, text="Yes"):  # "discard changes?"
            await self.driver.click(DIALOG_BUTTON, text="Yes")
        await self.driver.settle()
        return await self.read_screen()

    async def point_at(self, target: str) -> dict:
        sel = LANDMARKS.get(target)
        if not sel:
            raise ToolError(f"unknown target; allowed: {list(LANDMARKS)}")
        await self._need(sel, target)
        await self.driver.highlight(sel, target.split(":")[-1], pause=0.2)
        return {"pointed_at": target}

    # -- helpers ----------------------------------------------------------

    async def _after_save(self) -> dict:
        await self.driver.wait_js(_SAVE_SETTLED)  # a timeout is judged from the screen below
        await self.driver.settle()
        return judge_save(await self.read_screen())

    async def _leave_form_if_clean(self) -> None:
        s = await self.read_screen()
        if s.get("editing") and s.get("form"):
            raise ToolError("a contact form with unsaved values is open; save it or cancel it first")


def judge_save(s: dict) -> dict:
    """Decide from the screen alone whether a save happened."""
    if s.get("dialog"):
        return {"saved": False, "reason": "a dialog appeared", **s}
    if s["view"] == "contact_record" and not s.get("editing"):
        m = re.search(r"#Contact/view/(\w+)", s.get("hash", ""))
        return {"saved": True, "record_id": m.group(1) if m else None, **s}
    return {"saved": False, "reason": "the form is still open; nothing was saved", **s}


def full_phone(number: str, dial_code: str) -> str:
    """The whole number as the CRM will store it: "+380" + "44 123 4567"."""
    number = number.strip()
    if number.startswith("+") or not dial_code:
        return number
    return f"{dial_code} {number}"


def compare_form(expected: dict[str, str], actual: dict[str, str]) -> dict[str, dict]:
    """Fields where the form differs from what the user confirmed.

    Whitespace and letter case in emails are ignored, phone numbers are
    compared as whole numbers (country code included) by digits; everything
    else must match exactly, so a corrected spelling that never reached the
    form blocks the save.
    """
    def norm(k: str, v: str | None) -> str:
        v = re.sub(r"\s+", " ", (v or "").strip())
        if k == "email":
            v = v.lower()
        if k == "phone":
            v = re.sub(r"\D", "", v)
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
