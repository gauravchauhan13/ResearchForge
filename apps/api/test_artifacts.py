import asyncio
import hashlib
import json
import pickle
import sqlite3
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from threading import Barrier, BoundedSemaphore
from uuid import UUID

import pytest
from apps.api.fixture_client import signed_in_client
from starlette.requests import ClientDisconnect, Request

from apps.api import artifacts, main
from apps.api.test_datasets import archive, picture
from apps.api.test_experiments import OTHER, URL, client, register


DATA = b"synthetic binary fixture\x00\xff"
HASH = hashlib.sha256(DATA).hexdigest()
HEADERS = {"content-type": "application/octet-stream"}


@pytest.fixture
def revision(client):
    _, result, base = register(client)
    result["artifacts"] = [
        {"name": "best.pt", "sha256": HASH, "size_bytes": len(DATA)},
        {"name": "metrics.json", "sha256": hashlib.sha256(b"{}").hexdigest()},
    ]
    client.post(base + "/result", json=result).raise_for_status()
    client.post(base + "/manifest", json={}).raise_for_status()
    return base + "/verifications?revision=1"


def submit(client, path, data=DATA, index=0, **headers):
    return client.post(f"{path}&artifact_index={index}", content=data, headers={**HEADERS, **headers})


def test_comparison_history_export_and_restart(client, revision):
    base = revision.split("/verifications")[0]
    original = client.get(base + "/manifest").content
    registry = client.get(URL).json()
    assert [a["outcome"] for a in client.get(revision).json()["summary"]] == ["unverified"] * 2
    bad = submit(client, revision, DATA[:-1] + b"x").raise_for_status().json()
    assert bad["outcome"] == "mismatch" and bad["computed_sha256"] != HASH
    good = submit(client, revision).raise_for_status().json()
    assert good["outcome"] == "matched" and good["computed_sha256"] == good["declared_sha256"] == HASH
    assert good["observed_size_bytes"] == good["declared_size_bytes"] == len(DATA)
    assert good["schema_version"] == good["manifest_revision"] == good["project_id"] == 1
    assert good["experiment_id"] == base.split("/")[-1] and good["name"] == "best.pt"
    assert datetime.fromisoformat(good["verified_at"]).utcoffset() == timedelta(0)
    assert good["method"] == "sha256-stream-v1" and good["failure"] is None
    assert client.get(revision).json()["summary"][1]["outcome"] == "unverified"
    second = submit(client, revision, b"{}", 1).raise_for_status().json()
    assert second["outcome"] == "matched" and second["declared_size_bytes"] is None
    assert client.get(URL).json() == registry
    assert client.get(base + "/manifest").content == original
    client.post(base + "/manifest", json={"hardware": "other"}).raise_for_status()
    later = revision.replace("revision=1", "revision=2")
    assert client.get(later).json()["history"] == []
    with signed_in_client(main.app) as restarted:
        history = restarted.get(revision + "&download=true")
        assert history.json()["history"] == [second, good, bad]
        assert history.json()["summary"][0]["latest_verification_id"] == good["verification_id"]
        query = f"&verification_id={bad['verification_id']}"
        exported = restarted.get(revision + query + "&download=true")
        assert exported.headers["content-type"] == "application/json"
        assert exported.headers["content-disposition"].startswith('attachment; filename="evidence-')
        assert exported.json() == bad == restarted.get(revision + query).json()
        assert restarted.get(later + query).status_code == 404
        assert restarted.get(base + "/manifest?revision=1").content == original


def test_scope_and_references(client, revision):
    saved = submit(client, revision).raise_for_status().json()
    for path in (revision.replace(URL, OTHER), revision.replace("revision=1", "revision=99"),
                 URL + "/00000000-0000-4000-8000-000000000000/verifications?revision=1"):
        assert submit(client, path).status_code == 404
        assert client.get(path).status_code == 404
        assert client.get(path + f"&verification_id={saved['verification_id']}&download=true").status_code == 404
    assert submit(client, revision, index=2).status_code == 404
    assert submit(client, revision, index=-1).status_code == 422
    assert client.get(revision.replace("revision=1", "revision=0")).status_code == 422
    assert client.get(revision + "&verification_id=999").status_code == 404
    assert client.get(revision).json()["history"] == [saved]


