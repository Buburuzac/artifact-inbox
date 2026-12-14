import base64
import io
import json
import os
import re
import sys
import tempfile
import zipfile

import pytest

os.environ["INBOX_DATA_DIR"] = tempfile.mkdtemp()
os.environ["INBOX_API_TOKEN"] = "t" * 64
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from starlette.testclient import TestClient  # noqa: E402

from app import server, store, ui  # noqa: E402

AUTH = {"Authorization": "Bearer " + "t" * 64}
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app, base_url="http://inbox.test") as c:
        yield c


def rpc(client, method, params, id_=1, auth=AUTH):
    r = client.post("/mcp", headers={**auth, "Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": id_, "method": method, "params": params})
    assert r.status_code == 200, r.text
    return r.json()


def call(client, name, args, auth=AUTH):
    out = rpc(client, "tools/call", {"name": name, "arguments": args}, auth=auth)["result"]
    if not out.get("isError"):
        out["structuredContent"] = json.loads(out["content"][0]["text"])
    return out


def form(data=None):
    return {"_csrf": ui.CSRF_TOKEN, **(data or {})}


def test_auth(client):
    assert client.post("/mcp", json={}).status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer nope"}, json={}).status_code == 401
    assert client.post("/api/push", files={"file": ("a.md", b"x")}).status_code == 401
    assert client.get("/").status_code == 200  # UI auth is Traefik's job


def test_rest_push_list_done_delete(client):
    r = client.post("/api/push", headers=AUTH, data={"title": "Notes", "category": " Research ", "source_agent": "curl"},
                    files={"file": ("n.md", b"# Hello\n\n<script>alert(1)</script>\n\n[x](javascript:alert(1))\n\n<img src=x onerror=alert(1)>")})
    assert r.status_code == 201, r.text
    iid = r.json()["id"]
    it = store.get_item(iid)
    assert it["type"] == "markdown" and it["category"] == "research" and it["file_path"] == f"{iid}.md"
    page = client.get(f"/i/{iid}").text
    assert "<h1>Hello</h1>" in page and "<script>alert" not in page and "href=\"javascript" not in page and "<img src=x" not in page
    assert client.get("/").text.count("Notes") >= 1
    assert "Notes" not in client.get("/?tab=done").text
    assert client.post(f"/i/{iid}/done", data=form({"next": "/"}), follow_redirects=False).status_code == 303
    assert "Notes" in client.get("/?tab=done").text and "Notes" not in client.get("/?tab=unread").text
    assert store.get_item(iid)["done_at"]
    client.post(f"/i/{iid}/undone", data=form())
    assert store.get_item(iid)["done"] == 0
    assert client.post(f"/i/{iid}/delete", data=form({"next": f"/i/{iid}"}), follow_redirects=False).headers["location"] == "/"
    assert store.get_item(iid) is None and not (store.FILES_DIR / f"{iid}.md").exists()


def test_pdf_sniffing(client):
    # extension lies: a .txt that is really a PDF
    r = client.post("/api/push", headers=AUTH, data={"title": "Sneaky"}, files={"file": ("a.txt", PDF)})
    assert r.json()["type"] == "pdf"
    # claims pdf but is not
    r = client.post("/api/push", headers=AUTH, data={"title": "Fake"}, files={"file": ("a.pdf", b"hello")})
    assert r.status_code == 201 and r.json()["type"] == "file"
    # binary garbage
    r = client.post("/api/push", headers=AUTH, data={"title": "Bin"}, files={"file": ("a.bin", b"\x00\x01\xff\xfe")})
    assert r.status_code == 201 and r.json()["type"] == "file"
    raw = client.get(f"/raw/{r.json()['id']}")
    assert raw.headers["x-content-type-options"] == "nosniff"


def office_package(part, content_type):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            f'<Override PartName="/{part}" ContentType="{content_type}"/></Types>',
        )
        archive.writestr(part, "<document/>")
    return buf.getvalue()


@pytest.mark.parametrize(("typ", "part", "content_type"), [
    ("xlsx", "xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"),
    ("docx", "word/document.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
])
@pytest.mark.parametrize("declared_type", [None, "file"])
def test_office_artifact_download(client, typ, part, content_type, declared_type):
    data = office_package(part, content_type)
    res = call(client, "push_artifact", {
        "title": "Сверка", "content_base64": base64.b64encode(data).decode(), "type": declared_type,
    })["structuredContent"]
    assert res["type"] == typ
    iid = res["id"]
    assert "Download" in client.get(f"/i/{iid}").text
    raw = client.get(f"/raw/{iid}")
    assert raw.content == data
    assert raw.headers["content-type"] == store.OFFICE_MIME[typ]
    assert raw.headers["content-disposition"].startswith("attachment; ")
    assert "filename*=UTF-8''" in raw.headers["content-disposition"]
    assert raw.headers["content-disposition"].endswith(f".{typ}")


def test_office_previews(client):
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.active.title = "Totals"
    workbook.active["A1"] = "<script>Preview</script>"
    workbook.active["A51"] = "Out of preview"
    sheet_data = io.BytesIO()
    workbook.save(sheet_data)
    word_data = io.BytesIO()
    with zipfile.ZipFile(word_data, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
            'officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr("word/document.xml",
                         '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         '<w:body><w:p><w:r><w:t>&lt;script&gt;Preview&lt;/script&gt;</w:t></w:r></w:p>'
                         '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Word cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
                         '</w:body></w:document>')

    for typ, data, expected in (("xlsx", sheet_data, "Totals"), ("docx", word_data, "Word cell")):
        response = client.post("/api/push", headers=AUTH, data={"title": "Preview test"},
                               files={"file": (f"preview.{typ}", data.getvalue())})
        assert response.status_code == 201
        iid = response.json()["id"]
        _, token = store.create_share(iid, "day")
        for url in (f"/i/{iid}", f"/s/{token}"):
            page = client.get(url).text
            assert expected in page and "&lt;script&gt;Preview&lt;/script&gt;" in page
            assert "<script>Preview</script>" not in page and "Out of preview" not in page
        assert client.get(f"/raw/{iid}").content == data.getvalue()
        text = call(client, "get_content", {"id": iid})["structuredContent"]["content"]
        assert ("| Out of preview |" if typ == "xlsx" else "| Word cell |") in text


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC"
)


