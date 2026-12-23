"""Validate dataset ZIPs, then decode one image at a time in memory."""

import hashlib
import re
import stat
import zipfile
import zlib
from copy import copy
from io import BytesIO
from pathlib import PureWindowsPath

from fastapi import HTTPException
from PIL import Image

from .yolo import inspect_labels


MAX_UPLOAD = 8 * 1024 * 1024
MAX_DETECTION_UPLOAD = 12 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024
MAX_ENTRIES = 512
MAX_PIXELS = 16_000_000
MAX_TOTAL_PIXELS = 128_000_000
CHUNK_SIZE = 64 * 1024
FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}


def validate_members(archive, detection):
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES or sum(info.file_size for info in entries) > MAX_EXPANDED:
        raise HTTPException(413, "ZIP exceeds 512 entries or 32 MiB expanded.")
    files = []
    seen = set()
    classes = {}
    stems = set()
    for info in entries:
        name = info.orig_filename
        parts = name.removesuffix("/").split("/")
        class_list = detection and name == "classes.txt"
        if (name != info.filename or len(parts) != (1 if info.is_dir() or class_list else 2)
                or any(part in ("", ".", "..") or part.endswith((" ", "."))
                       or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
                       or PureWindowsPath(part).is_reserved() for part in parts)):
            raise HTTPException(400, "Unsafe ZIP path or unexpected folder depth.")
        mode = stat.S_IFMT(info.external_attr >> 16)
        expected = stat.S_IFDIR if info.is_dir() else stat.S_IFREG
        if mode not in (0, expected) or info.flag_bits & 1:
            raise HTTPException(400, "Links, special files and encrypted ZIP entries are not allowed.")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise HTTPException(400, "Use stored or deflated ZIP entries.")
        label = parts[0]
        if name.casefold() in seen or classes.setdefault(label.casefold(), label) != label:
            raise HTTPException(400, "Duplicate ZIP path or inconsistent class capitalization.")
        seen.add(name.casefold())
        if detection and not class_list and label not in ("images", "labels"):
            raise HTTPException(400, "Detection ZIPs require classes.txt, images/ and labels/ at the root.")
        if info.is_dir():
            if info.file_size:
                raise HTTPException(400, "ZIP folders must not contain file data.")
            files.append((info, label, None))
            continue
        if class_list or (detection and label == "labels"):
            if not class_list and PureWindowsPath(parts[1]).suffix != ".txt":
                raise HTTPException(415, "Detection labels must be .txt files.")
            files.append((info, label, None))
            continue
        suffix = PureWindowsPath(parts[1]).suffix.lower()
        if suffix not in FORMATS:
            raise HTTPException(415, "Only .jpg, .jpeg and .png images are supported.")
        if detection:
            stem = PureWindowsPath(parts[1]).stem.casefold()
            if stem in stems:
                raise HTTPException(400, "Detection image names must be unique across extensions.")
            stems.add(stem)
        files.append((info, label, FORMATS[suffix]))
    if detection:
        if not stems or "classes.txt" not in seen:
            raise HTTPException(400, "Detection ZIPs need classes.txt and at least one image.")
        return files
    if not files or len({label for _, label, fmt in files if fmt}) != len(classes):
        raise HTTPException(400, "The dataset and each class folder must contain image files.")
    return files


def read_member(archive, info, remaining):
    chunks = []
    read_bytes = 0
    # ZipExtFile truncates reads at the declared length. Allow the bounded
    # reader to see extra decompressed bytes even if that length was forged.
    probe = copy(info)
    probe.file_size = MAX_EXPANDED + CHUNK_SIZE
    with archive.open(probe) as stream:
        while True:
            chunk = stream.read(min(CHUNK_SIZE, remaining + 1 - read_bytes))
            if not chunk:
                break
            read_bytes += len(chunk)
            if read_bytes > remaining:
                raise HTTPException(413, "ZIP exceeds 512 entries or 32 MiB expanded.")
            chunks.append(chunk)
    return b"".join(chunks)


def inspect_archive(content, dataset_type="classification", *, image_hashes=None):
    detection = dataset_type == "detection"
    annotations = {}
    images = set()
    distribution = {}
    hashes = set()
    duplicates = expanded = pixels = 0
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            files = validate_members(archive, detection)
            bad_size = False
            for info, label, expected in files:
                data = read_member(archive, info, MAX_EXPANDED - expanded)
                expanded += len(data)
                bad_size |= len(data) != info.file_size
                if info.is_dir():
                    if data:
                        raise HTTPException(400, "ZIP folders must not contain file data.")
                    continue
                if expected is None:
                    if len(data) > 1024 * 1024:
                        raise HTTPException(413, "Limit each annotation file to 1 MiB.")
                    annotations[info.filename] = data
                    continue
                if detection:
                    images.add(PureWindowsPath(info.filename).stem)
                counts = distribution.setdefault(label, {"valid": 0, "corrupt": 0})
                try:
                    with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as image:
                        size = image.width * image.height
                        pixels += size
                        if size > MAX_PIXELS or pixels > MAX_TOTAL_PIXELS:
                            raise HTTPException(413, "Limit images to 16 MP each and 128 MP combined.")
                        if image.format != expected or getattr(image, "is_animated", False):
                            raise HTTPException(415, "Use static images matching their JPEG or PNG extensions.")
                        image.verify()
                    # verify() checks file structure. Reopen to decode the actual pixels.
                    with Image.open(BytesIO(data), formats=[expected]) as image:
                        image.load()
                except Image.DecompressionBombError as exc:
                    raise HTTPException(413, "Image exceeds the 16 MP limit.") from exc
                except (OSError, ValueError, SyntaxError, EOFError, zlib.error):
                    counts["corrupt"] += 1
                    continue
                counts["valid"] += 1
                digest = hashlib.sha256(data).digest()
                if image_hashes is not None:
                    image_hashes[info.filename] = digest.hex()
                if digest in hashes:
                    duplicates += 1
                hashes.add(digest)
            if bad_size:
                raise HTTPException(400, "ZIP entry size does not match its contents.")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, EOFError, zlib.error) as exc:
        raise HTTPException(400, "Invalid or damaged ZIP archive.") from exc
    summary = {
        "dataset_type": dataset_type,
        "version": hashlib.sha256(content).hexdigest(),
        "valid_images": sum(c["valid"] for c in distribution.values()),
        "corrupt_images": sum(c["corrupt"] for c in distribution.values()),
        "duplicate_images": duplicates,
    }
    if detection:
        return inspect_labels(images, annotations, summary)
    return {**summary, "class_count": len(distribution), "class_distribution": dict(sorted(distribution.items()))}
