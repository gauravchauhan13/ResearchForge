"""Reproducible splits over validated archives. No files are extracted to disk."""

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from io import BytesIO
from pathlib import PurePosixPath
from typing import Annotated, Literal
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


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def partitions(archive, split):
    # build_manifest already validated the archive and hashed every decoded image file.
    groups = {part: [] for part in PARTS}
    with ZipFile(BytesIO(archive)) as source:
        for entry in split["assignments"]:
            member = entry.copy()
            if "source_label" in entry:
                member["label_sha256"] = hashlib.sha256(source.read(entry["source_label"])).hexdigest()
            groups[entry["split"]].append(member)
    result = {}
    for part, entries in groups.items():
        content = {"classes": split["classes"], "assignments": entries}
        result[part] = {"count": len(entries), "sha256": fingerprint(content) if entries else None}
    return result


class FixedSettings(SplitRequest):
    format: Literal["fixed-v1"]
    canonical_manifest: str = Field(pattern=r"^[0-9a-f]{64}$")
    partitions: dict


def saved_settings(raw):
    data = json.loads(raw)
    return (FixedSettings if "format" in data else SplitRequest).model_validate(data)


def fixed_groups(manifest, hashes, request):
    entries = manifest["assignments"]
    if not isinstance(entries, list) or len(entries) != len(hashes):
        raise ValueError("Incomplete assignments")
    assignment = {}
    paths = []
    for item in entries:
        path, part = item["source"], item["split"]
        if part not in PARTS or path not in hashes or not request.proportions[part]:
            raise ValueError("Unknown source or partition")
        if assignment.setdefault(hashes[path], part) != part:
            raise ValueError("Identical images cross partitions")
        paths.append(path)
    if set(paths) != set(hashes):
        raise ValueError("Missing or repeated source")
    return assignment, paths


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


def build_manifest(content, kind, request, fixed=None):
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

    if isinstance(request, FixedSettings) != (fixed is not None):
        raise ValueError("Fixed splits require a manifest and its pins")
    if fixed is None:
        assignment, support = assign(groups, labels, request)
        paths = sorted(hashes)
    else:
        if excluded or inspection["corrupt_images"]:
            raise ValueError("Fixed assignments require a fully valid dataset")
        assignment, paths = fixed_groups(fixed, hashes, request)
    summary = {}
    for part in PARTS:
        summary[part] = {"images": 0, "class_images": dict.fromkeys(classes, 0)}
        if detection:
            summary[part].update(boxes=0, class_boxes=dict.fromkeys(classes, 0))
    entries = []
    for path in paths:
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

    if fixed is not None:
        # Reconstruct every path and count from the archive, retaining the supplied order.
        if detection:
            for part in PARTS:
                if "negatives" in fixed["summary"][part]:
                    summary[part]["negatives"] = sum(
                        not labels[e["source"]] for e in entries if e["split"] == part)
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}-v[1-9][0-9]*", fixed["algorithm"]) or fixed["algorithm"] == "grouped-v1":
            raise ValueError("Expected a versioned fixed assignment algorithm")
        warnings = fixed["warnings"]
        if not isinstance(warnings, list) or not all(isinstance(w, str) and len(w) <= 500 for w in warnings):
            raise ValueError("Invalid warnings")
        rebuilt = dict(algorithm=fixed["algorithm"], source_sha256=request.version, dataset_type=kind,
                       seed=request.seed, proportions=request.proportions, classes=classes,
                       summary=summary, assignments=entries, warnings=warnings, excluded=[])
        expected = request.canonical_manifest
        if fingerprint(fixed) != expected or fingerprint(rebuilt) != expected:
            raise ValueError("Manifest mismatch")
        if fingerprint(partitions(content, rebuilt)) != fingerprint(request.partitions):
            raise ValueError("Partition fingerprint mismatch")
        return rebuilt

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


def checked_manifest(row):
    """Check persisted imports again before registration or exporting ZIP members."""
    try:
        manifest = json.loads(row["manifest"])
        settings = saved_settings(row["settings"])
        if isinstance(settings, FixedSettings):
            summary = json.loads(row["summary_json"])
            if not isinstance(summary, dict):
                raise ValueError("Invalid dataset summary")
            kind = summary.get("dataset_type", "classification")
            if settings.version != row["version"]:
                raise ValueError("Version mismatch")
            return build_manifest(row["archive"], kind, settings, manifest)
        if manifest["algorithm"] == "grouped-v1":
            return manifest
    except (KeyError, TypeError, ValueError, IndexError, RecursionError, HTTPException):
        pass
    raise HTTPException(409, "Invalid saved split or dataset. Check the original import.")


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