@pytest.mark.parametrize(("filename", "data"), [
    ("broken.png", PNG[:8]),
    ("bad-checksum.png", PNG[:45] + bytes([PNG[45] ^ 1]) + PNG[46:]),
    ("book.xlsx", b"plain text"),
    ("report.json", b'{"report": true}'),
    ("image.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
    ("photo.jpg", b"plain text"),
    ("book.xlsm", office_package("xl/workbook.xml", "application/vnd.ms-excel.sheet.macroEnabled.main+xml")),
    ("letter.docm", office_package("word/document.xml", "application/vnd.ms-word.document.macroEnabled.main+xml")),
])
def test_download_only_artifact(client, filename, data):
    response = client.post("/api/push", headers=AUTH, data={"title": "Invalid"},
                           files={"file": (filename, data)})
    assert response.status_code == 201 and response.json()["type"] == "file"
    iid = response.json()["id"]
    page = client.get(f"/i/{iid}")
    assert "Download" in page.text and f"<img src='/raw/{iid}'" not in page.text
    raw = client.get(f"/raw/{iid}")
    assert raw.content == data
    assert raw.headers["content-type"] == "application/octet-stream"
    assert raw.headers["content-disposition"] == f'attachment; filename="{filename}"'


def test_image_artifact_preview_and_update(client):
    data = PNG
    result = client.post("/api/push", headers=AUTH, data={"title": "Image"},
                         files={"file": ("unknown", data)})
    assert result.status_code == 201
    iid = result.json()["id"]
    page = client.get(f"/i/{iid}")
    assert f"<img src='/raw/{iid}'" in page.text
    assert "img-src 'self'" in page.headers["content-security-policy"]
    raw = client.get(f"/raw/{iid}")
    assert raw.content == data and raw.headers["content-type"] == "image/png"
    assert raw.headers["content-disposition"] == 'inline; filename="Image.png"'

    result = call(client, "update_artifact", {"id": iid, "content_text": "# Updated"})
    assert result["structuredContent"]["type"] == "markdown"
    assert "<h1>Updated</h1>" in client.get(f"/i/{iid}").text


def test_size_limit(client, monkeypatch):
    monkeypatch.setattr(store, "MAX_BYTES", 100)
    r = client.post("/api/push", headers=AUTH, data={"title": "Big"}, files={"file": ("a.txt", b"x" * 101)})
    assert r.status_code == 413


def test_html_served_sandboxed(client):
    r = client.post("/api/push", headers=AUTH, data={"title": "H"}, files={"file": ("a.html", b"<script>1</script>")})
    iid = r.json()["id"]
    raw = client.get(f"/raw/{iid}")
    assert raw.headers["content-type"].startswith("text/html")
    assert "sandbox" in raw.headers["content-security-policy"]
    assert "sandbox='allow-scripts'" in client.get(f"/i/{iid}").text
    csp = raw.headers["content-security-policy"]
    assert "allow-same-origin" not in csp and "connect-src" not in csp and "default-src 'none'" in csp
    assert "readState" in raw.text and raw.text.index("readState") < raw.text.index("<script>1")


def test_unicode_title_raw_and_download(client):
    iid = client.post("/api/push", headers=AUTH, data={"title": "Вечерний час"},
                      files={"file": ("evening.html", b"<p>ok</p>")}).json()["id"]
    for suffix, kind in (("", "inline"), ("?download=1", "attachment")):
        response = client.get(f"/raw/{iid}{suffix}")
        assert response.status_code == 200
        assert "<p>ok</p>" in response.text
        assert response.headers["content-disposition"].startswith(kind + ";")
        assert "filename*=UTF-8''%D0%92" in response.headers["content-disposition"]


def test_html_state_roundtrip(client):
    iid = client.post("/api/push", headers=AUTH, data={"title": "S"}, files={"file": ("a.html", b"<html><head></head>x")}).json()["id"]
    assert client.get(f"/state/{iid}").json() == {}
    bad = {"Origin": "https://evil.example"}
    assert client.put(f"/state/{iid}", headers=bad, content=b"{}").status_code == 403
    ok = {"Origin": "http://inbox.test", "X-Inbox-CSRF": ui.CSRF_TOKEN}
    assert client.put(f"/state/{iid}", headers=ok, content=b"[1]").status_code == 400
    assert client.put(f"/state/{iid}", headers=ok, content=b'{"done:1":"1"}').status_code == 204
    assert client.get(f"/state/{iid}").json() == {"done:1": "1"}
    assert "done:1" in client.get(f"/raw/{iid}").text


def test_csrf(client):
    iid = client.post("/api/push", headers=AUTH, data={"title": "C"}, files={"file": ("a.md", b"x")}).json()["id"]
    r = client.post(f"/i/{iid}/delete", headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403 and store.get_item(iid)


def test_public_origin_works_behind_proxy(client, monkeypatch):
    monkeypatch.setattr(ui, "BASE_URL", "https://art.odusfera.pl")
    iid = client.post("/api/push", headers=AUTH, data={"title": "Behind proxy"},
                      files={"file": ("a.md", b"# Report")}).json()["id"]
    headers = {"Origin": "https://art.odusfera.pl"}
    assert f"name=_csrf value='{ui.CSRF_TOKEN}'" in client.get(f"/i/{iid}").text
    share = client.post(f"/i/{iid}/shares", headers=headers, data=form({"duration": "day"}))
    assert share.status_code == 200 and "https://art.odusfera.pl/s/" in share.text
    project = store.create_project("Proxy destination")
    assert client.post(f"/i/{iid}/project", headers=headers, data=form({"project_id": project["id"]}),
                       follow_redirects=False).status_code == 303
    assert store.get_item(iid)["project_id"] == project["id"]
    assert client.put(f"/state/{iid}", headers={**headers, "X-Inbox-CSRF": ui.CSRF_TOKEN},
                      content=b'{"checked":true}').status_code == 204
    assert client.post(f"/i/{iid}/shares", headers={"Origin": "https://evil.example"},
                       data={"duration": "day"}).status_code == 403
    assert client.put(f"/state/{iid}", headers={"Origin": "https://evil.example"},
                      content=b"{}").status_code == 403


def test_mcp_tools_flow(client):
    tools = {t["name"] for t in rpc(client, "tools/list", {})["result"]["tools"]}
    assert tools == {"push_artifact", "update_artifact", "move_artifact", "list_items", "get_item", "mark_done", "list_categories", "delete_item",
                     "create_project", "list_projects", "delete_project", "get_content", "search", "edit_artifact",
                     "append_section", "list_versions", "restore_version", "add_comment", "list_comments"}
    b64 = base64.b64encode(PDF).decode()
    res = call(client, "push_artifact", {"title": "A PDF", "category": "Finance", "content_base64": b64,
                                         "filename": "x.pdf", "source_agent": "test", "summary": "s"})
    out = res["structuredContent"]
    assert out["type"] == "pdf" and out["link"].endswith("/i/" + out["id"]) and not res.get("isError")
    iid = out["id"]
    res = call(client, "push_artifact", {"title": "Binary", "content_base64": base64.b64encode(b"zz\x00").decode()})
    assert res["structuredContent"]["type"] == "file"
    updated = call(client, "update_artifact", {
        "id": res["structuredContent"]["id"], "filename": "bundle.tar.gz", "content_base64": base64.b64encode(b"archive\x00").decode(),
        "type": "file",
    })
    assert updated["structuredContent"]["type"] == "file"
    download = client.get(f"/raw/{updated['structuredContent']['id']}")
    assert download.content == b"archive\x00"
    assert download.headers["content-disposition"] == 'attachment; filename="bundle.tar.gz"'
    res = call(client, "push_artifact", {"title": "Two", "content_text": "a", "url": "http://x"})
    assert res["isError"]
    call(client, "push_artifact", {"title": "Md", "category": "research", "content_text": "# Hi"})
    cats = call(client, "list_categories", {})["structuredContent"]["categories"]
    assert {c["category"] for c in cats} >= {"finance", "research"}
    lst = call(client, "list_items", {"category": "finance"})["structuredContent"]
    assert [i["id"] for i in lst["items"]] == [iid]
    assert call(client, "mark_done", {"id": iid})["structuredContent"]["done"] is True
    assert call(client, "list_items", {"category": "finance"})["structuredContent"]["count"] == 0
    assert call(client, "list_items", {"status": "done"})["structuredContent"]["count"] >= 1
    assert call(client, "get_item", {"id": iid})["structuredContent"]["done"] is True
    assert call(client, "delete_item", {"id": iid})["structuredContent"]["deleted"] is True
    assert call(client, "get_item", {"id": iid})["isError"]


def test_projects_can_file_and_filter_artifacts(client):
    project = call(client, "create_project", {"name": "House renovation"})["structuredContent"]
    assert project["name"] == "House renovation"
    duplicate = call(client, "create_project", {"name": " house   renovation "})
    assert duplicate["isError"] and "409" in duplicate["content"][0]["text"]
    pushed = call(client, "push_artifact", {"title": "Kitchen plan", "content_text": "# plan",
                                              "project_id": project["id"]})["structuredContent"]
    assert pushed["project_id"] == project["id"]
    listed = call(client, "list_items", {"status": "all", "project_id": project["id"]})["structuredContent"]
    assert any(item["id"] == pushed["id"] for item in listed["items"])
    projects = call(client, "list_projects", {})["structuredContent"]["projects"]
    assert next(p for p in projects if p["id"] == project["id"])["count"] == 1
    page = client.get(f"/projects/{project['id']}").text
    assert "House renovation" in page and "Kitchen plan" in page
    assert call(client, "delete_project", {"id": project["id"]})["structuredContent"]["deleted"]
    assert store.get_item(pushed["id"])["project_id"] is None


def test_projects_ui(client):
    created = client.post("/projects", data=form({"name": "UI folder"}), follow_redirects=False)
    assert created.status_code == 303 and created.headers["location"].startswith("/projects/")
    assert "UI folder" in client.get("/projects").text


def test_project_assignment_and_navigation(client):
    project = store.create_project("Navigation project")
    iid = client.post("/api/push", headers=AUTH, data={"title": "Filed report"},
                      files={"file": ("report.md", b"# Report")}).json()["id"]
    home = client.get("/").text
    assert "All projects" in home and "Settings" in home and "Agents" in home
    assert client.post(f"/i/{iid}/project", data=form({"project_id": project["id"]}),
                       follow_redirects=False).status_code == 303
    assert store.get_item(iid)["project_id"] == project["id"]
    assert "Filed report" in client.get(f"/projects/{project['id']}?tab=all").text
    assert "Manage agents" in client.get("/settings").text
    assert client.post(f"/i/{iid}/project", data=form({"project_id": ""})).status_code == 200
    assert store.get_item(iid)["project_id"] is None


def test_move_between_projects_from_list_and_agent(client):
    first = store.create_project("Move source")
    second = store.create_project("Move destination")
    iid = client.post("/api/push", headers=AUTH, data={"title": "Moving report", "project_id": first["id"]},
                      files={"file": ("report.md", b"# Keep this content")}).json()["id"]
    store.set_done(iid, True)
    source = client.get(f"/projects/{first['id']}?tab=all").text
    assert f"action='/i/{iid}/project'" in source
    assert f"value='{second['id']}'" in source
    moved = client.post(f"/i/{iid}/project", data=form({"project_id": second["id"],
                                                        "next": f"/projects/{first['id']}?tab=all"}), follow_redirects=False)
    assert moved.status_code == 303 and moved.headers["location"] == f"/projects/{first['id']}?tab=all"
    assert "Moving report" not in client.get(f"/projects/{first['id']}?tab=all").text
    assert "Moving report" in client.get(f"/projects/{second['id']}?tab=all").text
    assert store.get_item(iid)["done"] == 1
    assert client.get(f"/raw/{iid}").text == "# Keep this content"

    moved = call(client, "move_artifact", {"id": iid, "project_id": first["id"]})["structuredContent"]
    assert moved["project_id"] == first["id"]
    assert client.patch(f"/api/items/{iid}/project", headers=AUTH,
                        json={"project_id": second["id"]}).json()["project_id"] == second["id"]
    assert client.patch(f"/api/items/{iid}/project", headers=AUTH,
                        json={"project_id": "missing"}).status_code == 400
    assert client.patch(f"/api/items/{iid}/project", headers=AUTH, json={}).status_code == 400
    assert client.patch(f"/api/items/{iid}/project", json={"project_id": None}).status_code == 401
    assert call(client, "move_artifact", {"id": iid})["structuredContent"]["project_id"] is None
    assert store.get_item(iid)["done"] == 1
    assert client.get(f"/raw/{iid}").text == "# Keep this content"


def test_rest_agent_can_create_and_push_into_project(client):
    assert client.get("/api/projects").status_code == 401
    created = client.post("/api/projects", headers=AUTH, json={"name": "REST project"})
    assert created.status_code == 201
    project_id = created.json()["id"]
    assert any(p["id"] == project_id for p in client.get("/api/projects", headers=AUTH).json()["projects"])
    pushed = client.post("/api/push", headers=AUTH, data={"title": "REST report", "project_id": project_id},
                         files={"file": ("report.md", b"# Report")})
    assert pushed.status_code == 201 and pushed.json()["project_id"] == project_id
    assert store.get_item(pushed.json()["id"])["project_id"] == project_id
    assert client.post("/api/projects", headers=AUTH, json={"name": "REST project"}).status_code == 409


def test_share_link_is_scoped_revocable_and_hashed(client, monkeypatch):
    iid = client.post("/api/push", headers=AUTH, data={"title": "Отчёт"},
                      files={"file": ("report.md", b"# Shared report")}).json()["id"]
    created = client.post(f"/i/{iid}/shares", data=form({"duration": "week"}))
    assert created.status_code == 200
    token = re.search(r"/s/([A-Za-z0-9_-]{43})", created.text).group(1)
    share = store.list_shares(iid)[0]
    with store.db() as db:
        row = db.execute("SELECT token_hash FROM shares WHERE id=?", (share["id"],)).fetchone()
    assert token not in row["token_hash"]
    assert token not in client.get(f"/i/{iid}").text  # shown only once
    monkeypatch.setenv("INBOX_UI_PASSWORD", "secret")
    assert client.get(f"/i/{iid}").status_code == 401
    public = client.get(f"/s/{token}")
    assert public.status_code == 200 and "Shared report" in public.text
    assert "All artifacts" not in public.text and "Revoke" not in public.text
    assert public.headers["referrer-policy"] == "no-referrer"
    raw = client.get(f"/s/{token}/raw?download=1")
    assert raw.status_code == 200 and raw.content == b"# Shared report"
    assert "filename*=UTF-8''" in raw.headers["content-disposition"]
    assert client.get(f"/s/{'x'*43}").status_code == 404
    assert client.get(f"/state/{iid}").status_code == 401
    auth_ui = {"Authorization": "Basic " + base64.b64encode(b"admin:secret").decode()}
    assert client.post(f"/i/{iid}/shares/{share['id']}/revoke", headers=auth_ui, data=form(),
                       follow_redirects=False).status_code == 303
    assert client.get(f"/s/{token}").status_code == 404
    assert client.get(f"/s/{token}/raw").status_code == 404


def test_share_expiry_and_html_sandbox(client):
    iid = client.post("/api/push", headers=AUTH, data={"title": "Interactive"},
                      files={"file": ("page.html", b"<html><script>1</script></html>")}).json()["id"]
    _, token = store.create_share(iid, "day")
    raw = client.get(f"/s/{token}/raw")
    assert raw.status_code == 200
    assert "sandbox allow-scripts" in raw.headers["content-security-policy"]
    assert "readState" not in raw.text
    with store.db() as db:
        db.execute("UPDATE shares SET expires_at='2000-01-01T00:00:00Z' WHERE item_id=?", (iid,))
    assert client.get(f"/s/{token}").status_code == 404


def test_ui_sort_filter_bulk(client):
    for t, c in (("one", "zeta"), ("two", "alpha"), ("three", "alpha")):
        client.post("/api/push", headers=AUTH, data={"title": t, "category": c}, files={"file": ("a.md", b"x")})
    html = client.get("/?sort=category&tab=all").text
    assert html.index("alpha (") < html.index("zeta (")
    assert "alpha (2)" in html
    client.post("/bulk/done", data=form({"cat": "alpha", "next": "/"}))
    unread = {i["title"] for i in store.list_items("unread", "alpha")}
    assert unread == set()
    assert any(i["title"] == "one" for i in store.list_items("unread"))


def test_ssrf_blocked(client):
    res = call(client, "push_artifact", {"title": "x", "url": "http://127.0.0.1:1/x"})
    assert res["isError"] and "non-public" in res["content"][0]["text"]


def test_install_page_public(client, monkeypatch):
    from app import ui
    monkeypatch.setattr(ui, "DOC_DIR", os.path.dirname(os.path.dirname(__file__)))
    r = client.get("/install")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert "<INBOX_API_TOKEN>" in r.text and "t" * 64 not in r.text
    assert client.get("/install/SKILL.md").text.startswith("---\nname: artifact-inbox")
    assert "inbox.example.com" not in r.text and ui.BASE_URL in r.text


def test_update_in_place(client):
    iid = client.post("/api/push", headers=AUTH, data={"title": "U"}, files={"file": ("a.md", b"# one")}).json()["id"]
    store.set_done(iid, True)
    r = client.put(f"/api/items/{iid}", headers=AUTH, data={"title": "U2"}, files={"file": ("a.html", b"<p>two</p>")})
    assert r.status_code == 200 and r.json()["id"] == iid and r.json()["type"] == "html"
    it = store.get_item(iid)
    assert it["title"] == "U2" and it["done"] == 1 and "two" in client.get(f"/raw/{iid}").text
    assert store.file_for(store.item_version(iid, 1)).read_bytes() == b"# one"
    assert client.put("/api/items/nope", headers=AUTH, files={"file": ("a.md", b"x")}).status_code == 404
    assert client.put(f"/api/items/{iid}", files={"file": ("a.md", b"x")}).status_code == 401


def test_ui_basic_auth(client, monkeypatch):
    # off by default: the UI is open (proxy mode)
    assert client.get("/").status_code == 200
    monkeypatch.setenv("INBOX_UI_PASSWORD", "s3cret")
    r = client.get("/")
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
    good = {"Authorization": "Basic " + base64.b64encode(b"admin:s3cret").decode()}
    bad = {"Authorization": "Basic " + base64.b64encode(b"admin:nope").decode()}
    assert client.get("/", headers=good).status_code == 200
    assert client.get("/", headers=bad).status_code == 401
    assert client.get("/", headers={"Authorization": "Basic !!!"}).status_code == 401
    assert client.get("/raw/x").status_code == 401 and client.post("/bulk/done").status_code == 401
    # agent + public paths are unaffected
    assert client.get("/healthz").status_code == 200
    assert client.post("/api/push").status_code == 401  # bearer error, not basic
    assert "Bearer" in client.post("/api/push").headers["www-authenticate"]
    monkeypatch.setenv("INBOX_UI_USER", "larry")
    assert client.get("/", headers=good).status_code == 401


# ---- per-agent tokens / claim links ------------------------------------------------------------

from app import agents  # noqa: E402


def _claim(name="claude-code"):
    return agents.create_claim(name)[1]


def _redeem(client, code):
    return client.post("/api/claim", data={"claim": code})


def _docs(monkeypatch):
    from app import ui
    monkeypatch.setattr(ui, "DOC_DIR", os.path.dirname(os.path.dirname(__file__)))


def test_claim_is_single_use_and_does_not_burn_on_get(client, monkeypatch):
    _docs(monkeypatch)
    code = _claim("agent-one")
    page = client.get(f"/install?claim={code}")  # a link previewer / prefetch must not consume it
    assert page.status_code == 200 and code in page.text and "<CLAIM_CODE>" not in page.text
    r = _redeem(client, code)
    assert r.status_code == 200 and r.json()["name"] == "agent-one" and r.json()["token"].startswith("ain_")
    assert r.headers["cache-control"] == "no-store"
    assert _redeem(client, code).status_code == 410  # second use refused


def test_claim_unknown_expired_and_malformed(client, monkeypatch):
    _docs(monkeypatch)
    assert _redeem(client, "x" * 43).status_code == 410
    assert _redeem(client, "").status_code == 410
    code = _claim("old-one")
    with store.db() as c:
        c.execute("UPDATE claims SET expires_at='2000-01-01T00:00:00Z'")
    assert _redeem(client, code).status_code == 410
    bad = client.get("/install?claim=<script>alert(1)</script>")
    assert "<script>alert" not in bad.text and "<CLAIM_CODE>" in bad.text  # only [A-Za-z0-9_-] is substituted


def test_agent_token_works_and_forces_source_agent(client):
    token = _redeem(client, _claim("alice-bot")).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    r = client.post("/api/push", headers=h, data={"title": "T", "source_agent": "spoofed"},
                    files={"file": ("a.md", b"# hi")})
    assert r.status_code == 201
    assert store.get_item(r.json()["id"])["source_agent"] == "alice-bot"
    # MCP path too
    out = client.post("/mcp", headers={**h, "Accept": "application/json, text/event-stream"}, json={
        "jsonrpc": "2.0", "id": 9, "method": "tools/call",
        "params": {"name": "push_artifact", "arguments": {"title": "M", "content_text": "# x", "source_agent": "spoofed"}}})
    iid = json.loads(out.json()["result"]["content"][0]["text"])["id"]
    assert store.get_item(iid)["source_agent"] == "alice-bot"
    # admin token still works and keeps the caller-supplied name
    r = client.post("/api/push", headers=AUTH, data={"title": "A", "source_agent": "legacy"}, files={"file": ("a.md", b"x")})
    assert store.get_item(r.json()["id"])["source_agent"] == "legacy"


def test_revoke_cuts_off_only_that_agent(client):
    t1 = _redeem(client, _claim("keep-me")).json()["token"]
    t2 = _redeem(client, _claim("drop-me")).json()["token"]
    ids = {a["name"]: a["id"] for a in agents.list_agents() if not a["revoked_at"]}
    assert agents.revoke(ids["drop-me"])
    push = lambda t: client.post("/api/push", headers={"Authorization": f"Bearer {t}"}, data={"title": "t"},
                                 files={"file": ("a.md", b"x")}).status_code
    assert push(t1) == 201 and push(t2) == 401
    assert client.post("/api/push", headers={"Authorization": "Bearer ain_nope"}).status_code == 401


def test_tokens_stored_hashed_and_duplicate_names(client):
    token = _redeem(client, _claim("hash-check")).json()["token"]
    with store.db() as c:
        dump = json.dumps([tuple(r) for r in c.execute("SELECT * FROM agents")]) + \
               json.dumps([tuple(r) for r in c.execute("SELECT * FROM claims")])
    assert token not in dump
    with pytest.raises(store.PushError) as ei:
        agents.create_claim("hash-check")
    assert ei.value.status == 409
    for bad in ("", "  ", "<b>x</b>", "a" * 41):
        with pytest.raises(store.PushError):
            agents.create_claim(bad)


def test_agents_ui(client, monkeypatch):
    origin = {"Origin": "http://inbox.test"}
    r = client.post("/agents/new", data=form({"name": "ui-made"}), headers=origin)
    assert r.status_code == 200 and "/install?claim=" in r.text and r.headers["cache-control"] == "no-store"
    assert client.post("/agents/new", data={"name": "ui-made2"}, headers={"Origin": "http://evil.test"}).status_code == 403
    page = client.get("/agents")
    assert "ui-made" in page.text and "claim=" not in page.text  # the code is never shown again
    # with UI basic auth on, the agents page is protected but /api/claim stays reachable
    monkeypatch.setenv("INBOX_UI_PASSWORD", "pw")
    assert client.get("/agents").status_code == 401
    assert client.post("/agents/new", data={"name": "x"}).status_code == 401
    assert _redeem(client, "z" * 43).status_code == 410


def test_static_assets_are_public_and_versioned(client, monkeypatch):
    monkeypatch.setenv("INBOX_UI_PASSWORD", "s3cret")
    assert client.get("/").status_code == 401
    css = client.get("/static/app.css")
    assert css.status_code == 200 and "--side:" in css.text
    assert client.get("/static/app.js").status_code == 200
    monkeypatch.delenv("INBOX_UI_PASSWORD")
    home = client.get("/").text
    assert f"/static/app.css?v={ui.ASSET_V}" in home and "class=sidebar" in home


def test_russian_ui_and_local_time(client, monkeypatch):
    from app import i18n
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(i18n, "LANG", "ru")
    monkeypatch.setattr(i18n, "TZ", ZoneInfo("Europe/Warsaw"))
    assert i18n.when("2026-07-01T10:00:00Z") == "01.07.2026 12:00"
    home = client.get("/").text
    assert "Непрочитанные" in home and "Unread" not in home and "<html lang=ru>" in home
    assert "Агенты" in client.get("/agents").text


def test_sidebar_shows_access_email_for_display_only(client, monkeypatch):
    monkeypatch.setenv("INBOX_UI_PASSWORD", "s3cret")
    hdr = {"Cf-Access-Authenticated-User-Email": "someone@example.com"}
    assert client.get("/", headers=hdr).status_code == 401  # the header never grants access
    basic = "Basic " + base64.b64encode(b"admin:s3cret").decode()
    assert "someone@example.com" in client.get("/", headers={**hdr, "Authorization": basic}).text


def _pkce():
    import hashlib
    verifier = "v" * 64
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def test_oauth_discovery_and_challenge(client):
    r = client.post("/mcp", json={})
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]
    meta = client.get("/.well-known/oauth-protected-resource").json()
    assert meta["resource"] == ui.BASE_URL + "/mcp"
    srv = client.get("/.well-known/oauth-authorization-server").json()
    assert srv["code_challenge_methods_supported"] == ["S256"] and srv["registration_endpoint"].endswith("/oauth/register")
    assert client.options("/oauth/token").status_code == 200


def test_oauth_full_flow_refresh_and_revoke(client, monkeypatch):
    monkeypatch.setenv("INBOX_UI_PASSWORD", "s3cret")
    basic = {"Authorization": "Basic " + base64.b64encode(b"admin:s3cret").decode()}
    reg = client.post("/oauth/register", json={"client_name": "Claude", "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                                               "token_endpoint_auth_method": "none"})
    assert reg.status_code == 201
    cid = reg.json()["client_id"]
    verifier, chal = _pkce()
    q = {"response_type": "code", "client_id": cid, "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
         "code_challenge": chal, "code_challenge_method": "S256", "state": "st", "resource": ui.BASE_URL + "/mcp"}
    assert client.get("/oauth/authorize", params=q).status_code == 401  # consent needs the UI login
    page = client.get("/oauth/authorize", params=q, headers=basic)
    assert page.status_code == 200 and "Claude" in page.text and "form-action 'self' https://claude.ai" in page.headers["content-security-policy"]
    assert client.post("/oauth/authorize", data={**q, "decision": "allow"}, headers=basic,
                       follow_redirects=False).status_code == 403  # form token required
    r = client.post("/oauth/authorize", data=form({**q, "decision": "allow"}), headers=basic, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://claude.ai/api/mcp/auth_callback?code=")
    code = re.search(r"code=([^&]+)", r.headers["location"]).group(1)
    assert "state=st" in r.headers["location"]
    bad = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                            "code_verifier": "x" * 64})
    assert bad.status_code == 400  # wrong verifier burns the code
    r = client.post("/oauth/authorize", data=form({**q, "decision": "allow"}), headers=basic, follow_redirects=False)
    code = re.search(r"code=([^&]+)", r.headers["location"]).group(1)
    tok = client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                            "code_verifier": verifier, "redirect_uri": q["redirect_uri"]})
    assert tok.status_code == 200, tok.text
    access, refresh = tok.json()["access_token"], tok.json()["refresh_token"]
    assert client.post("/oauth/token", data={"grant_type": "authorization_code", "code": code, "client_id": cid,
                                             "code_verifier": verifier}).status_code == 400  # single use
    hdr = {"Authorization": "Bearer " + access}
    pushed = client.post("/api/push", headers=hdr, files={"file": ("o.md", b"# oauth")}, data={"title": "Via OAuth"})
    assert pushed.status_code == 201
    assert store.get_item(pushed.json()["id"])["source_agent"] == "Claude OAuth"
    new = client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": cid}).json()
    assert client.post("/api/push", headers=hdr, files={"file": ("o.md", b"x")}).status_code == 401  # old access rotated out
    assert client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": refresh,
                                             "client_id": cid}).status_code == 400  # old refresh rotated out
    hdr = {"Authorization": "Bearer " + new["access_token"]}
    assert client.post("/api/push", headers=hdr, files={"file": ("o.md", b"x")}).status_code == 201
    from app import agents
    agent = next(a for a in agents.list_agents() if a["name"] == "Claude OAuth" and not a["revoked_at"])
    agents.revoke(agent["id"])
    assert client.post("/api/push", headers=hdr, files={"file": ("o.md", b"x")}).status_code == 401
    assert client.post("/oauth/token", data={"grant_type": "refresh_token", "refresh_token": new["refresh_token"],
                                             "client_id": cid}).status_code == 400


