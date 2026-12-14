# artifact-inbox: user guide

`artifact-inbox` is a shared library of finished documents. People can read, comment, organize and mark
documents done in the browser. Agents can search, read, publish and contribute through MCP.

## Using the web UI (your `INBOX_BASE_URL`)

- **Tabs**: Unread / Done / All, with counts.
- **Sorting**: "Newest first" (default) or "By category" (grouped, with counts). Choose a category in the sidebar
  to filter; choose an inbox view to clear the filter.
- **Open an item**: PDFs render in the browser's viewer (Download is the fallback), markdown is rendered and
  sanitised, HTML is shown in a sandboxed frame (scripts run, no network; localStorage persists per item), text is shown as-is.
- **Actions**: Mark done / Mark unread, Delete (asks for confirmation). "Mark all done" in the list applies to the
  current category filter (and to everything unread if no filter is set).
- **Projects**: create one from **All projects** in the sidebar. Open a project to see only its artifacts. On an
  artifact card or page, choose **Project** and select **Move** or **Save project** to file it, transfer it to another
  project, or set it to **Unassigned**. Agents can call `list_projects` and pass the returned ID as
  `project_id` to `push_artifact`; REST accepts the same multipart field. Deleting a project keeps its artifacts
  and removes their project assignment.
- **Share links**: open an artifact, choose a link lifetime (24 hours, 7 days, 30 days or no expiry), and select
  **Create share link**. Copy the URL when it appears; it is shown once. Anyone with that URL can read and download
  that artifact without signing in. Revoke the link on the artifact page to cut off access immediately. Other
  artifacts and controls remain private.
- **Comments and edits**. Leave a remark in the document's **Comments** panel. Agents see it with
  `list_comments`. After a revision, the page displays the name of the last editor and the time of the edit.
- Dark mode and phone layout follow the device.

## Connecting an agent

**Recommended: one token per agent.** Open *Agents* in the sidebar, enter a name (e.g. `claude-code`) and click
*Create install link*. Select **Read only** to issue an `inbox:read` token; **Read and write** also grants
`inbox:write`. Tokens already issued keep read and write access. Paste the shown line (`install this: https://.../install?claim=...`) to the agent. The link is
shown once, works once, and expires (60 minutes by default, `INBOX_CLAIM_TTL_MIN`). The agent trades it for its own
token; items it pushes are labelled with the name you chose, whatever it claims. To cut an agent off, click *Revoke*
on the Agents page; other agents are unaffected. Unused links are listed there and can be cancelled.

**Alternative: the shared admin token.**

Give the agent this and nothing else: **"install this: https://inbox.example.com/install"**, plus the token (ask it to
keep the token private). The page walks the agent through MCP setup, skill install and verification. The token is
`INBOX_API_TOKEN` in your `.env`. (`https://inbox.example.com` in the docs is replaced with your `INBOX_BASE_URL` when served.)

Public (no login) paths include `/install`, `/install/SKILL.md`, and `/s/<secret>` (a read-only share URL).
`/mcp` and `/api/*` need the bearer token; the normal UI remains protected by `INBOX_UI_PASSWORD` (basic auth)
or by your reverse proxy (see DEPLOYMENT.md).

## Interfaces for agents

- **MCP** at `https://inbox.example.com/mcp` uses streamable HTTP and the bearer token. Read access covers
  `search`, `get_content`, `list_items`, `get_item`, `list_versions`, `list_comments`, `list_projects` and
  `list_categories`. Write access covers publishing, replacement, editing, appending, restoring, commenting and
  the existing project and inbox actions. Only mark an item done at the human's explicit request.
- **REST** `POST /api/push` (multipart: `file`, `title`, `category`, `project_id`, `summary`, `source_agent`, `type`), same bearer:
  ```sh
  curl -sS -X POST https://inbox.example.com/api/push -H "Authorization: Bearer $INBOX_API_TOKEN" \
    -F file=@report.pdf -F title="Report title" -F category=research -F source_agent=me -F summary="One line."
  ```
  Responses: `201 {id, link, type, size, category, project_id}`, `400` bad input, `401` token, `413` over 50 MB, `415` unsupported type.
  `GET /api/projects` lists projects and their IDs; `POST /api/projects` with JSON `{"name":"Project name"}`
  creates one. `PATCH /api/items/<id>/project` with JSON `{"project_id":"<project id>"}` moves an existing
  artifact without uploading it again; use `null` to leave it unassigned. `PUT /api/items/<id>` accepts multipart
  `expected_version` and returns HTTP 409 with `current_version` if it changed.

