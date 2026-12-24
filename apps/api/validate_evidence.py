"""Standalone ResearchForge v1 evidence validator. Only Python's standard library is needed."""

import argparse
import hashlib
import json
import math
import re
import stat
import struct
from datetime import datetime
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZIP_STORED, ZipFile


MAX_ATTEMPTS = 500
MAX_FILE = 1024**2
MAX_TOTAL = 2 * MAX_FILE
MAX_ZIP = MAX_TOTAL + 4096
PAYLOADS = ("bundle.json", "manifest.json", "reported-result.json", "artifact-verifications.json", "README.txt")
INDEX = "checksums.json"
README = b"""ResearchForge experiment evidence, schema 1

manifest.json is the immutable local snapshot. Its local fingerprints describe
the original archive, split, partitions and configuration. Declarations are
user supplied. reported-result.json repeats only the captured notebook report.
Null metrics mean no metrics were captured. Never fill gaps from a later run.

artifact-verifications.json contains the latest state per declaration and all
attempts visible in one SQLite read snapshot, newest first. bundle.json records
the count and highest visible verification ID for this revision. Later exports
may include additional attempts. The manifest's original verification flag
describes snapshot creation only. An unavailable attempt is not a mismatch.
A match means submitted bytes agreed with a declared SHA-256 at that time.
Size declarations are separate. No weights, dataset or external files are here.

checksums.json covers exact bytes of the other five entries, excluding itself.
Run python validate_evidence.py FILE.zip with a trusted copy of the validator.
Consistency does not prove authenticity. Someone can replace both data and
checksums. This check cannot establish model safety, training correctness,
metric accuracy, external artifact integrity or successful reproduction.
"""


class Invalid(ValueError):
    """Only fixed diagnostics, never untrusted field contents."""


def require(condition, message="Malformed evidence payload."):
    if not condition:
        raise Invalid(message)


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def checksum_index(files):
    return {name: {"sha256": sha(files[name]), "size_bytes": len(files[name])} for name in PAYLOADS}


def fields(obj, required, optional=""):
    keys = set(required.split())
    require(isinstance(obj, dict) and keys <= obj.keys() <= keys.union(optional.split()))


def positive(n):
    return type(n) is int and 0 < n < 2**63


def text(value):
    return isinstance(value, str) and bool(value.strip())


def digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def timestamp(value):
    require(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)", value),
        "Expected a UTC timestamp.")
    return datetime.fromisoformat(value)


