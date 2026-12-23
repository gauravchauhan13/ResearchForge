import hashlib
import stat
from contextlib import closing
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest
from fastapi.testclient import TestClient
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
    with TestClient(main.app) as api:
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
        "id": 1, "filename": "images.zip", "version": hashlib.sha256(data).hexdigest(),
        "valid_images": 4, "corrupt_images": 2, "duplicate_images": 2, "class_count": 2,
        "class_distribution": {"cats": {"valid": 2, "corrupt": 1}, "dogs": {"valid": 2, "corrupt": 1}},
    }
    with TestClient(main.app) as reopened:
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
