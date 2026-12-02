"""The rest of the contact form, through the agent's tools and the save gate, without voice.

    python scripts/smoke_fields.py [--headed]            # local stand: create, then correct
    python scripts/smoke_fields.py --public [--headed]   # the shared public demo: create only

Creates one contact per run (a random surname). The stand has no Birthday field and
one team; the public demo has the field and several teams.
"""

from __future__ import annotations

import asyncio
import random
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.async_api import async_playwright  # noqa: E402

from app import tools  # noqa: E402
from app.config import espo_from_env  # noqa: E402


def check(what: str, ok: bool, detail: object = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'}  {what}" + ("" if ok else f"\n      {detail}"))
    if not ok:
        raise SystemExit(1)


async def main(headed: bool, public: bool) -> int:
    last = "Smoke" + "".join(random.choices(string.ascii_lowercase, k=5)).capitalize()
    user, teams = ("Jack Adams", ["Sales", "Support"]) if public else ("Admin", ["Seed noise v1"])
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=not headed)
        page = await browser.new_page(viewport={"width": 1440, "height": 900})
        espo = espo_from_env(page, public)
        await espo.login()
        ctx = tools.ToolContext(espo)

        async def call(name: str, args: dict | None = None) -> dict:
            return await tools.call(ctx, name, args, answers=ctx.model_response_started())

        async def link_all(values: dict) -> dict:
            """Records are linked in two steps: the CRM's list is shown, the user answers, then it is picked."""
            r = await call("fill_fields", {"values": values})
            for _ in range(6):
                suggested = r["result"].get("suggested")
                if not suggested:
                    return r
                print("       offered:", suggested)
                ctx.user_message("yes, that one")
                r = await call("fill_fields", {"values": values})
            raise SystemExit(f"still waiting for the user: {r['result']}")

        async def approve() -> dict:
            back = await call("read_back")
            check("read back", back["ok"], back)
            print("      ", back["result"])
            ctx.user_message("yes, save it")
            r = await call("save", {"user_said": "yes, save it"})
            if r["ok"] and r["result"]["saved"] is None:          # a slow CRM: look again, never press twice
                await page.wait_for_timeout(15000)
                r = await call("read_screen")
                r["result"] = {"saved": r["task"]["stage"] == "done"}
            check("saved after the yes", r["ok"] and r["result"]["saved"] is True, r)
            return r

        print("CRM:", espo.base_url, "surname:", last)
        await call("start_new_contact")
        ctx.user_message("the details")
        r = await call("fill_fields", {"values": {"salutation": "Sir", "lastName": last}})
        check("a salutation that is not there is refused with the list",
              not r["ok"] and "Dr." in r["error"] and not r["screen"].get("dialog"), r)
        values = {"salutation": "dr.", "firstName": "Ada", "lastName": last, "phone": "+353 87 555 0142",
                  "phoneType": "Office", "assignedUser": user, "teams": teams, "description": "smoke of all fields"}
        if public:
            values["birthday"] = "1953-09-14"
        r = await call("fill_fields", {"values": values})
        check("the records are offered, not linked", r["ok"] and set(r["result"]["suggested"]) == {"assignedUser", "teams"}
              and not r["task"]["fields"].get("assignedUser", {}).get("value"), r["result"])
        r = await link_all(values)
        check("filled", r["ok"] and not r["task"]["warnings"], r)
        got = {n: f["value"] for n, f in r["task"]["fields"].items()}
        for name, want in (("salutation", "Dr."), ("phoneType", "Office"), ("assignedUser", user),
                           ("description", values["description"])):
            check(f"{name} on the form", got.get(name) == want, got)
        check("teams on the form", sorted(got.get("teams", "").split(", ")) == sorted(teams), got)
        if public:
            check("birthday on the form", got.get("birthday") == "1953-09-14", got)
        check("nothing flagged", not r["task"]["warnings"], r["task"]["warnings"])
        r = await call("fill_fields", {"values": {"assignedUser": "Nobody Atall"}})
        check("an unknown user is said, the field keeps the one linked",
              "no existing user" in r["result"]["notes"][0]
              and r["task"]["fields"]["assignedUser"] == {"value": user} and not r["task"]["warnings"], r)
        await approve()
        r = await call("read_screen")
        shown = r["screen"].get("shown", {})
        print("       record:", shown)
        text = " | ".join(shown.values())
        for part in ("Dr.", last, "Office", user, *teams, *(["1953"] if public else [])):
            check(f"the record shows '{part}'", part in text, shown)

        if not public:
            await call("edit_current_contact")
            ctx.user_message("change these")
            r = await call("fill_fields", {"values": {"salutation": "Ms.", "phoneType": "Mobile", "teams": [],
                                                      "assignedUser": ""}})
            check("corrected", r["ok"] and not r["result"].get("notes"), r)
            check("teams and user cleared", "teams" not in r["screen"] and
                  not r["task"]["fields"].get("assignedUser", {}).get("value"), r["task"]["fields"])
            await approve()
            r = await call("read_screen")
            text = " | ".join(r["screen"].get("shown", {}).values())
            check("the record shows the correction", "Ms." in text and "Mobile" in text and teams[0] not in text, text)
        await browser.close()
    print("\nOK")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main("--headed" in sys.argv, "--public" in sys.argv)))
