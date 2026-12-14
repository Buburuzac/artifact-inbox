"""Server-rendered web UI in the style of the other apps on the host (works without JS)."""
import contextvars
import html
import hashlib
import hmac
import json
import re
import os
import secrets
import urllib.parse

import nh3
from markdown_it import MarkdownIt
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import i18n, office_preview, store
from .i18n import t

CURRENT_USER: contextvars.ContextVar[str] = contextvars.ContextVar("inbox_ui_user", default="")
CURRENT_COMMENT_AUTHOR: contextvars.ContextVar[str] = contextvars.ContextVar("inbox_comment_author", default="human")
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
ASSET_V = hashlib.sha256(b"".join(open(os.path.join(STATIC_DIR, f), "rb").read()
                                  for f in sorted(os.listdir(STATIC_DIR)))).hexdigest()[:10]
BASE_URL = os.environ.get("INBOX_BASE_URL", "http://localhost:8000").rstrip("/")
_csrf_key = (os.environ.get("INBOX_API_TOKEN") or secrets.token_urlsafe(32)).encode()
CSRF_TOKEN = hmac.new(_csrf_key, b"artifact-inbox-ui-forms-v1", hashlib.sha256).hexdigest()
_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table").enable("strikethrough")
_TAGS = {"p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "pre", "code",
         "em", "strong", "del", "a", "img", "table", "thead", "tbody", "tr", "th", "td", "sup", "sub"}
_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "title"}, "th": {"align"}, "td": {"align"}}

# Injected into served HTML items. Runs in the sandboxed frame (opaque origin, so real storage throws):
# localStorage/sessionStorage become in-memory maps seeded from the server and mirrored to the parent;
# navigator.clipboard.writeText falls back to execCommand when the Clipboard API is blocked.
SHIM = """(function(){var seed=__STATE__,d={};try{d=JSON.parse(seed)||{}}catch(x){}
function mk(persist){var m=persist?d:{};var s={getItem:function(k){return Object.prototype.hasOwnProperty.call(m,k)?m[k]:null},
setItem:function(k,v){m[k]=String(v);sync()},removeItem:function(k){delete m[k];sync()},clear:function(){for(var k in m)delete m[k];sync()},
key:function(i){return Object.keys(m)[i]||null}};Object.defineProperty(s,'length',{get:function(){return Object.keys(m).length}});
function sync(){if(persist)try{parent.postMessage({readState:JSON.stringify(m)},'*')}catch(x){}}return s}
try{Object.defineProperty(window,'localStorage',{value:mk(true),configurable:true});
Object.defineProperty(window,'sessionStorage',{value:mk(false),configurable:true})}catch(x){}
function fb(t){return new Promise(function(ok,no){var a=document.createElement('textarea');a.value=t;a.style.cssText='position:fixed;opacity:0';
document.body.appendChild(a);a.select();var r=false;try{r=document.execCommand('copy')}catch(x){}a.remove();r?ok():no(new Error('copy blocked'))})}
var w=navigator.clipboard&&navigator.clipboard.writeText?navigator.clipboard.writeText.bind(navigator.clipboard):null;
var c={writeText:function(t){return w?w(t).catch(function(){return fb(t)}):fb(t)}};
try{Object.defineProperty(navigator,'clipboard',{value:c,configurable:true})}catch(x){}})();"""

# Parent side: persist the frame's state per item. Only messages from our own iframe are accepted.
BRIDGE = ("(function(){var f=document.getElementById('htmlview'),t;window.addEventListener('message',function(ev){"
          "if(!f||ev.source!==f.contentWindow||!ev.data||typeof ev.data.readState!=='string')return;"
          "var b=ev.data.readState;clearTimeout(t);t=setTimeout(function(){fetch('/state/__ID__',{method:'PUT',"
          "headers:{'Content-Type':'application/json','X-Inbox-CSRF':'__CSRF__'},body:b,credentials:'same-origin'})},300)})})();")


def e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


ICONS = {
    "inbox": '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.5 5h13L22 12v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6z"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13"/><path d="M3 6h.01M3 12h.01M3 18h.01"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "tag": '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><path d="M7.5 7.5h.01"/>',
    "key": '<circle cx="7.5" cy="15.5" r="4.5"/><path d="m10.7 12.3 9.3-9.3M17 6l3 3M15 8l2 2"/>',
    "settings": '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3"/><path d="M1 14h6M9 8h6M17 16h6"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "menu": '<path d="M3 6h18M3 12h18M3 18h18"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "trash": '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="m19 6-1 14H6L5 6"/>',
    "undo": '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
    "download": '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/>',
    "link": '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
    "copy": '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
    "back": '<path d="m15 18-6-6 6-6"/>',
    "alert": '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    "file": '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/>',
}


