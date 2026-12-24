"""Append-only experiment snapshots. External references are never fetched."""

import hashlib
import json
import re
from io import BytesIO
from typing import Annotated
from zipfile import ZipFile

from fastapi import HTTPException, Request
from pydantic import Field, HttpUrl, ValidationError, field_validator

from .experiments import IDENTITY_FIELDS, Result, Specification, StrictModel, Text, now
from .splits import PARTS, SplitRequest, build_manifest


MAX_METADATA_BYTES = 1024 * 1024


class Metadata(StrictModel):
    repository: HttpUrl | None = None
    commit: Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")] | None = None
    architecture: Text | None = None
    model_configuration: dict[Text, Text | int | float | bool] | None = Field(None, min_length=1, max_length=64)
    dependencies: dict[Text, Text] | None = Field(None, min_length=1, max_length=256)
    hardware: Text | None = None
    execution_reference: str | None = Field(None, min_length=1, max_length=500)

    @field_validator("repository")
    @classmethod
    def public_reference(cls, url):
        if url and (url.username or url.password or url.query or url.fragment):
            raise ValueError("Use a URL without credentials, query or fragment.")
        return url

    @field_validator("execution_reference")
    @classmethod
    def run_reference(cls, value):
        if value and "://" in value:
            cls.public_reference(HttpUrl(value))
        return value


def unique_keys(pairs):
    # StrictModel trims dictionary keys. Reject collisions before either JSON
    # parsing or normalization can silently discard a declaration.
    result = {}
    seen = set()
    for key, value in pairs:
        if key.strip() in seen:
            raise ValueError("Duplicate key")
        seen.add(key.strip())
        result[key] = value
    return result


async def read_metadata(request: Request) -> Metadata:
    """Bound this request before decoding, including requests without Content-Length."""
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type != "application/json" and not content_type.endswith("+json"):
        raise HTTPException(422, "Submit manifest metadata as JSON.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_METADATA_BYTES:
            raise HTTPException(413, "Manifest metadata exceeds 1 MiB.")
        body.extend(chunk)
    try:
        return Metadata.model_validate(json.loads(body, object_pairs_hook=unique_keys))
    except ValidationError as exc:
        # Never echo credentials or non-finite values into a JSON error response.
        errors = [{"loc": ["body", *e["loc"][:1]], "msg": e["msg"], "type": e["type"]}
                  for e in exc.errors(include_input=False, include_context=False, include_url=False)[:10]]
        raise HTTPException(422, errors) from exc
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "Use valid JSON with distinct metadata keys.") from exc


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


