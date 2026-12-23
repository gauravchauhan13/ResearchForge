import csv
import json
import sys
from io import BytesIO, StringIO
from zipfile import ZipFile

import pytest
from PIL import Image

from apps.api import rdd_pilot as pilot
from apps.api.splits import SplitRequest, build_manifest


def sample(i, names, **overrides):
    key = f"India_{i:06d}"
    targets = [n for n in names if n in pilot.CLASSES]
    state = "TRUE_NEGATIVE" if not names else "TARGET_POSITIVE"
    if len(names) != len(targets):
        state = "MIXED_TARGET_NON_TARGET" if targets else "NON_TARGET_ONLY"
    row = dict(sample_id=key, dataset="RDD2022_INDIA", split="train", width="30", height="20",
               manifest_state=state, e08_locked_test_quarantine="False", is_clean_negative=str(not names),
               other_count=str(len(names) - len(targets)), total_target_boxes=str(len(targets)))
    row.update({name.lower() + "_count": str(targets.count(name)) for name in pilot.CLASSES})
    row.update(overrides)
    buf = BytesIO()
    Image.new("RGB", (30, 20), (i % 16 * 15, i // 16 % 16 * 15, 0)).save(buf, format="JPEG")
    boxes = "".join(f"<object><name>{n}</name><bndbox><xmin>10</xmin><ymin>0</ymin>"
                    "<xmax>30</xmax><ymax>10</ymax></bndbox></object>" for n in names)
    xml = (f"<annotation><filename>{key}.jpg</filename><size><width>30</width><height>20</height></size>"
           f"{boxes}</annotation>")
    return row, buf.getvalue(), xml.encode()


@pytest.fixture
def source(tmp_path):
    samples = [sample(i, [pilot.CLASSES[i % 4], "D44"]) for i in range(56)]
    samples.extend(sample(i, []) for i in range(56, 69))
    samples.extend([sample(69, ["D44"]), sample(70, ["D10"], split="val"),
                    sample(71, ["D10"], e08_locked_test_quarantine="True"),
                    sample(6389, ["D00"], split="test", e08_locked_test_quarantine="True")])
    buf = StringIO()
    writer = csv.DictWriter(buf, fieldnames=samples[0][0].keys())
    writer.writeheader()
    archive = tmp_path / "India.zip"
    with ZipFile(archive, "w") as z:
        for row, image, xml in samples:
            key = row["sample_id"]
            writer.writerow(row)
            z.writestr(f"India/train/images/{key}.jpg", image)
            z.writestr(f"India/train/annotations/xmls/{key}.xml", xml)
    manifest = tmp_path / "audit.csv"
    manifest.write_bytes(buf.getvalue().encode())
    return archive, manifest


def test_pilot_cli(source, tmp_path, monkeypatch):
    archive, manifest = source
    out = tmp_path / "pilot.zip"
    monkeypatch.setattr(sys, "argv", ["pilot", "--archive", str(archive), "--manifest", str(manifest),
                                      "--output", str(out)])
    with pytest.raises(SystemExit):
        pilot.main()
    assert not out.exists()
    monkeypatch.setattr(pilot, "MANIFEST_SHA256", pilot.digest(manifest.read_bytes()))
    pilot.main()
    data = out.read_bytes()
    report = json.loads((tmp_path / "pilot.provenance.json").read_bytes())
    assert (data, report) == pilot.build(archive, manifest.read_bytes())
    assert report["zip_sha256"] == pilot.digest(data)
    assert report["source_sha256"] == pilot.digest(archive.read_bytes())
    assert report["ignored_boxes"] == {"D44": 50}
    assert report["exclusions"] == dict(non_target_only=1, outside_train=1,
                                        quarantine_or_unconfirmed=2, eligible_not_sampled=9)
    assert all(int(s["id"].split("_")[1]) < 69 for s in report["samples"])
    with ZipFile(out) as z:
        assert len(z.namelist()) == 121
        assert z.read("classes.txt") == b"D00\nD10\nD20\nD40\n"
        assert sum(not z.read(f"labels/{s['id']}.txt") for s in report["samples"]) == 10
    split = build_manifest(data, "detection", SplitRequest(version=report["zip_sha256"], seed=42,
                                                          train=.7, validation=.15, test=.15))
    assert all(min(part["class_boxes"].values()) > 0 for part in split["summary"].values())


def test_edge_box_and_scoped_typo():
    row, image, xml = sample(6389, ["D00", "D10", "D20", "D40", "D44"])
    xml = xml.replace(b"D00", b"D0w0")
    labels, ignored = pilot.convert(row, image, xml)
    assert ignored == {"D44": 1}
    assert labels.decode().splitlines() == [
        f"{i} 0.66666666665 0.2500000000 0.6666666667 0.5000000000" for i in range(4)]
    with pytest.raises(ValueError, match="Unknown class"):
        pilot.convert(dict(row, sample_id="India_000001"), image, xml.replace(b"006389", b"000001"))


@pytest.mark.parametrize("old,new", [(b"width>30", b"width>31"), (b"xmin>10", b"xmin>30"),
                                      (b"xmax>30", b"xmax>31"), (b"ymin>0", b"ymin>-1"),
                                      (b"ymin>0", b"ymin>NaN"), (b"D10", b"D40")])
def test_invalid_annotation(old, new):
    row, image, xml = sample(1, ["D10"])
    with pytest.raises(ValueError):
        pilot.convert(row, image, xml.replace(old, new))


def test_incomplete_archive_and_upload_limit(source, tmp_path, monkeypatch):
    archive, manifest = source
    empty = tmp_path / "empty.zip"
    with ZipFile(empty, "w"):
        pass
    with pytest.raises(ValueError, match="Missing train"):
        pilot.build(empty, manifest.read_bytes())
    monkeypatch.setattr(pilot, "MAX_UPLOAD", 2000)
    with pytest.raises(ValueError, match="upload limit"):
        pilot.build(archive, manifest.read_bytes())