def validate_manifest(m):
    fields(m, "schema_version project_id experiment_id revision created_at status specification dataset "
              "split local declared reported_result completeness")
    require(type(m["schema_version"]) is int and m["schema_version"] == 1, "Unsupported manifest schema.")
    require(positive(m["project_id"]) and positive(m["revision"]))
    require(re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", m["experiment_id"]))
    created = timestamp(m["created_at"])
    require(m["status"] in ("proposed", "running", "completed", "failed"))
    spec, dataset, split, local = (m[k] for k in ("specification", "dataset", "split", "local"))
    fields(spec, "experiment_id split_id dataset_sha256 task_type seed model_name training_parameters "
                 "code_version objective")
    fields(dataset, "id version filename")
    fields(split, "id seed algorithm classes proportions", "format")
    fields(local, "dataset_sha256 configuration_sha256 split_sha256 partitions")
    require(spec["experiment_id"] == m["experiment_id"] and positive(dataset["id"]) and positive(split["id"])
            and positive(spec["split_id"]) and spec["split_id"] == split["id"]
            and spec["dataset_sha256"] == dataset["version"] == local["dataset_sha256"],
            "Experiment, dataset or split identity differs.")
    require(digest(local["dataset_sha256"]) and digest(local["split_sha256"]))
    require(spec["task_type"] in ("detection", "classification") and type(spec["seed"]) is int
            and type(split["seed"]) is int and isinstance(split["classes"], list) and 1 <= len(split["classes"]) <= 1000
            and all(text(c) for c in split["classes"])
            and len(set(c.casefold() for c in split["classes"])) == len(split["classes"]))
    fields(spec["training_parameters"], "epochs batch_size learning_rate optimizer", "image_size")
    params = spec["training_parameters"]
    size = params.get("image_size")
    require(0 <= spec["seed"] < 2**32 and abs(split["seed"]) < 2**53
            and all(text(v) for v in (spec["model_name"], spec["objective"], spec["code_version"],
                                       dataset["filename"], split["algorithm"], params["optimizer"]))
            and all(type(params[k]) is int and params[k] > 0 for k in ("epochs", "batch_size"))
            and type(params["learning_rate"]) in (int, float) and params["learning_rate"] > 0
            and (size is None or (type(size) is int and 64 <= size <= 1280 and size % 32 == 0)))
    fields(split["proportions"], "train validation test")
    require(all(type(v) in (float, int) and 0 <= v <= 1 for v in split["proportions"].values())
            and math.isclose(sum(split["proportions"].values()), 1, rel_tol=0, abs_tol=1e-12))
    fields(local["partitions"], "train validation test")
    for name, part in local["partitions"].items():
        fields(part, "count sha256")
        require(type(part["count"]) is int and part["count"] >= 0
                and (not part["count"] or split["proportions"][name] > 0)
                and (digest(part["sha256"]) if part["count"] else part["sha256"] is None))
    # The source ZIP permits 512 members. Detection uses a class file and a label per image.
    max_images = 255 if spec["task_type"] == "detection" else 512
    require(0 < sum(p["count"] for p in local["partitions"].values()) <= max_images,
            "Invalid image count for a saved split.")
    declared = m["declared"]
    fields(declared, "repository commit architecture model_configuration dependencies hardware execution_reference")
    commit, version = declared["commit"], spec["code_version"]
    if commit is not None:
        require(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit))
    if re.fullmatch(r"[0-9a-fA-F]{7,64}", version):
        require(commit == version.lower() if len(version) in (40, 64)
                else commit is None or commit.startswith(version.lower()), "Commit and code version disagree.")
    for key, value in declared.items():
        if value is None:
            continue
        if key in ("dependencies", "model_configuration"):
            limit = 256 if key == "dependencies" else 64
            require(isinstance(value, dict) and 1 <= len(value) <= limit and all(text(k) for k in value))
            require(all(text(v) or (key == "model_configuration" and type(v) in (int, float, bool))
                        for v in value.values()))
        else:
            require(text(value))
    config = {k: spec[k] for k in ("model_name", "task_type", "seed", "training_parameters", "code_version")}
    config.update({k: declared[k] for k in ("architecture", "model_configuration", "repository", "commit", "dependencies")})
    config["split"] = dict(split["proportions"], version=dataset["version"], seed=split["seed"])
    if "format" in split:
        require(split["format"] == "fixed-v1")
        config["split"].update(format=split["format"], canonical_manifest=local["split_sha256"],
                               partitions=local["partitions"])
    require(sha(encode(config)) == local["configuration_sha256"], "Configuration fingerprint differs.")
    fields(m["completeness"], "missing metadata_complete")
    missing = m["completeness"]["missing"]
    require(isinstance(missing, list) and all(isinstance(key, str) for key in missing)
            and m["completeness"]["metadata_complete"] is (not missing))
    reported(m)
    report = m["reported_result"]
    if report["imported_at"] is not None:
        require(timestamp(report["imported_at"]) <= created, "Import postdates the snapshot.")
    expected = {k for k, v in declared.items() if v is None}
    expected.update("environment." + k for k, v in report["environment"].items() if v is None)
    expected.update("split." + k for k, v in local["partitions"].items() if not v["count"])
    if not report["artifacts"]:
        expected.add("artifacts")
    if spec["task_type"] == "detection" and size is None:
        expected.add("training_parameters.image_size")
    require(len(missing) == len(expected) and set(missing) == expected, "Missing fields contradict snapshot.")


