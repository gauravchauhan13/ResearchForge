import pytest
from fastapi.testclient import TestClient
from apps.api.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with TestClient(app) as test_client:
        yield test_client


def test_project(client):
    data = {"name": "RoadGuard", "goal": "Detect road damage on a phone"}
    response = client.post("/projects", json=data)
    assert response.status_code == 201
    key = response.json()["id"]
    assert dict(data, id=key) in client.get("/projects").json()


def test_blank_goal(client):
    assert client.post("/projects", json={"name":"Demo","goal":"  "}).status_code == 422


def test_get_project_by_id(client):
    for name in ("RoadGuard", "TreeMap"):
        data = {"name": name, "goal": f"Evaluate {name}"}
        created = client.post("/projects", json=data)
        assert created.status_code == 201
        project_id = created.json()["id"]
        response = client.get(f"/projects/{project_id}")
        assert response.status_code == 200
        assert response.json() == dict(data, id=project_id)


@pytest.mark.parametrize("project_id", [42, 2**63])
def test_missing_project(client, project_id):
    response = client.get(f"/projects/{project_id}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Project not found"}
