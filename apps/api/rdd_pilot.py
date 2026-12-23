"""Build a deterministic, four-class ResearchForge pilot from the official India ZIP."""

import argparse
import csv
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import HTTPException
from PIL import Image

from .datasets import MAX_PIXELS, MAX_UPLOAD, inspect_archive


ROADGUARD = "https://github.com/gauravchauhan13/RoadGuard-Project23/blob/e116d633ebda77add63dba0755975c9e09362771/"
MANIFEST = "data/manifests/P23_RDD2022_INDIA_AUDIT_MANIFEST.csv"
MANIFEST_SHA256 = "dd2cb9748fcc23fbbacb9e9df77c59a6b8ab1e009a76c34d9075f6e6cb66d65f"
SOURCE = ("https://bigdatacup.s3.ap-northeast-1.amazonaws.com/2022/CRDDC2022/"
          "RDD2022/Country_Specific_Data_CRDDC2022/RDD2022_India.zip")
CLASSES = ("D00", "D10", "D20", "D40")
IGNORED = {"D44", "D01", "D43", "D11", "D50"}
SEED = 42


def digest(data):
    return hashlib.sha256(data).hexdigest()


def counts(row):
    return {name: int(row[name.lower() + "_count"]) for name in CLASSES}


def select(rows):
    """Reserve ten distinct examples per class, rarest first, then fill to 50 positives."""
    seen = set()
    positives, negatives = [], []
    excluded = Counter()
    for row in rows:
        key = row["sample_id"]
        if key in seen or not re.fullmatch(r"India_[0-9]{6}", key) or row["dataset"] != "RDD2022_INDIA":
            raise ValueError(f"Duplicate or invalid audit ID: {key}")
        seen.add(key)
        if row["e08_locked_test_quarantine"] != "False":
            excluded["quarantine_or_unconfirmed"] += 1
        elif row["split"] != "train":
            excluded["outside_train"] += 1
        elif row["manifest_state"] == "NON_TARGET_ONLY":
            excluded["non_target_only"] += 1
        elif row["manifest_state"] == "TRUE_NEGATIVE" and row["is_clean_negative"] == "True":
            negatives.append(row)
        elif row["manifest_state"] in ("TARGET_POSITIVE", "MIXED_TARGET_NON_TARGET"):
            positives.append(row)
        else:
            raise ValueError(f"Unexpected training state: {key}")

    def rank(row):
        return digest(f"{SEED}:{row['sample_id']}".encode())

    positives.sort(key=rank)
    negatives.sort(key=rank)
    if len(positives) < 50 or len(negatives) < 10:
        raise ValueError("Need 50 eligible positives and 10 clean negatives")
    chosen = []
    pools = {name: [r for r in positives if counts(r)[name]] for name in CLASSES}
    for name in sorted(CLASSES, key=lambda c: len(pools[c])):
        candidates = [r for r in pools[name] if r not in chosen]
        if len(candidates) < 10:
            raise ValueError(f"Too few distinct candidates for {name}")
        chosen.extend(candidates[:10])
    remaining = [r for r in positives if r not in chosen]
    chosen.extend(remaining[:10])
    excluded["eligible_not_sampled"] = len(positives) + len(negatives) - 60
    return chosen + negatives[:10], dict(excluded)


def axis(lo, hi, size):
    # Round endpoints first so a box touching an edge still fits after serialization.
    if not (lo.is_finite() and hi.is_finite() and 0 <= lo < hi <= size):
        raise ValueError("Invalid or out-of-bounds VOC box")
    a, b = (round(x / size, 10) for x in (lo, hi))
    if a == b:
        raise ValueError("Box too small to serialize")
    return (a + b) / 2, b - a


def convert(row, image, xml):
    key = row["sample_id"]
    root = ET.fromstring(xml)
    if root.tag != "annotation" or root.findtext("filename", key + ".jpg").strip() not in (key, key + ".jpg"):
        raise ValueError("Unexpected annotation or image name")
    size = tuple(int(root.findtext("size/" + field, "")) for field in ("width", "height"))
    with Image.open(BytesIO(image), formats=["JPEG"]) as im:
        if im.size != size or size != (int(row["width"]), int(row["height"])) or im.width * im.height > MAX_PIXELS:
            raise ValueError("Image, XML and manifest dimensions must agree within the pixel limit")
        im.load()

    labels = []
    actual = Counter()
    ignored = Counter()
    for obj in root.findall("object"):
        name = obj.findtext("name", "").strip()
        if name == "D0w0" and key == "India_006389":
            name = "D00"
        xmin, ymin, xmax, ymax = (Decimal(obj.findtext("bndbox/" + k, ""))
                                  for k in ("xmin", "ymin", "xmax", "ymax"))
        x, width = axis(xmin, xmax, size[0])
        y, height = axis(ymin, ymax, size[1])
        if name in IGNORED:
            ignored[name] += 1
            continue
        if name not in CLASSES:
            raise ValueError(f"Unknown class: {name}")
        actual[name] += 1
        labels.append(f"{CLASSES.index(name)} {x:f} {y:f} {width:f} {height:f}\n")

    if (actual != Counter(counts(row)) or sum(ignored.values()) != int(row["other_count"])
            or len(labels) != int(row["total_target_boxes"])
            or (not labels and (ignored or row["is_clean_negative"] != "True"))):
        raise ValueError("XML objects disagree with audit or are non-target only")
    return "".join(labels).encode(), ignored


