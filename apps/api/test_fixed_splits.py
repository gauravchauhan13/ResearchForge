import json
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest

from apps.api import main, validate_evidence
from apps.api.splits import fingerprint, partitions
from apps.api.test_datasets import archive, picture
from apps.api.test_experiments import URL, client, register


SPLITS = "/projects/1/splits"


def fixture(client, duplicate=False):
    files = [("classes.txt", b"road\nhole\n")]
    for i in range(6):
        files.extend([(f"images/{i}.png", picture((0 if duplicate else i, 0, 0))),
                      (f"labels/{i}.txt", b"0 .5 .5 1 1" if i else b"")])
    data = archive(*files)
    version = client.post("/projects/1/datasets", data={"dataset_type": "detection"},
                          files={"file": ("road.zip", data)}).raise_for_status().json()["version"]
    settings = dict(version=version, seed=42, train=.5, validation=.25, test=.25)
    m = client.post(SPLITS, json=settings).raise_for_status().json()
    assert m.pop("id") == 1
    m["algorithm"] = "roadguard-scene-v1"
    # Exchange equal-label images across partitions so automatic reconstruction cannot pass.
    if not duplicate:
        a, b = next((a, b) for a in m["assignments"][1:] for b in m["assignments"][1:]
                    if a["split"] != b["split"])
        a["split"], b["split"] = b["split"], a["split"]
        for entry in (a, b):
            entry["image"] = entry["source"].replace("images/", f"images/{entry['split']}/")
            entry["label"] = entry["source_label"].replace("labels/", f"labels/{entry['split']}/")
    m["assignments"].reverse()
    for part, counts in m["summary"].items():
        counts["negatives"] = int(m["assignments"][-1]["split"] == part)
    return data, m


def pins(data, m):
    return dict(dataset=m["source_sha256"], canonical_manifest=fingerprint(m), partitions=partitions(data, m))


def submit(client, m, freeze, path=SPLITS):
    return client.post(path + "/import", files={"manifest": ("manifest.json", json.dumps(m)),
                                                "freeze": ("freeze.json", json.dumps(freeze))})


def test_fixed_roundtrip(client):
    data, m = fixture(client)
    freeze = pins(data, m)
    assert submit(client, m, freeze, "/projects/2/splits").status_code == 404
    for _ in range(2):
        assert submit(client, m, freeze).raise_for_status().json() == dict(m, id=2)
    assert len(client.get(SPLITS).json()) == 2
    assert client.get("/projects/2/splits/2/export").status_code == 404
    with ZipFile(BytesIO(client.get(SPLITS + "/2/export").raise_for_status().content)) as z:
        assert json.loads(z.read("manifest.json")) == dict(m, split_id=2)
        with ZipFile(BytesIO(data)) as original:
            for e in m["assignments"]:
                assert z.read(e["label"]) == original.read(e["source_label"])

    spec = dict(split_id=2, objective="Check fixed split", model_name="yolo11n.pt", seed=42,
                training_parameters=dict(epochs=50, batch_size=8, image_size=640,
                                         learning_rate=.001, optimizer="AdamW"), code_version="demo")
    item = client.post(URL, json=spec).raise_for_status().json()
    base = URL + "/" + item["specification"]["experiment_id"]
    snap = client.post(base + "/manifest", json={}).raise_for_status().json()
    assert snap["local"]["split_sha256"] == freeze["canonical_manifest"]
    assert snap["local"]["partitions"] == freeze["partitions"]
    assert snap["split"]["format"] == "fixed-v1"
    assert snap["split"]["algorithm"] == m["algorithm"]
    with closing(main.connect()) as db, db:
        db.execute("UPDATE dataset_splits SET manifest=json_set(manifest,'$.assignments[0].image','../x') WHERE id=2")
    assert client.get(SPLITS + "/2/export").status_code == 409
    assert client.post(URL, json=spec).status_code == 409
    assert client.post(base + "/manifest", json={"hardware": "CPU"}).status_code == 409
    evidence = client.get(base + "/evidence-bundle?revision=1").raise_for_status().content
    assert validate_evidence.validate(evidence)["result_state"] == "not_imported"
    with ZipFile(BytesIO(evidence)) as z:
        assert json.loads(z.read("manifest.json")) == snap


