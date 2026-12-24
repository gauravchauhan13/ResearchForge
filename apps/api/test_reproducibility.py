import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from threading import Barrier
from zipfile import ZipFile

import pytest
from apps.api.fixture_client import signed_in_client

from apps.api import main, reproducibility
from apps.api.reproducibility import fingerprint, partitions
from apps.api.test_datasets import archive, picture
from apps.api.test_experiments import OTHER, URL, client, register


def test_canonical_order_and_partition_contents():
    data = {"seed": 2, "model": {"name": "é", "layers": [2, 3]}}
    canonical = '{"model":{"layers":[2,3],"name":"é"},"seed":2}'
    assert fingerprint(data) == hashlib.sha256(canonical.encode()).hexdigest()
    assert fingerprint(data) == fingerprint({"model": {"layers": [2, 3], "name": "é"}, "seed": 2})
    assert fingerprint(data) != fingerprint(dict(data, seed=3))
    with pytest.raises(ValueError):
        fingerprint({"rate": float("nan")})
    entries = [dict(split="train", source_label=f"{i}.txt", sha256=str(i)) for i in range(2)]

    def digest(label=b"", classes=("a", "b"), assignments=entries):
        package = archive(("0.txt", label), ("1.txt", b""))
        return partitions(package, dict(classes=classes, assignments=assignments))["train"]["sha256"]

    assert len({digest(), digest(b"0 .5 .5 1 1"), digest(classes=("b", "a")),
                digest(assignments=entries[::-1])}) == 4


def test_existing_record_without_result_and_isolation(client):
    _, _, base = register(client)
    original = client.get(URL).json()
    path = base + "/manifest"
    assert client.get(path).status_code == 404
    assert client.get(URL + "?include_manifest=true").json()[0]["manifest"] is None
    saved = client.post(path, json={}).raise_for_status().json()
    assert saved["schema_version"] == saved["revision"] == saved["project_id"] == 1
    assert saved["dataset"]["version"] == saved["local"]["dataset_sha256"]
    assert saved["split"]["seed"] == 42 and saved["specification"]["seed"] == 7
    assert saved["local"]["partitions"]["test"] == {"count": 0, "sha256": None}
    assert saved["declared"]["commit"] is None
    assert saved["reported_result"]["artifacts"] is None
    assert saved["reported_result"]["artifact_bytes_verified"] is False
    assert not saved["completeness"]["metadata_complete"]
    assert {"split.validation", "split.test", "artifacts", "environment.python", "dependencies"} <= set(
        saved["completeness"]["missing"])
    assert client.get(URL).json() == original
    assert client.post(path, json={}).status_code == 409
    assert client.get(path + "?revision=2").status_code == 404
    foreign = path.replace(URL, OTHER)
    assert client.post(foreign, json={}).status_code == 404
    assert client.get(foreign).status_code == client.get(foreign + "?download=true").status_code == 404
    assert client.get(OTHER + "?include_manifest=true").json() == []
    for bad in ({"project_id": 2}, {"split_id": 1}, {"commit": "invalid"}, {"dependencies": {"torch": ""}},
                {"model_configuration": []}, {"repository": "https://user:secret@example.org"},
                {"hardware": " "}, {"artifact_bytes_verified": True}):
        assert client.post(path, json=bad).status_code == 422


def test_metadata_rejections_do_not_echo_values_or_create_snapshots(client):
    _, _, base = register(client)
    path = base + "/manifest"
    headers = {"content-type": "application/json"}
    for body in (
        '{"model_configuration":{"value":1e999}}',
        '{"model_configuration":{"value":NaN}}',
        '{"model_configuration":{"nested":{"value":2}}}',
        '{"dependencies":{"lib":"1"," lib ":"2"}}',
        '{"architecture":"a","architecture":"b"}',
        '{"repository":"https://user:private-value@example.org"}',
        '{"execution_reference":"https://example.org/run?token=private-value"}',
        '{"execution_reference":"https://user:private-value@example.org/run"}',
    ):
        response = client.post(path, content=body, headers=headers)
        assert response.status_code == 422 and "private-value" not in response.text
    chunks = iter([b" " * reproducibility.MAX_METADATA_BYTES, b"{}"])
    assert client.post(path, content=chunks, headers=headers).status_code == 413
    assert client.get(path).status_code == 404


