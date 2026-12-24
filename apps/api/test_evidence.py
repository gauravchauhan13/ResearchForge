import hashlib
import json
import subprocess
import sys
from contextlib import closing
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from apps.api import artifacts, main, validate_evidence as offline
from apps.api.test_artifacts import DATA, revision, submit
from apps.api.test_experiments import OTHER, URL, client, register


def files(data):
    with ZipFile(BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def pack(entries, compression=0):
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression) as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def edit(data, name, change):
    parts = files(data)
    value = json.loads(parts[name])
    change(value)
    parts[name] = offline.encode(value)
    if name != offline.INDEX:
        parts[offline.INDEX] = offline.encode(offline.checksum_index(parts))
    return pack(parts.items())


@pytest.fixture
def exported(client, revision):
    submit(client, revision, DATA + b"x").raise_for_status()
    submit(client, revision).raise_for_status()
    submit(client, revision, b"{}", 1).raise_for_status()
    return client.get(revision.replace("verifications", "evidence-bundle")).raise_for_status().content


def test_complete_bundle(client, revision, exported):
    info = offline.validate(exported)
    parts = files(exported)
    assert set(parts) == {*offline.PAYLOADS, "checksums.json"}
    assert DATA not in exported
    index = json.loads(parts["checksums.json"])
    assert set(index) == set(offline.PAYLOADS)
    for name in index:
        assert index[name] == {"sha256": hashlib.sha256(parts[name]).hexdigest(), "size_bytes": len(parts[name])}
    assert info["attempt_count"] == 3 and info["highest_verification_id"] == 3
    assert info["manifest_sha256"] == index["manifest.json"]["sha256"]
    evidence = json.loads(parts["artifact-verifications.json"])
    assert evidence == client.get(revision).json()
    assert [r["outcome"] for r in evidence["history"]] == ["matched", "matched", "mismatch"]
    assert len(evidence["summary"]) == 2
    assert json.loads(parts["reported-result.json"])["metrics"] == {"accuracy": 0.8}
    assert info["result_state"] == "captured"


def test_history_and_legacy_snapshot_never_use_live_result(client):
    _, result, base = register(client)
    old = client.post(base + "/manifest", json={}).raise_for_status().json()
    client.post(base + "/result", json=result).raise_for_status()
    client.post(base + "/manifest", json={}).raise_for_status()
    with closing(main.connect()) as db, db:
        db.execute("""UPDATE experiment_manifests SET payload=json_remove(payload,'$.reported_result.metrics')
                      WHERE revision=2""")
    url = base + "/evidence-bundle?revision="
    first = client.get(url + "1").raise_for_status()
    assert json.loads(files(first.content)["manifest.json"]) == old
    assert offline.validate(first.content)["result_state"] == "not_imported"
    second = client.get(url + "2").raise_for_status()
    assert offline.validate(second.content)["result_state"] == "metrics_not_captured"
    for response in (first, second):
        assert json.loads(files(response.content)["reported-result.json"])["metrics"] is None
    new = client.post(base + "/manifest", json={}).raise_for_status().json()
    assert new["revision"] == 3 and new["reported_result"]["metrics"] == result["metrics"]
    assert client.get(base + "/manifest?revision=1").json() == old
    assert client.get(base + "/bundle").status_code == 409  # Existing completion requirement.


def test_scoped_read_only_export(client, revision, exported):
    path = revision.replace("verifications", "evidence-bundle")
    before = Path(main.DATABASE).read_bytes()
    response = client.get(path)
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].endswith('-r1.zip"')
    assert client.get(path.replace(URL, OTHER)).status_code == 404
    assert client.get(path.replace("revision=1", "revision=2")).status_code == 404
    assert client.get(path.split("?")[0]).status_code == 422
    assert client.get(path.replace("revision=1", "revision=0")).status_code == 422
    assert Path(main.DATABASE).read_bytes() == before
    assert files(response.content)["manifest.json"] == files(exported)["manifest.json"]


def test_snapshot_isolation_during_new_attempt(client, revision, monkeypatch):
    with closing(main.connect()) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    initial = submit(client, revision, b"wrong").raise_for_status().json()
    scope = 1, initial["experiment_id"], 1
    item, fingerprint = artifacts.target(main.connect, scope, 0)
    original = artifacts.declarations

    def interleave(db, key):
        result = original(db, key)
        if db.execute("PRAGMA query_only").fetchone()[0]:
            assert db.in_transaction
            # A separate connection commits after the snapshot read, before history is read.
            artifacts.save(main.connect, scope, item, fingerprint, (len(DATA), item["declared_sha256"], 201, None))
        return result

    url = revision.replace("verifications", "evidence-bundle")
    with monkeypatch.context() as m:
        m.setattr(artifacts, "declarations", interleave)
        first = client.get(url).raise_for_status().content
    second = client.get(url).raise_for_status().content
    assert offline.validate(first)["attempt_count"] == 1
    assert offline.validate(second)["attempt_count"] == 2
    assert files(first)["manifest.json"] == files(second)["manifest.json"]
    assert json.loads(files(first)["artifact-verifications.json"])["history"] == [initial]