def snapshot(row, project_id, experiment_id, metadata):
    spec = json.loads(row["specification"])
    Specification.model_validate({key: spec[key] for key in Specification.model_fields})
    result = Result.model_validate_json(row["result"]).model_dump() if row["result"] else None
    settings = SplitRequest.model_validate_json(row["settings"])
    split = json.loads(row["manifest"])
    summary = json.loads(row["summary_json"])
    if not isinstance(summary, dict):
        raise HTTPException(409, "Invalid stored dataset summary.")
    kind = summary.get("dataset_type", "classification")
    if (spec["experiment_id"] != experiment_id or spec["split_id"] != row["split_id"]
            or spec["dataset_sha256"] != row["version"] or settings.version != row["version"]
            or spec["task_type"] != kind or kind not in ("classification", "detection")
            or result and any(result[k] != spec[k] for k in IDENTITY_FIELDS)):
        raise HTTPException(409, "Experiment, dataset, split or result references disagree.")
    archive = row["archive"]
    digest = hashlib.sha256(archive).hexdigest()
    if digest != row["version"]:
        raise HTTPException(409, "Stored dataset bytes disagree with the registered version.")
    rebuilt = build_manifest(archive, kind, settings)
    split_hash = fingerprint(split)
    if split_hash != fingerprint(rebuilt):
        raise HTTPException(409, "Saved split disagrees with the dataset or split settings.")

    supplied = metadata.model_dump(mode="json")
    version = spec["code_version"]
    if re.fullmatch("[0-9a-fA-F]{7,64}", version):
        if len(version) in (40, 64):
            supplied["commit"] = version.lower()
        if metadata.commit and (metadata.commit != supplied["commit"] or not metadata.commit.startswith(version.lower())):
            raise HTTPException(409, "Commit does not match the registered code version.")

    environment = result["environment"] if result else dict.fromkeys(("python", "framework", "accelerator"))
    artifacts = result["artifacts"] if result else None
    reported = {"environment": environment, "artifacts": artifacts,
                "artifact_bytes_verified": False, "imported_at": row["imported_at"]}
    if result:
        # Historical snapshots without metrics must never be backfilled from a live result.
        reported["metrics"] = result["metrics"]
    missing = [key for key, value in supplied.items() if value is None]
    missing.extend(f"environment.{k}" for k, v in environment.items() if v is None)
    if not artifacts:
        missing.append("artifacts")
    if kind == "detection" and not spec["training_parameters"].get("image_size"):
        missing.append("training_parameters.image_size")
    parts = partitions(archive, rebuilt)
    missing.extend(f"split.{k}" for k, v in parts.items() if not v["count"])
    config = {key: spec[key] for key in ("model_name", "task_type", "seed", "training_parameters", "code_version")}
    config.update({key: supplied[key] for key in
                   ("architecture", "model_configuration", "repository", "commit", "dependencies")})
    config["split"] = settings.model_dump()
    return {
        "schema_version": 1, "project_id": project_id, "experiment_id": experiment_id,
        "status": json.loads(row["history"])[-1]["status"], "specification": spec,
        "dataset": {"id": row["dataset_id"], "filename": row["filename"], "version": row["version"]},
        "split": {"id": row["split_id"], "algorithm": split["algorithm"], "seed": settings.seed,
                  "proportions": settings.proportions, "classes": split["classes"]},
        "local": {"dataset_sha256": digest, "configuration_sha256": fingerprint(config),
                  "split_sha256": split_hash, "partitions": parts},
        "declared": supplied, "reported_result": reported,
        "completeness": {"missing": missing, "metadata_complete": not missing},
    }


def create(db, project_id, experiment_id, metadata):
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        """SELECT e.*, s.dataset_id, s.settings, s.manifest, d.filename, d.version, d.summary_json, d.archive
           FROM experiments e JOIN dataset_splits s ON s.id=e.split_id
           JOIN datasets d ON d.id=s.dataset_id WHERE d.project_id=? AND e.id=?""",
        (project_id, experiment_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Experiment not found in this project.")
    try:
        value = snapshot(row, project_id, experiment_id, metadata)
    except (KeyError, TypeError, IndexError, ValueError) as exc:
        raise HTTPException(409, "Invalid stored metadata. Check the experiment and split.") from exc
    previous = db.execute(
        """SELECT revision, payload FROM experiment_manifests WHERE project_id=? AND experiment_id=?
           ORDER BY revision DESC LIMIT 1""", (project_id, experiment_id),
    ).fetchone()
    if previous:
        last = json.loads(previous["payload"])
        if all(last[k] == v for k, v in value.items()):
            raise HTTPException(409, "These inputs already match the latest snapshot.")
    value.update(revision=previous["revision"] + 1 if previous else 1, created_at=now())
    db.execute("INSERT INTO experiment_manifests(project_id,experiment_id,revision,payload) VALUES(?,?,?,?)",
               (project_id, experiment_id, value["revision"], json.dumps(value, ensure_ascii=False)))
    return value


def read(db, project_id, experiment_id, revision):
    query = """SELECT m.payload FROM experiment_manifests m JOIN experiments e ON e.id=m.experiment_id
               JOIN dataset_splits s ON s.id=e.split_id JOIN datasets d ON d.id=s.dataset_id
               WHERE d.project_id=m.project_id AND m.project_id=? AND e.id=?"""
    args = [project_id, experiment_id]
    if revision is not None:
        query += " AND m.revision=?"
        args.append(revision)
    row = db.execute(query + " ORDER BY m.revision DESC LIMIT 1", args).fetchone()
    if not row:
        raise HTTPException(404, "Manifest not found in this project.")
    return json.loads(row["payload"])
