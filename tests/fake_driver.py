"""A scripted driver: the screen is a dict, clicks run handlers that change it.

Lets the core be tested for situations that are awkward to produce on a real
CRM: a save that fails on the server, a dialog that appears, a slow page.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.espo import FIELDS, READ_JS


class FakeDriver:
    def __init__(self, screen: dict | None = None, form: dict[str, str] | None = None) -> None:
        self.screen = {
            "view": "contact_create", "hash": "#Contact/create", "title": "Create Contact",
            "editing": True, "dialog": None, "errors": [], "messages": [], "shown": None, "rows": None,
            "accounts": [], "phoneDialCode": "",
            **(screen or {}),
        }
        self.form = dict(form or {})           # field name -> value, as on screen
        self.on_click: dict[str, Callable[[FakeDriver], None]] = {}
        self.actions: list[tuple] = []         # what the core asked the page to do
        self.waits: list[tuple[str, int]] = [] # (predicate, timeout) the core waited on
        self.hidden: set[str] = set()          # css selectors that are not on screen
        self.highlights: list[tuple] = []      # (css, label, text, pause) of each frame before an action

    # -- reading
    async def evaluate(self, js: str, arg: Any = None) -> Any:
        assert js == READ_JS, "the core reads the screen only through READ_JS"
        return dict(self.screen)

    async def value(self, css: str) -> str:
        name = next((n for n, sel in FIELDS.items() if sel == css), None)
        return self.form.get(name, "") if self.screen["editing"] else ""

    async def visible(self, css: str, text: str | None = None) -> bool:
        return True

    async def wait_visible(self, css: str, timeout_ms: int = 8000, text: str | None = None) -> bool:
        return True

    async def wait_js(self, predicate_js: str, timeout_ms: int = 10000) -> bool:
        self.waits.append((predicate_js, timeout_ms))
        return True

    async def visible_texts(self, css: str) -> list[str]:
        return []

    # -- acting
    async def goto(self, url: str) -> None:
        self.actions.append(("goto", url))

    async def click(self, css: str, text: str | None = None, index: int = 0) -> None:
        self.actions.append(("click", css, text))
        for key, handler in self.on_click.items():
            if key in css or key == text:
                handler(self)

    async def type_text(self, css: str, text: str, instant: bool = False) -> None:
        self.actions.append(("type", css, text))
        name = next((n for n, sel in FIELDS.items() if sel == css), None)
        if name:
            self.form[name] = text

    async def press(self, css: str, key: str) -> None:
        self.actions.append(("press", css, key))

    async def commit(self, css: str) -> None:
        self.actions.append(("commit", css))

    async def highlight(self, css: str, label: str = "", text: str | None = None, pause: float = 0.45) -> None:
        self.highlights.append((css, label, text, pause))

    async def show(self, items: list[dict], ttl_ms: int = 2500) -> list[bool]:
        self.actions.append(("show", [(i["css"], i.get("label")) for i in items]))
        return [i["css"] not in self.hidden for i in items]

    async def clear_highlights(self) -> None:
        self.actions.append(("clear",))

    async def settle(self, ms: int = 600) -> None:
        pass

    def clicked(self, fragment: str) -> bool:
        return any(a[0] == "click" and fragment in a[1] for a in self.actions)