def test_invalid_stored_attempt_blocks_export(client, revision, exported):
    with closing(main.connect()) as db, db:
        db.execute("""UPDATE artifact_verifications SET payload=json_set(payload,'$.outcome','matched')
                      WHERE id=1""")
    assert client.get(revision.replace("verifications", "evidence-bundle")).status_code == 409


def test_missing_fields_must_agree_even_without_attempts(client, revision):
    data = client.get(revision.replace("verifications", "evidence-bundle")).raise_for_status().content
    altered = edit(data, "manifest.json", lambda m: m["completeness"].update(missing=[], metadata_complete=True))
    with pytest.raises(offline.Invalid, match="Missing fields"):
        offline.validate(altered)


@pytest.mark.parametrize("text", [
    r"C:\Users\person\private.pt", "/home/person/weights", "api_key=private-value",
    "Bearer private-value", "https://user:private-value@example.org",
    "https://user:private%20value@example.org", "[/home/person/weights]",
])
def test_unsafe_export_refused_without_rewriting(client, revision, text):
    base = revision.split("/verifications")[0]
    saved = client.post(base + "/manifest", json={"hardware": text}).raise_for_status().json()
    response = client.get(base + "/evidence-bundle?revision=2")
    assert response.status_code == 409 and text not in response.text and "private-value" not in response.text
    assert client.get(base + "/manifest").json() == saved


