# Self-hosting utileefy

utileefy runs in one of two ways:

- **Just you, on your own machine.** No sign-in and no setup. It answers only
  on `http://127.0.0.1:8765`, and you are the admin with every tool.
- **A server for a few people.** Google sign-in, invitation only. You are the
  admin and choose who gets in, which tools each person may use and their
  limits. It sits behind a reverse proxy or tunnel that gives it https.

Either way, files are processed on the machine running utileefy. The only
things that leave it are the optional OpenAI features, and only when a key is
set.

## 1. Just you

### With uv

```bash
git clone https://github.com/gevikn/utileefy.git
cd utileefy
uv sync --all-extras
uv run utileefy serve          # opens http://127.0.0.1:8765
```

See the README's Setup section for the system tools some features need
(ffmpeg, Tesseract, Cairo).

### With Docker

The image has every system tool inside, so the machine needs only Docker.

```bash
git clone https://github.com/gevikn/utileefy.git     # for compose.yaml and friends
cd utileefy
docker compose pull            # the published image (or: docker compose up -d --build)
docker compose up -d
```

The UI is at http://127.0.0.1:8765 and comes back after a restart. To use
OpenAI features, put `OPENAI_API_KEY=...` in a `.env` file next to
`compose.yaml` (start from `.env.example`).

## 2. A server for a few people

You need:

- a machine that stays on (a small VM is fine; see [Sizing](#sizing))
- a host name, e.g. `tools.example.com`
- something in front that serves https: a reverse proxy such as Caddy or
  nginx, or a tunnel such as Cloudflare Tunnel
- a Google account to sign in with, and a Google Cloud project for the OAuth
  client

### Google sign-in

1. In the Google Cloud console, open **APIs & Services > Credentials** and
   create an **OAuth client ID** of type **Web application**.
2. Add `https://tools.example.com/auth/callback` as an authorised redirect URI.
3. Configure the OAuth consent screen. "External" with you as a test user is
   enough to start; publish it once you invite people outside your Google
   Workspace.

### Settings

Copy `.env.example` to `.env` and set at least:

```ini
UTILEEFY_GOOGLE_CLIENT_ID=...apps.googleusercontent.com
UTILEEFY_GOOGLE_CLIENT_SECRET=...
UTILEEFY_ADMIN_EMAIL=you@example.com
UTILEEFY_SECRET_KEY=...         # python -c "import secrets; print(secrets.token_urlsafe(48))"
UTILEEFY_SITE_URL=https://tools.example.com
UTILEEFY_TRUST_PROXY=1
```

Set the three Google values together or not at all: half a configuration
stops the app at start. Add the `UTILEEFY_EMAIL_*` settings to send
invitations by email. Without them, the admin page shows each invitation's
link for you to send yourself.

Then start it with `docker compose up -d` as above. The container still
listens on `127.0.0.1:8765` only, and the proxy or tunnel on the same machine
reaches it there.

### In front of it

The proxy has to:

- **pass the original `Host` header.** The Google callback address is built
  from it.
- **set `X-Forwarded-Proto: https` and `X-Forwarded-For`**, so the app knows
  the visit was over https and who made it.
- **be the only way in.** With `UTILEEFY_TRUST_PROXY=1` the app believes
  those headers, so anyone who could reach port 8765 directly could fake them.
  Keep the container on `127.0.0.1` (the default) or on a private network.

**Caddy** does all of this by default and gets the certificate itself:

```caddyfile
tools.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

**nginx:**

```nginx
location / {
    proxy_pass http://127.0.0.1:8765;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    client_max_body_size 2g;      # the largest upload utileefy accepts
    proxy_read_timeout 300s;
}
```

**Cloudflare Tunnel** needs no open port on your router at all. Run
`cloudflared` on the same machine, with a public hostname pointing at
`http://127.0.0.1:8765`. The app reads the visitor's address from
`CF-Connecting-IP`.

Requests that arrive through a proxy are refused unless sign-in is set up, so
a half-finished server never ends up open to the internet.

### First sign-in

Open `https://tools.example.com` and sign in as the admin email. The admin
site at `/admin/` handles invitations, presets (templates for tools, limits
and disk space), per-person tools and limits, and the audit log. Members who
use OpenAI tools add their own key on `/settings`. Keys are stored encrypted,
and only a cookie in that member's browser can unlock them.

## GPU or CPU

Transcription uses Whisper. On a CPU it works, just several times more slowly
than on a GPU. With an
NVIDIA GPU and the NVIDIA Container Toolkit (or Docker Desktop with WSL 2 on
Windows):

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

Models (about 3.2 GB) download into the `models` volume the first time you
transcribe. If you already have them from running utileefy outside Docker,
seed the volume from that cache instead:

```bash
UTILEEFY_MODELS=~/.cache/transcriber/models \
  docker compose -f compose.yaml -f compose.host-models.yaml up -d
```

(On Windows the cache is `%LOCALAPPDATA%\transcriber\models`.)

## Data, backups and updates

| Volume | Holds | Back it up? |
|---|---|---|
| `utileefy_data` | the SQLite database: people, invitations, limits, encrypted keys, run history, audit log | **yes** |
| `utileefy_jobs` | uploads (kept 24 h) and results (7 days with sign-in) | no |
| `utileefy_models` | transcription models | no, they download again |

A simple backup while it runs:

```bash
docker run --rm -v utileefy_data:/d -v "$PWD":/b alpine \
  tar czf /b/utileefy-data-$(date +%F).tgz -C /d .
```

To update:

```bash
git pull                   # newer compose files, if any
docker compose pull
docker compose up -d
```

Pin a release instead of following `latest` with
`UTILEEFY_IMAGE=ghcr.io/gevikn/utileefy:v0.1.0` in `.env`.

## Sizing

For a handful of people: 4 or more CPU cores, 8 GB of RAM or more if you
transcribe, and disk for the image (several
GB with the CUDA libraries), the models and a few days of uploads. With sign-in
on, uploads are refused while the data disk has less than 15 GB free.
Transcriptions take turns, one at a time.
