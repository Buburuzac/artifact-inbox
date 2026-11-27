"""Sign-in through Cloudflare Access instead of the UI password.

Cloudflare Access puts a signed JWT in the Cf-Access-Jwt-Assertion header of every request it lets
through. When INBOX_ACCESS_TEAM_DOMAIN, INBOX_ACCESS_AUD and INBOX_ACCESS_EMAILS are set, a request
whose JWT verifies (RS256 signature from the team's keys, audience, issuer, expiry) and whose email is
on the list skips the basic-auth prompt. Anything else falls back to INBOX_UI_PASSWORD, so a direct or
non-Access address keeps working with the password and a forged header gets nothing.
"""
import logging
import os

import jwt

log = logging.getLogger("uvicorn.error")

TEAM = os.environ.get("INBOX_ACCESS_TEAM_DOMAIN", "").strip().removeprefix("https://").rstrip("/")
AUD = [a.strip() for a in os.environ.get("INBOX_ACCESS_AUD", "").split(",") if a.strip()]
EMAILS = {e.strip().lower() for e in os.environ.get("INBOX_ACCESS_EMAILS", "").split(",") if e.strip()}
HEADER = b"cf-access-jwt-assertion"

_jwks = jwt.PyJWKClient(f"https://{TEAM}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600, timeout=5,
                        headers={"User-Agent": "artifact-inbox/1.0"}) if TEAM else None


def enabled() -> bool:
    return bool(TEAM and AUD and EMAILS)


def signing_key(token: str):
    return _jwks.get_signing_key_from_jwt(token).key


def verified_email(token: str) -> str | None:
    """Email from a valid Access JWT if it is allowed, else None. May fetch the team keys (blocking)."""
    if not enabled() or not token or len(token) > 8192:
        return None
    try:
        claims = jwt.decode(token, signing_key(token), algorithms=["RS256"], audience=AUD,
                            issuer=f"https://{TEAM}", options={"require": ["exp", "iat", "aud", "iss"]},
                            leeway=30)
    except (jwt.PyJWTError, OSError, ValueError) as exc:
        log.warning("Cloudflare Access JWT rejected: %s: %s", type(exc).__name__, exc)
        return None
    email = str(claims.get("email") or "").lower()
    if email and (email in EMAILS or "*" in EMAILS):
        return email
    log.warning("Cloudflare Access JWT valid, but %r is not in INBOX_ACCESS_EMAILS", email or "(no email)")
    return None
