"""Validated experiment records. All writes are local registry actions."""

import json
from datetime import datetime, timezone
from io import BytesIO
from typing import Annotated, Literal
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .splits import checked_manifest


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


Text = Annotated[str, Field(min_length=1, max_length=120)]
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
SplitID = Annotated[int, Field(gt=0, lt=2**63)]
Score = Annotated[float, Field(ge=0, le=1)]
IDENTITY_FIELDS = ("experiment_id", "dataset_sha256", "split_id", "task_type", "code_version")


class TrainingParameters(StrictModel):
    epochs: int = Field(gt=0)
    batch_size: int = Field(gt=0)
    image_size: int | None = Field(default=None, ge=64, le=1280, multiple_of=32)
    learning_rate: float = Field(gt=0)
    optimizer: Text


class Specification(StrictModel):
    split_id: SplitID
    model_name: Text
    seed: int = Field(ge=0, le=2**32 - 1)
    training_parameters: TrainingParameters
    code_version: Text
    objective: str = Field(min_length=1, max_length=500)


class StatusChange(StrictModel):
    status: Literal["running", "completed", "failed"]


class Artifact(StrictModel):
    name: str = Field(min_length=1, max_length=255, pattern=r'^[^/\\:\x00-\x1f]+$')
    sha256: SHA256
    size_bytes: int | None = Field(None, ge=0, le=2**53 - 1, exclude_if=lambda value: value is None)


class Environment(StrictModel):
    python: Text
    framework: Text
    accelerator: Text


class Result(StrictModel):
    experiment_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    dataset_sha256: SHA256
    split_id: SplitID
    task_type: Literal["classification", "detection"]
    code_version: Text
    metrics: dict[str, Score]
    artifacts: list[Artifact] = Field(min_length=1, max_length=32)
    environment: Environment

    @model_validator(mode="after")
    def check_result(self):
        required = "accuracy" if self.task_type == "classification" else "map50"
        allowed = {required, "precision", "recall", "f1"}
        if self.task_type == "detection":
            allowed.add("map50_95")
        if required not in self.metrics or self.metrics.keys() - allowed:
            raise ValueError(f"Expected {required}. Allowed metrics are {', '.join(sorted(allowed))}.")
        names = {a.name.casefold() for a in self.artifacts}
        if len(names) != len(self.artifacts) or names & {".", ".."}:
            raise ValueError("Provide distinct artifact filenames.")
        return self


def now():
    return datetime.now(timezone.utc).isoformat()


