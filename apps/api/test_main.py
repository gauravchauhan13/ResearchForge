import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient
from apps.api.main import app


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
