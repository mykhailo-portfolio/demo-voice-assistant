# Deploying the demo to a server

You need: a server with Docker and Compose, a domain connected to Cloudflare, and a
Gemini API key. No ports have to be opened on the server: the app is reachable only
through the tunnel.

The image is large (a Playwright base with browsers, several gigabytes on disk). Two
sessions run at the same time, with a 3 GB memory limit; plan for about 2 GB per pair
of sessions (an estimate, not measured).

In the examples below `demo.example.com` stands for your domain.

## 1. Cloudflare tunnel

1. Zero Trust → Networks → Tunnels → Create a tunnel → type **Cloudflared**.
   Cloudflare renames menu items from time to time.
2. Copy the tunnel **token** (the long string after `--token` in the command it
   shows). You do not need to run that command on the server.
3. In the tunnel, add a Public Hostname: `demo.example.com` → type **HTTP**,
   address `app:8000`.

Cloudflare passes WebSockets without configuration. HTTPS comes from Cloudflare;
without it the browser will not give the page the microphone.

## 2. Server

```bash
git clone <repository url> voice-demo
cd voice-demo/deploy
cp .env.example .env
nano .env
```

In `.env` set `GEMINI_API_KEY`, `LINK_CODE` (the code for the shared link, for
example `<code>:20`), `ACCESS_CODES` (your own codes for testing, `<code>:50`) and
`TUNNEL_TOKEN`. Codes are letters and digits, for example from `openssl rand -hex 8`.
Without `ACCESS_CODES` the server invents a code and prints it to the log; it changes
on every restart.

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f
```

Check: open `https://demo.example.com/`, enter a code, press Start, see the CRM and
say something. This is a live conversation and it costs money.

## Codes and the link

The shared link is `https://demo.example.com/#code=<LINK_CODE>`. The part after "#"
stays in the browser, so the code is not in the server or proxy logs; the page then
removes it from the address bar.

Two sessions run at once: one is always kept free for the code from the link, the
other is for your own codes. Each Start spends one session of its code (except
failures before the first answer).

## Logs

```bash
docker compose logs --since 1h app                      # the server
docker compose exec app ls logs                         # session journals
docker compose exec app python scripts/play_log.py      # the latest one, as a dialogue
docker compose cp app:/srv/logs ./logs-copy             # copy them out
```

The journals hold everything the visitor said (as text). Retention is not enforced by
the app; to delete journals older than 30 days:

```bash
docker compose exec app find /srv/logs -name 'voice-*' -mtime +30 -delete
```

Audio is not recorded (only in a local run with `--wav`).

## Usage and blocks

- Code usage is in `data/usage.json`, blocked addresses in `data/blocked.json`
  (three wrong codes block an address for good).
- To lift a block, empty the list and restart:

```bash
docker compose exec app sh -c 'echo "[]" > data/blocked.json'
docker compose restart app
```

## Updating and rolling back

Update only after a run against the local stand.

1. Raise `DEMO_VERSION` in `.env` (for example `0.2.0`) and add a line to the
   Changelog in the root `README.md` (done in the repository, before `git pull`).
2. Pull and rebuild:

   ```bash
   git pull
   docker compose up -d --build app
   ```

   Only `app` is rebuilt: the tunnel is not restarted. An update cuts the sessions in
   progress, so pick a quiet time.
3. To roll back, put the previous `DEMO_VERSION` back in `.env` and run

   ```bash
   docker compose up -d --no-build app
   ```

   The old image must still be on the server (do not run `docker image prune -a`).

## Trying the image on your machine

Without the tunnel, against the local stand, from the repository root:

```bash
docker compose -f stand/docker-compose.yml up -d
docker compose --env-file .env -f deploy/docker-compose.yml -f deploy/docker-compose.local.yml up -d --build app
```

Open `http://localhost:8000/` (if the port is taken, for example by `serve.py`, set
`LOCAL_PORT`). To stop:

```bash
docker compose --env-file .env -f deploy/docker-compose.yml -f deploy/docker-compose.local.yml down
```

## Notes next to the demo

PDF and HTML files in `data/notes` are served at `/notes/<name>`. They are not listed and
not indexed, but whoever has the address can open them, so give them names that cannot be
guessed (letters, digits, "-"). No restart is needed.

```bash
docker compose exec app mkdir -p data/notes
docker compose cp notes-<random>.pdf app:/srv/data/notes/
docker compose cp notes-<random>.html app:/srv/data/notes/
```
