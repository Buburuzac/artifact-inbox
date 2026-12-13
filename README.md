# artifact-inbox

A self-hosted **inbox for everything your AI agents produce**. Agents push finished documents (PDF, markdown,
HTML, text) over MCP or REST; you read, sort and mark them done in one clean web UI.

![The inbox](docs/screenshots/inbox.png)

## Why

I run several agents: a chat bot, a coding agent, a research agent, scheduled jobs. Each one produces real work
(reports, comparisons, drafts, summaries), and each one leaves it somewhere different: a chat thread, a desktop
app, a file on a server. A 10-page report scrolling past in a chat bubble doesn't get read. A week later nobody
(me included) can find it.

What I wanted was a single place where *every* artifact from *every* agent lands, so there is one thing to check
instead of five, and a proper reading interface instead of whatever each bot's UI happens to offer: a real PDF
viewer, rendered markdown, categories, an unread/done state, and a layout that works on a phone. Agents write;
I read when I have time; nothing is lost in scrollback.

So: one small container, one bearer token, and a skill that teaches any agent when to push something and when
to just answer in chat.

## Features

- **Agent-friendly**: MCP (streamable HTTP) at `/mcp`, REST at `/api/push`, and `/install`, a page an agent can
  follow to configure itself (plus a ready-made skill, `/install/SKILL.md`).
- **Claude connectors (OAuth 2.1)**: add `https://your-host/mcp` in Claude (claude.ai, Desktop, mobile) under
  *Settings → Connectors → Add custom connector*, approve it in the inbox, done. Discovery, dynamic client
  registration, PKCE and rotating refresh tokens; each connection shows up on the Agents page and can be revoked.
- **Per-agent tokens with one-click setup**: in the UI, *Agents → Add agent* gives you a **single-use install link**.
  Hand it to the agent ("install this: https://your-host/install?claim=..."); it swaps the link for its own token,
  and the inbox then labels everything it pushes with that name. Revoke one agent later without touching the others.
- **Reads well**: PDFs in the browser's viewer, sanitised markdown, sandboxed interactive HTML (a pushed checklist
  keeps its ticks), plain text and inline images. Excel and Word have an inline preview and can be downloaded. Phone layout, English or Russian UI (`INBOX_LANG`).
- **Projects**: create folder-like projects, move artifacts between them from any list or artifact page, and browse each project independently. Agents can move an existing artifact without reuploading it.
- **Share links**: create an expiring, revocable read-only link for one artifact; the secret token is stored only as a hash.
- **Navigation**: a responsive sidebar for the inbox, projects, categories, agents and settings.
- **Triage**: unread/done, categories with counts, "mark all done" per category, source agent and summary on every item.
- **Small**: Python, SQLite, one container, ~256 MB.

| Markdown | PDF | Interactive HTML | Phone | Agents |
|---|---|---|---|---|
| ![](docs/screenshots/reader-markdown.png) | ![](docs/screenshots/reader-pdf.png) | ![](docs/screenshots/reader-html-checklist.png) | <img src="docs/screenshots/inbox-mobile.png" width="200"> | ![](docs/screenshots/agents.png) |

## Quick start

```sh
cp .env.example .env            # set INBOX_API_TOKEN (openssl rand -hex 32), INBOX_BASE_URL, INBOX_UI_PASSWORD
mkdir -p data && sudo chown 1000:1000 data
docker compose up -d            # pulls ghcr.io/mrlo/artifact-inbox (amd64/arm64); UI on http://127.0.0.1:8000
```

To build from source instead: `docker compose up -d --build`. Pin a release with `image: ghcr.io/mrlo/artifact-inbox:0.2.0`.

Push something:

```sh
curl -sS -X POST http://127.0.0.1:8000/api/push \
  -H "Authorization: Bearer $INBOX_API_TOKEN" \
  -F file=@report.pdf -F title="Report title" -F category=research -F source_agent=me -F summary="One line."
```

Connect an agent over MCP (Claude Code example):

```sh
claude mcp add --transport http artifact-inbox http://127.0.0.1:8000/mcp --header "Authorization: Bearer $INBOX_API_TOKEN"
```

## Security: read this before exposing it

Two layers, both optional to combine:

- `/mcp` and `/api/*` always require a bearer token: either the admin token (`INBOX_API_TOKEN`) or a per-agent token.
- Per-agent tokens come from **single-use claim links** (`/install?claim=...`, valid 60 minutes by default). Opening the
  link doesn't use it up (so chat link previews can't burn it); the agent redeems it once with `POST /api/claim`.
  Only SHA-256 hashes of tokens and claims are stored, and the server stamps each item with the agent's registered name.
- The web UI is protected by **built-in HTTP basic auth when `INBOX_UI_PASSWORD` is set** (user `INBOX_UI_USER`,
  default `admin`). If you leave it empty, the UI is open and you must put it behind your own auth (SSO proxy,
  VPN/Tailscale). The default compose file binds to `127.0.0.1` for that reason.

Basic auth has no lockout or rate limiting, so use a long password and serve it over HTTPS (or keep it private). See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the model and a Traefik example
([examples/compose.traefik.yml](examples/compose.traefik.yml)).

What the app does enforce:

- Constant-time token compare; fails closed if `INBOX_API_TOKEN` is unset.
- Binary formats are identified by their contents. Recognized files include PDF, XLS/XLSX, DOC/DOCX,
  JPEG, PNG, GIF, WebP, BMP, TIFF and ICO. Other files are available for download with their original
  filename when supplied. Uploads are capped at 50 MB (413).
- Files stored under random ids; user-supplied names never touch the disk.
- Markdown rendered with raw HTML disabled, then sanitised (nh3). HTML items run in
  `<iframe sandbox="allow-scripts">` with a CSP that blocks network access; `/raw/<id>` sends `CSP: sandbox`.
  All files carry `X-Content-Type-Options: nosniff`.
- `push_artifact(url=...)` fetches only public addresses (non-global IPs refused, redirects re-checked, size capped).
- UI POSTs reject cross-origin `Origin` headers.

Known limitations: one human user (no multi-user, no per-agent permissions beyond on/off), DNS-rebinding race on URL fetch
(resolve-then-connect), UI lists only the newest 500 items, no rate limiting on failed token or password attempts.

## Configuration

| Variable | Purpose |
|---|---|
| `INBOX_API_TOKEN` | Bearer token for `/mcp` and `/api/*` (required) |
| `INBOX_UI_PASSWORD` | Enables basic auth on the web UI (empty = no UI auth; rely on your proxy) |
| `INBOX_UI_USER` | Basic-auth user (default `admin`) |
| `INBOX_CLAIM_TTL_MIN` | Minutes an install link stays valid (default 60) |
| `INBOX_BASE_URL` | Public URL, used in returned links and the `/install` page (default `http://localhost:8000`) |
| `INBOX_DATA_DIR` | Data directory inside the container (default `/data`) |
| `INBOX_EXTRA_URLS` | Other public URLs of the same instance, comma-separated; OAuth metadata follows the host a client used (`COOLIFY_URL` is added automatically) |
| `INBOX_ACCESS_TEAM_DOMAIN`, `INBOX_ACCESS_AUD`, `INBOX_ACCESS_EMAILS` | Cloudflare Access sign-in instead of the UI password: team domain (`<team>.cloudflareaccess.com`), the Access application's AUD tag, and the allowed emails (comma-separated). See [DEPLOYMENT](docs/DEPLOYMENT.md) |
| `INBOX_LANG` | Web UI language: `en` (default) or `ru` |
| `INBOX_TZ` | Time zone for dates in the web UI, e.g. `Europe/Warsaw` (default `UTC`) |

Data lives in `./data` (`inbox.db` and `files/`). Back it up. Rotate the token: new value in `.env`,
`docker compose up -d`, update each agent.

## Docs

- [docs/GUIDE.md](docs/GUIDE.md): user guide (UI, interfaces, rules, troubleshooting)
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md): security model and reverse-proxy setups
- [docs/INSTALL.md](docs/INSTALL.md): agent-facing setup page served at `/install`
- [skill/SKILL.md](skill/SKILL.md): agent skill (`artifact-inbox`)

## Try it with demo data

```sh
INBOX_API_TOKEN=... python3 scripts/seed_demo.py http://127.0.0.1:8000
```

Adds seven fictional items (markdown, a PDF, an interactive HTML checklist, text). The screenshots above were taken this way.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest && .venv/bin/python -m pytest -q tests
```

## License

[MIT](LICENSE)
