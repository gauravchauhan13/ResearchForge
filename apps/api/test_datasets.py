import hashlib
import stat
from contextlib import closing
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
from apps.api.fixture_client import signed_in_client
from PIL import Image

from apps.api import datasets, main


URL = "/projects/1/datasets"


def picture(color="red", fmt="PNG"):
    data = BytesIO()
    Image.new("RGB", (8, 8), color).save(data, format=fmt)
    return data.getvalue()


def archive(*entries):
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as package:
        for path, content in entries:
            package.writestr(path, content)
    return data.getvalue()


def upload(client, data, url=URL, filename="images.zip"):
    return client.post(url, files={"file": (filename, data, "application/zip")})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "researchforge.db")
    with signed_in_client(main.app) as api:
        for name in ("First", "Other"):
            api.post("/projects", json={"name": name, "goal": "Classify", "target_device": "CPU"}).raise_for_status()
        yield api


def test_summary_duplicates_and_original_survive_restart(client):
    png = picture()
    data = archive(("cats/", b""), ("cats/a.png", png), ("cats/b.png", png),
                   ("dogs/c.PNG", png), ("dogs/d.jpeg", picture("blue", "JPEG")),
                   ("dogs/broken.jpg", b"bad"), ("cats/truncated.png", png[:45]))
    response = upload(client, data)
    assert response.status_code == 201
    result = response.json()
    assert result == {
        "dataset_type": "classification",
        "id": 1, "filename": "images.zip", "version": hashlib.sha256(data).hexdigest(),
        "valid_images": 4, "corrupt_images": 2, "duplicate_images": 2, "class_count": 2,
        "class_distribution": {"cats": {"valid": 2, "corrupt": 1}, "dogs": {"valid": 2, "corrupt": 1}},
    }
    with signed_in_client(main.app) as reopened:
        assert reopened.get(URL).json() == [result]
    with closing(main.connect()) as db:
        assert db.execute("SELECT archive FROM datasets WHERE id=1").fetchone()[0] == data


def test_project_and_version_isolation(client):
    data = archive(("cats/a.png", picture()))
    first = upload(client, data).raise_for_status().json()
    assert upload(client, data, filename="renamed.zip").status_code == 409
    other = "/projects/2/datasets"
    assert client.get(other).json() == []
    second = upload(client, data, other).raise_for_status().json()
    assert second["version"] == first["version"] and second["id"] != first["id"]
    updated = upload(client, archive(("cats/a.png", picture("blue")))).raise_for_status().json()
    assert updated["version"] != first["version"]
    assert client.get(URL).json() == [updated, first]
    assert client.get(other).json() == [second]
    assert upload(client, data, "/projects/999/datasets").status_code == 404
    assert client.get("/projects/999/datasets").status_code == 404


@pytest.mark.parametrize("path", [
    "../a.png", "cats/../a.png", "/a.png", "C:/a.png", r"..\a.png", r"cats/..\a.png",
    "cats//a.png", "./a.png", "cats/NUL.png", "cats/file:alt.png", "a.png", "train/cats/a.png",
])
def test_validate_all_paths_before_decoding(client, path, monkeypatch):
    data = archive(("safe/a.png", picture()), (path, picture()))
    monkeypatch.setattr(Image, "open", lambda *a, **kw: pytest.fail("Decoded before validating all paths"))
    assert upload(client, data).status_code == 400
    assert client.get(URL).json() == []


def test_link_and_duplicate_paths(client):
    link = ZipInfo("cats/link.png")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    assert upload(client, archive((link, b"target"))).status_code == 400
    assert upload(client, archive(("cats/a.png", picture()), ("cats/A.PNG", picture()))).status_code == 400
    assert client.get(URL).json() == []


def test_invalid_archives(client):
    for data in (b"", b"bad", archive(), archive(("cats/", b""))):
        assert upload(client, data).status_code == 400
    assert upload(client, archive(("cats/a.txt", b"x"))).status_code == 415
    assert upload(client, archive(("cats/a.jpg", picture()))).status_code == 415
    assert upload(client, b"bad", filename="data.txt").status_code == 415
    files = [("file", ("a.zip", archive(("cats/a.png", picture()))))] * 2
    assert client.post(URL, files=files).status_code == 400
    assert client.get(URL).json() == []