def reported(m):
    report = m["reported_result"]
    fields(report, "environment artifacts artifact_bytes_verified imported_at", "metrics")
    require(report["artifact_bytes_verified"] is False)
    fields(report["environment"], "python framework accelerator")
    metrics = report.get("metrics")
    if report["imported_at"] is None:
        require(metrics is None and report["artifacts"] is None and all(
            v is None for v in report["environment"].values()), "Unexpected result in a pre-import revision.")
        state = "not_imported"
    else:
        require(all(text(v) for v in report["environment"].values()))
        require(isinstance(report["artifacts"], list) and 1 <= len(report["artifacts"]) <= 32)
        state = "metrics_not_captured" if metrics is None else "captured"
        if metrics is not None:
            detection = m["specification"]["task_type"] == "detection"
            fields(metrics, "map50" if detection else "accuracy", "precision recall f1" + (" map50_95" if detection else ""))
            require(all(type(v) in (int, float) and 0 <= v <= 1 for v in metrics.values()), "Invalid metrics.")
    return {**scope(m), "state": state, "metrics": metrics, "environment": report["environment"],
            "artifacts": report["artifacts"], "imported_at": report["imported_at"]}


def scope(m):
    return dict(project_id=m["project_id"], experiment_id=m["experiment_id"], manifest_revision=m["revision"])


def check_attempts(m, evidence):
    fields(evidence, "manifest_revision summary history")
    history = evidence["history"]
    require(type(evidence["manifest_revision"]) is int and evidence["manifest_revision"] == m["revision"]
            and isinstance(history, list) and len(history) <= MAX_ATTEMPTS, "Invalid revision or history limit.")
    expected = []
    names = set()
    for index, artifact in enumerate(m["reported_result"]["artifacts"] or []):
        fields(artifact, "name", "sha256 size_bytes")
        name, checksum, size = artifact["name"], artifact.get("sha256"), artifact.get("size_bytes")
        require(text(name) and name == name.strip() and re.fullmatch(r'[^/\\:\x00-\x1f]{1,255}', name)
                and name not in (".", "..") and name.casefold() not in names)
        names.add(name.casefold())
        require(checksum is None or digest(checksum))
        require(size is None or (type(size) is int and 0 <= size < 2**53))
        expected.append(dict(artifact_index=index, name=name, declared_sha256=checksum, declared_size_bytes=size))
    fingerprint = sha(encode(m))
    previous = 2**63
    latest = {}
    for entry in history:
        fields(entry, "verification_id schema_version project_id experiment_id manifest_revision manifest_sha256 "
                      "artifact_index name declared_sha256 declared_size_bytes computed_sha256 observed_size_bytes "
                      "outcome verified_at method failure")
        index, vid = entry["artifact_index"], entry["verification_id"]
        require(positive(vid) and vid < previous, "Verification IDs must be distinct and newest first.")
        previous = vid
        require(type(index) is int and 0 <= index < len(expected), "Invalid artifact index.")
        identity = {**scope(m), **expected[index], "manifest_sha256": fingerprint,
                    "schema_version": 1, "method": "sha256-stream-v1"}
        require(encode({k: entry[k] for k in identity}) == encode(identity), "Verification association differs.")
        observed, actual = entry["observed_size_bytes"], entry["computed_sha256"]
        require(type(observed) is int and 0 <= observed <= 8 * 1024**2)
        if actual is None:
            require(isinstance(entry["failure"], str) and entry["failure"].strip())
            outcome = "unavailable"
        else:
            require(observed > 0 and digest(actual) and entry["failure"] is None)
            declared = entry["declared_sha256"]
            outcome = "missing_checksum" if declared is None else ("matched" if declared == actual else "mismatch")
        require(entry["outcome"] == outcome, "Verification outcome contradicts its digests.")
        latest.setdefault(index, (vid, outcome))
    for item in expected:
        initial = "unverified" if item["declared_sha256"] else "missing_checksum"
        vid, state = latest.get(item["artifact_index"], (None, initial))
        item.update(latest_verification_id=vid, outcome=state)
    require(encode(evidence["summary"]) == encode(expected), "Verification summary contradicts history.")


