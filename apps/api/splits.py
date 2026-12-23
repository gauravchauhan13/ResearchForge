"""Reproducible splits over validated archives. No files are extracted to disk."""

import hashlib
import json
import math
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .datasets import FORMATS, inspect_archive


PARTS = ("train", "validation", "test")
Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class SplitRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: str = Field(pattern=r"^[0-9a-f]{64}$")
    seed: int = Field(ge=-(2**53 - 1), le=2**53 - 1)
    train: Fraction
    validation: Fraction
    test: Fraction

    @model_validator(mode="after")
    def check_total(self):
        if not math.isclose(self.train + self.validation + self.test, 1, rel_tol=0, abs_tol=1e-12):
            raise ValueError("Split proportions must sum to 1.")
        return self

    @property
    def proportions(self):
        return {part: getattr(self, part) for part in PARTS}


def assign(groups, labels, request):
    """Balance image totals and per-class image presence without breaking hash groups."""
    ratios = request.proportions
    active = [part for part in PARTS if ratios[part]]
    presence = {digest: Counter(c for path in paths for c in labels[path])
                for digest, paths in groups.items()}
    remaining = Counter(c for counts in presence.values() for c in counts)
    support = remaining.copy()
    totals = Counter(c for counts in labels.values() for c in counts)
    sizes = Counter()
    by_class = {part: Counter() for part in PARTS}
    assignment = {}

    def order(digest):
        tie = hashlib.sha256(f"{request.seed}:{digest}".encode()).digest()
        return -len(groups[digest]), tie

    for index, digest in enumerate(sorted(groups, key=order)):
        counts = presence[digest]
        size = len(groups[digest])
        # Reserve the last available groups for as-yet uncovered partitions.
        needs = {c for c in counts if support[c] >= len(active) and
                 remaining[c] <= sum(not by_class[p][c] for p in active)}
        empty = [p for p in active if not sizes[p]]
        choices = empty if len(groups) - index <= len(empty) else active

        def score(part):
            # Change in squared deviation, scaled by the population being balanced.
            def cost(current, added, total):
                return added * (2 * (current - ratios[part] * total) + added) / total

            error = cost(sizes[part], size, len(labels))
            error += sum(cost(by_class[part][c], n, totals[c]) for c, n in counts.items())
            return -sum(not by_class[part][c] for c in needs), error

        part = min(choices, key=score)
        sizes[part] += size
        by_class[part].update(counts)
        remaining.subtract(counts.keys())
        assignment[digest] = part
    return assignment, support


def build_manifest(content, kind, request):
    hashes = {}
    inspection = inspect_archive(content, kind, image_hashes=hashes)
    if inspection["version"] != request.version:
        raise HTTPException(409, "Stored archive does not match its version.")
    if not hashes:
        raise HTTPException(422, "No valid images are available for splitting.")
    detection = kind == "detection"
    classes = inspection["class_names"] if detection else sorted(inspection["class_distribution"])
    groups = defaultdict(list)
    labels = {}
    label_paths = {}
    with ZipFile(BytesIO(content)) as source:
        excluded = sorted(path for path in source.namelist()
                          if PurePosixPath(path).suffix.lower() in FORMATS and path not in hashes
                          and not path.endswith("/"))
        for path in sorted(hashes):
            groups[hashes[path]].append(path)
            if detection:
                label = f"labels/{PurePosixPath(path).stem}.txt"
                label_paths[path] = label
                lines = source.read(label).decode("utf-8-sig").splitlines()
                labels[path] = Counter(classes[int(line.split()[0])] for line in lines if line.strip())
            else:
                labels[path] = Counter([path.split("/")[0]])

    assignment, support = assign(groups, labels, request)
    summary = {}
    for part in PARTS:
        summary[part] = {"images": 0, "class_images": dict.fromkeys(classes, 0)}
        if detection:
            summary[part].update(boxes=0, class_boxes=dict.fromkeys(classes, 0))
    entries = []
    for path in sorted(hashes):
        digest = hashes[path]
        part = assignment[digest]
        counts = summary[part]
        counts["images"] += 1
        for name, number in labels[path].items():
            counts["class_images"][name] += 1
            if detection:
                counts["class_boxes"][name] += number
                counts["boxes"] += number
        entry = {"source": path, "sha256": digest, "split": part, "image": f"{part}/{path}"}
        if detection:
            entry.update(image=f"images/{part}/{PurePosixPath(path).name}",
                         label=f"labels/{part}/{PurePosixPath(label_paths[path]).name}",
                         source_label=label_paths[path])
        entries.append(entry)

    active = [part for part, ratio in request.proportions.items() if ratio]
    warnings = []
    for name in classes:
        missing = [part for part in active if not summary[part]["class_images"][name]]
        if missing:
            warnings.append(f"{name} has {support[name]} distinct image groups. Missing from {', '.join(missing)}.")
    for part in active:
        if not summary[part]["images"]:
            warnings.append(f"No images in {part}.")
    if excluded:
        warnings.append(f"Excluded {len(excluded)} corrupt images and any associated labels.")
    return {"algorithm": "grouped-v1", "source_sha256": request.version, "dataset_type": kind,
            "seed": request.seed, "proportions": request.proportions, "classes": classes,
            "summary": summary, "warnings": warnings, "excluded": excluded, "assignments": entries}


def export_zip(content, manifest):
    if hashlib.sha256(content).hexdigest() != manifest["source_sha256"]:
        raise HTTPException(409, "Stored archive does not match the split version.")
    output = BytesIO()
    with ZipFile(BytesIO(content)) as source, ZipFile(output, "w") as target:
        def write(path, data):
            # ZipInfo defaults to a fixed timestamp for reproducible exports.
            target.writestr(ZipInfo(path), data, compress_type=ZIP_DEFLATED)

        write("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        write("classes.txt", "\n".join(manifest["classes"]) + "\n")
        if manifest["dataset_type"] == "detection":
            # JSON syntax is valid YAML and preserves arbitrary class names safely.
            config = {"names": manifest["classes"]}
            for part, counts in manifest["summary"].items():
                if counts["images"]:
                    config["val" if part == "validation" else part] = f"images/{part}"
            write("data.yaml", json.dumps(config, ensure_ascii=False, indent=2))
        for entry in manifest["assignments"]:
            write(entry["image"], source.read(entry["source"]))
            if "label" in entry:
                write(entry["label"], source.read(entry["source_label"]))
    return output.getvalue()
