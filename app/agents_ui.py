"""Web UI for managing agents (named tokens) and single-use install links."""
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from . import agents, i18n, oauth, store, ui
from .i18n import t

e = ui.e


def _permission(row: dict) -> str:
    return t("Read and write") if row["can_write"] else t("Read only")


def _view(extra: str = "", status: int = 200) -> Response:
    rows = []
    for a in agents.list_agents():
        if a["revoked_at"]:
            state = f"<span class='badge badge-muted'>{t('revoked')} {i18n.when(a['revoked_at'])}</span>"
            action = ""
        else:
            state = f"<span class='badge badge-ok'>{t('active')}</span>"
            action = (f"<form method=post action='/agents/{e(a['id'])}/revoke' "
                      f"data-confirm='{t('Revoke {name}? Its token stops working immediately.', name=e(a['name']))}'>"
                      f"<button class='btn btn-sm btn-ghost-danger'>{t('Revoke')}</button></form>")
        rows.append(f"<tr{' class=row-muted' if a['revoked_at'] else ''}><td><strong>{e(a['name'])}</strong></td>"
                    f"<td>{state}</td><td>{_permission(a)}</td><td>{i18n.when(a['created_at'])}</td>"
                    f"<td>{i18n.when(a['last_used_at']) or t('never')}</td><td class=actions-col>{action}</td></tr>")
    pending = "".join(
        f"<tr><td><strong>{e(p['name'])}</strong></td><td class=muted>{t('install link unused, expires')} "
        f"{i18n.when(p['expires_at'])} · {_permission(p)}</td><td class=actions-col><form method=post action='/agents/claims/{e(p['id'])}/cancel'>"
        f"<button class='btn btn-sm'>{t('Cancel link')}</button></form></td></tr>" for p in agents.list_pending())
    body = (extra
            + f"<div class=card><h3 class=card-title>{ui.icon('plus')} {t('Add an agent')}</h3>"
            f"<p class=hint>{t('Creates a single-use install link. Give the agent the link; it exchanges it once for its own token, which you can revoke later.')}</p>"
            "<form method=post action='/agents/new' class=inline-form>"
            f"<input name=name placeholder='{t('e.g. claude-code')}' aria-label='{t('Name of the agent')}' required maxlength=40 style='min-width:260px'>"
            f"<select name=permission aria-label='{t('Permissions')}'>"
            f"<option value=write>{t('Read and write')}</option><option value=read>{t('Read only')}</option></select>"
            f"<button class='btn btn-primary'>{t('Create install link')}</button></form></div>"
            f"<div class=card><h3 class=card-title>{ui.icon('link')} {t('Claude connector (OAuth)')}</h3>"
            f"<p class=hint>{t('In Claude: Settings → Connectors → Add custom connector, URL')}</p>"
            + "".join(ui.copy_line(f"connector-url-{i}", f"{u}/mcp") for i, u in enumerate(oauth.public_urls()))
            + f"<p class=hint>{t('You confirm the connection here; it then appears in the list below.')}</p></div>"
            + (f"<div class='card card-flush'><div class=card-head><h3 class=card-title>{t('Pending install links')}</h3></div>"
               f"<table class=table><tbody>{pending}</tbody></table></div>" if pending else "")
            + f"<div class='card card-flush'><div class=card-head><h3 class=card-title>{ui.icon('key')} {t('Agents')}</h3></div>"
            f"<table class=table><thead><tr><th>{t('Name')}</th><th>{t('Status')}</th><th>{t('Permissions')}</th><th>{t('Created')}</th>"
            f"<th>{t('Last used')}</th><th></th></tr></thead><tbody>"
            + ("".join(rows) or f"<tr><td colspan=6 class=empty-row>{t('No per-agent tokens yet.')}</td></tr>")
            + f"</tbody></table></div><p class=hint>{t('The admin token (<code>INBOX_API_TOKEN</code>) keeps working and is not listed here.')}</p>")
    return ui.page(t("Agents"), body, status, side=ui.sidebar(section="agents"))


async def index(request: Request) -> Response:
    return _view()


async def new(request: Request) -> Response:
    form = await ui._form(request)
    if form is None:
        return ui.form_error()
    try:
        permission = form.get("permission", "write")
        if permission not in ("read", "write"):
            raise store.PushError(400, "unknown permission")
        _, code = agents.create_claim(form.get("name"), read_only=permission == "read")
    except store.PushError as err:
        return _view(ui.alert("error", e(err)), err.status)
    prompt = f"install this: {ui.BASE_URL}/install?claim={code}"
    box = ui.alert("success", f"<strong>{t('Install link created for {name}', name=e(form.get('name')))}.</strong> "
                   f"{t('Shown once. Single use, expires in {ttl} min. Paste this to the agent:', ttl=agents.CLAIM_TTL_MIN)}"
                   + ui.copy_line("install-prompt", prompt))
    r = _view(box)
    r.headers["Cache-Control"] = "no-store"
    return r


async def revoke(request: Request) -> Response:
    form = await ui._form(request)
    if form is None:
        return ui.form_error()
    agents.revoke(request.path_params["id"])
    return RedirectResponse("/agents", 303)


async def cancel(request: Request) -> Response:
    form = await ui._form(request)
    if form is None:
        return ui.form_error()
    agents.cancel_claim(request.path_params["id"])
    return RedirectResponse("/agents", 303)


routes = [
    Route("/agents", index),
    Route("/agents/new", new, methods=["POST"]),
    Route("/agents/{id}/revoke", revoke, methods=["POST"]),
    Route("/agents/claims/{id}/cancel", cancel, methods=["POST"]),
]