@pytest.mark.parametrize("module,limit", [
    (main, "MAX_UPLOAD"), (datasets, "MAX_EXPANDED"), (datasets, "MAX_ENTRIES"),
    (datasets, "MAX_PIXELS"), (datasets, "MAX_TOTAL_PIXELS"),
])
def test_limits(client, monkeypatch, module, limit):
    data = archive(("one/a.png", picture()), ("two/b.png", picture()))
    monkeypatch.setattr(module, limit, 1)
    assert upload(client, data).status_code == 413
    assert client.get(URL).json() == []


@pytest.mark.parametrize("limit_delta", [-1, 20])
def test_underreported_header_size_rejected(client, monkeypatch, limit_delta):
    png = picture()
    assert len(png) > 40
    data = archive(("one/a.png", png), ("two/b.png", png))
    monkeypatch.setattr(datasets, "MAX_EXPANDED", len(png) + limit_delta)

    real_zipfile = datasets.zipfile.ZipFile

    class UnderreportedZipFile(real_zipfile):
        def infolist(self):
            infos = super().infolist()
            for info in infos:
                info.file_size = 10
            return infos

        def open(self, name, mode="r", pwd=None, *, force_zip64=False):
            return BytesIO(png)

    monkeypatch.setattr(datasets.zipfile, "ZipFile", UnderreportedZipFile)
    response = upload(client, data)
    assert response.status_code == 413
    assert "32 MiB" in response.json()["detail"]
    assert client.get(URL).json() == []


def detect(client, *entries, url=URL):
    return client.post(url, data={"dataset_type": "detection"},
                       files={"file": ("road.zip", archive(*entries), "application/zip")})


CLASSES = ("classes.txt", b"crack\npothole\nunused\n")
BOX = b"0 0.5 0.5 1 1"


def test_only_detection_has_larger_upload_budget(client, monkeypatch):
    assert main.MAX_UPLOAD == 8 * 1024**2
    assert main.MAX_DETECTION_UPLOAD == 12 * 1024**2
    entries = (CLASSES, ("images/a.png", picture()), ("labels/a.txt", BOX))
    size = len(archive(*entries))
    monkeypatch.setattr(main, "MAX_UPLOAD", size - 1)
    monkeypatch.setattr(main, "MAX_DETECTION_UPLOAD", size)
    assert upload(client, archive(*entries)).status_code == 413
    assert detect(client, *entries).status_code == 201
    monkeypatch.setattr(main, "MAX_DETECTION_UPLOAD", size - 1)
    assert detect(client, *entries).status_code == 413


def test_detection_persistence_counts_and_isolation(client):
    png = picture()
    entries = [CLASSES, ("images/", b""), ("labels/", b""),
               ("images/a.png", png), ("labels/a.txt", BOX + b"\n0 .9 .1 .2 .2\n1 .5 .5 .2 .3"),
               ("images/b.jpg", picture("blue", "JPEG")), ("labels/b.txt", b""),
               ("images/c.png", png), ("labels/c.txt", BOX),
               ("images/d.png", b"corrupt"), ("labels/d.txt", b"\n")]
    result = detect(client, *entries).raise_for_status().json()
    assert result["dataset_type"] == "detection"
    assert result["image_count"] == 4 and result["valid_images"] == 3
    assert result["corrupt_images"] == result["duplicate_images"] == 1
    assert result["class_count"] == 3 and result["box_count"] == 4
    assert result["class_distribution"] == {"crack": 3, "pothole": 1, "unused": 0}
    assert result["missing_labels"] == result["invalid_labels"] == 0
    assert result["empty_labels"] == 2
    with closing(main.connect()) as db:
        saved = db.execute("SELECT archive FROM datasets WHERE project_id=1").fetchone()[0]
        assert result["version"] == hashlib.sha256(saved).hexdigest()
    with signed_in_client(main.app) as reopened:
        assert reopened.get(URL).json() == [result]
        assert reopened.get("/projects/2/datasets").json() == []
        assert detect(reopened, *entries, url="/projects/2/datasets").status_code == 201
        assert reopened.get(URL).json() == [result]


