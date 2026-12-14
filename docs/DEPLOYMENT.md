# Deployment

## Security model

| Path | Protection |
|---|---|
| `/mcp`, `/api/*` | Bearer token: admin `INBOX_API_TOKEN` or a per-agent token, enforced by the app. Fails closed. |
| `/api/claim` | Public, protected by the single-use claim code in the request. Must be reachable by agents. |
| `/install`, `/install/SKILL.md` | Public by design. Setup docs for agents; `?claim=` only echoes the code you already hold. |
| `/healthz` | Public (health check). |
| `/s/<token>`, `/s/<token>/raw` | Public read and download access to one artifact while the link is valid. The token is stored as a SHA-256 hash and can be revoked. |
| `/dl/…` | GET/HEAD with a 10-minute HMAC signature for one binary version. Disabled without `INBOX_DOWNLOAD_SIGNING_KEY`. |
| everything else (web UI) | HTTP basic auth if `INBOX_UI_PASSWORD` is set (user `INBOX_UI_USER`, default `admin`); otherwise **open**. |

The simplest safe setup: set `INBOX_UI_PASSWORD`, serve over HTTPS. Alternatively keep the port on
localhost or a private network (Tailscale, WireGuard), or leave the password empty and let a proxy do SSO for the
UI paths while letting `/mcp`, `/api`, `/install` and `/s/` through (they carry their own protection).
Basic auth has no lockout; use a long password.

## Setup

```sh
cp .env.example .env            # set INBOX_API_TOKEN (openssl rand -hex 32) and INBOX_BASE_URL
mkdir -p data && sudo chown 1000:1000 data
docker compose up -d --build
```

The UI is then on `http://127.0.0.1:8000`.

## Behind a reverse proxy

With `INBOX_UI_PASSWORD` set, a plain proxy is enough: forward everything. To use SSO instead, leave the password
empty and make two rules: the UI behind your auth, and `/mcp` + `/api` + `/install` + `/s/` without it.
`examples/compose.traefik.yml` shows this with Traefik labels (forward-auth middleware for the UI).

Caddy sketch:

```
inbox.example.com {
    @agents path /mcp* /api/* /install* /s/*
    handle @agents { reverse_proxy artifact-inbox:8000 }
    handle {
        basicauth { you <bcrypt-hash> }   # not needed if INBOX_UI_PASSWORD is set
        reverse_proxy artifact-inbox:8000
    }
}
```

Set `INBOX_BASE_URL` to the public URL so returned links and the `/install` page are correct.
Agents outside your private network need `/mcp` to be reachable (e.g. via a tunnel or public hostname);
that path is protected only by the single shared token, so use a long random one and rotate it if leaked.

Install links contain the claim code in the URL, so a proxy access log may record it. It is single-use and short-lived,
so a leaked, already-used link is harmless; keep `INBOX_CLAIM_TTL_MIN` low if you log full URLs.
Share URLs also contain secret tokens. Keep them out of public logs and chat history when possible; revoke a link
from its artifact page if it is disclosed to the wrong person.

## Coolify

The image runs as a plain Coolify application (build pack *Docker Image*):

- port `8000`, one persistent volume mounted at `/data`;
- environment: `INBOX_API_TOKEN`, `INBOX_BASE_URL`, `INBOX_UI_PASSWORD` (or your own SSO in front), and optionally
  `INBOX_LANG=ru`, `INBOX_TZ=Europe/Warsaw`;
- health check path `/healthz` with host **`127.0.0.1`**, not `localhost`: in the Alpine image `localhost` resolves to
  `::1`, where uvicorn does not listen, and the container never becomes healthy;
- if TLS ends at Cloudflare (Tunnel), turn *Force HTTPS* off in Coolify, otherwise the redirect loops.

Behind Cloudflare Access you can drop the second password prompt: set `INBOX_ACCESS_TEAM_DOMAIN`
(`<team>.cloudflareaccess.com`), `INBOX_ACCESS_AUD` (the Access application's AUD tag) and `INBOX_ACCESS_EMAILS`
(who may skip the password). The inbox then verifies the `Cf-Access-Jwt-Assertion` JWT on every UI request: RS256
signature against the team's published keys, audience, issuer and expiry, and the email against the list. Requests
without a valid JWT (another hostname, the LAN port, a forged header) still need `INBOX_UI_PASSWORD`. The plain
`Cf-Access-Authenticated-User-Email` header is only ever displayed, never trusted. Agents need `/mcp`, `/api/*`, `/install*` and share links `/s/*` without Access (a bypass policy, a
separate hostname, or the LAN address).

Claude connectors (OAuth) additionally need `/.well-known/oauth-*`, `/oauth/register`, `/oauth/token` and
`/oauth/revoke` reachable without Access; they are public by design. `/oauth/authorize` is the consent page and stays
behind the UI login. The OAuth metadata (issuer, resource) follows the address the connector uses, as long as it is
`INBOX_BASE_URL`, one of `INBOX_EXTRA_URLS` or the domain Coolify assigned (`COOLIFY_URL`); any other Host gets
`INBOX_BASE_URL`.

To move an existing instance, stop the old container, copy its data volume into the new one
(`docker run --rm -v old:/from:ro -v new:/to alpine cp -a /from/. /to/`), then deploy.


## Enabling signed downloads

Set `INBOX_DOWNLOAD_SIGNING_KEY` to an independent secret generated with `openssl rand -hex 32`.
Keep it the same across replicas of this instance. Rotation invalidates outstanding links. A link is
bound to one item version and is valid for up to 600 seconds. Revoking the agent token also invalidates its links.

With the owner's approval, add a separate Cloudflare Access Bypass policy scoped to `/dl/*` on each hostname
used for downloads. Keep other Access applications and policies in place. Configure a cache bypass for the
same paths and exclude these URLs from proxy access logs. The signed URL grants temporary access to the file.
The response is an attachment and has `Cache-Control: private, no-store`. Verify that a signed URL downloads
with `curl`, an expired or modified URL returns 404, and UI pages still require login.
[Cloudflare Access application paths](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/app-paths/)
[Cloudflare Cache Rules](https://developers.cloudflare.com/cache/how-to/cache-rules/settings/)

## Upgrading the document store

Stop writers and take a fresh snapshot of the volume. Include the SQLite database and `files/`. With writers
stopped, take a complete volume copy or use SQLite's online backup API to include WAL contents in the copied
database. Check the snapshot with `PRAGMA integrity_check` and verify the referenced files exist.

Start the new image with the snapshot tested on a separate volume first. At production cutover, use a single
writer generation during migration. The old image writes files in place and can overwrite an old revision if
it shares the upgraded volume. After cutover check `/healthz`, search and get_content with an agent token, and
verify the UI still requires login. If reverting the app after writers have resumed, first preserve the upgraded
volume and reconcile any writes before restoring a pre-upgrade snapshot.