def test_oauth_rejects_bad_requests(client):
    assert client.post("/oauth/register", json={"redirect_uris": ["http://evil.example/cb"]}).status_code == 400
    reg = client.post("/oauth/register", json={"redirect_uris": ["https://app.example/cb"]}).json()
    assert reg["client_secret"]  # confidential client by default
    q = {"response_type": "code", "client_id": reg["client_id"], "redirect_uri": "https://other.example/cb",
         "code_challenge": "c" * 43, "code_challenge_method": "S256"}
    r = client.get("/oauth/authorize", params=q, follow_redirects=False)
    assert r.status_code == 400  # unknown redirect_uri: error page, never a redirect
    q["redirect_uri"] = "https://app.example/cb"
    q["code_challenge_method"] = "plain"
    r = client.get("/oauth/authorize", params=q, follow_redirects=False)
    assert r.status_code == 303 and "error=invalid_request" in r.headers["location"]
    assert client.post("/oauth/token", data={"grant_type": "authorization_code", "client_id": reg["client_id"],
                                             "client_secret": "wrong"}).status_code == 401
    assert client.get("/oauth/authorize", params={"client_id": "https://evil.example/client.json"}).status_code == 400


def test_oauth_metadata_follows_published_host(client, monkeypatch):
    monkeypatch.setenv("COOLIFY_URL", "https://art.example.org")
    meta = client.get("/.well-known/oauth-protected-resource", headers={"Host": "art.example.org"}).json()
    assert meta["resource"] == "https://art.example.org/mcp" and meta["authorization_servers"] == ["https://art.example.org"]
    srv = client.get("/.well-known/oauth-authorization-server", headers={"Host": "art.example.org"}).json()
    assert srv["issuer"] == "https://art.example.org"
    r = client.post("/mcp", json={}, headers={"Host": "art.example.org"})
    assert 'resource_metadata="https://art.example.org/' in r.headers["www-authenticate"]
    # an unknown Host never steers the metadata elsewhere
    other = client.get("/.well-known/oauth-protected-resource", headers={"Host": "evil.example"}).json()
    assert other["resource"] == ui.BASE_URL + "/mcp"
    assert "https://art.example.org/mcp" in client.get("/agents").text


