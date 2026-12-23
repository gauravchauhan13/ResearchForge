import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api import main
from apps.api.test_datasets import archive, picture


URL = "/projects/1/experiments"
OTHER = "/projects/2/experiments"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "researchforge.db")
    with TestClient(main.app) as api:
        for name in ("Road", "Other"):
            api.post("/projects", json={"name": name, "goal": "Inspect", "target_device": "CPU"}).raise_for_status()
        yield api


def register(client, kind="classification"):
    entries = [("road/a.png", picture())] if kind == "classification" else [
        ("classes.txt", b"crack"), ("images/a.png", picture()), ("labels/a.txt", b"0 .5 .5 1 1")]
    dataset = client.post("/projects/1/datasets", data={"dataset_type": kind},
                          files={"file": ("road.zip", archive(*entries))}).raise_for_status().json()
    split = client.post("/projects/1/splits", json={"version": dataset["version"], "seed": 42,
                        "train": 1, "validation": 0, "test": 0}).raise_for_status().json()
    body = {"split_id": split["id"], "model_name": "Demo", "seed": 7, "objective": "Test baseline",
            "training_parameters": {"epochs": 3, "batch_size": 8, "learning_rate": 0.001, "optimizer": "Adam"},
            "code_version": "notebook-v2"}
    item = client.post(URL, json=body).raise_for_status().json()
    spec = item["specification"]
    assert spec == dict(body, task_type=kind, dataset_sha256=dataset["version"], experiment_id=spec["experiment_id"])
    result = json.loads((Path(__file__).parents[2] / "examples/synthetic-result.json").read_text())
    for key in ("experiment_id", "dataset_sha256", "split_id", "task_type", "code_version"):
        result[key] = spec[key]
    if kind == "classification":
        result["metrics"] = {"accuracy": 0.8}
    return body, result, f"{URL}/{spec['experiment_id']}"


@pytest.mark.parametrize("kind", ["classification", "detection"])
def test_result_and_status_are_independent_and_persistent(client, kind):
    _, result, url = register(client, kind)
    assert client.post(url + "/status", json={"status": "completed"}).status_code == 409
    client.post(url + "/status", json={"status": "running"}).raise_for_status()
    saved = client.post(url + "/result", json=result).raise_for_status().json()
    assert saved["status"] == "running" and saved["result"] == result and saved["imported_at"]
    assert client.post(url + "/result", json=result).status_code == 409
    final = client.post(url + "/status", json={"status": "completed"}).raise_for_status().json()
    assert [e["status"] for e in final["history"]] == ["proposed", "running", "completed"]
    assert all(e["at"] for e in final["history"])
    assert final["result"] == result
    with TestClient(main.app) as reopened:
        assert reopened.get(URL).json() == [final]


def test_reject_mismatches_and_invalid_results(client):
    _, result, url = register(client)
    for changes in [{"experiment_id": "00000000-0000-4000-8000-000000000000"}, {"split_id": 99},
                    {"dataset_sha256": "f"*64}, {"code_version": "wrong"},
                    {"task_type": "detection", "metrics": {"map50": 0.5}}]:
        assert client.post(url + "/result", json={**result, **changes}).status_code == 409
    for changes in [{"metrics": {"accuracy": 1.1}}, {"metrics": {"accuracy": True}},
                    {"metrics": {"map50": 0.8}}, {"environment": {}},
                    {"artifacts": [{"name": "weights.pt", "sha256": "bad"}]}]:
        assert client.post(url + "/result", json={**result, **changes}).status_code == 422
    assert client.get(URL).json()[0]["result"] is None


def test_project_isolation(client):
    spec, result, url = register(client)
    assert client.post(OTHER, json=spec).status_code == 404
    assert client.get(OTHER).json() == []
    foreign = url.replace(URL, OTHER)
    assert client.post(foreign + "/result", json=result).status_code == 404
    assert client.post(foreign + "/status", json={"status": "failed"}).status_code == 404
    assert client.get(URL).json()[0]["status"] == "proposed"
    assert client.post(url + "/status", json={"status": "failed"}).json()["status"] == "failed"
