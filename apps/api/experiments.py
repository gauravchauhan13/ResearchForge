"""Validated experiment records. All writes are local registry actions."""

import json
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


Text = Annotated[str, Field(min_length=1, max_length=120)]
SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
SplitID = Annotated[int, Field(gt=0, lt=2**63)]
Score = Annotated[float, Field(ge=0, le=1)]


class TrainingParameters(StrictModel):
    epochs: int = Field(gt=0)
    batch_size: int = Field(gt=0)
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
        """SELECT d.version, s.manifest FROM dataset_splits s JOIN datasets d ON d.id=s.dataset_id
           WHERE d.project_id=? AND s.id=?""", (project_id, spec.split_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Split not found in this project.")
    manifest = json.loads(row["manifest"])
    if manifest["source_sha256"] != row["version"]:
        raise HTTPException(409, "Split and dataset versions disagree.")
    experiment_id = str(uuid4())
    specification = dict(spec.model_dump(), experiment_id=experiment_id, dataset_sha256=row["version"],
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
    for row in db.execute(sql + " ORDER BY e.rowid DESC", args):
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
    for key in ("experiment_id", "dataset_sha256", "split_id", "task_type", "code_version"):
        if getattr(result, key) != record["specification"][key]:
            raise HTTPException(409, f"Result {key} does not match this experiment.")
    if record["result"] is not None:
        raise HTTPException(409, "A result is already saved. Create another experiment for a new run.")
    record["result"] = result.model_dump()
    record["imported_at"] = now()
    db.execute("UPDATE experiments SET result=?, imported_at=? WHERE id=?",
               (result.model_dump_json(), record["imported_at"], experiment_id))
    return record