def test_cloudflare_access_jwt_replaces_password(client, monkeypatch):
    import time as _t

    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app import cf_access
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setenv("INBOX_UI_PASSWORD", "s3cret")
    monkeypatch.setattr(cf_access, "TEAM", "team.cloudflareaccess.com")
    monkeypatch.setattr(cf_access, "AUD", ["aud-1"])
    monkeypatch.setattr(cf_access, "EMAILS", {"boss@example.com"})
    monkeypatch.setattr(cf_access, "signing_key", lambda token: key.public_key())

    def tok(email="boss@example.com", aud="aud-1", iss="https://team.cloudflareaccess.com", exp=300, signer=key):
        now = int(_t.time())
        return pyjwt.encode({"email": email, "aud": [aud], "iss": iss, "iat": now, "exp": now + exp}, signer, "RS256")

    def get(token):
        return client.get("/", headers={"Cf-Access-Jwt-Assertion": token})

    ok = get(tok())
    assert ok.status_code == 200 and "boss@example.com" in ok.text
    assert get(tok(email="intruder@example.com")).status_code == 401
    assert get(tok(aud="other-app")).status_code == 401
    assert get(tok(iss="https://evil.cloudflareaccess.com")).status_code == 401
    assert get(tok(exp=-120)).status_code == 401
    assert get(tok(signer=other)).status_code == 401  # forged signature
    assert get("garbage").status_code == 401
    assert client.get("/", headers={"Cf-Access-Authenticated-User-Email": "boss@example.com"}).status_code == 401
    # the machine endpoints are unaffected: a browser JWT is not an API token
    assert client.post("/api/push", headers={"Cf-Access-Jwt-Assertion": tok()},
                       files={"file": ("a.md", b"x")}).status_code == 401
    monkeypatch.setattr(cf_access, "EMAILS", set())  # not configured: password only
    assert get(tok()).status_code == 401


