import json
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest
from apps.api.fixture_client import signed_in_client

from apps.api import main
from apps.api.splits import SplitRequest, build_manifest
from apps.api.test_datasets import archive, picture, upload


URL = "/projects/1/splits"
SETTINGS = {"seed": 42, "train": 0.6, "validation": 0.2, "test": 0.2}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "researchforge.db")
    with signed_in_client(main.app) as client:
        for name in ("Road", "Other"):
            client.post("/projects", json={"name": name, "goal": "Detect", "target_device": "CPU"}).raise_for_status()
        yield client


def test_classification_reproducibility_and_export(api):
    files = [(f"{label}/{i}.png", picture((i, color, 0)))
             for label, color in [("a", 1), ("b", 2)] for i in range(10)]
    data = archive(*files)
    version = upload(api, data).raise_for_status().json()["version"]
    settings = dict(SETTINGS, version=version)
    first = api.post(URL, json=settings).raise_for_status().json()
    assert api.post(URL, json=settings).json() == first
    assert len(api.get(URL).json()) == 1
    assert first["source_sha256"] == version
    assert first["warnings"] == []
    for part, expected in (("train", 6), ("validation", 2), ("test", 2)):
        assert first["summary"][part]["class_images"] == {"a": expected, "b": expected}
    recomputed = build_manifest(data, "classification", SplitRequest(**settings))
    assert recomputed["assignments"] == first["assignments"]
    changed = api.post(URL, json=dict(settings, seed=99)).json()
    assert changed["assignments"] != first["assignments"]
    url = f"{URL}/{first['id']}/export"
    exported = api.get(url).raise_for_status()
    assert exported.headers["content-type"] == "application/zip"
    with signed_in_client(main.app) as reopened:
        assert reopened.get(url).content == exported.content
        assert len(reopened.get(URL).json()) == 2
    with ZipFile(BytesIO(exported.content)) as package:
        assert package.read("classes.txt") == b"a\nb\n"
        assert json.loads(package.read("manifest.json")) == dict(recomputed, split_id=first["id"])
        assert len(package.namelist()) == 22
        for item in first["assignments"]:
            assert item["image"] == f"{item['split']}/{item['source']}"
            assert package.read(item["image"]) == dict(files)[item["source"]]
    with closing(main.connect()) as db:
        assert db.execute("SELECT archive FROM datasets").fetchone()[0] == data


def test_cross_class_duplicates_and_missing_classes(api):
    same = picture()
    data = archive(("a/a.png", same), ("b/b.png", same), ("a/c.png", same),
                   ("c/x.png", b"corrupt"), ("d/d.png", picture("blue")))
    version = upload(api, data).json()["version"]
    result = api.post(URL, json=dict(SETTINGS, version=version)).raise_for_status().json()
    assert result["excluded"] == ["c/x.png"]
    assert len(result["assignments"]) == 4
    assert len({item["split"] for item in result["assignments"][:3]}) == 1
    assert any("a has 1 distinct" in w for w in result["warnings"])
    assert any("c has 0 distinct" in w for w in result["warnings"])
    assert any("No images" in w for w in result["warnings"])
    assert all(part["class_images"]["c"] == 0 for part in result["summary"].values())


def test_detection_pairs_boxes_and_groups(api):
    box = b"0 .5 .5 .2 .2\n"
    other = b"1 .5 .5 .1 .1\n"
    files = {"classes.txt": b"crack\nhole\nunused\n"}
    for i, rows in enumerate([box + box + other, other, b"", box, box + other, box]):
        files[f"images/{i}.png"] = picture((max(i, 1), 0, 0)) if i != 5 else b"broken"
        files[f"labels/{i}.txt"] = rows
    data = archive(*files.items())
    saved = api.post("/projects/1/datasets", data={"dataset_type": "detection"},
                     files={"file": ("road.zip", data)}).raise_for_status().json()
    result = api.post(URL, json=dict(SETTINGS, version=saved["version"])).raise_for_status().json()
    assert result["excluded"] == ["images/5.png"]
    assert result["assignments"][0]["split"] == result["assignments"][1]["split"]
    assert any("unused has 0" in w for w in result["warnings"])
    assert sum(part["boxes"] for part in result["summary"].values()) == 7
    with ZipFile(BytesIO(api.get(f"{URL}/{result['id']}/export").content)) as package:
        assert package.read("classes.txt") == files["classes.txt"]
        assert len(package.namelist()) == 13
        assert json.loads(package.read("data.yaml")) == {
            "names": ["crack", "hole", "unused"], "train": "images/train",
            "val": "images/validation", "test": "images/test",
        }
        for part, counts in result["summary"].items():
            members = [item for item in result["assignments"] if item["split"] == part]
            assert len(members) == counts["images"] > 0
            for item in members:
                stem = item["source"].split("/")[1].split(".")[0]
                assert package.read(f"images/{part}/{stem}.png") == files[item["source"]]
                assert package.read(f"labels/{part}/{stem}.txt") == files[f"labels/{stem}.txt"]
            for i, name in enumerate(result["classes"]):
                boxes = [files[m["source_label"]].count(f"{i} .5".encode()) for m in members]
                assert counts["class_boxes"][name] == sum(boxes)
                assert counts["class_images"][name] == sum(n > 0 for n in boxes)


def test_split_isolation_and_validation(api):
    version = upload(api, archive(("a/a.png", picture()))).json()["version"]
    settings = dict(SETTINGS, version=version)
    for invalid in ({"train": -1}, {"validation": 0.3}, {"seed": True}, {"test": "0.2"}, {"version": "bad"}):
        assert api.post(URL, json={**settings, **invalid}).status_code == 422
    result = api.post(URL, json=settings).json()
    other = "/projects/2/splits"
    assert api.post(other, json=settings).status_code == 404
    assert api.get(other).json() == []
    assert api.get(f"{other}/{result['id']}/export").status_code == 404
    assert api.get(f"{URL}/999/export").status_code == 404
    assert api.post("/projects/999/splits", json=settings).status_code == 404
    broken = upload(api, archive(("b/b.png", b"bad"))).json()["version"]
    assert api.post(URL, json=dict(settings, version=broken)).status_code == 422
    assert len(api.get(URL).json()) == 1


def test_small_classes_and_zero_weight(api):
    files = [(f"{label}/{i}.png", picture((i, color, 0)))
             for label, color in [("a", 1), ("b", 2)] for i in range(3)]
    version = upload(api, archive(*files)).json()["version"]
    settings = dict(version=version, seed=0, train=0.8, validation=0.1, test=0.1)
    result = api.post(URL, json=settings).raise_for_status().json()
    assert all(p["class_images"] == {"a": 1, "b": 1} for p in result["summary"].values())
    result = api.post(URL, json=dict(settings, validation=0.2, test=0)).raise_for_status().json()
    assert result["summary"]["test"]["images"] == 0
    assert result["warnings"] == []
