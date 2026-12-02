"""Make the local stand look like a lived-in CRM. Only the local stand, never the public demo.

    python scripts/seed_stand.py

Two parts:
- **confusers**: specific records that scenarios rely on (namesakes, similar
  accounts, a contact with a deal, many emails, odd names…). Ensured by key on
  every run.
- **noise**: random accounts, contacts, deals, cases, meetings, calls, tasks,
  target lists and stream posts with a fixed seed. Each section checks what
  is already there, so a failed run can simply be repeated.

The agent never works with most of this. It is here because it is on the
screen in a real CRM and can confuse reading (a deal's "name" cell on a
contact page did exactly that).
"""

from __future__ import annotations

import os
import random
import sys
from datetime import date, datetime, timedelta

import httpx

BASE = os.getenv("STAND_URL", "http://localhost:8080/").rstrip("/") + "/api/v1/"
AUTH = (os.getenv("STAND_ADMIN_USERNAME", "admin"), os.getenv("STAND_ADMIN_PASSWORD", "admin-local"))
NOISE_TEAM = "Seed noise v1"
TODAY = date.today()

FIRST = ["James", "Mary", "Robert", "Patricia", "Michael", "Linda", "David", "Elizabeth", "Daniel", "Susan",
         "Thomas", "Karen", "Mark", "Nancy", "Paul", "Lisa", "Steven", "Emily", "Andrew", "Grace",
         "Liam", "Aoife", "Sean", "Niamh", "Oleksii", "Iryna", "Mateo", "Sofia", "Yuki", "Ananya"]
LAST = ["Brown", "Wilson", "Taylor", "Walsh", "Murphy", "Kelly", "Garcia", "Martin", "Clarke", "Hughes",
        "Kowalski", "Novak", "Petrenko", "Moreno", "Tanaka", "Sharma", "Fischer", "Rossi", "Dubois", "Larsen"]
COMPANIES = ["Northwind Traders", "Blue Harbor Logistics", "Granite Peak Software", "Lumen Health", "Oakridge Foods",
             "Silverline Media", "Copperleaf Energy", "Brightway Education", "Harborview Hotels", "Redwood Analytics",
             "Atlas Freight", "Cedar & Pine Legal"]
CITIES = [("Dublin", "Ireland"), ("Cork", "Ireland"), ("Boston", "USA"), ("Austin", "USA"), ("Berlin", "Germany"),
          ("Kyiv", "Ukraine"), ("Lisbon", "Portugal"), ("Toronto", "Canada")]
ROLES = ["CEO", "CTO", "Head of Sales", "Office Manager", "Procurement Lead", "Engineer", "Accountant", "Consultant"]
STAGES = ["Prospecting", "Qualification", "Proposal", "Negotiation", "Closed Won", "Closed Lost"]


def phone(rng: random.Random) -> str:
    return f"+1 {rng.choice(['212', '415', '617', '512'])} 555 {rng.randint(100, 199):04d}"


class Api:
    def __init__(self) -> None:
        self.c = httpx.Client(base_url=BASE, auth=AUTH, timeout=30)
        self.created = 0
        self.failed: list[str] = []

    def find(self, entity: str, **where) -> dict | None:
        params = {"maxSize": 1}
        for i, (attr, value) in enumerate(where.items()):
            params |= {f"where[{i}][type]": "equals", f"where[{i}][attribute]": attr, f"where[{i}][value]": value}
        r = self.c.get(entity, params=params)
        r.raise_for_status()
        rows = r.json().get("list", [])
        return rows[0] if rows else None

    def create(self, entity: str, data: dict) -> str | None:
        # namesakes and shared values are on purpose: skip the CRM's duplicate check (HTTP 409)
        r = self.c.post(entity, json=data, headers={"X-Skip-Duplicate-Check": "true"})
        if r.status_code >= 400:
            self.failed.append(f"{entity} {data.get('name') or data.get('lastName')}: {r.status_code} {r.text[:160]}")
            return None
        self.created += 1
        return r.json()["id"]

    def ensure(self, entity: str, key: dict, data: dict) -> str | None:
        found = self.find(entity, **key)
        return found["id"] if found else self.create(entity, {**key, **data})

    def total(self, entity: str) -> int:
        return self.c.get(entity, params={"maxSize": 1}).json().get("total", 0)

    def link(self, entity: str, eid: str, relation: str, ids: list[str]) -> None:
        r = self.c.post(f"{entity}/{eid}/{relation}", json={"ids": ids})
        if r.status_code >= 400:
            self.failed.append(f"link {entity}.{relation}: {r.status_code} {r.text[:120]}")

    def me(self) -> str:
        return self.c.get("App/user").json()["user"]["id"]