@pytest.mark.parametrize("damage", ["missing", "repeat", "overlap", "hash", "label", "path", "classes",
                                   "summary", "partition", "manifest", "dataset", "algorithm"])
def test_fixed_rejects_invalid_import(client, damage):
    data, m = fixture(client, duplicate=damage == "overlap")
    entries = m["assignments"]
    if damage == "missing":
        entries.pop()
    elif damage == "repeat":
        entries[1] = entries[0]
    elif damage == "overlap":
        e = entries[0]
        old = m["summary"][e["split"]]
        e["split"] = "validation" if e["split"] == "train" else "train"
        for totals, delta in [(old, -1), (m["summary"][e["split"]], 1)]:
            totals["images"] += delta
            totals["boxes"] += delta
            totals["class_boxes"]["road"] += delta
            totals["class_images"]["road"] += delta
        e.update(image=f"images/{e['split']}/5.png", label=f"labels/{e['split']}/5.txt")
    elif damage == "hash":
        entries[0]["sha256"] = "0" * 64
    elif damage == "label":
        entries[0]["source_label"] = entries[-1]["source_label"]
    elif damage == "path":
        entries[0]["image"] = "../out.png"
    elif damage == "classes":
        m["classes"].reverse()
    elif damage == "summary":
        m["summary"]["test"]["boxes"] += 1
    elif damage == "algorithm":
        m["algorithm"] = "grouped-v1"
    freeze = pins(data, m)
    if damage == "partition":
        freeze["partitions"]["test"]["sha256"] = "1" * 64
    elif damage == "manifest":
        freeze["canonical_manifest"] = "1" * 64
    elif damage == "dataset":
        freeze["dataset"] = "1" * 64
    assert submit(client, m, freeze).status_code == 422
    assert len(client.get(SPLITS).json()) == 1


def test_fixed_completed_bundle_and_distinct_versions(client):
    data, m = fixture(client)
    first = submit(client, m, pins(data, m)).raise_for_status().json()
    m["assignments"].reverse()
    second = submit(client, m, pins(data, m)).raise_for_status().json()
    assert first["id"] != second["id"]
    body, result, _ = register(client, "detection", True)
    body["split_id"] = first["id"]
    spec = client.post(URL, json=body).raise_for_status().json()["specification"]
    base = URL + "/" + spec["experiment_id"]
    for key in ("experiment_id", "split_id", "dataset_sha256"):
        result[key] = spec[key]
    client.post(base + "/status", json={"status": "running"}).raise_for_status()
    client.post(base + "/result", json=result).raise_for_status()
    client.post(base + "/status", json={"status": "completed"}).raise_for_status()
    client.post(base + "/manifest", json={}).raise_for_status()
    with ZipFile(BytesIO(client.get(base + "/bundle").raise_for_status().content)) as z:
        exported = json.loads(z.read("manifest.json"))
        assert exported.pop("split_id") == first.pop("id")
        assert exported == first
    evidence = client.get(base + "/evidence-bundle?revision=1").raise_for_status().content
    assert validate_evidence.validate(evidence)["result_state"] == "captured"


def test_fixed_import_rejects_changed_label_bytes_with_same_counts(client):
    data, m = fixture(client)
    freeze = pins(data, m)
    with ZipFile(BytesIO(data)) as z:
        changed = archive(*[(name, b"0 .5 .5 .4 .4" if name == "labels/1.txt" else z.read(name))
                            for name in z.namelist()])
    version = client.post("/projects/1/datasets", data={"dataset_type": "detection"},
                          files={"file": ("changed.zip", changed)}).raise_for_status().json()["version"]
    m["source_sha256"] = freeze["dataset"] = version
    freeze["canonical_manifest"] = fingerprint(m)
    assert submit(client, m, freeze).status_code == 422
    assert submit(client, m, pins(changed, m)).status_code == 200