def test_concurrent_duplicates_and_distinct_revisions(client):
    _, _, base = register(client)
    path = base + "/manifest"
    barrier = Barrier(4, timeout=10)

    def submit(hardware):
        barrier.wait()
        return client.post(path, json={"hardware": hardware})

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(submit, ["same"] * 4))
        assert sorted(r.status_code for r in responses) == [201, 409, 409, 409]
        distinct = [r.raise_for_status().json() for r in pool.map(submit, ["a", "b", "c", "d"])]
    assert sorted(item["revision"] for item in distinct) == [2, 3, 4, 5]
    for item in distinct:
        assert client.get(path, params={"revision": item["revision"]}).json() == item
    assert client.get(path + "?revision=1").json()["declared"]["hardware"] == "same"


def test_writer_contention_and_dataset_lock(client, monkeypatch):
    _, _, base = register(client)
    path = base + "/manifest"
    connect = main.connect

    def immediate():
        db = connect()
        db.execute("PRAGMA busy_timeout=0")
        return db

    monkeypatch.setattr(main, "connect", immediate)
    with closing(immediate()) as writer:
        writer.execute("BEGIN IMMEDIATE")
        busy = client.post(path, json={})
        assert busy.status_code == 503 and busy.headers["retry-after"] == "1"
    original = reproducibility.build_manifest

    def check_lock(*args):
        with closing(immediate()) as writer, pytest.raises(sqlite3.OperationalError, match="locked"):
            writer.execute("UPDATE datasets SET archive=?", (b"changed",))
        return original(*args)

    monkeypatch.setattr(reproducibility, "build_manifest", check_lock)
    assert client.post(path, json={}).raise_for_status().json()["revision"] == 1


def test_migration_and_isolation_with_same_dataset_in_two_projects(client):
    body, _, base = register(client)
    original = client.get(URL).json()
    with closing(main.connect()) as db, db:
        # Recreate the pre-migration layout in the disposable fixture only.
        db.execute("DROP TABLE experiment_manifests")
        package = db.execute("SELECT archive FROM datasets").fetchone()["archive"]
    main.migrate_projects()
    assert client.get(URL).json() == original
    dataset = client.post("/projects/2/datasets", files={"file": ("road.zip", package)}).raise_for_status().json()
    assert dataset["version"] == original[0]["specification"]["dataset_sha256"]
    split = client.post("/projects/2/splits", json=dict(version=dataset["version"], seed=42,
                        train=1, validation=0, test=0)).raise_for_status().json()
    assert client.post(OTHER, json=body).status_code == 404
    item = client.post(OTHER, json=dict(body, split_id=split["id"])).raise_for_status().json()
    other = f"{OTHER}/{item['specification']['experiment_id']}/manifest"
    own = client.post(base + "/manifest", json={"hardware": "original"}).raise_for_status().json()
    second = client.post(other, json={"hardware": "other"}).raise_for_status().json()
    assert second["project_id"] == 2 and second["dataset"]["id"] != own["dataset"]["id"]
    assert second["local"] == own["local"]
    foreign = other.replace(OTHER, URL)
    assert client.get(foreign + "?revision=1&download=true").status_code == 404
    assert client.post(foreign, json={}).status_code == 404
    assert client.get(URL + "?include_manifest=true").json()[0]["manifest"] == own