def members(source):
    result = {}
    for info in source.infolist():
        match = re.search(r"(?:^|/)train/(images/India_[0-9]{6}\.jpg|annotations/xmls/India_[0-9]{6}\.xml)$",
                          info.filename)
        if match:
            name = match[1]
            if name in result:
                raise ValueError(f"Ambiguous member: {name}")
            result[name] = info
    return result


def build(archive, manifest):
    rows = list(csv.DictReader(StringIO(manifest.decode("utf-8-sig"))))
    selection, excluded = select(rows)
    output = BytesIO()
    samples = []
    skipped = Counter()
    with ZipFile(archive) as source, ZipFile(output, "w") as target:
        index = members(source)
        for row in rows:
            for path in (f"images/{row['sample_id']}.jpg", f"annotations/xmls/{row['sample_id']}.xml"):
                if path not in index:
                    raise ValueError(f"Missing train/{path} in India archive")

        def write(name, content):
            target.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)

        write("classes.txt", ("\n".join(CLASSES) + "\n").encode())
        for row in selection:
            key = row["sample_id"]
            jpg = f"images/{key}.jpg"
            xml_path = f"annotations/xmls/{key}.xml"
            if index[jpg].file_size > MAX_UPLOAD or index[xml_path].file_size > 1024**2:
                raise ValueError(f"Oversized input: {key}")
            image, xml = source.read(index[jpg]), source.read(index[xml_path])
            try:
                label, ignored = convert(row, image, xml)
            except (ET.ParseError, InvalidOperation, ValueError, OSError, Image.DecompressionBombError) as exc:
                raise ValueError(f"{key}: {exc}") from exc
            skipped.update(ignored)
            write(jpg, image)
            write(f"labels/{key}.txt", label)
            samples.append(dict(id=key, state=row["manifest_state"], boxes=counts(row),
                                image_sha256=digest(image), xml_sha256=digest(xml), label_sha256=digest(label)))

    data = output.getvalue()
    if len(data) > MAX_UPLOAD:
        raise ValueError("Pilot exceeds 8 MiB upload limit")
    summary = inspect_archive(data, "detection")
    if summary["corrupt_images"] or summary["duplicate_images"] or summary["empty_labels"] != 10:
        raise ValueError("Unexpected corruption, duplicate images or negative count")
    with archive.open("rb") as stream:
        source_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    report = dict(expected_source=SOURCE, source_file=archive.name, source_sha256=source_hash,
                  manifest=ROADGUARD + MANIFEST, manifest_sha256=digest(manifest), audit_rows=len(rows),
                  policy=ROADGUARD + "docs/PHASE8A_DATA_QUALITY_REPORT.md",
                  class_ids={name: i for i, name in enumerate(CLASSES)},
                  conversion="VOC edges divided by image dimensions, rounded to 10 places before center/size. "
                             "D0w0 means D00 only for India_006389. No clipping.",
                  excluded_classes=sorted(IGNORED),
                  selection="train only, quarantine=False, SHA256(seed:id), 10 per class rarest first, "
                            "10 extra positives, 10 clean negatives",
                  seed=SEED, exclusions=excluded, ignored_boxes=dict(skipped), samples=samples,
                  zip_bytes=len(data), zip_sha256=digest(data), inspection=summary)
    return data, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sidecar = args.output.with_suffix(".provenance.json")
    try:
        if args.output.suffix.lower() != ".zip" or args.output.exists() or sidecar.exists():
            raise ValueError("Choose an unused .zip and provenance path")
        manifest = args.manifest.read_bytes()
        if digest(manifest) != MANIFEST_SHA256:
            raise ValueError("Expected the unmodified RoadGuard audit manifest at " + ROADGUARD + MANIFEST)
        data, report = build(args.archive, manifest)
        with args.output.open("xb") as stream:
            stream.write(data)
        with sidecar.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
        print(args.output, sidecar, report["inspection"])
    except HTTPException as exc:
        parser.error(str(exc.detail))
    except (OSError, ValueError, BadZipFile, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