def test_mcp_get_content_search_and_filters(client):
    project = call(client, "create_project", {"name": "Search trial files"})["structuredContent"]["id"]
    raw = ("<!doctype html><html><head><style>.secretstyle { color:red; }</style></head>"
           "<body><h1>Ускорение пересчёта · Trial 19–23</h1><p>ИНДЕКСЫ stock_move_line</p>"
           "<script>hiddenkeyword()</script><table><tr><th>Plan</th><th>Cost</th></tr>"
           "<tr><td>Faktura</td><td>123</td></tr></table><!--" + "я" * 45_000 + "--></body></html>")
    iid = call(client, "push_artifact", {"title": "Trial 23", "type": "html", "content_text": raw,
                                       "summary": "Проверка скорости", "project_id": project,
                                       "source_agent": "trial-author"})["structuredContent"]["id"]
    client.post(f"/i/{iid}/done", data=form())

    for fmt in ("text", "markdown"):
        result = call(client, "get_content", {"id": iid, "format": fmt})["structuredContent"]
        assert result["version"] == 1 and result["next_offset"] is None
        assert "| Plan | Cost |" in result["content"] and "| Faktura | 123 |" in result["content"]
        assert "hiddenkeyword" not in result["content"] and "secretstyle" not in result["content"]

    page = {"next_offset": 0}
    parts = []
    while page["next_offset"] is not None:
        page = call(client, "get_content", {"id": iid, "format": "raw", "version": 1,
                                             "limit": 10_000, "offset": page["next_offset"]})["structuredContent"]
        parts.append(page["content"])
    assert len(parts) == 5 and "".join(parts) == raw and page["total_length"] == len(raw)

    for query in ("trial 23", "индексы stock_move_line", "FAKTUR", "проверк скор"):
        found = call(client, "search", {"query": query, "project_id": project, "source_agent": "trial-author"})
        result = found["structuredContent"]["items"]
        assert len(result) == 1 and result[0]["id"] == iid
        assert result[0]["project"] == "Search trial files" and "[" in result[0]["snippets"][0]
    for query in ("secretstyle", "hiddenkeyword"):
        assert not call(client, "search", {"query": query})["structuredContent"]["items"]
    assert not call(client, "search", {"query": "faktur", "status": "unread"})["structuredContent"]["items"]
    filters = {"status": "all", "project_id": project, "source_agent": "trial-author"}
    items = call(client, "list_items", dict(filters, updated_since="2020-01-01T01:00:00+01:00"))
    assert [it["id"] for it in items["structuredContent"]["items"]] == [iid]
    assert call(client, "list_items", dict(filters, updated_since="2099-01-01T00:00:00Z"))["structuredContent"]["count"] == 0


