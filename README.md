# demo-voice-assistant

A voice agent that guides you through a CRM while operating it: you talk, it shows
around, fills in the contact form on screen, reads the values back before saving and
checks the saved record. You watch its browser live, with subtitles and a list of
every action it takes. Target app: [EspoCRM](https://demo.us.espocrm.com/).

Version **0.1.14**. See [Changelog](#changelog) for what was there on a given date.

## Try it

Open [voice-agent-demo.me](https://voice-agent-demo.me/); the access code is sent
separately. Allow the microphone when the browser asks. A computer is better than a
phone. Headphones help but are not required.

Three things to start with:

1. "What can I do here?"
2. "Create a contact: Anna Smith, anna at example dot com."
3. Interrupt it while it reads the values back, and correct something.

## How it works

```
your browser                          the server (FastAPI)                        Gemini Live
  microphone ── PCM 16 kHz ──►  one WebSocket  ──►  conversation  ──── audio ────►
  speaker    ◄─ PCM 24 kHz ──   per visitor    ◄──  (runtime)     ◄─── voice, transcript,
  CRM screen ◄─ JPEG frames ─                         │                  tool calls
  subtitles, actions, read-back card                  ▼
                                             tools ► task state ► save gate
                                                      │
                                                      ▼
                                   headless Chromium on EspoCRM (clicks and typing)
```

The model listens, talks and chooses tools. The code owns what must not go wrong.

## Why it is built this way

**Saving is decided by code.** In test runs both the main and the fallback voice model
pressed Save without the user's consent, and a prompt rule did not stop them. So Save is
pressed only when the values have been read back and shown on the page, the user has
answered after that, nothing they said since asks to wait, to change anything or says
no, the form is still what was read, and the user has stopped speaking. "Create" in the duplicate warning passes the
same gate. A refusal tells the model what to do instead.

**The agent works through the interface.** It opens menus, types into fields and reads
the page, the way you would; there are no API calls to the CRM. What it claims to have
done is what you saw happen, and the result of a save is judged from the screen: saved
record, duplicate warning or validation error.

**The screen is the truth.** Task state is kept in code and brought in line with the
form after every action. Every tool answer carries the screen, the task and a hint of
what to do next.

**Interruptions are accounted for.** When you cut the agent off, the page reports how
much was actually played and the model is told what you heard, counted on the low side.

**The model was chosen by measurement.** Four Gemini Live models were compared on the
same scripted conversations for speed, price and mistakes.
`gemini-3.8-live` is the main one, `gemini-3.1-flash-live-preview` the fallback.

## How it scales

Today the agent works with contacts. It is built so that the rest of the CRM is more
data, not more tools. The tools are verbs of the interface (open, fill, read back,
save, find, point at): about twenty would cover the whole CRM, with the record type as
a parameter. What the agent knows about a record type lives in the maps (`app/maps/`):
its screens, fields and the rules of its task. The save gate, the task state, the
checks, the frames on the screen and the voice are not about contacts in how they work.
What remains to be done:

- parameterise the core, the task state and the checks, which still have the selectors and
  screen names of contacts;
- links between records (a deal with its company and its people);
- give the model only the map of the current screen instead of the whole app.

## What works now

- Talk to it in English: what is where in the CRM, with the named things framed on the
  screen while it says them.
- Create a contact: salutation, first and last name, email, phone and its type, company,
  address, birthday, description, assigned user and teams; all at once or piece by piece.
- Read-back before saving, on the page too, with names spelled letter by letter.
- Correct a saved contact; find and open contacts.
- Duplicate warnings: it shows the existing record and lets you decide; what you had
  entered is kept.
- Interrupt it, change your mind, ask something halfway.
- Pause the voice and continue; the live screen, subtitles and action list.

## Known limits

- Contacts only. Other sections are explained and shown, not edited.
- English only: other languages are not supported, and speech in them may be heard
  wrong.
- The screen is watch-only: you cannot click in it.
- Names and emails are heard, so they can be heard wrong. The read-back is the safety
  net; spelling a name letter by letter helps.
- A pause of under a second ends your turn: if you stop to think mid-sentence, the agent
  may answer the half you said. Fluent speech works best; you can always interrupt it.
- Headphones are recommended: the agent's own voice can come back into the microphone.
- Frames and "what you heard" are placed from transcript timing and are approximate.
- The gate checks that you answered after the values were read back and shown on the
  page, not that you heard every word: if the agent asks "shall I save?" without saying
  them, the card on the page shows what will be saved.
- A refusal is recognised by words ("no", "wait", "don't", "cancel"…). A "yes" with a
  "no" in it holds the save too, and the agent asks again.
- If the connection to the model drops while the voice is paused ("Stop voice"), a new one
  starts without the memory of the talk (the screen and the entries stay). Otherwise the
  session ends.
- One email and one phone number per contact: the plus that adds more is not used, and
  fields that already hold several are read as one string.
- Portal User is not filled.
- The public EspoCRM demo is a shared sandbox: other people's records, periodic resets.
- Text in other people's records reaches the model. It cannot cause a save: that takes your
  answer. Nothing else in the code holds it back from steering what the agent says or opens.
- Two sessions at a time; each conversation is closed at a cost limit.

## Roadmap

- A push-to-talk mode, for people who pause while they speak.
- Clicks in the screen stream, so that you can interrupt by acting, and the agent
  notices what you changed.
- Several languages, in what you say and in what it answers.
- Watching the page for changes between actions and checking before acting.
- Reconnecting with the memory of the conversation.
- A panel with the full trace of a session.
- Fields with several values; other record types.
- A second driver that runs the agent inside the CRM page.

## Changelog

- **0.1.14, 2026-12-02**: a save held by an earlier "wait" or "not" can no longer get stuck: the
  refusal itself gives the values to read back, and the next clear "yes" counts.
  A suggested record you decline no longer stays on the screen: its list is closed.
- **0.1.13, 2026-12-02**: a failure around a step in the CRM is told to the model instead of
  leaving the conversation hanging. An empty model budget is said plainly on the page.
- **0.1.12, 2026-12-02**: leaving an existing contact opened from the duplicate warning without
  deciding is mentioned too: the new contact is not saved, and the agent offers to go back to it.
  A company the CRM suggests by something other than its name is no longer reported as missing.
- **0.1.11, 2026-12-02**: a birthday in the future or more than 120 years ago is asked about
  once, then kept if you confirm it. Speech the agent could not make sense of is asked about,
  not answered with "noted".
- **0.1.10, 2026-12-01**: any refusal holds the save ("do not", "never mind", "cancel", any
  "don't"), and it keeps holding it until the values are read back again: a "wait, that's
  wrong" is not undone by the "okay" after it. A suggestion is not picked from an answer
  that refuses. The access code in a link goes after "#", so it never reaches a server log.
- **0.1.9, 2026-12-01**: nothing the agent says while a step in the CRM is still running is
  played: such words guess at a result that has not come. It speaks once the result is in.
- **0.1.8, 2026-12-01**: a company, user or team is never picked from the CRM's suggestions
  by the agent alone: the list is shown on the screen and left open, the agent reads the
  options out, and one is clicked only after your answer, as the one you chose.
- **0.1.7, 2026-12-01**: the agent sees what is in the search box and can clear it with its
  cross; opening Contacts waits for the list itself; an empty search says what to try; a
  company named again before saving replaces the one just entered, while the companies a
  saved contact already had stay.
- **0.1.6, 2026-12-01**: the rest of the contact form: salutation, phone type, birthday,
  assigned user and teams, filled, read back and saved like the other fields. Cancelling
  while the duplicate warning is open now closes it and then the form; a click that cannot
  be made gives up after 8 seconds and says so.
- **0.1.5, 2026-12-01**: cancelling the duplicate warning no longer hangs for 25 seconds,
  and the agent then asks what to do with the form; a phone number given without a country
  code gets one question about the country.
- **0.1.4, 2026-11-30**: speech is transcribed as English and the agent answers in
  English; a hint about a task lives only on its own screen, and leaving unsaved work is
  mentioned once.
- **0.1.3, 2026-11-30**: the page opens with an overlay that labels what is on it and
  starts the session with one click; errors are explained there. The code that goes out
  in a link has a place of its own.
- **0.1.2, 2026-11-30**: the access code can come in the link; the page says what to do
  and what to say before the first session, and explains why it cannot start (microphone,
  browser, busy demo, lost connection).
- **0.1.1, 2026-11-30**: task hints stay on their own screens: a saved contact is not
  announced again elsewhere, and a form left unsaved is offered back instead of being
  returned to without asking. The voice is set to English.
- **0.1.0, 2026-11-29**: first version of the hosted demo: voice in the browser, live
  screen, subtitles and actions, barge-in, read-back card, access codes, Docker image.
- 2026-11-28 to 29: text conversations with the real model, the save gate, task state,
  framing of what the agent names.
- 2026-11-27: the core that operates EspoCRM, app maps, a local stand.

## Run it

```
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     # Linux/macOS: .venv/bin/pip
.venv/Scripts/python -m playwright install chromium

.venv/Scripts/python -m pytest                        # no browser, no network
docker compose -f stand/docker-compose.yml up -d      # local EspoCRM on :8080
.venv/Scripts/python scripts/seed_stand.py            # the records smoke.py looks for
.venv/Scripts/python scripts/smoke.py                 # the core against it
.venv/Scripts/python scripts/serve.py                 # voice: http://localhost:8000
.venv/Scripts/python scripts/chat.py                  # the same agent by text
```

Voice and text need `GEMINI_API_KEY` in `.env` and spend money. `serve.py --public`
works with the public demo. `serve.py` prints the access code to enter unless `ACCESS_CODES`
is set. The smoke script creates a contact with a random surname
on each run. Deployment with Docker and a Cloudflare tunnel: `deploy/`.

## Code map

| Path | What it does |
|---|---|
| `app/espo.py` | Core: reads the screen, fills the form, presses Save, judges the result |
| `app/driver_api.py`, `app/playwright_driver.py` | What the core asks of a page, and the Playwright implementation, the only part that touches it |
| `app/tools.py` | The agent's tools; one shape of answer |
| `app/state.py`, `app/checks.py`, `app/readback.py` | Task state, checks, the save gate's words |
| `app/maps/` | What the app has on its screens and what a task needs, as data |
| `app/agent.py` | The agent's instructions |
| `app/live.py`, `app/runtime.py` | Gemini Live client; the conversation: turns, tool calls, barge-in, cost, journal |
| `app/heard.py`, `app/loudness.py` | Where in its speech the agent is; whether the microphone carries a voice |
| `app/show.py`, `app/mentions.py` | Frames for what the agent names |
| `app/server.py`, `app/demo.py`, `app/browser.py`, `web/` | The hosted demo: server, a visitor's session, their browser, the page |
| `app/access.py` | Access codes |
| `app/config.py`, `app/pace.py` | Which CRM; every timing |
| `scripts/`, `stand/`, `tests/`, `deploy/` | Tools, local CRM, tests (a scripted page and a scripted model), deployment |
