import sqlite3
from contextlib import closing
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from apps.api.main import MAX_PDF_BYTES, app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with TestClient(app) as test_client:
        yield test_client


def test_project(client):
    data = {
        "name": "RoadGuard", "goal": "Detect road damage on a phone",
        "target_device": "Android phone", "max_latency_ms": 50, "max_model_size_mb": 12.5,
    }
    response = client.post("/projects", json=data)
    assert response.status_code == 201
    key = response.json()["id"]
    expected = dict(data, id=key)
    assert response.json() == expected
    assert expected in client.get("/projects").json()
    assert client.get(f"/projects/{key}").json() == expected


def test_blank_goal(client):
    data = {"name": "Demo", "goal": "  ", "target_device": "CPU"}
    assert client.post("/projects", json=data).status_code == 422


def test_get_project_by_id(client):
    for name in ("RoadGuard", "TreeMap"):
        data = {"name": name, "goal": f"Evaluate {name}", "target_device": "CPU"}
        created = client.post("/projects", json=data)
        assert created.status_code == 201
        project_id = created.json()["id"]
        response = client.get(f"/projects/{project_id}")
        assert response.status_code == 200
        assert response.json() == dict(data, id=project_id, max_latency_ms=None, max_model_size_mb=None)


def test_migrate_existing_projects(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with closing(sqlite3.connect("researchforge.db")) as db, db:
        db.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL)")
        db.execute("INSERT INTO projects VALUES (17, 'Legacy', 'Detect damage')")

    legacy = {
        "id": 17, "name": "Legacy", "goal": "Detect damage",
        "target_device": "Unspecified", "max_latency_ms": None, "max_model_size_mb": None,
    }
    with TestClient(app) as client:
        assert client.get("/projects").json() == [legacy]
        data = {"name": "New", "goal": "Test", "target_device": " CPU ",
                "max_latency_ms": None, "max_model_size_mb": 0.5}
        created = client.post("/projects", json=data)
        assert created.status_code == 201
        expected = dict(data, id=created.json()["id"], target_device="CPU")

    with TestClient(app) as client:
        assert client.get("/projects/17").json() == legacy
        assert client.get("/projects").json() == [expected, legacy]


@pytest.mark.parametrize("device", [None, "  ", "a" * 101])
def test_invalid_device(client, device):
    data = {"name": "Demo", "goal": "Test"}
    if device is not None:
        data["target_device"] = device
    assert client.post("/projects", json=data).status_code == 422


@pytest.mark.parametrize("field", ["max_latency_ms", "max_model_size_mb"])
@pytest.mark.parametrize("value", [0, -0.1, "invalid", True])
def test_invalid_limit(client, field, value):
    data = {"name": "Demo", "goal": "Test", "target_device": "CPU", field: value}
    assert client.post("/projects", json=data).status_code == 422
    assert client.get("/projects").json() == []


@pytest.mark.parametrize("project_id", [42, 2**63])
def test_missing_project(client, project_id):
    response = client.get(f"/projects/{project_id}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Project not found"}


def create_project(client, name="Research"):
    response = client.post("/projects", json={"name": name, "goal": "Read papers", "target_device": "CPU"})
    assert response.status_code == 201
    return response.json()["id"]