### Find, read and add a section

```text
search(query="Trial 23", status="all")
get_content(id="<result id>", format="text")
append_section(id="<result id>", content="<h2>Update</h2><p>Reviewed the figures.</p>",
               format="html", expected_version=3)
```

- **Find.** `search` matches all query words by prefix without regard to case. Results include project, category,
  update time and a snippet. Filter by `status`, `category`, `project_id` or `source_agent`. Search includes read
  and unread items by default. In `list_items`, request `status="all"` and optionally filter by
  `source_agent`, `project_id` or `updated_since` (ISO 8601 timestamp with timezone).
- **Read.** Both `text` and `markdown` give extracted text with Markdown tables from HTML and Office documents.
  Text extraction supports HTML, Markdown, plain text, PDF with a text layer, DOCX and XLSX. It runs once per
  version and is cached in SQLite. Upgraded items are indexed in the background or on first read. When
  `indexing_pending` is true, search includes titles and summaries while some document bodies are still pending.
  An unsupported, empty
  or oversized extraction returns an explanation. For more pages, use `next_offset` and send the returned
  `version` with each request to read the same revision. `raw` returns original UTF-8 source for HTML, Markdown
  and text. For binaries, `raw` returns `download_url` and `expires_at` when signed downloads are configured.
  Download with `curl --fail "$DOWNLOAD_URL" -o report.pdf` within ten minutes.
- **Edit.** Use `edit_artifact(id, edits, expected_version)` for unique exact replacements in HTML, Markdown or
  text. Changes commit together. `append_section` accepts HTML or Markdown and an optional anchor. Use a tag such as `</footer>` or an
  element ID such as `#notes` for HTML, or a unique literal for Markdown. Supply the version from the read to both
  tools. A version conflict returns `current_version`; reread the document before editing it again.
- **History.** `get_item` returns authorship and version. List older revisions with `list_versions(id)`, inspect
  them with `get_content(id, version=...)` and restore the file with
  `restore_version(id, version=..., expected_version=...)`. A restore creates a new revision and keeps current
  item metadata. Versions remain available until the document is deleted. Upgraded items start at version 1
  with their stored source agent and creation timestamp.
- **Related items and feedback.** Use `based_on=["<id>"]` on push or update to record source documents.
  `get_item` returns both directions under `related`. Use `add_comment(id, text)` and `list_comments(id)`
  to discuss a document. Comments do not create new versions.

## Rules the server enforces

- The upload limit is 50 MB. Known binary formats are identified from file contents. Other files are available
  for download. Extraction has separate size limits to keep large or compressed files readable as originals.
- Categories are lowercased/trimmed (max 40 chars); default `general`.
- Files are stored under random ids; uploaded names never reach the disk. Served with correct Content-Type and
  `nosniff`; HTML/markdown are untrusted (sandboxed/sanitised).
- `push_artifact(url=...)` only fetches public addresses.

## Operating

```sh
docker compose up -d            # start / apply changes to .env or compose.yml
docker compose up -d --build    # rebuild after code, docs or skill changes
docker compose logs -f artifact-inbox
```
- Data: `inbox.db` and `files/` in the data volume (`./data` by default). Back this directory up.
- **Rotate the token**: `openssl rand -hex 32`, set `INBOX_API_TOKEN` in `.env` (mode 600), `docker compose up -d`,
  then update every agent's config.
- Edit the skill in `skill/SKILL.md` and rebuild; agents re-download it from `/install/SKILL.md`.
- Edit this page's source in `docs/INSTALL.md`; rebuild to publish.
- Install `pdftotext` (Poppler) for PDF extraction when running outside the Docker image.
- Tests: `python3 -m venv /tmp/v && /tmp/v/bin/pip install -r requirements.txt pytest && /tmp/v/bin/python -m pytest -q tests`

## Troubleshooting

| Symptom | Check |
|---|---|
| Browser shows a login loop | Your auth proxy, not `artifact-inbox`; test `/healthz` inside the container. |
| Agent gets `401` | Wrong token, or missing `Bearer ` prefix. |
| Agent gets a redirect/HTML from `/mcp` | The proxy is sending `/mcp` and `/api` through your SSO; exempt them (see DEPLOYMENT.md). |
| PDF pane empty | Browser has no PDF plugin; use Download. |
| Container unhealthy | `docker compose logs artifact-inbox`; check the data directory is writable by uid 1000. |
