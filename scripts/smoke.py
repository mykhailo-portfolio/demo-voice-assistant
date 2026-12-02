"""Drive the tools against EspoCRM, without voice.

    python scripts/smoke.py [--headed]            # local stand, stand/docker-compose.yml
    python scripts/smoke.py --public [--headed]   # the shared public demo

Creates one contact per run (a random surname), so it can be re-run without
hitting the duplicate warning; the second save checks that warning on purpose.
"""

from __future__ import annotations

import asyncio
import json
import random
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.async_api import async_playwright  # noqa: E402

from app.config import espo_from_env  # noqa: E402
from app.espo import EspoTools  # noqa: E402

PHONE = "+1 617 555 0142"  # a valid US number: EspoCRM 9 rejects malformed ones


def show(step: str, result: dict) -> None:
    print(f"\n== {step}\n{json.dumps(result, ensure_ascii=False, indent=1)[:1200]}")


# Records from scripts/seed_stand.py: search query -> name the record page must show.
CONFUSERS = {
    "Withdeal": "Rita Withdeal",              # linked deal: its panel has its own "name" cell
    "Everything": "Clara Everything",         # every panel of the page has something
    "Twocompanies": "Dana Twocompanies",      # two accounts with roles
    "Manychannels": "Priya Manychannels",     # three emails, three phones
    "O'Brien": "Siobhan O'Brien",
    "Kovalenkó": "Olena Kovalenkó",
    "Wolfeschlegel": "Hubert Blaine Wolfeschlegelsteinhausenbergerdorff",
    "Bareminimum": "Bareminimum",             # surname only
}
NOISE = ("Seed Deal", "Everything:", "Noise ", "Met at the conference")


async def confusers(t: EspoTools) -> None:
    for query, name in CONFUSERS.items():
        r = await t.find_contact(query)
        rows = [row for row in r.get("rows", []) if name.split()[-1] in row["text"]]
        assert rows, f"{query}: not found, run scripts/seed_stand.py first ({r.get('rows')})"
        r = await t.open_contact(rows[0]["id"])
        shown = r.get("shown", {})
        print(f"\n== record: {name}\n   {shown}")
        assert shown.get("name") == name, shown
        leaked = [v for v in shown.values() if any(n in v for n in NOISE)]
        assert not leaked, f"{name}: related-panel values read as record fields: {leaked}"
    r = await t.find_contact("John Smith")
    smiths = [row for row in r.get("rows", []) if "John Smith" in row["text"]]
    print(f"\n== namesakes: {[row['text'] for row in smiths]}")
    assert len(smiths) >= 2, smiths


async def main(headed: bool, public: bool) -> int:
    last = "Smoke" + "".join(random.choices(string.ascii_lowercase, k=5)).capitalize()
    email = f"{last.lower()}@example.com"
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not headed)
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        t = espo_from_env(page, public)
        print("stand:", t.base_url)
        await t.login()
        show("start_new_contact", await t.start_new_contact())
        show("fill_fields", await t.fill_fields({
            "firstName": "Jon", "lastName": last, "email": email, "phone": PHONE,
            "city": "Dublin", "account": "Zzz no such account",
        }))
        # user corrects the name before Save, model forgets to fill it -> blocked
        r = await t.save({"firstName": "John", "lastName": last, "email": email,
                          "phone": PHONE, "city": "Dublin"})
        show("save with stale form (must refuse)", r)
        assert r["saved"] is False and "firstName" in r["differences"]
        show("fill correction", await t.fill_fields({"firstName": "John"}))
        r = await t.save({"firstName": "John", "lastName": last, "email": email,
                          "phone": PHONE, "city": "Dublin"})
        show("save", r)
        assert r["saved"] is True, r
        # same name again -> duplicate dialog
        await t.start_new_contact()
        await t.fill_fields({"firstName": "John", "lastName": last})
        r = await t.save({"firstName": "John", "lastName": last})
        show("duplicate save", r)
        assert r.get("dialog"), r
        show("answer Cancel", await t.answer_dialog("Cancel"))
        show("cancel_form", await t.cancel_form())
        # a malformed email must come back as a CRM validation error, not as "saved"
        await t.start_new_contact()
        await t.fill_fields({"firstName": "Val", "lastName": last + "x", "email": "not-an-email"})
        r = await t.save({"firstName": "Val", "lastName": last + "x", "email": "not-an-email"})
        show("save with invalid email (must report the error)", r)
        assert r["saved"] is False and "emailAddress" in r.get("errors", []), r
        r = await t.cancel_form()
        # the full list is longer than one screen: the agent must know it sees only part
        print(f"\n== full list: {r.get('list')}")
        assert r["view"] == "contact_list" and r["list"]["more"] is True, r.get("list")
        assert r["list"]["on_screen"] >= len(r["rows"]), r["list"]
        show("find_contact", r := await t.find_contact(last))
        print(f"   list: {r.get('list')}")
        assert r["list"]["more"] is False, r["list"]
        if r.get("rows"):
            show("open_contact", await t.open_contact(r["rows"][0]["id"]))
        if not public:
            await confusers(t)
        await browser.close()
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--headed" in sys.argv, "--public" in sys.argv)))