def test_new_content_and_registered_commit(client):
    body, _, base = register(client)
    first = client.post(base + "/manifest", json={}).raise_for_status().json()
    package = archive(("road/a.png", picture("green")))
    dataset = client.post("/projects/1/datasets", files={"file": ("road.zip", package)}).raise_for_status().json()
    split = client.post("/projects/1/splits", json=dict(version=dataset["version"], seed=42,
                        train=1, validation=0, test=0)).raise_for_status().json()
    body.update(split_id=split["id"], code_version="abcdef1")
    spec = client.post(URL, json=body).raise_for_status().json()["specification"]
    path = f"{URL}/{spec['experiment_id']}/manifest"
    assert client.post(path, json={"commit": "0" * 40}).status_code == 409
    updated = client.post(path, json={}).raise_for_status().json()
    assert updated["declared"]["commit"] is None
    assert updated["local"]["dataset_sha256"] == hashlib.sha256(package).hexdigest()
    assert updated["local"]["dataset_sha256"] != first["local"]["dataset_sha256"]
    assert updated["local"]["partitions"]["train"] != first["local"]["partitions"]["train"]
    declared = client.post(path, json={"commit": "abcdef1" + "0" * 33}).raise_for_status().json()
    assert updated["local"]["configuration_sha256"] != declared["local"]["configuration_sha256"]
    assert updated["local"]["split_sha256"] == declared["local"]["split_sha256"]


def test_snapshot_history_export_and_reported_provenance(client):
    _, result, base = register(client, "detection", True)
    path = base + "/manifest"
    first = client.post(path, json={}).raise_for_status().json()
    client.post(base + "/status", json={"status": "running"}).raise_for_status()
    client.post(base + "/result", json=result).raise_for_status()
    client.post(base + "/status", json={"status": "completed"}).raise_for_status()
    assert client.get(path).json() == first
    meta = dict(commit="a" * 40, repository="https://example.org/repo", architecture="Fixture",
                model_configuration={"layers": 3}, hardware="test CPU", dependencies={"demo": "1.2"},
                execution_reference="fixture-run")
    second = client.post(path, json=meta).raise_for_status().json()
    assert second["revision"] == 2 and second["status"] == "completed"
    assert second["declared"] == meta
    assert second["completeness"] == {"metadata_complete": True, "missing": []}
    assert second["reported_result"]["artifacts"] == result["artifacts"]
    assert second["reported_result"]["environment"] == result["environment"]
    assert second["reported_result"]["artifact_bytes_verified"] is False
    assert second["local"]["configuration_sha256"] != first["local"]["configuration_sha256"]
    assert second["local"]["partitions"] == first["local"]["partitions"]
    assert all(v["count"] and len(v["sha256"]) == 64 for v in second["local"]["partitions"].values())
    with signed_in_client(main.app) as restarted:
        assert restarted.get(URL + "?include_manifest=true").json()[0]["manifest"] == second
        assert restarted.get(path).json() == second
        export = restarted.get(path + "?revision=1&download=true")
        assert export.headers["content-type"] == "application/json"
        assert export.headers["content-disposition"] == (
            f'attachment; filename="reproducibility-{result["experiment_id"]}-r1.json"')
        assert export.json() == first
        with ZipFile(BytesIO(restarted.get(base + "/bundle").content)) as bundle:
            assert "manifest.json" in bundle.namelist()


@pytest.mark.parametrize("damage", ["archive", "assignment", "settings", "identity", "result", "summary"])
def test_reject_changed_inputs_without_rewriting_history(client, damage):
    _, result, base = register(client, "detection", True)
    path = base + "/manifest"
    first = client.post(path, json={}).raise_for_status().json()
    with closing(main.connect()) as db, db:
        if damage == "archive":
            db.execute("UPDATE datasets SET archive=?", (b"changed",))
        elif damage == "summary":
            db.execute("UPDATE datasets SET summary_json='[]'")
        elif damage == "assignment":
            db.execute("UPDATE dataset_splits SET manifest=json_set(manifest,'$.assignments[0].split','other')")
        elif damage == "settings":
            db.execute("UPDATE dataset_splits SET settings=json_set(settings,'$.seed',17)")
        elif damage == "identity":
            db.execute("UPDATE experiments SET specification=json_set(specification,'$.split_id',99)")
        else:
            db.execute("UPDATE experiments SET result=?", (json.dumps(dict(result, split_id=99)),))
    assert client.post(path, json={"hardware": "CPU"}).status_code == 409
    assert client.get(path).json() == first