def header(m, evidence, exported_at):
    created, cutoff = timestamp(m["created_at"]), timestamp(exported_at)
    history = evidence["history"]
    require(created <= cutoff and all(created <= timestamp(e["verified_at"]) <= cutoff for e in history),
            "Export, snapshot and verification times disagree.")
    return {**scope(m), "schema_version": 1, "exported_at": exported_at,
            "manifest_sha256": sha(encode(m)), "snapshot": "sqlite-read-transaction",
            "attempt_count": len(history), "highest_verification_id": history[0]["verification_id"] if history else None,
            "result_state": reported(m)["state"], "missing": m["completeness"]["missing"]}


def decode(data):
    value = json.loads(data.decode("utf-8"))
    # Canonical bytes also reject repeated keys, NaN and alternate encodings.
    require(encode(value) == data, "Expected canonical JSON.")
    return value


def inspect(data):
    require(len(data) <= MAX_ZIP, "Archive size limit exceeded.")
    # Version 1 has a single classic ZIP directory, no comments or extra fields.
    # Bound the directory before ZipFile allocates an object for each entry.
    names = (*PAYLOADS, INDEX)
    directory_size = sum(46 + len(name) for name in names)
    directory_offset = len(data) - 22 - directory_size
    require(directory_offset > 0 and data.endswith(struct.pack(
        "<4s4H2IH", b"PK\x05\x06", 0, 0, len(names), len(names), directory_size, directory_offset, 0)),
        "Invalid ZIP directory or entry count.")
    files = {}
    total = 0
    offset = 0
    with ZipFile(BytesIO(data)) as archive:
        require(len(archive.infolist()) == len(names), "Expected exactly six entries.")
        for entry in sorted(archive.infolist(), key=lambda item: item.header_offset):
            name = entry.orig_filename
            require(name in names and name == entry.filename and name not in files,
                    "Unexpected, unsafe or duplicate entry.")
            require(entry.compress_type == ZIP_STORED and entry.flag_bits == 0
                    and not entry.extra and not entry.comment and not entry.external_attr & 0x10
                    and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG),
                    "Only plain, uncompressed regular files are permitted.")
            total += entry.file_size
            require(entry.compress_size == entry.file_size and 0 < entry.file_size <= MAX_FILE and total <= MAX_TOTAL,
                    "Invalid entry size or expansion limit exceeded.")
            # ZipFile reads by central directory and ignores some local header fields.
            local = entry.FileHeader()
            require(entry.header_offset == offset and data.startswith(local, offset),
                    "Local ZIP header disagrees with directory.")
            offset += len(local) + entry.file_size
            with archive.open(entry) as stream:
                files[name] = stream.read(MAX_FILE + 1)
            require(len(files[name]) == entry.file_size, "Entry size differs.")
    require(offset == directory_offset, "Unexpected bytes outside ZIP entries.")
    require(files[INDEX] == encode(checksum_index(files)), "Payload checksum or byte size differs.")
    require(files["README.txt"] == README, "Unexpected README.")
    info = decode(files["bundle.json"])
    require(isinstance(info, dict) and info.get("schema_version") == 1, "Unsupported bundle schema.")
    m = decode(files["manifest.json"])
    validate_manifest(m)
    checks = decode(files["artifact-verifications.json"])
    check_attempts(m, checks)
    require(files["reported-result.json"] == encode(reported(m)), "Reported result differs from snapshot.")
    require(encode(header(m, checks, info["exported_at"])) == files["bundle.json"], "Bundle identity or cutoff differs.")
    return info


def validate(data):
    try:
        return inspect(data)
    except Invalid:
        raise
    except (BadZipFile, ValueError, TypeError, KeyError, OverflowError, RecursionError, EOFError,
            RuntimeError, OSError, IndexError, struct.error) as exc:
        raise Invalid("Malformed ZIP or evidence payload.") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        with args.bundle.open("rb") as stream:
            info = validate(stream.read(MAX_ZIP + 1))
        report = {"consistent": True, **info}
        code = 0
    except (Invalid, OSError) as exc:
        report = {"consistent": False, "error": str(exc) if isinstance(exc, Invalid) else "Cannot read bundle."}
        code = 1 if isinstance(exc, Invalid) else 2
    report["scope"] = "Internal consistency only. No external file checks, authentication or reproduction."
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        for key, value in report.items():
            print(f"{key.replace('_', ' ')} = {value}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