def icon(name: str, size: int = 18) -> str:
    return (f'<svg class=icon width={size} height={size} viewBox="0 0 24 24" fill=none stroke=currentColor '
            f'stroke-width=1.8 stroke-linecap=round stroke-linejoin=round aria-hidden=true>{ICONS[name]}</svg>')


def alert(level: str, html_body: str) -> str:
    return f"<div class='alert alert-{level}' role=status>{icon('check' if level == 'success' else 'alert')}<div>{html_body}</div></div>"


def form_error(message: str = "Form expired. Reload the page and try again.", status: int = 403) -> Response:
    return Response(t(message), status, media_type="text/plain; charset=utf-8")


def page(title: str, body: str, status: int = 200, side: str = "", script: str = "", public: bool = False,
         actions: str = "", heading: str | None = None, form_action: str = "") -> HTMLResponse:
    nonce = secrets.token_urlsafe(12)
    if not public:
        # Every server-rendered form carries a token. This works behind a proxy even when
        # it rewrites Host or Origin, while a different site cannot read the protected page.
        body = re.sub(r"(<form\b[^>]*>)", lambda m: m.group(1) +
                      f"<input type=hidden name=_csrf value='{CSRF_TOKEN}'>", body)
        actions = re.sub(r"(<form\b[^>]*>)", lambda m: m.group(1) +
                         f"<input type=hidden name=_csrf value='{CSRF_TOKEN}'>", actions)
        frame = (f"<div class=layout>{side or sidebar()}<div class=sidebar-backdrop id=sidebar-backdrop></div>"
                 f"<div class=main><header class=topbar>"
                 f"<button class='btn-ghost menu-toggle' type=button data-toggle-sidebar aria-label='{t('Menu')}'>{icon('menu')}</button>"
                 f"<div class=topbar-title>{e(title) if heading is None else heading}</div>"
                 f"<div class=topbar-actions>{actions}</div></header>"
                 f"<main class=content>{body}</main></div></div>")
    else:
        frame = f"<main class=public-wrap>{body}</main>"
    inline = f"<script nonce='{nonce}'>{script}</script>" if script else ""
    doc = (f"<!doctype html><html lang={i18n.LANG}><head><meta charset=utf-8>"
           f"<meta name=viewport content='width=device-width,initial-scale=1'><meta name=robots content='noindex, nofollow'>"
           f"<title>{e(title)} · {t('Artifact inbox')}</title>"
           f"<link rel=icon href='/static/favicon.svg?v={ASSET_V}' type='image/svg+xml'>"
           f"<link rel=stylesheet href='/static/app.css?v={ASSET_V}'>"
           f"<script src='/static/app.js?v={ASSET_V}' defer></script></head>"
           f"<body>{frame}{inline}</body></html>")
    return HTMLResponse(doc, status_code=status, headers={
        "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data:; "
                                   f"frame-src 'self'; connect-src 'self'; object-src 'self'; form-action 'self'{' ' + form_action if form_action else ''}; "
                                   f"base-uri 'none'; frame-ancestors 'self'; script-src 'self' 'nonce-{nonce}'",
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow" if public else "noindex"})


def _nav(href: str, label: str, active: bool, count=None, ico: str = "", sub: bool = False) -> str:
    cls = " ".join(c for c in ("active" if active else "", "sub" if sub else "") if c)
    num = f"<span class=count>{count}</span>" if count is not None else ""
    return (f"<a href='{e(href)}'{f' class={chr(39)}{cls}{chr(39)}' if cls else ''}>"
            f"{icon(ico) if ico else ''}<span class=label>{e(label)}</span>{num}</a>")


def sidebar(tab: str = "", cat: str = "", sort: str = "", project_id: str = "", section: str = "") -> str:
    cnt = store.counts()
    s_arg = sort if sort and sort != "recent" else ""
    plain = not cat and not project_id and not section
    status = "".join(_nav("/" + qs(tab=tb, sort=s_arg), t(label), tb == tab and plain, cnt[tb], ico)
                     for tb, label, ico in (("unread", "Unread", "inbox"), ("done", "Done", "check"),
                                            ("all", "All artifacts", "list")))
    view = tab if tab in ("unread", "done", "all") else "unread"
    cats = "".join(_nav("/" + qs(tab=view, sort=s_arg, cat=c["category"]), c["category"],
                        c["category"] == cat and not project_id, c["count"], "tag", sub=True)
                   for c in store.categories(view)) or f"<div class=nav-empty>{t('No categories yet')}</div>"
    projects = "".join(_nav(f"/projects/{p['id']}", p["name"], p["id"] == project_id, p["unread"], "folder", sub=True)
                       for p in store.list_projects()) or f"<div class=nav-empty>{t('No projects yet')}</div>"
    user = CURRENT_USER.get()
    foot = (f"<div class=sidebar-foot><div class=me>{icon('user', 16)} <span>{e(user)}<small>{t('Signed in')}</small>"
            f"</span></div></div>") if user else ""
    return (f"<aside class=sidebar id=sidebar><a class=brand href='/'><span class=brand-mark>a</span>"
            f"<span><strong>{t('Artifact inbox')}</strong><small>{t('agent artifacts')}</small></span></a>"
            f"<nav>{status}"
            f"<div class=nav-group>{t('Projects')}</div>"
            f"{_nav('/projects', t('All projects'), section == 'projects', None, 'plus')}{projects}"
            f"<div class=nav-group>{t('Categories')}</div>{cats}"
            f"<div class=nav-group>{t('Inbox')}</div>"
            f"{_nav('/agents', t('Agents'), section == 'agents', None, 'key')}"
            f"{_nav('/settings', t('Settings'), section == 'settings', None, 'settings')}"
            f"</nav>{foot}</aside>")


def render_markdown(text: str) -> str:
    return nh3.clean(_md.render(text), tags=_TAGS, attributes=_ATTRS,
                     url_schemes={"http", "https", "mailto"}, link_rel="noopener noreferrer nofollow")


def qs(**kw) -> str:
    return "?" + urllib.parse.urlencode({k: v for k, v in kw.items() if v})


def safe_next(v: str | None, default: str = "/") -> str:
    return v if v and v.startswith("/") and not v.startswith("//") and "\\" not in v else default


def project_options(projects: list[dict], current: str | None) -> str:
    return (f"<option value=''{' selected' if not current else ''}>{t('Unassigned')}</option>" + "".join(
        f"<option value='{p['id']}'{' selected' if p['id'] == current else ''}>{e(p['name'])}</option>"
        for p in projects))


TYPE_LABEL = {"pdf": "PDF", "markdown": "Markdown", "html": "HTML", "text": "TXT",
              "xls": "XLS", "xlsx": "XLSX", "doc": "DOC", "docx": "DOCX"}


def _toggle(it: dict, nxt: str, compact: bool = True) -> str:
    done = it["done"]
    label = t("Mark unread") if done else t("Mark done")
    if compact:
        btn = f"<button class=btn-icon title='{label}' aria-label='{label}'>{icon('undo' if done else 'check')}</button>"
    else:
        btn = (f"<button class='btn {'' if done else 'btn-primary'}'>{icon('undo' if done else 'check', 16)} {label}</button>")
    return (f"<form method=post action='/i/{it['id']}/{'undone' if done else 'done'}'>"
            f"<input type=hidden name=next value='{e(nxt)}'>{btn}</form>")


def _delete(it: dict, nxt: str, compact: bool = True) -> str:
    btn = (f"<button class='btn-icon danger' title='{t('Delete')}' aria-label='{t('Delete')}'>{icon('trash')}</button>"
           if compact else f"<button class='btn btn-ghost-danger'>{icon('trash', 16)} {t('Delete')}</button>")
    return (f"<form method=post action='/i/{it['id']}/delete' data-confirm='{t('Delete this item permanently?')}'>"
            f"<input type=hidden name=next value='{e(nxt)}'>{btn}</form>")


def _meta(it: dict, link_project: bool = True) -> str:
    parts = [f"<span class='badge badge-info'>{e(it['category'])}</span>",
             f"<span class='badge badge-muted'>{TYPE_LABEL.get(it['type'], e(it['type']))}</span>",
             f"<span>{e(it['source_agent'])}</span>", f"<span>{i18n.when(it['created_at'])}</span>"]
    if it.get("version", 1) > 1:
        parts.append(f"<span>{t('Updated by {name} · {when}', name=e(it['updated_by']), when=i18n.when(it['updated_at']))}</span>")
    if it.get("project_id") and it.get("project_name"):
        name = e(it["project_name"])
        parts.append(f"<a href='/projects/{it['project_id']}'>{icon('folder', 13)} {name}</a>" if link_project
                     else f"<span>{icon('folder', 13)} {name}</span>")
    if it["done"]:
        parts.append(f"<span class='badge badge-ok'>{t('done')}</span>")
    return f"<div class=item-meta>{''.join(parts)}</div>"


def card(it: dict, nxt: str, projects: list[dict]) -> str:
    summ = f"<div class=item-sum>{e(it['summary'])}</div>" if it["summary"] else ""
    if projects:
        move = (f"<form method=post action='/i/{it['id']}/project' class=item-move>"
                f"<input type=hidden name=next value='{e(nxt)}'>"
                f"<label class=sr-only for='project-{it['id']}'>{t('Project')}</label>{icon('folder', 14)}"
                f"<select id='project-{it['id']}' name=project_id data-autosubmit>"
                f"{project_options(projects, it.get('project_id'))}</select>"
                f"<button class='btn btn-sm nojs'>{t('Move')}</button></form>")
    else:
        move = ""
    return (f"<div class='item{' is-done' if it['done'] else ''}'><span class=item-dot></span>"
            f"<div class=item-body><a class=item-title href='/i/{it['id']}'>{e(it['title'])}</a>"
            f"{_meta(it)}{summ}{move}</div>"
            f"<div class=item-actions>{_toggle(it, nxt)}{_delete(it, nxt)}</div></div>")


def _item_list(items: list[dict], nxt: str, projects: list[dict], grouped: bool = False) -> str:
    if not items:
        return f"<div class='card empty muted'>{t('Nothing here.')}</div>"
    if not grouped:
        return "<div class='card card-flush'>" + "".join(card(it, nxt, projects) for it in items) + "</div>"
    out, last = [], None
    for it in items:
        if it["category"] != last:
            last = it["category"]
            n = sum(1 for x in items if x["category"] == last)
            out.append(f"<div class=group-title>{e(last)} ({n})</div>")
        out.append(card(it, nxt, projects))
    return "<div class='card card-flush'>" + "".join(out) + "</div>"


def _heading(title: str, n: int) -> str:
    return f"{e(title)}<span class=count>{n}</span>"


def index(request: Request) -> Response:
    q = request.query_params
    tab = q.get("tab") if q.get("tab") in ("unread", "done", "all") else "unread"
    sort = "category" if q.get("sort") == "category" else "recent"
    cat = store.norm_category(q["cat"]) if q.get("cat") else ""
    items = store.list_items(tab, cat or None, limit=500, sort=sort)
    projects = store.list_projects()
    here = "/" + qs(tab=tab, sort=sort if sort != "recent" else "", cat=cat)
    sorts = "".join(f"<a class='{'on' if s == sort else ''}' href='/{qs(tab=tab, sort=s if s != 'recent' else '', cat=cat)}'>{label}</a>"
                    for s, label in (("recent", t("Newest first")), ("category", t("By category"))))
    unread_here = sum(1 for i in items if not i["done"])
    bulk = ""
    if tab != "done" and unread_here:
        bulk = (f"<form method=post action='/bulk/done' data-confirm='{t('Mark {n} item(s) done?', n=unread_here)}'>"
                f"<input type=hidden name=cat value='{e(cat)}'><input type=hidden name=next value='{e(here)}'>"
                f"<button class='btn btn-sm'>{icon('check', 16)} {t('Mark all done')} ({unread_here})</button></form>")
    title = cat or {"unread": t("Unread"), "done": t("Done"), "all": t("All artifacts")}[tab]
    body = (f"<div class=toolbar><div class=segmented>{sorts}</div><span class=spacer></span></div>"
            + _item_list(items, here, projects, grouped=sort == "category"))
    return page(title, body, side=sidebar(tab, cat, sort), heading=_heading(title, len(items)), actions=bulk)


def _share_panel(it: dict) -> str:
    rows = []
    for share in store.list_shares(it["id"]):
        expired = share["expires_at"] and share["expires_at"] <= store.now()
        if share["revoked_at"]:
            state = f"<span class='badge badge-muted'>{t('Revoked')}</span>"
        elif expired:
            state = f"<span class='badge badge-warn'>{t('Expired')}</span>"
        else:
            state = f"<span class='badge badge-ok'>{t('Active')}</span>"
        action = (f"<form method=post action='/i/{it['id']}/shares/{share['id']}/revoke' "
                  f"data-confirm='{t('Revoke this link? Anyone using it will lose access.')}'>"
                  f"<button class='btn btn-sm btn-ghost-danger'>{t('Revoke')}</button></form>"
                  ) if not share["revoked_at"] and not expired else ""
        expires = i18n.when(share["expires_at"]) if share["expires_at"] else t("never")
        rows.append(f"<li><div>{state} <span class='small muted'>{t('Created')} {i18n.when(share['created_at'])}"
                    f" · {t('Expires')} {expires}</span></div>{action}</li>")
    return (f"<div class=card><h3 class=card-title>{icon('link')} {t('Share this artifact')}</h3>"
            f"<p class=hint>{t('Anyone with a link can read and download this artifact. Links can be revoked at any time. The secret URL is shown once.')}</p>"
            f"<form method=post action='/i/{it['id']}/shares' class=inline-form>"
            f"<label class=sr-only for=share-duration>{t('Link expires')}</label><select id=share-duration name=duration>"
            f"<option value=week>{t('In 7 days')}</option><option value=day>{t('In 24 hours')}</option>"
            f"<option value=month>{t('In 30 days')}</option><option value=never>{t('Never')}</option></select>"
            f"<button class='btn btn-primary'>{t('Create share link')}</button></form>"
            + (f"<ul class=share-list>{''.join(rows)}</ul>" if rows else f"<p class='hint'>{t('No share links yet.')}</p>")
            + "</div>")


def copy_line(el_id: str, value: str) -> str:
    return (f"<div class=share-line><code id='{el_id}'>{e(value)}</code>"
            f"<button type=button class='btn btn-sm' data-copy='{el_id}' data-label='{t('Copy to clipboard')}' "
            f"data-ok='{t('Copied!')}' data-fail='{t('Copy failed')}'>{icon('copy', 16)} "
            f"<span class=label>{t('Copy to clipboard')}</span></button></div>")


def _comments_panel(item_id: str, offset: int) -> str:
    target = f"/i/{item_id}"
    comments = store.list_comments(item_id, limit=51, offset=offset)
    notes = "".join(
        f"<p><strong>{e(note['author'])}</strong> · {i18n.when(note['created_at'])}</p>"
        f"<p style='white-space:pre-wrap;overflow-wrap:anywhere'>{e(note['text'])}</p>"
        for note in comments[:50]
    )
    previous = (f"<a class=btn href='{target}?comments_offset={max(0, offset - 50)}#comments'>{t('Previous')}</a>"
                if offset else "")
    following = (f"<a class=btn href='{target}?comments_offset={offset + 50}#comments'>{t('Next')}</a>"
                 if len(comments) > 50 else "")
    return (f"<div class=card id=comments><h3 class=card-title>{t('Comments')}</h3>{notes}"
            f"<form method=post action='{target}/comments'>"
            f"<textarea name=text rows=3 maxlength=10000 aria-label='{t('Comment')}' required></textarea>"
            f"<button class=btn>{t('Add comment')}</button></form>{previous}{following}</div>")


def _reader(it: dict, notice: str = "", *, comments_offset: int = 0) -> Response:
    me = f"/i/{it['id']}"
    raw = f"/raw/{it['id']}"
    path = store.file_for(it)
    extra = ""
    if it["type"] == "pdf":
        hint = t("Can't see the PDF?")
        view = (f"<embed class=viewer src='{raw}#view=FitH' type='application/pdf'>"
                f"<p class=hint>{hint} <a href='{raw}?download=1'>{t('Download it')}</a>.</p>")
    elif it["type"] == "html":
        view = (f"<iframe id=htmlview class=viewer sandbox='allow-scripts' allow='clipboard-write' "
                f"src='{raw}' title='{e(it['title'])}'></iframe>")
        extra = BRIDGE.replace("__ID__", it["id"]).replace("__CSRF__", CSRF_TOKEN)
    elif it["type"] in store.IMAGE_MIME:
        view = (f"<img src='{raw}' alt='{e(it['title'])}' "
                "style='max-width:100%;height:auto'>")
    elif it["type"] in store.OFFICE_MIME:
        view = office_preview.render(store.file_for(it), it["type"])
    elif it["type"] == "file":
        view = ""
    else:
        text = path.read_text("utf-8", errors="replace")
        view = (f"<div class=doc>{render_markdown(text)}</div>" if it["type"] == "markdown"
                else f"<div class=doc><pre class=txt>{e(text)}</pre></div>")
    summ = f"<div class=item-sum>{e(it['summary'])}</div>" if it["summary"] else ""
    choices = project_options(store.list_projects(), it.get("project_id"))
    project_card = (f"<div class=card><h3 class=card-title>{icon('folder')} {t('Project')}</h3>"
                    f"<form method=post action='{me}/project' class=inline-form>"
                    f"<label class=sr-only for=item-project>{t('Project')}</label>"
                    f"<select id=item-project name=project_id>{choices}</select>"
                    f"<button class=btn>{t('Save project')}</button></form></div>")
    head = (f"<div class=reader-head><a href='/' class='small'>{icon('back', 14)} {t('Back to inbox')}</a>"
            f"{_meta(it)}{summ}</div>")
    actions = (_toggle(it, me, compact=False)
               + f"<a class=btn href='{raw}?download=1'>{icon('download', 16)} {t('Download')}</a>"
               + _delete(it, "/", compact=False))
    body = (notice + head + view + f"<div class=reader-side>{project_card}{_share_panel(it)}"
            f"{_comments_panel(it['id'], comments_offset)}</div>")
    return page(it["title"], body, side=sidebar("all", it["category"], project_id=it.get("project_id") or ""),
                script=extra, actions=actions)


def reader(request: Request) -> Response:
    it = store.get_item(request.path_params["id"])
    if not it:
        return page(t("Not found"), alert("error", f"{t('Not found')}. <a href='/'>{t('Back to inbox')}</a>"), 404)
    try:
        comments_offset = max(0, min(int(request.query_params.get("comments_offset", 0)), 2**31 - 1))
    except ValueError:
        comments_offset = 0
    return _reader(it, comments_offset=comments_offset)


async def comment(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return form_error()
    item_id = request.path_params["id"]
    try:
        store.add_comment(item_id, str(form.get("text") or ""), author=CURRENT_COMMENT_AUTHOR.get())
    except store.PushError as error:
        return page(t("Comments"), alert("error", e(error)), error.status)
    return RedirectResponse(f"/i/{item_id}#comments", 303)


async def create_share(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return form_error()
    try:
        _, token = store.create_share(request.path_params["id"], form.get("duration") or "week")
    except store.PushError as exc:
        return page(t("Could not create link"), alert("error", f"<strong>{t('Could not create link')}.</strong> {e(exc)}"),
                    exc.status)
    it = store.get_item(request.path_params["id"])
    url = f"{BASE_URL}/s/{token}"
    notice = alert("success", f"<strong>{t('Share link created')}.</strong> {t('Copy it now; it will not be shown again.')}"
                   + copy_line("share-url", url))
    return _reader(it, notice)


async def revoke_share(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return form_error()
    store.revoke_share(request.path_params["id"], request.path_params["share_id"])
    return RedirectResponse(f"/i/{request.path_params['id']}", 303)


async def move_item(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return form_error()
    try:
        item = store.set_project(request.path_params["id"], form.get("project_id") or None)
    except store.PushError as exc:
        return page(t("Project"), alert("error", f"<strong>{t('Could not move artifact')}.</strong> {e(exc)}"), exc.status)
    if not item:
        return Response("not found", 404)
    return RedirectResponse(safe_next(form.get("next"), f"/i/{item['id']}"), 303)


def _projects_view(error: str = "", status: int = 200) -> Response:
    rows = "".join(f"<tr><td><a href='/projects/{p['id']}'>{icon('folder', 16)} {e(p['name'])}</a></td>"
                   f"<td>{p['count']}</td><td>{p['unread']}</td></tr>" for p in store.list_projects())
    table = (f"<div class='card card-flush'><table class=table><thead><tr><th>{t('Name')}</th><th>{t('Total')}</th>"
             f"<th>{t('Unread in project')}</th></tr></thead><tbody>"
             + (rows or f"<tr><td colspan=3 class=empty-row>{t('No projects yet')}</td></tr>") + "</tbody></table></div>")
    body = ((alert("error", e(error)) if error else "")
            + f"<div class=card><h3 class=card-title>{icon('plus')} {t('New project')}</h3>{_project_form()}</div>" + table)
    return page(t("Projects"), body, status, side=sidebar(section="projects"))


async def projects(request: Request) -> Response:
    if request.method == "POST":
        form = await _form(request)
        if form is None:
            return form_error()
        try:
            project = store.create_project(form.get("name"))
        except store.PushError as exc:
            return _projects_view(str(exc), 400)
        return RedirectResponse(f"/projects/{project['id']}", 303)
    return _projects_view()


def _project_form() -> str:
    return (f"<form method=post action=/projects class=inline-form><input name=name required maxlength=120 "
            f"placeholder='{t('Project name')}' aria-label='{t('Project name')}' style='min-width:260px'>"
            f"<button class='btn btn-primary'>{t('Create project')}</button></form>")


async def project(request: Request) -> Response:
    p = store.get_project(request.path_params["id"])
    if not p:
        return page(t("Project not found"), alert("error", f"{t('Project not found')}. <a href='/projects'>{t('Projects')}</a>"), 404)
    tab = request.query_params.get("tab") if request.query_params.get("tab") in ("unread", "done", "all") else "unread"
    items = store.list_items(tab, project_id=p["id"], limit=500)
    projects = store.list_projects()
    tabs = "".join(f"<a class='{'on' if tb == tab else ''}' href='/projects/{p['id']}?tab={tb}'>{label}</a>"
                   for tb, label in (("unread", t("Unread")), ("done", t("Done")), ("all", t("All"))))
    body = (f"<div class=toolbar><div class=segmented>{tabs}</div></div>"
            + _item_list(items, f"/projects/{p['id']}?tab={tab}", projects))
    return page(p["name"], body, side=sidebar(tab, project_id=p["id"]), heading=_heading(p["name"], len(items)))


def settings(request: Request) -> Response:
    auth = t("Enabled") if os.environ.get("INBOX_UI_PASSWORD") else t("Managed by reverse proxy")
    from . import cf_access
    access = (t("Signed-in users skip the password: {emails}", emails=e(", ".join(sorted(cf_access.EMAILS))))
              if cf_access.enabled() else t("Not configured"))
    body = (f"<p class=muted>{t('Manage how people and agents access this inbox.')}</p>"
            "<div class='grid grid-2'>"
            f"<div class=card><h3 class=card-title>{t('Public address')}</h3><dl class=kv>"
            f"<dt>URL</dt><dd><code>{e(BASE_URL)}</code></dd><dt>MCP</dt><dd><code>{e(BASE_URL)}/mcp</code></dd>"
            f"<dt>{t('Connecting agents')}</dt><dd><a href=/install>{e(BASE_URL)}/install</a></dd>"
            f"<dt>{t('Time zone')}</dt><dd>{e(i18n.tz_name())}</dd></dl>"
            f"<p class=hint>{t('Links returned to agents use this address.')}</p></div>"
            f"<div class=card><h3 class=card-title>{t('Access')}</h3><dl class=kv><dt>{t('Web password')}</dt><dd>{auth}</dd>"
            f"<dt>Cloudflare Access</dt><dd>{access}</dd></dl>"
            f"<p class=hint>{t('API requests require an admin or per-agent bearer token.')}</p>"
            f"<a class=btn href=/agents>{icon('key', 16)} {t('Manage agents')}</a></div>"
            f"<div class=card><h3 class=card-title>{t('Sharing')}</h3><p class=hint>"
            f"{t('Create a link from an artifact page. The link grants read and download access to that artifact until it expires or you revoke it.')}</p>"
            f"<a class=btn href='/?tab=all'>{icon('list', 16)} {t('Browse artifacts')}</a></div>"
            f"<div class=card><h3 class=card-title>{t('Projects')}</h3><p class=hint>"
            f"{t('Agents can send artifacts directly to a project by passing its ID to the MCP tool or REST API.')}</p>"
            f"<a class=btn href=/projects>{icon('folder', 16)} {t('Manage projects')}</a></div></div>")
    return page(t("Settings"), body, side=sidebar(section="settings"))


def raw(request: Request) -> Response:
    it = store.get_item(request.path_params["id"])
    if not it:
        return Response("not found", 404)
    return _raw_response(it, bool(request.query_params.get("download")))


def _raw_response(it: dict, download: bool = False, shared: bool = False) -> Response:
    path = store.file_for(it)
    ctype = store.MIME[it["type"]]
    download = download or it["type"] == "file" or it["type"] in store.OFFICE_MIME
    safe = "".join(ch if ch.isalnum() or ch in "-_ ." else "_" for ch in it["title"])[:80].strip() or "item"
    filename = it["download_name"] or f"{safe}.{store.EXT[it['type']]}"
    fallback = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "-_ .") else "_" for ch in filename)
    disposition = f"{'attachment' if download else 'inline'}; filename=\"{fallback}\""
    if filename != fallback:
        disposition += f"; filename*=UTF-8''{urllib.parse.quote(filename, safe='')}"
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
               "Content-Disposition": disposition, "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}
    if it["type"] != "pdf":
        # Untrusted bytes: no scripts, no network, opaque origin even if opened directly.
        headers["Content-Security-Policy"] = ("sandbox; default-src 'none'; style-src 'unsafe-inline'; "
                                              "img-src data:")
    if it["type"] == "html" and not download:
        # Scripts run in an opaque origin (no same-origin, no network): the shim gives them a
        # localStorage backed by the parent page, which persists it per item.
        headers["Content-Security-Policy"] = (
            "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
            "img-src data:")
        if not shared:
            html = path.read_text("utf-8", errors="replace")
            state = json.dumps(store.get_state(it["id"])).replace("<", "\\u003c")
            shim = f"<script>{SHIM.replace('__STATE__', state)}</script>"
            m = re.search(r"<head[^>]*>", html, re.I) or re.search(r"<html[^>]*>", html, re.I)
            html = html[:m.end()] + shim + html[m.end():] if m else shim + html
            return Response(html, media_type=ctype, headers=headers)
    return FileResponse(path, media_type=ctype, headers=headers)


def shared_reader(request: Request) -> Response:
    token = request.path_params["token"]
    it = store.shared_item(token)
    brand = (f"<div class=brand><span class=brand-mark>a</span>"
             f"<span><strong>{t('Artifact inbox')}</strong><small>{t('agent artifacts')}</small></span></div>")
    if not it:
        return page(t("Link unavailable"), brand + f"<h1>{t('Link unavailable')}</h1>"
                    f"<p class=muted>{t('This link has expired or was revoked.')}</p>", 404, public=True)
    raw_url = f"/s/{token}/raw"
    if it["type"] == "pdf":
        view = f"<embed class=viewer src='{raw_url}#view=FitH' type='application/pdf'>"
    elif it["type"] == "html":
        view = f"<iframe class=viewer sandbox='allow-scripts' src='{raw_url}' title='{e(it['title'])}'></iframe>"
    elif it["type"] in store.IMAGE_MIME:
        view = (f"<img src='{raw_url}' alt='{e(it['title'])}' "
                "style='max-width:100%;height:auto'>")
    elif it["type"] in store.OFFICE_MIME:
        view = office_preview.render(store.file_for(it), it["type"])
    elif it["type"] == "file":
        view = ""
    else:
        content = store.file_for(it).read_text("utf-8", errors="replace")
        view = (f"<div class=doc>{render_markdown(content)}</div>" if it["type"] == "markdown"
                else f"<div class=doc><pre class=txt>{e(content)}</pre></div>")
    summary = f"<div class=item-sum>{e(it['summary'])}</div>" if it["summary"] else ""
    body = (f"{brand}<h1>{e(it['title'])}</h1><div class=item-meta>"
            f"<span class='badge badge-muted'>{TYPE_LABEL.get(it['type'], e(it['type']))}</span>"
            f"<span>{i18n.when(it['created_at'])}</span></div>{summary}"
            f"<div class=toolbar style='margin-top:14px'><a class=btn href='{raw_url}?download=1'>{icon('download', 16)} "
            f"{t('Download')}</a></div>{view}")
    return page(it["title"], body, public=True)


def shared_raw(request: Request) -> Response:
    it = store.shared_item(request.path_params["token"])
    if not it:
        return Response("not found", 404, headers={"Cache-Control": "no-store"})
    return _raw_response(it, bool(request.query_params.get("download")), shared=True)


async def state(request: Request) -> Response:
    item_id = request.path_params["id"]
    if not store.get_item(item_id):
        return Response("not found", 404)
    if request.method == "PUT":
        if not hmac.compare_digest(request.headers.get("x-inbox-csrf", ""), CSRF_TOKEN):
            return form_error()
        body = await request.body()
        if len(body) > store.MAX_STATE:
            return Response("too large", 413)
        try:
            ok = isinstance(json.loads(body), dict)
        except ValueError:
            ok = False
        if not ok:
            return Response("expected a JSON object", 400)
        store.set_state(item_id, body.decode("utf-8"))
        return Response(status_code=204)
    return Response(store.get_state(item_id), media_type="application/json", headers={"Cache-Control": "no-store"})


async def _form(request: Request):
    form = await request.form()
    if not hmac.compare_digest(str(form.get("_csrf") or ""), CSRF_TOKEN):
        return None
    return form


async def act(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return form_error()
    item_id, action = request.path_params["id"], request.path_params["action"]
    nxt = safe_next(form.get("next"))
    if action == "delete":
        store.delete_item(item_id)
        if nxt.startswith(f"/i/{item_id}"):
            nxt = "/"
    elif action in ("done", "undone"):
        store.set_done(item_id, action == "done")
    return RedirectResponse(nxt, 303)


async def bulk(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return form_error()
    store.mark_all_done(form.get("cat") or None)
    return RedirectResponse(safe_next(form.get("next")), 303)


DOC_DIR = os.environ.get("INBOX_DOC_DIR", "/srv")


def _public_text(rel: str):
    def handler(request: Request) -> Response:
        try:
            body = open(os.path.join(DOC_DIR, rel), encoding="utf-8").read()
        except OSError:
            return Response("not found", 404)
        body = body.replace("https://inbox.example.com", BASE_URL)
        claim = request.query_params.get("claim", "")
        if re.fullmatch(r"[A-Za-z0-9_-]{20,128}", claim):  # GET never consumes the claim; POST /api/claim does
            body = body.replace("<CLAIM_CODE>", claim)
        return Response(body, media_type="text/markdown; charset=utf-8", headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})
    return handler


def healthz(request: Request) -> Response:
    store.counts()
    return Response("ok", media_type="text/plain")


routes = [
    Route("/", index), Route("/healthz", healthz),
    Route("/install", _public_text("docs/INSTALL.md")), Route("/install/SKILL.md", _public_text("skill/SKILL.md")), Route("/i/{id}", reader), Route("/raw/{id}", raw), Route("/state/{id}", state, methods=["GET", "PUT"]),
    Route("/i/{id}/project", move_item, methods=["POST"]),
    Route("/i/{id}/comments", comment, methods=["POST"]),
    Route("/i/{id}/shares", create_share, methods=["POST"]),
    Route("/i/{id}/shares/{share_id}/revoke", revoke_share, methods=["POST"]),
    Route("/i/{id}/{action}", act, methods=["POST"]), Route("/bulk/done", bulk, methods=["POST"]),
    Route("/projects", projects, methods=["GET", "POST"]), Route("/projects/{id}", project),
    Route("/settings", settings),
    Route("/s/{token}", shared_reader), Route("/s/{token}/raw", shared_raw),
    Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
]
