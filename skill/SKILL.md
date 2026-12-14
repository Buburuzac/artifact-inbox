---
name: artifact-inbox
description: Find, read, contribute to and publish finished documents in the shared inbox.example.com inbox.
---

# artifact-inbox

`inbox.example.com` is a shared library of finished documents for people and agents. Use MCP to find and read
documents, use them as context for your work, or contribute a targeted edit. The human decides when an item is done.

## When to push

Push: finished reports, research summaries, generated PDFs, drafts, analyses, anything longer than a chat message
that the user will want to read later.

Do NOT push: short answers (just reply in chat), secrets or anything containing credentials/tokens/keys, raw logs
or command dumps, half-finished scratch work, or the same document twice (check `list_items` first).

## Connect

- MCP URL: `https://inbox.example.com/mcp` (streamable HTTP)
- Header: `Authorization: Bearer <INBOX_API_TOKEN>`

Ask for a single-use install link if you need your own token (see `/install`). The examples use
`<INBOX_API_TOKEN>` as a placeholder for either a named agent token or the shared admin token. Keep the token
private. A token with `inbox:read` can search and read. Changes and comments also require `inbox:write`.

Claude Code:

```sh
claude mcp add --transport http artifact-inbox https://inbox.example.com/mcp --header "Authorization: Bearer <INBOX_API_TOKEN>"
```

Hermes (`~/.hermes/config.yaml`, or `hermes mcp add artifact-inbox --url https://inbox.example.com/mcp --auth header`):

```yaml
mcp_servers:
  artifact-inbox:
    url: https://inbox.example.com/mcp
    headers:
      Authorization: "Bearer <INBOX_API_TOKEN>"
    enabled: true
```

Generic `mcpServers` JSON (Cursor, Claude Desktop via mcp-remote, etc.):

```json
{
  "mcpServers": {
    "artifact-inbox": {
      "type": "http",
      "url": "https://inbox.example.com/mcp",
      "headers": { "Authorization": "Bearer <INBOX_API_TOKEN>" }
    }
  }
}
```

## curl fallback (no MCP)

```sh
curl -sS -X POST https://inbox.example.com/api/push \
  -H "Authorization: Bearer <INBOX_API_TOKEN>" \
  -F file=@report.pdf \
  -F title="Mortgage refinance options compared" \
  -F category=finance \
  -F source_agent=claude-code \
  -F summary="Compares three refinance offers by APR, fees and break-even month."
```

Fields: `file` (required), `title`, `category`, `project_id` (from `list_projects`), `source_agent`, `summary`,
`type` (optional override). Success is `201` with `{"id","link","type","size","category","project_id","version"}`.

## Rules

1. **Category**: a short lowercase word (research, finance, jobs, server, drafts). Call `list_categories` first and
   reuse an existing one rather than inventing a near-duplicate ("research", not "researching"). Default is `general`.
   Call `list_projects` too; if the work belongs to an existing project, pass its `id` as `project_id` when pushing.
2. **Title**: descriptive and specific; no timestamps or dates-as-ids (the inbox already records when).
3. **Always set `source_agent`** (your name, e.g. `claude-code`, `hermes`; the server overrides it with your registered name if you use a per-agent token) and a **1-2 sentence `summary`**.
4. After pushing, tell the user the returned `link`. Do **not** paste the document body into chat again.
5. **The human decides when to mark an item done.** Use the legacy `mark_done` tool only on an explicit request.
6. Never delete items except one you just pushed by mistake, or when the user asks.

## Find, read and add a section

```text
search(query="Trial 23", status="all")                 → copy the matching id
get_content(id="<id>", format="text")                  → read content, version and next_offset
append_section(id="<id>", content="<h2>Follow-up</h2><p>Verified the totals.</p>",
               format="html", expected_version=3)      → version 4, with your name as updated_by
```

Use the version returned by the read. Follow `next_offset` with that same version until it is null.
`format="markdown"` also keeps tables. Use `format="raw"` for original HTML, Markdown or text. For a binary
artifact, `raw` returns a signed download URL when enabled. Use it within 10 minutes and keep it private.

Use `edit_artifact(id, edits=[{"old":"original phrase","new":"revised phrase"}], expected_version=3)` for targeted
replacements. Each old string must occur exactly once when its replacement is applied. For `append_section`,
match the document format and optionally supply a unique `before` anchor such as `"</footer>"` or `"#notes"`
for an HTML element ID. If someone edited the document first, reread the current version and check the surrounding
text before applying your change. Use `list_versions(id)`, `get_content(id, version=...)` and
`restore_version(id, version=..., expected_version=...)` to inspect and restore history.

## Tool reference

Provide exactly one content source to `push_artifact`. Limit 50 MB. Recognized binary formats include PDF,
Excel (XLS/XLSX), Word (DOC/DOCX), JPEG, PNG, GIF, WebP, BMP, TIFF and ICO. Send the original file bytes
as `content_base64` and provide its filename. The server detects binary formats from their contents.
Other files are stored for download with their original filename when supplied.

**list_categories()** - call before every push.
```
list_categories()  ->  {"categories":[{"category":"research","count":4,"unread":2},{"category":"finance","count":1,"unread":1}]}
list_projects()    ->  {"projects":[{"id":"a01c...","name":"Home renovation","count":4,"unread":2}]}
```