def test_no_declarations_before_import(client):
    _, result, base = register(client)
    client.post(base + "/manifest", json={}).raise_for_status()
    path = base + "/verifications?revision=1"
    assert client.get(path).json()["summary"] == []
    assert submit(client, path).status_code == 404
    del result["artifacts"][0]["sha256"]
    assert client.post(base + "/result", json=result).status_code == 422


def change_checksum(value):
    with closing(main.connect()) as db, db:
        db.execute("""UPDATE experiment_manifests SET payload=json_set(payload,
                      '$.reported_result.artifacts[0].sha256', ?)""", (value,))


def test_incomplete_and_malformed_historical_declarations(client, revision):
    for value in ("not-a-hash", HASH.upper(), HASH + " ", 123):
        change_checksum(value)
        assert submit(client, revision).status_code == 409
    change_checksum(None)
    assert client.get(revision).json()["summary"][0]["outcome"] == "missing_checksum"
    record = submit(client, revision).raise_for_status().json()
    assert record["outcome"] == "missing_checksum" and record["declared_sha256"] is None
    assert record["computed_sha256"] == HASH


def test_resource_limits_and_invalid_requests(client, revision, monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_BYTES", len(DATA))
    assert submit(client, revision, DATA + b"x").status_code == 413
    assert submit(client, revision, DATA + b"x", **{"content-length": str(len(DATA))}).status_code == 413
    assert submit(client, revision, **{"x-artifact-size": "1"}).status_code == 400
    assert submit(client, revision, **{"content-encoding": "gzip"}).status_code == 415
    assert client.post(revision + "&artifact_index=0", json={"url": "https://example.org"}).status_code == 415
    assert client.post(revision + "&artifact_index=0", files={"file": ("a.pt", DATA)}).status_code == 415
    assert client.get(revision).json()["history"] == []
    assert submit(client, revision).status_code == 201
    assert submit(client, revision, b"").status_code == 422
    assert submit(client, revision, b"a", **{"content-length": str(len(DATA))}).status_code == 400
    state = client.get(revision).json()
    assert state["summary"][0]["outcome"] == "unavailable"
    assert [v["observed_size_bytes"] for v in state["history"]] == [1, 0, len(DATA)]
    assert all(r["computed_sha256"] is None and r["failure"] for r in state["history"][:2])


def test_streaming_without_files_or_deserialization(client, revision, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Artifact body was spooled, buffered or deserialized")

    directory = tmp_path / "uploads"
    directory.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(directory))
    for module, key in ((pickle, "load"), (pickle, "loads"), (tempfile, "SpooledTemporaryFile"),
                        (Request, "body"), (Request, "form")):
        monkeypatch.setattr(module, key, forbidden)
    monkeypatch.setattr(artifacts, "CHUNK", 3)
    assert submit(client, revision).json()["computed_sha256"] == HASH

    async def interrupted(self):
        yield DATA[:4]
        raise ClientDisconnect()

    monkeypatch.setattr(Request, "stream", interrupted)
    response = submit(client, revision)
    assert response.status_code == 400
    record = response.json()["evidence"]
    assert record["outcome"] == "unavailable" and record["computed_sha256"] is None
    assert record["observed_size_bytes"] == 4
    assert not list(directory.iterdir())
    with closing(main.connect()) as db:
        assert all(DATA not in row[0].encode() for row in db.execute("SELECT payload FROM artifact_verifications"))


def test_timeout_releases_capacity_and_discards_partial_digest(client, revision, monkeypatch):
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(artifacts, "SLOTS", slots)
    with slots:
        assert submit(client, revision).status_code == 429

    async def stalled(self):
        yield DATA[:3]
        await asyncio.sleep(1)

    with monkeypatch.context() as m:
        m.setattr(artifacts, "UPLOAD_SECONDS", 0.02)
        m.setattr(Request, "stream", stalled)
        response = submit(client, revision)
    assert response.status_code == 408
    entry = response.json()["evidence"]
    assert entry["observed_size_bytes"] == 3 and entry["computed_sha256"] is None
    assert entry["outcome"] == "unavailable"
    assert submit(client, revision).json()["outcome"] == "matched"
    assert client.get(revision).json()["history"][1] == entry


def test_recheck_after_streaming_without_write_lock(client, revision, monkeypatch):
    original = artifacts.measure

    async def change_during_upload(request):
        measurement = await original(request)
        change_checksum("f" * 64)
        return measurement

    monkeypatch.setattr(artifacts, "measure", change_during_upload)
    assert submit(client, revision).status_code == 409
    assert client.get(revision).json()["history"] == []


def test_concurrent_attempts_and_contention(client, revision, monkeypatch):
    barrier = Barrier(4, timeout=10)

    def send(i):
        barrier.wait()
        return submit(client, revision, DATA if i % 2 else b"other").raise_for_status().json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(send, range(4)))
    history = client.get(revision).json()["history"]
    assert len({r["verification_id"] for r in records}) == 4
    assert sorted(records, key=lambda r: -r["verification_id"]) == history
    assert sum(r["outcome"] == "matched" for r in history) == 2
    connect = main.connect

    def immediate():
        db = connect()
        db.execute("PRAGMA busy_timeout=0")
        return db

    monkeypatch.setattr(main, "connect", immediate)
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        assert submit(client, revision).status_code == 503
    assert client.get(revision).json()["history"] == history


