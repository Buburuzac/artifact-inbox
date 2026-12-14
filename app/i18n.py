"""UI language and time zone. English strings are the keys; INBOX_LANG=ru switches to Russian."""
import os
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ.get("INBOX_TZ", "UTC"))
except Exception:  # unknown zone or no tz database: fall back to UTC
    TZ = timezone.utc

LANG = "ru" if os.environ.get("INBOX_LANG", "en").lower().startswith("ru") else "en"

RU = {
    "Updated by {name} · {when}": "Дополнено: {name} · {when}",
    "Comments": "Комментарии",
    "Comment": "Комментарий",
    "Add comment": "Добавить комментарий",
    "Previous": "Назад",
    "Next": "Далее",
    "Permissions": "Права",
    "Read only": "Только чтение",
    "Read and write": "Чтение и запись",
    "Preview unavailable. Download the original file to view it.": "Предпросмотр недоступен. Скачайте оригинал для просмотра.",
    "Preview shows up to 12 sheets and the first 50 rows and 20 columns per sheet.":
        "В предпросмотре до 12 листов и первые 50 строк и 20 столбцов каждого листа.",
    "Preview shows an excerpt of the document.": "В предпросмотре показан фрагмент документа.",
    # Navigation
    "Artifact inbox": "Артефакты",
    "agent artifacts": "документы от агентов",
    "Menu": "Меню",
    "Library": "Библиотека",
    "Unread": "Непрочитанные",
    "Done": "Прочитанные",
    "All artifacts": "Все артефакты",
    "Projects": "Проекты",
    "All projects": "Все проекты",
    "Categories": "Категории",
    "No categories yet": "Категорий пока нет",
    "No projects yet": "Проектов пока нет",
    "Inbox": "Инбокс",
    "Agents": "Агенты",
    "Settings": "Настройки",
    "Signed in": "Вход выполнен",
    # Lists
    "Newest first": "Сначала новые",
    "By category": "По категориям",
    "Mark all done": "Отметить все прочитанными",
    "Mark {n} item(s) done?": "Отметить прочитанными: {n}?",
    "Nothing here.": "Здесь пока пусто.",
    "Mark done": "Прочитано",
    "Mark unread": "Вернуть в непрочитанные",
    "Delete": "Удалить",
    "Delete this item permanently?": "Удалить артефакт навсегда?",
    "Open": "Открыть",
    "Project": "Проект",
    "Unassigned": "Без проекта",
    "Move": "Перенести",
    "Create a project": "Создайте проект",
    "to file this artifact.": "чтобы разложить артефакты.",
    "done": "прочитано",
    "Artifacts": "Артефакты",
    "Title": "Название",
    "Agent": "Агент",
    "Received": "Получено",
    "Type": "Тип",
    "Category": "Категория",
    # Reader
    "Download": "Скачать",
    "Can't see the PDF?": "PDF не отображается?",
    "Download it": "Скачайте его",
    "Save project": "Сохранить",
    "Not found": "Не найдено",
    "Back to inbox": "Назад во входящие",
    "Details": "Сведения",
    "Summary": "Кратко",
    "Status": "Статус",
    "Share this artifact": "Ссылка для просмотра",
    "Anyone with a link can read and download this artifact. Links can be revoked at any time. "
    "The secret URL is shown once.":
        "Любой, у кого есть ссылка, может прочитать и скачать этот артефакт. Ссылку можно отозвать "
        "в любой момент. Адрес показывается один раз.",
    "Link expires": "Срок действия",
    "In 7 days": "7 дней",
    "In 24 hours": "24 часа",
    "In 30 days": "30 дней",
    "Never": "Бессрочно",
    "Create share link": "Создать ссылку",
    "No share links yet.": "Ссылок пока нет.",
    "Active": "Действует",
    "Revoked": "Отозвана",
    "Expired": "Истекла",
    "Created": "Создана",
    "Expires": "Истекает",
    "never": "никогда",
    "Revoke": "Отозвать",
    "Revoke this link? Anyone using it will lose access.": "Отозвать ссылку? Доступ по ней сразу пропадёт.",
    "Share link created": "Ссылка создана",
    "Copy it now; it will not be shown again.": "Скопируйте её сейчас, повторно она не показывается.",
    "Copy to clipboard": "Скопировать",
    "Copied!": "Скопировано",
    "Copy failed": "Не удалось скопировать",
    "Could not create link": "Не удалось создать ссылку",
    "Could not move artifact": "Не удалось перенести артефакт",
    "Link unavailable": "Ссылка недоступна",
    "This link has expired or was revoked.": "Срок действия ссылки истёк, или её отозвали.",
    "Form expired. Reload the page and try again.": "Форма устарела. Обновите страницу и повторите.",
    # Projects
    "Project name": "Название проекта",
    "Create project": "Создать проект",
    "Project not found": "Проект не найден",
    "Unread in project": "Непрочитанных",
    "Name": "Название",
    "Total": "Всего",
    "All": "Все",
    "New project": "Новый проект",
    # Settings
    "Manage how people and agents access this inbox.": "Как люди и агенты получают доступ к инбоксу.",
    "Public address": "Публичный адрес",
    "Links returned to agents use this address.": "Ссылки, которые получают агенты, строятся от этого адреса.",
    "Access": "Доступ",
    "Web password": "Пароль веб-интерфейса",
    "Enabled": "Включён",
    "Managed by reverse proxy": "Вход обеспечивает прокси",
    "API requests require an admin or per-agent bearer token.":
        "Запросы к API и MCP требуют токен администратора или токен агента.",
    "Manage agents": "Управление агентами",
    "Sharing": "Ссылки для просмотра",
    "Create a link from an artifact page. The link grants read and download access to that artifact until it "
    "expires or you revoke it.":
        "Ссылку создают на странице артефакта. Она даёт право читать и скачивать артефакт, пока не истечёт "
        "или не будет отозвана.",
    "Browse artifacts": "К артефактам",
    "Agents can send artifacts directly to a project by passing its ID to the MCP tool or REST API.":
        "Агенты могут сразу класть артефакты в проект: для этого они передают его ID в MCP или REST API.",
    "Manage projects": "Управление проектами",
    "Connecting agents": "Подключение агентов",
    "Time zone": "Часовой пояс",
    # Agents
    "Add an agent": "Добавить агента",
    "Creates a single-use install link. Give the agent the link; it exchanges it once for its own token, "
    "which you can revoke later.":
        "Создаёт одноразовую ссылку установки. Отдайте её агенту: он один раз обменяет её на свой токен, "
        "который потом можно отозвать.",
    "e.g. claude-code": "например, claude-code",
    "Create install link": "Создать ссылку",
    "Pending install links": "Неиспользованные ссылки",
    "install link unused, expires": "ссылка не использована, истекает",
    "Cancel link": "Отменить",
    "No per-agent tokens yet.": "Токенов агентов пока нет.",
    "The admin token (<code>INBOX_API_TOKEN</code>) keeps working and is not listed here.":
        "Токен администратора (<code>INBOX_API_TOKEN</code>) продолжает работать и здесь не показан.",
    "Revoke {name}? Its token stops working immediately.": "Отозвать {name}? Его токен сразу перестанет работать.",
    "Install link created for {name}": "Ссылка установки для {name}",
    "Shown once. Single use, expires in {ttl} min. Paste this to the agent:":
        "Показывается один раз. Одноразовая, действует {ttl} мин. Отправьте агенту:",
    "Last used": "Последний запрос",
    "revoked": "отозван",
    "active": "активен",
    "Name of the agent": "Имя агента",
    # OAuth
    "Connect a connector": "Подключение коннектора",
    "Connect {name}?": "Подключить «{name}»?",
    "The app will be able to list, read, add and change artifacts in this inbox.":
        "Приложение сможет просматривать, читать, добавлять и изменять артефакты в этом инбоксе.",
    "After you allow, you return to": "После разрешения вы вернётесь на",
    "The connection appears on the Agents page, where you can revoke it at any time.":
        "Подключение появится на странице «Агенты», там его можно отозвать в любой момент.",
    "This app is not from Anthropic. Allow only if you started this connection yourself.":
        "Это приложение не от Anthropic. Разрешайте, только если подключение начали вы сами.",
    "Allow": "Разрешить",
    "Signed-in users skip the password: {emails}": "Вошедшие через Cloudflare заходят без пароля: {emails}",
    "Not configured": "Не настроен",
    "Deny": "Отклонить",
    "Connection rejected": "Запрос на подключение отклонён",
    "Claude connector (OAuth)": "Коннектор Claude (OAuth)",
    "In Claude: Settings → Connectors → Add custom connector, URL": "В Claude: Settings → Connectors → Add custom connector, адрес",
    "You confirm the connection here; it then appears in the list below.": "Подключение подтверждается здесь, после чего оно появится в списке ниже.",
}


def t(s: str, **kw) -> str:
    out = RU.get(s, s) if LANG == "ru" else s
    return out.format(**kw) if kw else out


def when(iso: str | None) -> str:
    """'2026-11-27T13:05:00Z' -> local time in INBOX_TZ."""
    if not iso:
        return ""
    try:
        dt = datetime.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(TZ)
    except ValueError:
        return iso
    return dt.strftime("%d.%m.%Y %H:%M" if LANG == "ru" else "%Y-%m-%d %H:%M")


def tz_name() -> str:
    return str(getattr(TZ, "key", "UTC"))
