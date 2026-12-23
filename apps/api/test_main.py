from fastapi.testclient import TestClient
from apps.api.main import app, connect


def test_project():
    with TestClient(app) as client:
        data = {"name": "RoadGuard", "goal": "Detect road damage on a phone"}
        response = client.post("/projects", json=data)
        assert response.status_code == 201
        key = response.json()["id"]
        try:
            assert dict(data, id=key) in client.get("/projects").json()
        finally:
            with connect() as db:
                db.execute("DELETE FROM projects WHERE id=?", (key,))


def test_blank_goal():
    with TestClient(app) as client:
        assert client.post("/projects", json={"name":"Demo","goal":"  "}).status_code == 422
