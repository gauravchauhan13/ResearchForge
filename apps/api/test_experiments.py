import hashlib
import json
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from apps.api.fixture_client import signed_in_client

from apps.api import main
from apps.api.test_datasets import archive, picture


URL = "/projects/1/experiments"
OTHER = "/projects/2/experiments"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "researchforge.db")
    with signed_in_client(main.app) as api:
        for name in ("Road", "Other"):
            api.post("/projects", json={"name": name, "goal": "Inspect", "target_device": "CPU"}).raise_for_status()
        yield api


def register(client, kind="classification", three_way=False):
    entries = [("road/a.png", picture())] if kind == "classification" else [
        ("classes.txt", b"crack"), ("images/a.png", picture()), ("labels/a.txt", b"0 .5 .5 1 1")]
    if three_way:
        for name, color in [("b", "blue"), ("c", "green"), ("d", "yellow")]:
            entries.extend([(f"images/{name}.png", picture(color)), (f"labels/{name}.txt", b"0 .5 .5 1 1")])
    dataset = client.post("/projects/1/datasets", data={"dataset_type": kind},
                          files={"file": ("road.zip", archive(*entries))}).raise_for_status().json()
    split = client.post("/projects/1/splits", json={"version": dataset["version"], "seed": 42,
                        "train": .5 if three_way else 1, "validation": .25 if three_way else 0,
                        "test": .25 if three_way else 0}).raise_for_status().json()
    body = {"split_id": split["id"], "model_name": "Demo", "seed": 7, "objective": "Test baseline",
            "training_parameters": {"epochs": 3, "batch_size": 8, "learning_rate": 0.001, "optimizer": "Adam"},
            "code_version": "notebook-v2"}
    if kind == "detection":
        body["model_name"] = "yolo11n.pt"
        body["training_parameters"]["image_size"] = 416
    item = client.post(URL, json=body).raise_for_status().json()
    spec = item["specification"]
    assert spec == dict(body, task_type=kind, dataset_sha256=dataset["version"], experiment_id=spec["experiment_id"])
    result = json.loads((Path(__file__).parents[2] / "examples/synthetic-result.json").read_text())
    for key in ("experiment_id", "dataset_sha256", "split_id", "task_type", "code_version"):
        result[key] = spec[key]
    if kind == "classification":
        result["metrics"] = {"accuracy": 0.8}
    return body, result, f"{URL}/{spec['experiment_id']}"


def notebook_run(client, tmp_path, kind, three_way=False):
    """Execute the shipped cells with temporary paths and actual API exports."""
    body, _, url = register(client, kind, three_way)
    path = Path(__file__).parents[2] / "notebooks/researchforge.ipynb"
    cells = [c for c in json.loads(path.read_text(encoding="utf-8"))["cells"] if c["cell_type"] == "code"]
    namespace = {}
    for cell in cells[:-1]:
        exec("".join(cell["source"]), namespace)
    spec = tmp_path / "experiment.json"
    split = tmp_path / "split.bin"
    spec.write_bytes(client.get(url + "/specification").raise_for_status().content)
    split.write_bytes(client.get(f"/projects/1/splits/{body['split_id']}/export").raise_for_status().content)
    namespace.update(SPEC=spec, SPLIT=split, OUTPUT=tmp_path / "result.json")

    def run():
        exec("".join(cells[-1]["source"]), namespace)

    return namespace, run, url