def make_pdf(*lines):
    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    for line in lines:
        page = writer.add_blank_page(width=300, height=200)
        if line:
            page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 20 100 Td ({line}) Tj ET".encode())
            page.replace_contents(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_upload_and_reload(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    pdf = make_pdf("Abstract", "", "Results")
    with TestClient(app) as client:
        project = create_project(client)
        url = f"/projects/{project}/documents"
        response = client.post(url, files={"file": ("paper.pdf", pdf, "application/pdf")})
        assert response.status_code == 201
        key = response.json()["id"]
        expected = {"id": key, "project_id": project, "filename": "paper.pdf",
                    "page_count": 3, "status": "ready"}
        assert response.json() == expected

    with TestClient(app) as client:
        assert client.get(url).json() == [expected]
    with closing(sqlite3.connect("researchforge.db")) as db:
        assert db.execute("SELECT pdf FROM documents WHERE id=?", (key,)).fetchone() == (pdf,)
        rows = db.execute(
            "SELECT page_number, text FROM document_pages WHERE document_id=? ORDER BY page_number",
            (key,),
        )
        assert [(n, text.strip()) for n, text in rows] == [(1, "Abstract"), (2, ""), (3, "Results")]


def test_document_isolation(client):
    first = f"/projects/{create_project(client, 'First')}/documents"
    second = f"/projects/{create_project(client, 'Second')}/documents"
    files = {"file": ("scan.PDF", make_pdf(""), "application/pdf")}
    a = client.post(first, files=files).json()
    assert a["status"] == "no_text"
    assert client.get(second).json() == []
    b = client.post(second, files=files).json()
    assert a["id"] != b["id"]
    assert client.get(first).json() == [a]
    assert client.get(second).json() == [b]


def test_missing_document_project(client):
    url = "/projects/42/documents"
    assert client.get(url).status_code == 404
    response = client.post(url, files={"file": ("paper.pdf", make_pdf("Test"))})
    assert response.status_code == 404
    assert response.json()["detail"] == "Project not found"


@pytest.mark.parametrize("filename,content,code,message", [
    ("paper.txt", b"hello", 415, "PDF"),
    ("fake.pdf", b"hello", 415, "PDF"),
    ("empty.pdf", b"", 400, "empty"),
    ("broken.pdf", b"%PDF-1.4\ninvalid", 422, "Cannot read"),
    ("big.pdf", None, 413, "8 MiB"),
])
def test_invalid_document(client, filename, content, code, message):
    url = f"/projects/{create_project(client)}/documents"
    if content is None:
        content = b"%PDF-" + bytes(MAX_PDF_BYTES - 4)
    response = client.post(url, files={"file": (filename, content, "application/pdf")})
    assert response.status_code == code
    assert message in response.json()["detail"]
    assert client.get(url).json() == []


def test_multiple_files_rejected(client):
    url = f"/projects/{create_project(client)}/documents"
    response = client.post(url, files=[("file", ("a.pdf", make_pdf("Test")))] * 2)
    assert response.status_code == 400
    assert client.get(url).json() == []


def upload_paper(client, project, filename, *pages):
    response = client.post(
        f"/projects/{project}/documents",
        files={"file": (filename, make_pdf(*pages), "application/pdf")},
    )
    assert response.status_code == 201
    return response.json()["id"]


def test_rank_and_cite_pages(client):
    project = create_project(client)
    document = upload_paper(client, project, "trial.pdf", "Road safety test", "",
                            "Road road road", "Road safety test")
    url = f"/projects/{project}/research/search"
    response = client.get(url, params={"q": "ROAD"})
    assert response.status_code == 200
    hits = response.json()
    assert [hit["page_number"] for hit in hits] == [3, 1, 4]
    assert hits[0] == {
        "document_id": document, "filename": "trial.pdf", "page_number": 3,
        "excerpt": "Road road road", "source_label": "trial.pdf, p. 3",
    }
    assert client.get(url, params={"q": 'road " OR *'}).json() == hits


def test_search_is_project_local(client):
    first = create_project(client)
    second = create_project(client, "Other")
    url = f"/projects/{first}/research/search"
    upload_paper(client, first, "scan.pdf", "")
    assert client.get(url, params={"q": "scan"}).json() == []
    paper = upload_paper(client, first, "local.pdf", "Sensor data")
    upload_paper(client, second, "private.pdf", "Sensor sensor sensor secret")
    hits = client.get(url, params={"q": "sensor secret"}).json()
    assert [hit["document_id"] for hit in hits] == [paper]
    for term in ("secret", "local", "missing"):
        assert client.get(url, params={"q": term}).json() == []


def test_search_validation(client):
    url = f"/projects/{create_project(client)}/research/search"
    assert client.get(url).status_code == 422
    for query in ("", "  ", "***", "a" * 201):
        assert client.get(url, params={"q": query}).status_code == 422
    assert client.get("/projects/999/research/search?q=test").status_code == 404


def test_search_without_fts5(client):
    from apps.api.research import search_pages

    project = create_project(client)
    upload_paper(client, project, "data.pdf", "Road study", "Road road", "Roadside")
    upload_paper(client, create_project(client), "other.pdf", "Road")
    with closing(sqlite3.connect("researchforge.db")) as db:
        class WithoutFTS:
            def execute(self, sql, *args):
                if "USING fts5" in sql:
                    raise sqlite3.OperationalError("no such module: fts5")
                return db.execute(sql, *args)

        hits = search_pages(WithoutFTS(), project, "road")
        assert [hit["source_label"] for hit in hits] == ["data.pdf, p. 2", "data.pdf, p. 1"]