def register(db, project_id, spec):
    row = db.execute(
        """SELECT d.version, d.archive, d.summary_json, s.settings, s.manifest
           FROM dataset_splits s JOIN datasets d ON d.id=s.dataset_id
           WHERE d.project_id=? AND s.id=?""", (project_id, spec.split_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Split not found in this project.")
    manifest = checked_manifest(row)
    if manifest["source_sha256"] != row["version"]:
        raise HTTPException(409, "Split and dataset versions disagree.")
    experiment_id = str(uuid4())
    specification = dict(spec.model_dump(exclude_none=True), experiment_id=experiment_id, dataset_sha256=row["version"],
                         task_type=manifest["dataset_type"])
    history = [{"status": "proposed", "at": now()}]
    db.execute(
        "INSERT INTO experiments(id,split_id,specification,history) VALUES(?,?,?,?)",
        (experiment_id, spec.split_id, json.dumps(specification), json.dumps(history)),
    )
    return records(db, project_id, experiment_id)[0]


def records(db, project_id, experiment_id=None):
    sql = """SELECT e.* FROM experiments e JOIN dataset_splits s ON s.id=e.split_id
             JOIN datasets d ON d.id=s.dataset_id WHERE d.project_id=?"""
    args = [project_id]
    if experiment_id is not None:
        sql += " AND e.id=?"
        args.append(experiment_id)
    items = []
    order = "e.seq DESC" if getattr(db, "is_postgres", False) else "e.rowid DESC"
    for row in db.execute(sql + f" ORDER BY {order}", args):
        history = json.loads(row["history"])
        items.append({"specification": json.loads(row["specification"]), "history": history,
                      "status": history[-1]["status"], "created_at": history[0]["at"],
                      "result": json.loads(row["result"]) if row["result"] else None,
                      "imported_at": row["imported_at"]})
    if experiment_id is not None and not items:
        raise HTTPException(404, "Experiment not found in this project.")
    return items


def change_status(db, project_id, experiment_id, change):
    db.execute("BEGIN IMMEDIATE")
    record = records(db, project_id, experiment_id)[0]
    transitions = {"proposed": {"running", "failed"}, "running": {"completed", "failed"}}
    if change.status not in transitions.get(record["status"], set()):
        raise HTTPException(409, "Invalid status transition. Reload to check the latest status.")
    record["history"].append({"status": change.status, "at": now()})
    record["status"] = change.status
    db.execute("UPDATE experiments SET history=? WHERE id=?", (json.dumps(record["history"]), experiment_id))
    return record


def import_result(db, project_id, experiment_id, result):
    db.execute("BEGIN IMMEDIATE")
    record = records(db, project_id, experiment_id)[0]
    for key in IDENTITY_FIELDS:
        if getattr(result, key) != record["specification"][key]:
            raise HTTPException(409, f"Result {key} does not match this experiment.")
    if record["result"] is not None:
        raise HTTPException(409, "A result is already saved. Create another experiment for a new run.")
    record["result"] = result.model_dump()
    record["imported_at"] = now()
    db.execute("UPDATE experiments SET result=?, imported_at=? WHERE id=?",
               (result.model_dump_json(), record["imported_at"], experiment_id))
    return record


BUNDLE_README = """# Reproducing this experiment externally

1. Obtain the training code at the code_version recorded in experiment.json.
   Use its model, training seed and training_parameters. The split seed is separate.
2. Download the matching split ZIP from the same ResearchForge project. Compare its
   manifest.json with this one, including split_id, source_sha256 and assignments.
   If starting from the original dataset ZIP, check its SHA-256 against source_sha256
   and copy each source to its assigned image path. For detection also copy each
   source_label to its label path. Preserve the order of classes.
3. Check each image's bytes against its assignment sha256. Use the recorded
   partitions and recreate the reported environment in result.json as closely as
   possible. Run the code externally and compare new measurements with the report.
4. history.json records manual status changes and the local result import time.

ResearchForge checks that the stored experiment, split and result identifiers agree.
Metrics, execution environment, artifact names and hashes are reported metadata.
They have not been independently verified. The bundle contains no dataset bytes,
training code, model weights or credentials. Exact reproduction is not guaranteed.
"""


def bundle(db, project_id, experiment_id):
    db.execute("BEGIN")
    item = records(db, project_id, experiment_id)[0]
    if item["status"] != "completed" or item["result"] is None:
        raise HTTPException(409, "Complete the experiment and import its result before downloading a bundle.")
    row = db.execute(
        """SELECT s.id, s.manifest, s.settings, d.version, d.archive, d.summary_json FROM experiments e
           JOIN dataset_splits s ON s.id=e.split_id JOIN datasets d ON d.id=s.dataset_id
           WHERE d.project_id=? AND e.id=?""", (project_id, experiment_id),
    ).fetchone()
    spec, result = item["specification"], item["result"]
    manifest = checked_manifest(row)
    if (spec["experiment_id"] != experiment_id or spec["split_id"] != row["id"]
            or spec["dataset_sha256"] != row["version"] or manifest["source_sha256"] != row["version"]
            or manifest["dataset_type"] != spec["task_type"]
            or any(result[key] != spec[key] for key in IDENTITY_FIELDS)):
        raise HTTPException(409, "Stored experiment, split and result metadata disagree.")

    files = {
        "experiment.json": spec,
        "manifest.json": dict(manifest, split_id=row["id"]),
        "result.json": result,
        "history.json": {"experiment_id": experiment_id, "status": item["status"],
                         "created_at": item["created_at"], "imported_at": item["imported_at"],
                         "history": item["history"]},
    }
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        # Fixed names and timestamps keep user-supplied metadata out of ZIP paths.
        for name, value in files.items():
            archive.writestr(ZipInfo(name), json.dumps(value, indent=2, ensure_ascii=False),
                             compress_type=ZIP_DEFLATED)
        archive.writestr(ZipInfo("README.md"), BUNDLE_README, compress_type=ZIP_DEFLATED)
    return output.getvalue()