def test_real_upload_boundary_and_large_transport_chunks(client, revision, monkeypatch):
    limit = 8 * 1024**2
    assert artifacts.MAX_BYTES == limit
    block = bytes(range(256)) * 1024
    expected = hashlib.sha256(block * 32).hexdigest()
    change_checksum(expected)
    sizes = []
    sha256 = hashlib.sha256

    class TrackedDigest:
        def __init__(self):
            self.digest = sha256()

        def update(self, data):
            sizes.append(len(data))
            self.digest.update(data)

        def hexdigest(self):
            return self.digest.hexdigest()

    # Only instrument the streaming hasher, leaving canonical JSON hashes alone.
    monkeypatch.setattr(artifacts, "hashlib", type("Hashes", (), {"sha256": TrackedDigest}))
    extra = False

    async def large_chunks(self):
        for _ in range(32):
            yield block
        if extra:
            yield b"x"

    monkeypatch.setattr(Request, "stream", large_chunks)
    headers = {"content-length": str(limit)}
    record = submit(client, revision, **headers).raise_for_status().json()
    assert record["outcome"] == "matched" and record["computed_sha256"] == expected
    assert record["observed_size_bytes"] == limit and record["declared_size_bytes"] == len(DATA)
    assert sum(sizes) == limit and max(sizes) <= 65536
    extra = True
    assert submit(client, revision, **headers).status_code == 413
    assert client.get(revision).json()["history"] == [record]


def test_invalid_transfer_headers(client, revision):
    url = revision + "&artifact_index=0"
    for extra, status in [
        ([("content-type", "text/plain")], 415),
        ([("content-encoding", "identity"), ("content-encoding", "gzip")], 415),
        ([("transfer-encoding", "chunked")], 400),
        ([("x-artifact-size", str(len(DATA))), ("x-artifact-size", "0")], 400),
    ]:
        response = client.post(url, headers=[*HEADERS.items(), *extra], content=DATA)
        assert response.status_code == status and "synthetic binary" not in response.text
    for length in ("-1", "+1", "1.5", "1,1", "9" * 19):
        assert submit(client, revision, **{"content-length": length}).status_code == 400
    assert submit(client, revision, **{"content-length": "9" * 18}).status_code == 413
    assert submit(client, revision, iter([DATA])).status_code == 411
    assert client.get(revision).json()["history"] == []
    response = submit(client, revision, iter([DATA]), **{"x-artifact-size": str(len(DATA))})
    assert response.json()["outcome"] == "matched"