@pytest.mark.parametrize("kind,metric", [("classification", "accuracy"), ("detection", "map50")])
def test_notebook_export_and_import(client, tmp_path, kind, metric):
    ns, run, url = notebook_run(client, tmp_path, kind)
    error = NotImplementedError if kind == "classification" else ValueError
    with pytest.raises(error, match="training" if kind == "classification" else "validation"):
        run()
    assert not ns["OUTPUT"].exists()
    artifact = tmp_path / "weights.bin"
    scores = {}

    def synthetic(spec, root):
        assert spec["seed"] == 7
        if kind == "detection":
            assert (root / "labels/train/a.txt").read_bytes() == b"0 .5 .5 1 1"
        else:
            assert (root / "train/road/a.png").read_bytes() == picture()
        return scores, [artifact], "test", "CPU"

    ns[f"train_{kind}"] = synthetic
    with pytest.raises(ValueError, match="metrics"):
        run()
    scores[metric] = 0.75
    with pytest.raises(ValueError, match="Missing or empty artifact"):
        run()
    assert not ns["OUTPUT"].exists()
    artifact.write_bytes(b"synthetic test bytes")
    run()
    result = json.loads(ns["OUTPUT"].read_bytes())
    assert result["artifacts"] == [{"name": artifact.name, "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}]
    assert result["metrics"] == scores
    client.post(url + "/result", json=result).raise_for_status()


@pytest.mark.parametrize("failure", [None, "training", "checkpoint", "val", "test"])
def test_yolo_notebook_with_mock_trainer(client, tmp_path, failure):
    ns, run, url = notebook_run(client, tmp_path, "detection", three_way=True)
    calls = []

    class MockYOLO:
        def __init__(self, weights):
            self.weights = weights

        def train(self, **options):
            calls.append("train")
            assert self.weights == "yolo11n.pt"
            config = json.loads(Path(options["data"]).read_bytes())
            assert config["train"] == "images/train" and config["val"] == "images/validation"
            assert "test" not in config and options["val"] and options["split"] == "val"
            for key, value in dict(seed=7, imgsz=416, epochs=3, batch=8, optimizer="Adam", lr0=.001).items():
                assert options[key] == value
            if failure == "training":
                raise RuntimeError("training failed")
            self.trainer = SimpleNamespace(best=Path(config["path"]) / "best.pt")
            if failure != "checkpoint":
                self.trainer.best.write_bytes(b"mock checkpoint")

        def val(self, split, data, **options):
            calls.append(split)
            assert Path(self.weights).read_bytes() == b"mock checkpoint"
            config = json.loads(Path(data).read_bytes())
            assert config[split] == ("images/test" if split == "test" else "images/validation")
            box = SimpleNamespace(map50=.75 if split == "val" else .5, map=.3, mp=.4, mr=.6)
            return SimpleNamespace(box=box, nt_per_class=[0 if failure == split else 1])

    ns["load_yolo"] = lambda: (MockYOLO, "mock", "CPU")
    if failure:
        with pytest.raises((RuntimeError, ValueError), match="training failed|best.pt|No evaluated targets"):
            run()
        assert not ns["OUTPUT"].exists()
        assert "test" not in calls or failure == "test"
        return
    run()
    assert calls == ["train", "val", "test"]
    report = json.loads((tmp_path / "evaluation.json").read_bytes())
    result = json.loads(ns["OUTPUT"].read_bytes())
    assert report["validation"]["map50"] == .75 and report["registry_split"] == "test"
    assert result["metrics"] == report["test"] == dict(map50=.5, map50_95=.3, precision=.4, recall=.6)
    assert result["artifacts"] == [
        {"name": name, "sha256": hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()}
        for name in ("best.pt", "evaluation.json")]
    client.post(url + "/result", json=result).raise_for_status()


@pytest.mark.parametrize("changes,message", [
    ({"model_name": "other.pt"}, "Unsupported model"),
    ({"optimizer": "auto"}, "AdamW"),
    ({"image_size": 417}, "image_size"),
    ({"extra": True}, "Unsupported training settings"),
])
def test_yolo_settings_checked_before_install(client, tmp_path, changes, message):
    ns, run, _ = notebook_run(client, tmp_path, "detection", three_way=True)
    ns["load_yolo"] = lambda: pytest.fail("unexpected trainer setup")
    spec = json.loads(ns["SPEC"].read_bytes())
    target = spec if "model_name" in changes else spec["training_parameters"]
    target.update(changes)
    ns["SPEC"].write_text(json.dumps(spec))
    with pytest.raises(ValueError, match=message):
        run()
    assert not ns["OUTPUT"].exists()


@pytest.mark.parametrize("key,value", [
    ("dataset_sha256", "0" * 64), ("split_id", 999), ("task_type", "detection"),
])
def test_notebook_rejects_wrong_spec(client, tmp_path, key, value):
    ns, run, _ = notebook_run(client, tmp_path, "classification")
    spec = json.loads(ns["SPEC"].read_bytes())
    spec[key] = value
    ns["SPEC"].write_text(json.dumps(spec))
    with pytest.raises(ValueError, match="mismatch"):
        run()
    assert not ns["OUTPUT"].exists()


@pytest.mark.parametrize("member", ["manifest.json", "classes.txt", "data.yaml", "labels/train/a.txt", "images/train/a.png"])
def test_notebook_checks_split_members_before_training(client, tmp_path, member):
    ns, run, _ = notebook_run(client, tmp_path, "detection")
    with ZipFile(ns["SPLIT"]) as source:
        files = {name: source.read(name) for name in source.namelist()}
    if member.endswith(".png"):
        files[member] = b"changed"
    else:
        del files[member]
    ns["SPLIT"].write_bytes(archive(*files.items()))
    with pytest.raises(ValueError, match="Missing|Image hash mismatch"):
        run()
    assert not ns["OUTPUT"].exists()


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
    with signed_in_client(main.app) as reopened:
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


def test_synthetic_workflow_and_bundle_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "researchforge.db")
    data = archive(*[(f"{label}/{i}.png", picture((i, color, 0)))
                     for label, color in (("day", 1), ("night", 2)) for i in range(5)])
    with signed_in_client(main.app) as api:
        api.post("/projects", json={"name": "Synthetic", "goal": "Compare", "target_device": "CPU"}).raise_for_status()
        dataset = api.post("/projects/1/datasets", files={"file": ("sample.zip", data)}).raise_for_status().json()
        split = api.post("/projects/1/splits", json={"version": dataset["version"], "seed": 23,
                         "train": 0.6, "validation": 0.2, "test": 0.2}).raise_for_status().json()
        params = {"epochs": 2, "batch_size": 4, "learning_rate": 0.01, "optimizer": "SGD"}
        created = api.post(URL, json={"split_id": split["id"], "model_name": "../demo\\unsafe",
                           "objective": "Synthetic check", "seed": 12, "code_version": "test-v1",
                           "training_parameters": params}).raise_for_status().json()
        identifier = created["specification"]["experiment_id"]
        base = f"{URL}/{identifier}"
        spec = api.get(base + "/specification").raise_for_status().json()
        assert spec == created["specification"] and spec["training_parameters"] == params
        exported = api.get(f"/projects/1/splits/{split['id']}/export").raise_for_status()
        with ZipFile(BytesIO(exported.content)) as package:
            manifest = json.loads(package.read("manifest.json"))
            assert manifest["source_sha256"] == spec["dataset_sha256"] == hashlib.sha256(data).hexdigest()
            assert manifest["split_id"] == spec["split_id"] == split["id"]
            assert manifest["seed"] == 23 and spec["seed"] == 12
            assert {e["split"] for e in manifest["assignments"]} == {"train", "validation", "test"}
            for entry in manifest["assignments"]:
                assert hashlib.sha256(package.read(entry["image"])).hexdigest() == entry["sha256"]
        api.post(base + "/status", json={"status": "running"}).raise_for_status()
        result = {"experiment_id": identifier, "dataset_sha256": dataset["version"], "split_id": split["id"],
                  "task_type": "classification", "code_version": "test-v1", "metrics": {"accuracy": 0.75},
                  "artifacts": [{"name": "synthetic.bin", "sha256": "a"*64}],
                  "environment": {"python": "3.12", "framework": "Synthetic", "accelerator": "None"}}
        api.post(base + "/result", json=result).raise_for_status()
        assert api.get(base + "/bundle").status_code == 409
        final = api.post(base + "/status", json={"status": "completed"}).raise_for_status().json()
        assert final["status"] == "completed" and final["result"]["metrics"] == {"accuracy": 0.75}
        original = api.get(base + "/bundle").raise_for_status()
        assert original.headers["content-type"] == "application/zip"
        assert original.headers["content-disposition"] == f'attachment; filename="experiment-{identifier}.zip"'

    with signed_in_client(main.app) as restarted:
        assert restarted.get(URL).json() == [final]
        assert restarted.get(base + "/bundle").content == original.content
    with ZipFile(BytesIO(original.content)) as bundle:
        assert sorted(bundle.namelist()) == ["README.md", "experiment.json", "history.json",
                                           "manifest.json", "result.json"]
        assert json.loads(bundle.read("experiment.json")) == spec
        assert json.loads(bundle.read("manifest.json")) == manifest
        assert json.loads(bundle.read("result.json")) == result
        history = json.loads(bundle.read("history.json"))
        assert history == {"experiment_id": identifier, **{k: final[k] for k in
                           ("status", "history", "created_at", "imported_at")}}
        assert b"not been independently verified" in bundle.read("README.md")


def test_export_guards(client):
    _, result, url = register(client, "detection")
    assert client.get(url + "/bundle").status_code == 409
    client.post(url + "/status", json={"status": "running"}).raise_for_status()
    client.post(url + "/status", json={"status": "completed"}).raise_for_status()
    assert client.get(url + "/bundle").status_code == 409
    client.post(url + "/result", json=result).raise_for_status()
    assert client.get(url + "/bundle").status_code == 200
    for action in ("bundle", "specification"):
        assert client.get(f"{url.replace(URL, OTHER)}/{action}").status_code == 404
        assert client.get(f"{URL}/00000000-0000-4000-8000-000000000000/{action}").status_code == 404
    assert client.get(f"{URL}/invalid%0Aname/bundle").status_code == 422
    with closing(main.connect()) as db, db:
        db.execute("UPDATE experiments SET result=?", (json.dumps(dict(result, code_version="changed")),))
    assert client.get(url + "/bundle").status_code == 409