def test_mcp_versions_edit_append_and_restore(client):
    writer = _redeem(client, _claim("version-writer")).json()
    auth = {"Authorization": f"Bearer {writer['token']}"}
    source = '<html><body><p>Original clue</p><p>dupe dupe</p><footer id="notes">Footer</footer></body></html>'
    author = _redeem(client, _claim("original-author")).json()
    author_auth = {"Authorization": f"Bearer {author['token']}"}
    iid = call(client, "push_artifact", {"title": "Versioned notes", "type": "html",
                                       "content_text": source}, author_auth)["structuredContent"]["id"]
    conflict = call(client, "edit_artifact", {"id": iid, "expected_version": 0,
                    "edits": [{"old": "Original", "new": "Updated"}]}, auth)
    assert conflict["isError"] and "current_version=1" in conflict["content"][0]["text"]
    assert conflict["structuredContent"]["current_version"] == 1
    invalid = call(client, "edit_artifact", {"id": iid, "expected_version": 1,
                   "edits": [{"old": "Original", "new": "Updated"}, {"old": "dupe", "new": ""}]}, auth)
    assert invalid["isError"]
    failed_rest = client.put(f"/api/items/{iid}", headers=auth, data={"expected_version": "0"},
                             files={"file": ("x.html", b"<p>stale</p>")})
    assert failed_rest.status_code == 409 and failed_rest.json()["current_version"] == 1

    def get_version(version=None):
        return call(client, "get_content", {"id": iid, "format": "raw", "version": version}, auth)["structuredContent"]

    assert get_version()["content"] == source and get_version()["version"] == 1
    edit = call(client, "edit_artifact", {"id": iid, "expected_version": 1,
                "edits": [{"old": "Original clue", "new": "Different clue"}]}, auth)["structuredContent"]
    assert edit["version"] == 2 and edit["updated_by"] == writer["name"] and edit["created_by"] == "original-author"
    assert edit["updated_at"] and writer["name"] in client.get(f"/i/{iid}").text
    assert call(client, "search", {"query": "different clue"}, auth)["structuredContent"]["items"][0]["id"] == iid
    assert get_version(1)["content"] == source

    append = call(client, "append_section", {"id": iid, "content": "<p>Added</p>", "before": "notes",
                                            "expected_version": 2}, auth)["structuredContent"]
    assert append["version"] == 3 and "<p>Added</p>\n\n<footer" in get_version()["content"]
    versions = call(client, "list_versions", {"id": iid}, auth)["structuredContent"]["versions"]
    assert [(row["version"], row["updated_by"]) for row in versions] == [
        (3, writer["name"]), (2, writer["name"]), (1, "original-author"),
    ]
    restored = call(client, "restore_version", {"id": iid, "version": 1, "expected_version": 3}, auth)
    assert restored["structuredContent"]["version"] == 4 and get_version()["content"] == source
    assert not call(client, "search", {"query": "different clue"}, auth)["structuredContent"]["items"]
    paths = {store.file_for(store.item_version(iid, version)) for version in (1, 2, 3, 4)}
    assert len(paths) == 3
    assert call(client, "delete_item", {"id": iid})["structuredContent"]["deleted"]
    assert all(not path.exists() for path in paths)