def dt(days: int, hour: int = 10) -> str:
    return (datetime.combine(TODAY, datetime.min.time()) + timedelta(days=days, hours=hour)).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# confusers: each one exists for a reason
# ---------------------------------------------------------------------------

def confusers(api: Api) -> None:
    acme = api.ensure("Account", {"name": "Acme"}, {"website": "acme.example", "type": "Customer"})
    acme_corp = api.ensure("Account", {"name": "Acme Corp"}, {"website": "acmecorp.example", "type": "Partner"})
    globex = api.ensure("Account", {"name": "Globex"}, {"type": "Customer"})

    # a deal's "name" cell on the contact page was read as the contact's name
    rita = api.ensure("Contact", {"lastName": "Withdeal"},
                      {"firstName": "Rita", "emailAddress": "rita.withdeal@example.com"})
    api.ensure("Opportunity", {"name": "Seed Deal Q4"},
               {"stage": "Proposal", "amount": 5000, "amountCurrency": "USD",
                "closeDate": str(TODAY + timedelta(days=30)), "contactsIds": [rita]})

    # namesakes: "find John Smith" must ask which one
    api.ensure("Contact", {"emailAddress": "john.smith@acme.example"},
               {"firstName": "John", "lastName": "Smith", "accountId": acme, "phoneNumber": "+1 617 555 0101"})
    api.ensure("Contact", {"emailAddress": "jsmith@globex.example"},
               {"firstName": "John", "lastName": "Smith", "accountId": globex, "phoneNumber": "+1 212 555 0102"})

    # one person in two companies, with roles
    api.ensure("Contact", {"lastName": "Twocompanies"},
               {"firstName": "Dana", "accountsIds": [acme, acme_corp],
                "accountsColumns": {acme: {"role": "Advisor"}, acme_corp: {"role": "CFO"}}})

    # several emails (primary / opted out / invalid) and phones of different types
    api.ensure("Contact", {"lastName": "Manychannels"}, {
        "firstName": "Priya",
        "emailAddressData": [
            {"emailAddress": "priya@work.example", "primary": True, "optOut": False, "invalid": False},
            {"emailAddress": "priya.home@example.com", "primary": False, "optOut": True, "invalid": False},
            {"emailAddress": "priya.old@example.com", "primary": False, "optOut": False, "invalid": True},
        ],
        "phoneNumberData": [
            {"phoneNumber": "+1 415 555 0110", "primary": True, "type": "Mobile"},
            {"phoneNumber": "+1 415 555 0111", "primary": False, "type": "Office"},
            {"phoneNumber": "+1 415 555 0112", "primary": False, "type": "Home"},
        ],
    })

    # one family phone on three people (the CRM does not flag shared phones)
    for first in ("Mikhail", "Olena", "Petro"):
        api.ensure("Contact", {"firstName": first, "lastName": "Sharedphone"}, {"phoneNumber": "+1 512 555 0150"})

    # odd names
    api.ensure("Contact", {"lastName": "O'Brien"}, {"firstName": "Siobhan"})
    api.ensure("Contact", {"lastName": "Lefebvre-Dumont"}, {"firstName": "Anne-Marie"})
    api.ensure("Contact", {"lastName": "Kovalenkó"}, {"firstName": "Olena"})
    api.ensure("Contact", {"lastName": "Wolfeschlegelsteinhausenbergerdorff"},
               {"firstName": "Hubert Blaine", "description": "Very long name on purpose."})

    # nothing but a surname
    api.ensure("Contact", {"lastName": "Bareminimum"}, {})

    # everything at once: every panel of the contact page has something
    full = api.ensure("Contact", {"lastName": "Everything"}, {
        "firstName": "Clara", "accountId": acme, "title": "Head of Operations",
        "emailAddress": "clara.everything@acme.example", "phoneNumber": "+1 617 555 0160",
        "addressStreet": "1 Long Walk", "addressCity": "Galway", "addressState": "Connacht",
        "addressPostalCode": "H91 XY12", "addressCountry": "Ireland",
        "description": "Prefers email. " * 20,
    })
    if full:
        me = api.me()
        api.ensure("Opportunity", {"name": "Everything: renewal"},
                   {"stage": "Negotiation", "amount": 12000, "amountCurrency": "USD",
                    "closeDate": str(TODAY + timedelta(days=14)), "accountId": acme, "contactsIds": [full]})
        api.ensure("Case", {"name": "Everything: onboarding issue"},
                   {"status": "Assigned", "priority": "High", "accountId": acme, "contactsIds": [full]})
        api.ensure("Meeting", {"name": "Everything: quarterly review"},
                   {"status": "Planned", "dateStart": dt(3), "dateEnd": dt(3, 11), "assignedUserId": me,
                    "parentType": "Contact", "parentId": full, "contactsIds": [full]})
        api.ensure("Call", {"name": "Everything: intro call"},
                   {"status": "Held", "direction": "Outbound", "dateStart": dt(-5), "dateEnd": dt(-5, 10),
                    "assignedUserId": me, "parentType": "Contact", "parentId": full, "contactsIds": [full]})
        api.ensure("Task", {"name": "Everything: send contract"},
                   {"status": "Not Started", "priority": "Normal", "dateEnd": dt(7), "assignedUserId": me,
                    "parentType": "Contact", "parentId": full})
        tl = api.ensure("TargetList", {"name": "Everything: newsletter"}, {})
        if tl:
            api.link("TargetList", tl, "contacts", [full])
        if not api.find("Note", post="Met at the conference, follow up next week."):
            api.create("Note", {"type": "Post", "parentType": "Contact", "parentId": full,
                                "post": "Met at the conference, follow up next week."})