@pytest.mark.parametrize("row", [
    b"3 .5 .5 1 1", b"-1 .5 .5 1 1", b"1.5 .5 .5 1 1", b"0 NaN 0 1 1",
    b"0 .5 inf .2 .2", b"0 .5 .5 .1", b"0 .5 .5 .1 .2 extra", b"0 .5 .5 0 1",
    b"0 .5 .5 .1 -.2", b"0 .95 .5 .2 .1", b"0 .5 .1 .2 .3", b"0 1.1 .5 .2 .2", b"\xff",
])
def test_bad_label_returns_report_without_saving(client, row):
    response = detect(client, CLASSES, ("images/a.png", picture()), ("labels/a.txt", BOX + b"\n" + row),
                      ("images/b.png", picture()), ("labels/orphan.txt", BOX))
    assert response.status_code == 422
    report = response.json()["detail"]
    summary = report["summary"]
    assert summary["invalid_labels"] == summary["missing_labels"] == summary["unmatched_labels"] == 1
    assert summary["box_count"] == 0
    assert "labels/a.txt" in report["errors"][-1]
    assert client.get(URL).json() == []


@pytest.mark.parametrize("extra", [
    ("images/../x.png", b""), ("labels/../x.txt", BOX), ("../x.txt", BOX),
    ("images/A.jpg", b""), ("labels/A.txt", BOX), ("images/b.gif", b""),
    ("other/b.png", b""), ("labels/a.json", b""), ("train/images/b.png", b""),
])
def test_detection_paths_and_duplicate_stems(client, extra):
    response = detect(client, CLASSES, ("images/a.png", picture()), ("labels/a.txt", BOX), extra)
    assert response.status_code in (400, 415)
    assert client.get(URL).json() == []


def test_detection_manifest_and_layout(client):
    files = [("images/a.png", picture()), ("labels/a.txt", BOX)]
    assert detect(client, *files).status_code == 400
    assert detect(client, CLASSES).status_code == 400
    for names in (b"", b"crack\nCrack", b"a\n\nb", b"\xff"):
        assert detect(client, ("classes.txt", names), *files).status_code == 400
    assert detect(client, CLASSES, files[0], ("labels/A.txt", BOX)).status_code == 422
    assert upload(client, archive(CLASSES, *files)).status_code == 400
    assert client.get(URL).json() == []


def test_detection_actual_expansion_includes_annotations(client, monkeypatch):
    png = picture()
    data = bytearray(archive(CLASSES, ("images/a.png", png), ("labels/a.txt", BOX)))
    # Understate just the label's expanded size in the ZIP central directory.
    offset = data.rindex(b"PK\x01\x02")
    data[offset+24:offset+28] = (1).to_bytes(4, "little")
    monkeypatch.setattr(datasets, "MAX_EXPANDED", len(CLASSES[1]) + len(png) + 2)
    result = client.post(URL, data={"dataset_type": "detection"}, files={"file": ("test.zip", bytes(data))})
    assert result.status_code == 413
    assert client.get(URL).json() == []


def test_detection_folder_cannot_hide_expanded_bytes(client, monkeypatch):
    png = picture()
    data = bytearray(archive(CLASSES, ("images/a.png", png), ("labels/a.txt", BOX),
                             ("images/", b"hidden")))
    offset = data.rindex(b"PK\x01\x02")
    data[offset+24:offset+28] = bytes(4)
    monkeypatch.setattr(datasets, "MAX_EXPANDED", len(CLASSES[1]) + len(png) + len(BOX))
    response = client.post(URL, data={"dataset_type": "detection"}, files={"file": ("road.zip", bytes(data))})
    assert response.status_code == 413
    assert client.get(URL).json() == []


def test_legacy_classification_type_and_detection_pixel_limit(client, monkeypatch):
    with closing(main.connect()) as db, db:
        db.execute("""INSERT INTO datasets(project_id,filename,version,summary_json,archive)
                      VALUES(1,'old.zip','legacy','{"valid_images":1}',?)""", (b"old",))
    assert client.get(URL).json()[0]["dataset_type"] == "classification"
    monkeypatch.setattr(datasets, "MAX_PIXELS", 1)
    assert detect(client, CLASSES, ("images/a.png", picture()), ("labels/a.txt", BOX)).status_code == 413