def test_buffered_stream_deadline(client, revision, monkeypatch):
    async def buffered(self):
        yield DATA[:1]
        # No await in this iterator. A timer callback alone cannot enforce the deadline.
        time.sleep(0.02)
        yield DATA[1:]

    monkeypatch.setattr(Request, "stream", buffered)
    monkeypatch.setattr(artifacts, "UPLOAD_SECONDS", 0.005)
    response = submit(client, revision)
    assert response.status_code == 408
    assert response.json()["evidence"]["computed_sha256"] is None


def test_cancel_during_upload_releases_slot_without_partial_evidence(client, revision, monkeypatch):
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(artifacts, "SLOTS", slots)

    async def exercise():
        started = asyncio.Event()

        async def receive():
            if not started.is_set():
                started.set()
                return {"type": "http.request", "body": DATA[:1], "more_body": True}
            await asyncio.Event().wait()

        headers = [(b"content-type", b"application/octet-stream"), (b"content-length", str(len(DATA)).encode())]
        request = Request({"type": "http", "headers": headers}, receive)
        task = asyncio.create_task(main.verify_artifact(request, 1, UUID(revision.split("/")[4]), 1, 0))
        await asyncio.wait_for(started.wait(), 3)
        assert not slots.acquire(blocking=False)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert client.get(revision).json()["history"] == []
    assert submit(client, revision).status_code == 201


def test_migration_foreign_key_and_exclusive_lock(client, revision, monkeypatch):
    manifest = revision.split("/verifications")[0] + "/manifest"
    original = client.get(manifest).json()
    with closing(main.connect()) as db, db:
        db.execute("DROP TABLE artifact_verifications")
    main.migrate_projects()
    main.migrate_projects()
    assert client.get(manifest).json() == original
    connect = main.connect

    def immediate():
        db = connect()
        db.execute("PRAGMA busy_timeout=0")
        return db

    monkeypatch.setattr(main, "connect", immediate)
    with closing(connect()) as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("""INSERT INTO artifact_verifications(project_id,experiment_id,revision,payload)
                          VALUES (2,?,1,'{}')""", (original["experiment_id"],))
        db.rollback()
        db.execute("BEGIN EXCLUSIVE")
        assert client.get(revision).status_code == 503
        assert submit(client, revision).status_code == 503
    assert client.get(revision).json()["history"] == []
    assert submit(client, revision).status_code == 201


def test_wrong_declaration_cannot_be_displayed_or_exported(client, revision):
    saved = submit(client, revision).raise_for_status().json()
    with closing(main.connect()) as db, db:
        db.execute("UPDATE artifact_verifications SET payload=json_set(payload,'$.artifact_index',1)")
    assert client.get(revision).status_code == 409
    assert client.get(revision + f"&verification_id={saved['verification_id']}&download=true").status_code == 409


def test_known_verification_id_in_another_populated_project(client, revision):
    saved = submit(client, revision).raise_for_status().json()
    source = client.get(URL).json()[0]
    dataset = client.post("/projects/2/datasets", files={"file": ("test.zip", archive(
        ("road/a.png", picture())))}).raise_for_status().json()
    split = client.post("/projects/2/splits", json=dict(version=dataset["version"], seed=42, train=1,
                        validation=0, test=0)).raise_for_status().json()
    spec = {k: source["specification"][k] for k in main.experiments.Specification.model_fields}
    spec["split_id"] = split["id"]
    other = client.post(OTHER, json=spec).raise_for_status().json()["specification"]
    base = f"{OTHER}/{other['experiment_id']}"
    result = source["result"]
    result.update({key: other[key] for key in main.experiments.IDENTITY_FIELDS})
    client.post(base + "/result", json=result).raise_for_status()
    client.post(base + "/manifest", json={}).raise_for_status()
    path = base + "/verifications?revision=1"
    second = submit(client, path, b"other").raise_for_status().json()
    assert client.get(path).json()["history"] == [second]
    assert client.get(revision).json()["history"] == [saved]
    for target, foreign in [(revision, second), (path, saved)]:
        query = f"{target}&verification_id={foreign['verification_id']}"
        assert client.get(query).status_code == client.get(query + "&download=true").status_code == 404
    assert client.get(f"{OTHER}/invalid/verifications?revision=1").status_code == 422