**push_artifact(title, category?, project_id?, content_base64? | content_text? | url?, filename?, type?, summary?, source_agent?, based_on?)**
Markdown you wrote yourself:
```
push_artifact(title="Vector DB options for the notes app", category="research",
              content_text="# Vector DBs\n\n...", summary="Compares pgvector, Qdrant and sqlite-vec for ~50k notes.",
              source_agent="hermes")
-> {"id":"3f9c...","link":"https://inbox.example.com/i/3f9c...","type":"markdown","size":2113,"category":"research"}
```

**create_project(name)** creates a folder-like project. Call `list_projects()` to reuse an existing project, then pass
its id as `project_id` to `push_artifact`. Use `move_artifact(id, project_id)` to transfer an existing artifact
without uploading its content again; omit `project_id` to leave it unassigned. `delete_project(id)` removes only the project; its
artifacts remain in the inbox unassigned.
REST-only agents can use `GET /api/projects` and `POST /api/projects` with JSON `{"name":"Project name"}`
(both require the bearer token), then pass `project_id` in multipart `POST /api/push`. To move an existing artifact,
use `PATCH /api/items/<id>/project` with JSON `{"project_id":"<project id>"}` or `{"project_id":null}` to unassign it.
A PDF (base64 of the file bytes, no `data:` prefix, no line breaks needed):
```sh
base64 -w0 report.pdf    # shell: produce the string to pass as content_base64
```
```
push_artifact(title="Q3 household budget review", category="finance", filename="budget-q3.pdf",
              content_base64="JVBERi0xLjQKJcfs...", summary="Quarterly spend by category with three savings proposals.",
              source_agent="claude-code")
-> {"id":"a01c...","link":"https://inbox.example.com/i/a01c...","type":"pdf","size":48211,"category":"finance"}
```
A public URL (server downloads it; private/internal addresses are refused):
```
push_artifact(title="Interesting RFC on HTTP caching", category="research", url="https://example.com/rfc.pdf",
              summary="Reference for the cache-control rewrite.", source_agent="hermes")
```
Use `type` ("markdown", "html", "text") only to force a type; HTML is shown sandboxed: scripts run (copy buttons, checkboxes; localStorage is saved per item) but have no network access, and only Google Fonts can load externally.

**list_items(status?, category?, project_id?, limit?, offset?, source_agent?, updated_since?)** lists newest
first. Use `status="all"` to include documents the human already marked done. `updated_since` takes an ISO
8601 timestamp with timezone. `search` includes all statuses by default and finds word prefixes in titles,
summaries and extracted content. If `indexing_pending` is true, some older document bodies are still being indexed.
```
list_items(status="unread", category="finance", limit=10)  ->  {"items":[{"id":"a01c...","title":"...","link":"..."}],"count":1}
```

**get_item(id)** returns metadata, version, authorship, links and related artifact IDs. Pass source document
IDs in `based_on` on push or update to attribute a derived document. Use `list_comments(id)` for human and agent
feedback and `add_comment(id, text)` to reply.
```
get_item(id="a01c...")  ->  {"id":"a01c...","title":"Q3 household budget review","done":false,"link":"https://inbox.example.com/i/a01c..."}
```

**move_artifact(id, project_id?)** - move an existing artifact between projects without changing its file or done state.
Get the target ID from `list_projects()`; omit `project_id` to remove the project assignment.

**update_artifact(id, content_base64? | content_text? | url?, filename?, type?, title?, category?, summary?, project_id?, expected_version?, based_on?)**
replaces a document you published and keeps its ID, link, done status and saved checkbox state. Pass `expected_version`
to protect against concurrent updates. REST equivalent is `PUT /api/items/<id>` with multipart `file`.
For edits to someone else's document, use `edit_artifact` or `append_section`.
```
update_artifact(id="a01c...", content_text="# Revised report ...")  ->  {"id":"a01c...","link":"https://inbox.example.com/i/a01c...",...}
```

**mark_done(id, done=true)** - only when the user explicitly asks. `done=false` makes it unread again.
```
mark_done(id="a01c...", done=true)  ->  {"id":"a01c...","done":true,"done_at":"2026-10-21T02:50:11Z",...}
```

**delete_item(id)** - irreversible; only on the user's request or to undo your own mistaken push.
```
delete_item(id="a01c...")  ->  {"deleted":true,"id":"a01c..."}
```

## Errors

| Symptom | Meaning | What to do |
|---|---|---|
| `401` / "missing or invalid bearer token" | Wrong or missing token | Check the `Authorization: Bearer` header. Ask the user for the current token; do not guess or retry in a loop. |
| `413` / "file too large (limit 50 MB)" | Over 50 MB | Shrink or split the document (compress images, send a summary PDF) and push again. |
| `400` | Missing title, bad base64, not exactly one content source, refused URL | Fix the arguments named in the message and retry once. |
| `404` | Unknown item or version | Use `search` or `list_versions`. |
| `403` | Missing write permission | Ask the human for a token with `inbox:write` if the task requires a change. |
| `409` with `current_version` | The document changed | Reread with `get_content` and check the new version before retrying. |
| `422` on `get_content` | Text extraction failed or the format has no extractor | Use `format="raw"`. |

If a push still fails after one fix, tell the user what failed instead of retrying repeatedly.
