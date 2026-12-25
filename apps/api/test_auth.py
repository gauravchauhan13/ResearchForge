from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from apps.api import auth, main


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "registry.sqlite3")
    monkeypatch.delenv("RESEARCHFORGE_ORIGIN", raising=False)
    with TestClient(main.app) as client:
        yield client


def provision(name, claim=False):
    credentials = dict(username=name, password="synthetic password " + name)
    with closing(main.connect()) as db, db:
        auth.provision(db, auth.Credentials(**credentials), claim)
    return credentials


def test_login_expiry_logout_and_origin(api, monkeypatch):
    assert api.get("/projects").status_code == 401
    assert api.get("/auth/session").status_code == 401
    credentials = provision("local")
    assert api.post("/auth/login", json=dict(credentials, password="incorrect password")).status_code == 401
    assert api.post("/auth/login", json=credentials, headers={"Origin": "https://other.test"}).status_code == 403
    login = api.post("/auth/login", json=credentials).raise_for_status()
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = api.cookies[auth.COOKIE]
    assert api.get("/auth/session").json() == {"username": "local"}
    assert api.post("/auth/logout", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    api.post("/auth/logout").raise_for_status()
    assert api.get("/projects", headers={"cookie": f"{auth.COOKIE}={token}"}).status_code == 401
    monkeypatch.setenv("RESEARCHFORGE_ORIGIN", "https://research.example")
    login = api.post("/auth/login", json=credentials).raise_for_status()
    assert "secure" in login.headers["set-cookie"].lower()
    token = login.cookies[auth.COOKIE]
    with closing(main.connect()) as db, db:
        assert db.execute("SELECT digest FROM sessions").fetchone()[0] == auth.digest(token)
        db.execute("UPDATE sessions SET expires=0")
    assert api.get("/projects", headers={"cookie": f"{auth.COOKIE}={token}"}).status_code == 401


def test_owner_scope_including_legacy_and_nested_routes(api):
    with closing(main.connect()) as db, db:
        db.execute("INSERT INTO projects(name,goal) VALUES('legacy','preserve')")
    other = provision("other")
    api.post("/auth/login", json=other).raise_for_status()
    assert api.get("/projects").json() == []
    assert api.get("/projects/1").status_code == 404
    data = dict(name="other", goal="private", target_device="CPU")
    assert api.post("/projects", json=data).raise_for_status().json()["id"] == 2
    owner = provision("owner", claim=True)
    api.post("/auth/login", json=owner).raise_for_status()
    assert [p["id"] for p in api.get("/projects").json()] == [1]
    assert api.get("/projects/1").json()["name"] == "legacy"
    assert api.get("/projects/2").status_code == 404
    for path in ("datasets", "splits", "documents", "experiments", "research/search?q=road",
                 "research/answers", "research/plans", "splits/1/export"):
        assert api.get("/projects/2/" + path).json() == {"detail": "Project not found"}
    assert api.post("/projects/2/research/plans").status_code == 404
    assert api.post("/projects/2/documents", files={"file": ("x.pdf", b"x")}).status_code == 404
    assert api.get("/projects/2/experiments/00000000-0000-0000-0000-000000000000/evidence-bundle?revision=1").status_code == 404
    api.post("/auth/login", json=other).raise_for_status()
    assert [p["id"] for p in api.get("/projects").json()] == [2]


def test_signup_is_private_and_case_insensitive(api):
    with closing(main.connect()) as db, db:
        db.execute("INSERT INTO projects(name,goal) VALUES('legacy','preserve')")
    data = dict(username="Researcher", password="a synthetic password")
    response = api.post("/auth/signup", json=data)
    assert response.status_code == 201
    assert response.json() == {"username": "Researcher"}
    assert "httponly" in response.headers["set-cookie"].lower()
    assert api.get("/auth/session").json() == response.json()
    assert api.get("/projects").json() == []
    assert api.get("/projects/1").status_code == 404
    project = dict(name="Project A", goal="private", target_device="CPU")
    pid = api.post("/projects", json=project).raise_for_status().json()["id"]
    api.post("/auth/logout").raise_for_status()
    duplicate = dict(username="RESEARCHER", password="another password")
    assert api.post("/auth/signup", json=duplicate).status_code == 409
    assert api.get("/auth/session").status_code == 401
    api.post("/auth/signup", json=dict(data, username="Second")).raise_for_status()
    assert api.get(f"/projects/{pid}").status_code == 404
    api.post("/auth/logout").raise_for_status()
    api.post("/auth/login", json=dict(data, username="researcher")).raise_for_status()
    assert api.get(f"/projects/{pid}").json()["name"] == "Project A"


def test_signup_rejects_invalid_requests_without_echoing_passwords(api):
    data = dict(username="valid", password="synthetic password")
    for changes in ({"password": "short"}, {"password": "x"*257}, {"username": "bad name"},
                    {"username": "x"*65}, {"claim_legacy": True}, {"password": 42}):
        response = api.post("/auth/signup", json={**data, **changes})
        assert response.status_code == 422
        assert data["password"] not in response.text and "short" not in response.text
    assert api.post("/auth/signup", json=data, headers={"Origin": "https://other.test"}).status_code == 403
    assert api.post("/auth/signup", content=b"x"*4097).status_code == 413
    with closing(main.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
    assert api.get("/projects").status_code == 401


def test_signup_session_failure_rolls_back_account(api, monkeypatch):
    def fail(db, account_id):
        raise RuntimeError("session failed")

    monkeypatch.setattr(auth, "create_session", fail)
    with pytest.raises(RuntimeError, match="session failed"):
        api.post("/auth/signup", json=dict(username="new", password="synthetic password"))
    with closing(main.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
