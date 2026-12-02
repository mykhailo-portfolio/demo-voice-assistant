"""App and process maps as data, loaded once and checked on load.

A broken map (a target pointing at a missing screen, a workflow field with no
rules, an unknown "need") fails here, at start-up, not in the middle of a
conversation. Whether the maps agree with the code's selectors is checked by
tests/test_maps.py.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

HERE = Path(__file__).parent
NEEDS = ("required", "recommended", "optional")
READBACK = ("when_asked", "after_change")
AGENT_ROLES = ("fill", "explain", "not_supported")
SECTION_ROLES = ("works", "explain")


class MapError(ValueError):
    pass


@dataclass(frozen=True)
class Maps:
    app: dict
    process: dict

    # -- app map ---------------------------------------------------------

    def landmarks(self) -> dict[str, dict]:
        """Every landmark of every screen: name -> {where, screen}."""
        out: dict[str, dict] = {}
        for screen, spec in self.app["screens"].items():
            for name, lm in (spec.get("landmarks") or {}).items():
                out.setdefault(name, {**lm, "screen": screen})
        return out

    def field_info(self, name: str) -> dict:
        return self.app["fields"][name]

    def fillable(self) -> set[str]:
        return {n for n, f in self.app["fields"].items() if f["agent"] == "fill"}

    def is_duplicate_dialog(self, dialog: dict | None) -> bool:
        """The CRM's "this might already exist" modal, as read from the screen."""
        return self.app["dialogs"]["duplicate_warning"]["text_contains"] in (dialog or {}).get("text", "")

    def idea(self, screen: str) -> str | None:
        return (self.app["screens"].get(screen) or {}).get("idea")

    # -- process map -----------------------------------------------------

    def workflow(self, name: str) -> dict:
        return self.process["workflows"][name]

    def field_rules(self, name: str) -> dict:
        return self.process["fields"][name]

    def form_fields(self, name: str) -> list[str]:
        """Process field -> form fields it covers ("address" -> city, street…)."""
        rules = self.field_rules(name)
        return list(rules.get("group") or [name])


def load(app_path: Path = HERE / "app.yaml", process_path: Path = HERE / "process.yaml") -> Maps:
    maps = Maps(_read(app_path), _read(process_path))
    problems = _check_app(maps.app) + _check_process(maps.process, maps.app)
    if problems:
        raise MapError("maps are inconsistent:\n  " + "\n  ".join(problems))
    return maps


@lru_cache(maxsize=1)
def default() -> Maps:
    return load()


def _read(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MapError(f"{path.name}: not a mapping")
    return data


def _check_app(app: dict) -> list[str]:
    p: list[str] = []
    screens = app.get("screens") or {}
    if not screens:
        p.append("app: no screens")
    for name, spec in screens.items():
        if not (spec or {}).get("what"):
            p.append(f"screen {name}: no 'what'")
        for lm, v in ((spec or {}).get("landmarks") or {}).items():
            if not (v or {}).get("where"):
                p.append(f"screen {name}: landmark {lm} has no 'where'")
        for f in (spec or {}).get("shows") or []:
            if f not in (app.get("fields") or {}):
                p.append(f"screen {name}: shows '{f}', which is not in fields")
    for f, v in (app.get("fields") or {}).items():
        if not (v or {}).get("label") or not v.get("what"):
            p.append(f"field {f}: needs 'label' and 'what'")
        if (v or {}).get("agent") not in AGENT_ROLES:
            p.append(f"field {f}: agent must be one of {AGENT_ROLES}")
    if not app.get("fields"):
        p.append("app: no fields")
    for name, sec in (app.get("sections") or {}).items():
        if (sec or {}).get("agent") not in SECTION_ROLES or not sec.get("what"):
            p.append(f"section {name}: needs 'what' and agent in {SECTION_ROLES}")
        if (sec or {}).get("group") not in (app.get("section_groups") or {}):
            p.append(f"section {name}: group '{(sec or {}).get('group')}' is not in section_groups")
    return p


def _check_process(process: dict, app: dict) -> list[str]:
    p: list[str] = []
    rules = process.get("fields") or {}
    form = {n for n, f in (app.get("fields") or {}).items() if (f or {}).get("agent") == "fill"}
    workflows = process.get("workflows") or {}
    for name, spec in (app.get("screens") or {}).items():
        if (spec or {}).get("idea") and spec["idea"] not in workflows:
            p.append(f"screen {name}: idea '{spec['idea']}' is not a workflow")
    for name, r in rules.items():
        if (r or {}).get("need") not in NEEDS:
            p.append(f"field {name}: need must be one of {NEEDS}")
        for member in (r or {}).get("group") or [name]:
            if member not in form:
                p.append(f"field {name}: '{member}' is not a field the agent can fill")
    for name, wf in (process.get("workflows") or {}).items():
        for f in wf.get("fields") or []:
            if f not in rules:
                p.append(f"workflow {name}: field '{f}' has no rules")
    for name, wf in (process.get("workflows") or {}).items():
        if (wf or {}).get("readback") not in READBACK:
            p.append(f"workflow {name}: readback must be one of {READBACK}")
    stop_words = (process.get("save_gate") or {}).get("stop_words") or []
    if not stop_words or not all(isinstance(w, str) and w.strip() for w in stop_words):
        p.append("save_gate: stop_words must be a list of non-empty strings")
    return p
