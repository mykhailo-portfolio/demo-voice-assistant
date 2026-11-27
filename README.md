# demo-voice-assistant

A voice agent that guides a user through a CRM workflow by operating the app in a
browser while it talks: it navigates, fills the form, asks before saving and checks
the saved record. Target app: the public [EspoCRM demo](https://demo.us.espocrm.com/);
workflow: creating a contact.

**Status: work in progress.** The browser layer works and is tested; the language
model, voice and the hosted page are not built yet.

## What is here

| Path | What it does |
|---|---|
| `app/espo.py` | Core: reads the screen, fills the form, saves only values the user confirmed, judges the result (saved / dialog / validation error) |
| `app/driver.py` | The only part that touches the page. `PlaywrightDriver` today; the core does not depend on it |
| `app/browser.py` | Headless Chromium, one context per session, screencast for the viewer |
| `app/agent.py` | Draft model instructions and tool schemas |
| `app/access.py` | Access codes and limits for the hosted demo |
| `stand/` | Local EspoCRM 9 in Docker for offline testing |
| `scripts/smoke.py` | Drives the tools end to end on the local stand or the public demo |
| `tests/` | Unit tests of the core on a scripted fake page |

## Run

```
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m playwright install chromium

.venv/Scripts/python -m pytest                        # unit tests, no browser
docker compose -f stand/docker-compose.yml up -d      # local EspoCRM on :8080
.venv/Scripts/python scripts/smoke.py                 # tools against the stand
.venv/Scripts/python scripts/smoke.py --public        # tools against the public demo
```

The smoke script creates a contact with a random surname on each run.
