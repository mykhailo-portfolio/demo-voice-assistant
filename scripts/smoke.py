"""Drive the tools against EspoCRM, without voice.

    python scripts/smoke.py [--headed]            # local stand, stand/docker-compose.yml
    python scripts/smoke.py --public [--headed]   # the shared public demo

Creates one contact per run (a random surname), so it can be re-run without
hitting the duplicate warning; the second save checks that warning on purpose.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.async_api import async_playwright  # noqa: E402

from app.driver import PlaywrightDriver  # noqa: E402
from app.espo import EspoTools  # noqa: E402

PHONE = "+1 617 555 0142"  # a valid US number: EspoCRM 9 rejects malformed ones
PUBLIC = "https://demo.us.espocrm.com/"
LOCAL = os.getenv("STAND_URL", "http://localhost:8080/")


def show(step: str, result: dict) -> None:
    print(f"\n== {step}\n{json.dumps(result, ensure_ascii=False, indent=1)[:1200]}")


async def main(headed: bool, public: bool) -> int:
    last = "Smoke" + "".join(random.choices(string.ascii_lowercase, k=5)).capitalize()
    email = f"{last.lower()}@example.com"
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not headed)
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        if public:
            t = EspoTools(PlaywrightDriver(page), PUBLIC)
        else:
            t = EspoTools(PlaywrightDriver(page), LOCAL, os.getenv("STAND_ADMIN_USERNAME", "admin"),
                          os.getenv("STAND_ADMIN_PASSWORD", "admin-local"))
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
        show("cancel_form", await t.cancel_form())
        show("find_contact", r := await t.find_contact(last))
        if r.get("rows"):
            show("open_contact", await t.open_contact(r["rows"][0]["id"]))
        await browser.close()
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--headed" in sys.argv, "--public" in sys.argv)))