# ---------------------------------------------------------------------------
# noise: random, fixed seed, created once
# ---------------------------------------------------------------------------

def noise(api: Api) -> None:
    rng = random.Random(42)
    me = api.me()
    industries = [o for o in api.c.get("Metadata", params={"key": "entityDefs.Account.fields.industry.options"}).json() if o]
    team = api.ensure("Team", {"name": NOISE_TEAM}, {})
    users = [u for u in (api.ensure("User", {"userName": f"seed.{n.lower()}"},
                                    {"firstName": n, "lastName": "Seeduser", "type": "regular",
                                     "password": "seed-local-only", "teamsIds": [team] if team else []})
                         for n in ("Alex", "Sam")) if u] or [me]

    accounts = []
    for name in COMPANIES:
        city, country = rng.choice(CITIES)
        accounts.append(api.ensure("Account", {"name": name}, {
            "type": rng.choice(["Customer", "Partner", "Investor", "Reseller"]),
            "industry": rng.choice(industries), "billingAddressCity": city, "billingAddressCountry": country,
            "assignedUserId": rng.choice(users),
        }))
    accounts = [a for a in accounts if a]

    # contacts: tagged by an email domain so the section can tell it already ran
    tagged = api.c.get("Contact", params={"maxSize": 200, "select": "id,accountId",
                                          "where[0][type]": "endsWith", "where[0][attribute]": "emailAddress",
                                          "where[0][value]": "@noise.example"}).json().get("list", [])
    if tagged:
        contacts = [(c["id"], c.get("accountId")) for c in tagged]
    else:
        contacts = []
        for i in range(40):
            first, last = rng.choice(FIRST), rng.choice(LAST)
            city, country = rng.choice(CITIES)
            data = {"firstName": first, "lastName": last, "addressCity": city, "addressCountry": country,
                    "emailAddress": f"{first}.{last}.{i}@noise.example".lower()}
            if rng.random() < 0.6:
                data["phoneNumber"] = phone(rng)
            if accounts and rng.random() < 0.7:
                data |= {"accountId": rng.choice(accounts), "title": rng.choice(ROLES)}
            if rng.random() < 0.5:
                data["assignedUserId"] = rng.choice(users)
            if team and rng.random() < 0.3:
                data["teamsIds"] = [team]
            if rng.random() < 0.2:
                data["description"] = rng.choice(["Met at a trade show.", "Referred by a partner.", "Prefers calls."])
            cid = api.create("Contact", data)
            if cid:
                contacts.append((cid, data.get("accountId")))
    if not contacts:
        return

    def deals() -> None:
        for i in range(15):
            cid, acc = rng.choice(contacts)
            api.create("Opportunity", {
                "name": f"Noise deal {i + 1}: {rng.choice(['renewal', 'expansion', 'pilot', 'new license', 'support plan'])}",
                "stage": rng.choice(STAGES), "amount": rng.randrange(1000, 90000, 500), "amountCurrency": "USD",
                "closeDate": str(TODAY + timedelta(days=rng.randint(-60, 120))), "accountId": acc, "contactsIds": [cid]})
    if not api.c.get("Opportunity", params={"maxSize": 1, "where[0][type]": "startsWith",
                                            "where[0][attribute]": "name", "where[0][value]": "Noise deal"}).json().get("total"):
        deals()

    def has_prefix(entity: str, prefix: str) -> bool:
        return bool(api.c.get(entity, params={"maxSize": 1, "where[0][type]": "startsWith",
                                              "where[0][attribute]": "name", "where[0][value]": prefix}).json().get("total"))

    if not has_prefix("Case", "Noise case"):
        for i in range(8):
            cid, acc = rng.choice(contacts)
            api.create("Case", {"name": f"Noise case {i + 1}: {rng.choice(['login problem', 'billing question', 'feature request', 'bug report'])}",
                                "status": rng.choice(["New", "Assigned", "Pending", "Closed"]),
                                "priority": rng.choice(["Low", "Normal", "High"]), "accountId": acc, "contactsIds": [cid]})
    for kind in ("Meeting", "Call"):
        if has_prefix(kind, f"Noise {kind.lower()}"):
            continue
        for i in range(6):
            cid, _ = rng.choice(contacts)
            day = rng.randint(-20, 20)
            data = {"name": f"Noise {kind.lower()} {i + 1}: {rng.choice(['check-in', 'demo', 'follow-up', 'kickoff'])}",
                    "status": "Held" if day < 0 else "Planned", "dateStart": dt(day), "dateEnd": dt(day, 11),
                    "assignedUserId": rng.choice(users), "parentType": "Contact", "parentId": cid, "contactsIds": [cid]}
            if kind == "Call":
                data["direction"] = rng.choice(["Inbound", "Outbound"])
            api.create(kind, data)
    if not has_prefix("Task", "Noise task"):
        for i in range(10):
            cid, _ = rng.choice(contacts)
            api.create("Task", {"name": f"Noise task {i + 1}: {rng.choice(['send proposal', 'call back', 'update details', 'prepare quote'])}",
                                "status": rng.choice(["Not Started", "Started", "Completed"]),
                                "priority": rng.choice(["Low", "Normal", "High", "Urgent"]),
                                "dateEnd": dt(rng.randint(-10, 20)), "assignedUserId": rng.choice(users),
                                "parentType": "Contact", "parentId": cid})
    tl = api.ensure("TargetList", {"name": "Noise: spring newsletter"}, {})
    if tl:
        api.link("TargetList", tl, "contacts", [c for c, _ in rng.sample(contacts, min(10, len(contacts)))])
    posts = ["Asked for a discount.", "Moving offices next month.", "Interested in the new plan.", "Out of office until Monday."]
    if not api.find("Note", post=posts[0]):
        for text in posts * 2:
            cid, _ = rng.choice(contacts)
            api.create("Note", {"type": "Post", "parentType": "Contact", "parentId": cid, "post": text})


def main() -> int:
    api = Api()
    confusers(api)
    noise(api)
    total = api.c.get("Contact", params={"maxSize": 1}).json().get("total")
    print(f"created {api.created}, failed {len(api.failed)}, contacts now {total}")
    for f in api.failed:
        print("  FAILED", f)
    return 1 if api.failed else 0


if __name__ == "__main__":
    sys.exit(main())