def test_limits_never_truncate(client, revision, monkeypatch, exported):
    url = revision.replace("verifications", "evidence-bundle")
    monkeypatch.setattr(offline, "MAX_ATTEMPTS", 2)
    assert client.get(url).status_code == 413
    with pytest.raises(offline.Invalid):
        offline.validate(exported)
    monkeypatch.setattr(offline, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(offline, "MAX_TOTAL", 100)
    assert client.get(url).status_code == 413
    assert len(client.get(revision).json()["history"]) == 3


def test_actual_history_boundary(client, revision):
    submit(client, revision).raise_for_status()
    with closing(main.connect()) as db, db:
        db.executemany("""INSERT INTO artifact_verifications(project_id,experiment_id,revision,payload)
                          SELECT project_id,experiment_id,revision,payload FROM artifact_verifications WHERE id=?""",
                       [(1,)] * 499)
    url = revision.replace("verifications", "evidence-bundle")
    assert offline.validate(client.get(url).raise_for_status().content)["attempt_count"] == 500
    submit(client, revision).raise_for_status()
    assert client.get(url).status_code == 413


def test_corrupt_headers_and_unindexed_bytes(exported):
    for pos in (6, 8, 14, 18, 22, 80):
        changed = bytearray(exported)
        changed[pos] ^= 1  # flags, method, CRC, sizes, then actual payload
        with pytest.raises(offline.Invalid):
            offline.validate(bytes(changed))
    for data in (b"extra" + exported, exported + b"extra"):
        with pytest.raises(offline.Invalid):
            offline.validate(data)
    entries = list(files(exported).items())
    for mode in (0o120777 << 16, 0x10):
        special = ZipInfo(entries[0][0])
        special.external_attr = mode
        with pytest.raises(offline.Invalid):
            offline.validate(pack([(special, entries[0][1]), *entries[1:]]))


def test_actual_combined_size_limit():
    entries = [(name, b"x" * (1024**2 if i < 2 else 1))
               for i, name in enumerate((*offline.PAYLOADS, offline.INDEX))]
    data = pack(entries)
    assert len(data) < offline.MAX_ZIP
    with pytest.raises(offline.Invalid, match="expansion limit"):
        offline.validate(data)


def test_declaration_limit(client):
    _, result, base = register(client)
    result["artifacts"] = [dict(result["artifacts"][0], name=f"{i}.pt") for i in range(32)]
    client.post(base + "/result", json=result).raise_for_status()
    client.post(base + "/manifest", json={}).raise_for_status()
    url = base + "/evidence-bundle?revision=1"
    assert offline.validate(client.get(url).raise_for_status().content)["attempt_count"] == 0
    with closing(main.connect()) as db, db:
        db.execute("""UPDATE experiment_manifests SET payload=json_insert(payload,
                      '$.reported_result.artifacts[#]',json_object('name','extra.pt'))""")
    assert client.get(url).status_code == 409


@pytest.mark.parametrize("bad", [b"{", b'"\xff"', b'{"a":1,"a":1}', b"NaN", b"1e999",
                                  b"[" * 2000 + b"]" * 2000])
def test_invalid_json_with_fresh_index(exported, bad):
    parts = files(exported)
    parts["manifest.json"] = bad
    parts[offline.INDEX] = offline.encode(offline.checksum_index(parts))
    with pytest.raises(offline.Invalid):
        offline.validate(pack(parts.items()))


def test_contradictory_snapshot_with_updated_fingerprints(client, revision):
    data = client.get(revision.replace("verifications", "evidence-bundle")).raise_for_status().content
    for mutate in (
        lambda m: m["split"]["classes"].append("road"),
        lambda m: m["local"]["partitions"]["train"].update(count=513),
        lambda m: m["reported_result"].update(imported_at="2099-01-01T00:00:00+00:00"),
    ):
        parts = files(data)
        manifest = json.loads(parts["manifest.json"])
        mutate(manifest)
        info = json.loads(parts["bundle.json"])
        parts["manifest.json"] = offline.encode(manifest)
        info["manifest_sha256"] = hashlib.sha256(parts["manifest.json"]).hexdigest()
        parts["bundle.json"] = offline.encode(info)
        parts["reported-result.json"] = offline.encode(offline.reported(manifest))
        parts[offline.INDEX] = offline.encode(offline.checksum_index(parts))
        with pytest.raises(offline.Invalid):
            offline.validate(pack(parts.items()))


def test_reject_bad_zip_layout_and_resources(exported):
    entries = list(files(exported).items())
    with pytest.warns(UserWarning, match="Duplicate"):
        duplicated = pack(entries[:-1] + [entries[0]])
    for bad in (duplicated, pack(entries[:-1]), pack(entries + [("data.pt", b"bytes")]),
                pack(entries[:-1] + [("../checksums.json", b"{}")]), exported[:-12], b"bad zip",
                pack(entries, ZIP_DEFLATED), b"x" * (offline.MAX_ZIP + 1),
                pack(entries[:-1] + [("checksums.json", b"x" * (offline.MAX_FILE + 1))])):
        with pytest.raises(offline.Invalid):
            offline.validate(bad)


@pytest.mark.parametrize("name,change", [
    ("checksums.json", lambda d: d.pop("manifest.json")),
    ("checksums.json", lambda d: d["manifest.json"].update(size_bytes=1)),
    ("bundle.json", lambda d: d.update(schema_version=99)),
    ("bundle.json", lambda d: d.update(project_id=2)),
    ("bundle.json", lambda d: d.update(attempt_count=1)),
    ("bundle.json", lambda d: d.update(exported_at="2000-01-01T00:00:00+00:00")),
    ("artifact-verifications.json", lambda d: d["history"][0].update(verified_at="2099-01-01T00:00:00+00:00")),
    ("artifact-verifications.json", lambda d: d["history"][1].update(verification_id=3)),
    ("artifact-verifications.json", lambda d: d["history"].reverse()),
    ("manifest.json", lambda d: d.update(experiment_id="invalid")),
    ("manifest.json", lambda d: d["specification"].update(seed=123)),
    ("reported-result.json", lambda d: d["metrics"].update(accuracy=0.1)),
    ("artifact-verifications.json", lambda d: d["history"][0].update(manifest_revision=5)),
    ("artifact-verifications.json", lambda d: d["history"][0].update(artifact_index=0)),
    ("artifact-verifications.json", lambda d: d["history"][0].update(outcome="mismatch")),
    ("artifact-verifications.json", lambda d: d["summary"][0].update(outcome="unverified")),
])
def test_inconsistent_payload_with_recomputed_index(exported, name, change):
    with pytest.raises(offline.Invalid):
        offline.validate(edit(exported, name, change))


def test_offline_exit_codes_without_site_packages(tmp_path, exported):
    def validate(path):
        return subprocess.run([sys.executable, "-I", "-S", offline.__file__, str(path), "--json"],
                              cwd=tmp_path, capture_output=True, text=True, timeout=10)

    path = tmp_path / "evidence.zip"
    assert validate(path).returncode == 2
    path.write_bytes(exported)
    valid = validate(path)
    assert valid.returncode == 0 and json.loads(valid.stdout)["consistent"]
    parts = files(exported)
    parts["reported-result.json"] = parts["reported-result.json"].replace(b"0.8", b"0.1")
    path.write_bytes(pack(parts.items()))
    invalid = validate(path)
    assert invalid.returncode == 1 and "checksum" in json.loads(invalid.stdout)["error"]
