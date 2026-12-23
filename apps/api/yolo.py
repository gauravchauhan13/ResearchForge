"""Validate YOLO annotations without treating missing files as background images."""

import re
from collections import Counter
from decimal import Decimal

from fastapi import HTTPException


def parse_box(line, class_count):
    fields = line.split()
    if len(fields) != 5:
        raise ValueError("Expected class_id center_x center_y width height.")
    if not re.fullmatch(r"[0-9]{1,10}", fields[0]) or int(fields[0]) >= class_count:
        raise ValueError(f"Class ID must be an integer from 0 to {class_count - 1}.")
    # Use exact decimal arithmetic for boxes touching an edge.
    if any(not re.fullmatch(r"(?:[01](?:\.[0-9]{0,20})?|\.[0-9]{1,20})", v) for v in fields[1:]):
        raise ValueError("Coordinates must be decimal numbers between 0 and 1.")
    x, y, width, height = map(Decimal, fields[1:])
    for center, extent in ((x, width), (y, height)):
        if extent <= 0 or center - extent / 2 < 0 or center + extent / 2 > 1:
            raise ValueError("Boxes must have positive area and fit inside the image.")
    return int(fields[0])


def inspect_labels(images, annotations, summary):
    try:
        classes = [name.strip() for name in annotations.pop("classes.txt").decode("utf-8-sig").splitlines()]
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "classes.txt must be UTF-8.") from exc
    if not classes or len(classes) > 1000 or any(not name or len(name) > 100 or "\x00" in name for name in classes):
        raise HTTPException(400, "Use 1–1000 nonblank class names of up to 100 characters each.")
    if len(set(name.casefold() for name in classes)) != len(classes):
        raise HTTPException(400, "Class names must be unique.")

    expected = {f"labels/{stem}.txt" for stem in images}
    missing = expected - annotations.keys()
    extra = annotations.keys() - expected
    errors = [f"Missing {path}" for path in sorted(missing)]
    errors.extend(f"No matching image for {path}" for path in sorted(extra))
    counts = Counter()
    empty = invalid = 0
    for path in sorted(expected & annotations.keys()):
        try:
            text = annotations[path].decode("utf-8-sig")
        except UnicodeDecodeError:
            invalid += 1
            errors.append(f"{path} must be UTF-8.")
            continue
        per_image = Counter()
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                class_id = parse_box(line, len(classes))
            except ValueError as exc:
                errors.append(f"{path}, line {number} — {exc}")
                invalid += 1
                break
            per_image[class_id] += 1
        else:
            counts.update(per_image)
            if not per_image:
                empty += 1

    summary.update(
        image_count=len(images), class_count=len(classes), class_names=classes, box_count=sum(counts.values()),
        class_distribution={name: counts[i] for i, name in enumerate(classes)},
        empty_labels=empty, missing_labels=len(missing), invalid_labels=invalid, unmatched_labels=len(extra),
    )
    if errors:
        raise HTTPException(422, {"message": "Fix the detection labels before saving.",
                                  "errors": errors[:10], "summary": summary})
    return summary