def test_temporary_download_attachment(client, monkeypatch):
    from urllib.parse import urlsplit

    from app import downloads
    from types import SimpleNamespace

    monkeypatch.setenv("INBOX_DOWNLOAD_SIGNING_KEY", "s" * 64)
    monkeypatch.setenv("INBOX_UI_PASSWORD", "ui-password")
    clock = SimpleNamespace(time=lambda: 1_850_000_000, strftime=downloads.time.strftime,
                            gmtime=downloads.time.gmtime)
    monkeypatch.setattr(downloads, "time", clock)
    reader = _redeem(client, _claim("download-agent")).json()
    auth = {"Authorization": f"Bearer {reader['token']}"}
    iid = call(client, "push_artifact", {"title": "Download PDF", "filename": "artifact.pdf",
               "content_base64": base64.b64encode(PDF).decode()}, auth)["structuredContent"]["id"]
    link = call(client, "get_content", {"id": iid, "format": "raw"}, auth)["structuredContent"]
    path = urlsplit(link["download_url"]).path
    downloaded = client.get(path)
    assert downloaded.status_code == 200 and downloaded.content == PDF
    assert downloaded.headers["content-disposition"].startswith("attachment")
    assert "no-store" in downloaded.headers["cache-control"]
    assert client.get(path[:-1] + ("0" if path[-1] != "0" else "1")).status_code == 404
    assert client.get(f"/i/{iid}", headers=auth).status_code == 401
    assert client.get(f"/raw/{iid}", headers=auth).status_code == 401
    clock.time = lambda: 1_850_000_599
    assert client.head(path).status_code == 200
    clock.time = lambda: 1_850_000_600
    assert client.get(path).status_code == 404
    clock.time = lambda: 1_850_000_001
    agent_id = next(item["id"] for item in agents.list_agents() if item["name"] == reader["name"])
    assert agents.revoke(agent_id)
    assert client.get(path).status_code == 404


def test_read_only_claim_relations_and_comments(client, monkeypatch):
    _docs(monkeypatch)
    issued = client.post("/agents/new", data=form({"name": "scoped-reader", "permission": "read"}))
    assert issued.status_code == 200 and "Read only" in issued.text
    code = re.search(r"claim=([\w-]{43})", issued.text)[1]
    result = _redeem(client, code).json()
    assert result["scopes"] == ["inbox:read"]
    auth = {"Authorization": f"Bearer {result['token']}"}
    parent = call(client, "push_artifact", {"title": "First draft", "content_text": "Readable source"})
    parent = parent["structuredContent"]["id"]
    child = call(client, "push_artifact", {"title": "Second draft", "content_text": "# Child", "based_on": [parent]})
    child = child["structuredContent"]["id"]
    assert call(client, "get_item", {"id": child}, auth)["structuredContent"]["related"]["based_on"] == [parent]
    assert call(client, "get_item", {"id": parent}, auth)["structuredContent"]["related"]["derived"] == [child]
    assert call(client, "get_content", {"id": parent}, auth)["structuredContent"]["content"] == "Readable source"
    assert call(client, "search", {"query": "Readable"}, auth)["structuredContent"]["count"] == 1

    for name, args in (
        ("push_artifact", {"title": "No write", "content_text": "text"}),
        ("update_artifact", {"id": parent, "content_text": "text"}),
        ("edit_artifact", {"id": parent, "edits": [{"old": "source", "new": "body"}], "expected_version": 1}),
        ("append_section", {"id": parent, "content": "text", "format": "markdown"}),
        ("restore_version", {"id": parent, "version": 1, "expected_version": 1}),
        ("move_artifact", {"id": parent}), ("mark_done", {"id": parent}), ("delete_item", {"id": parent}),
        ("create_project", {"name": "No write"}), ("delete_project", {"id": parent}),
        ("add_comment", {"id": parent, "text": "No write"}),
    ):
        error = call(client, name, args, auth)
        assert error["isError"] and "inbox:write" in error["content"][0]["text"], name
    assert client.post("/api/push", headers=auth).status_code == 403
    assert client.put(f"/api/items/{parent}", headers=auth).status_code == 403
    assert client.patch(f"/api/items/{parent}/project", headers=auth).status_code == 403
    assert client.post("/api/projects", headers=auth).status_code == 403
    assert client.get("/api/projects", headers=auth).status_code == 200
    assert client.post(f"/i/{parent}/comments", data={"text": "Rejected"}).status_code == 403
    assert client.post(f"/i/{parent}/comments", data=form({"text": "<script>alert(1)</script>"})).status_code == 200
    comments = call(client, "list_comments", {"id": parent}, auth)["structuredContent"]["comments"]
    assert comments[0]["text"] == "<script>alert(1)</script>" and comments[0]["author"] == "human"
    page = client.get(f"/i/{parent}").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)</script>" not in page


def test_concurrent_expected_version_only_commits_once(client):
    from concurrent.futures import ThreadPoolExecutor

    iid = call(client, "push_artifact", {"title": "Concurrent update", "content_text": "start"})["structuredContent"]["id"]

    def write(label):
        return call(client, "update_artifact", {"id": iid, "content_text": label, "expected_version": 1})

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(write, ("first writer", "second writer")))
    assert sorted(result.get("isError", False) for result in results) == [False, True]
    failure = next(result for result in results if result.get("isError"))
    assert failure["structuredContent"]["current_version"] == 2
    assert [row["version"] for row in store.versions(iid)] == [2, 1]
    assert store.source_text(store.item_version(iid, 1)) == "start"


def test_html_append_anchors_ignore_comments_scripts_and_templates(client):
    source = ('<body><!-- </footer> --><script>const s = "</footer>";</script>'
              '<template><footer id="notes">Template</footer></template>'
              '<footer id="notes">Visible</footer></body>')
    iid = call(client, "push_artifact", {
        "title": "HTML anchors", "content_text": source, "type": "html",
    })["structuredContent"]["id"]
    args = {"id": iid, "content": "<p>Added</p>", "expected_version": 1}
    missing = call(client, "append_section", dict(args, before="</aside>"))
    assert missing["isError"]
    assert call(client, "get_item", {"id": iid})["structuredContent"]["version"] == 1
    assert call(client, "append_section", dict(args, before="</footer>"))["structuredContent"]["version"] == 2
    raw = call(client, "get_content", {"id": iid, "format": "raw"})["structuredContent"]["content"]
    assert raw == source.replace("Visible</footer>", "Visible\n\n<p>Added</p>\n\n</footer>")
    assert call(client, "append_section", dict(args, before="#notes", expected_version=2))["structuredContent"]["version"] == 3


def test_extracted_html_table_preserves_literal_pipes(client):
    from markdown_it import MarkdownIt

    source = ("<table><tr><th>Left | right</th><th>Value</th></tr>"
              "<tr><td><code>A | B</code></td><td>12</td></tr></table>")
    iid = call(client, "push_artifact", {
        "title": "Pipe table", "content_text": source, "type": "html",
    })["structuredContent"]["id"]
    markdown = call(client, "get_content", {"id": iid})["structuredContent"]["content"]
    rendered = MarkdownIt("commonmark").enable("table").render(markdown)
    assert rendered.count("<th>") == rendered.count("<td>") == 2
    assert "<th>Left | right</th>" in rendered
    assert "<td><code>A | B</code></td>" in rendered and "<td>12</td>" in rendered


def test_search_reports_pending_index_without_extracting_on_request(client):
    import asyncio

    iid = call(client, "push_artifact", {
        "title": "Legacy zircon title", "summary": "Legacy garnet summary",
        "category": "index-migration", "content_text": "migrated heliotrope",
    })["structuredContent"]["id"]
    with store.db() as c:
        rev = c.execute("SELECT revision_id FROM item_versions WHERE item_id=?", (iid,)).fetchone()[0]
        c.execute("UPDATE item_versions SET extracted=NULL WHERE revision_id=?", (rev,))
        c.execute("DELETE FROM item_search WHERE rowid=?", (rev,))
    store.init()
    store.init()

    def search(query, **filters):
        return call(client, "search", {"query": query, "category": "index-migration", **filters})["structuredContent"]

    for query in ("zircon", "garnet"):
        result = search(query)
        assert result["indexing_pending"] is True
        assert [row["id"] for row in result["items"]] == [iid]
    assert search("heliotrope")["items"] == []
    assert search("zircon", status="done")["indexing_pending"] is False
    assert store.item_version(iid)["extracted"] is None

    asyncio.run(server._backfill_search(asyncio.Event()))
    result = search("heliotrope")
    assert result["indexing_pending"] is False
    assert [row["id"] for row in result["items"]] == [iid]


def test_upgrade_reindexes_old_markdown_table_cache(client):
    iid = call(client, "push_artifact", {
        "title": "Old table cache", "type": "html",
        "content_text": "<table><tr><th>Label</th></tr><tr><td>Red | blue</td></tr></table>",
    })["structuredContent"]["id"]
    with store.db() as c:
        c.execute("PRAGMA user_version=0")
        c.execute("UPDATE item_versions SET extracted='| Red | blue |' WHERE item_id=?", (iid,))
    store.init()
    assert store.item_version(iid)["extracted"] is None
    content = call(client, "get_content", {"id": iid})["structuredContent"]["content"]
    assert r"| Red \| blue |" in content
    store.init()
    assert store.item_version(iid)["extracted"] == content
