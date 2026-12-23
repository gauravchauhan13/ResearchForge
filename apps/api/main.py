import sqlite3
from contextlib import asynccontextmanager, closing

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field


def connect():
    db = sqlite3.connect("researchforge.db")
    db.row_factory = sqlite3.Row
    return db


def migrate_projects():
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            goal TEXT NOT NULL
        )""")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(projects)")}
        if "target_device" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN target_device TEXT NOT NULL DEFAULT 'Unspecified'")
        if "max_latency_ms" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN max_latency_ms REAL CHECK (max_latency_ms > 0)")
        if "max_model_size_mb" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN max_model_size_mb REAL CHECK (max_model_size_mb > 0)")


@asynccontextmanager
async def lifespan(app):
    migrate_projects()
    yield


app = FastAPI(title="ResearchForge", lifespan=lifespan)


class ProjectInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1, max_length=1000)
    target_device: str = Field(min_length=1, max_length=100)
    max_latency_ms: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    max_model_size_mb: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)


PROJECT_FIELDS = "id, name, goal, target_device, max_latency_ms, max_model_size_mb"


@app.post("/projects", status_code=201)
def create(project: ProjectInput):
    with connect() as db:
        cursor = db.execute(
            f"""INSERT INTO projects(name, goal, target_device, max_latency_ms, max_model_size_mb)
                VALUES (:name, :goal, :target_device, :max_latency_ms, :max_model_size_mb)
                RETURNING {PROJECT_FIELDS}""",
            project.model_dump(),
        )
        return dict(cursor.fetchone())


@app.get("/projects")
def projects():
    with connect() as db:
        rows = db.execute(
            f"SELECT {PROJECT_FIELDS} FROM projects ORDER BY id DESC"
        ).fetchall()
        return [dict(row) for row in rows]


@app.get("/projects/{project_id}")
def get_project(project_id: int):
    if not -(2**63) <= project_id < 2**63:
        raise HTTPException(status_code=404, detail="Project not found")
    with connect() as db:
        row = db.execute(
            f"SELECT {PROJECT_FIELDS} FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return dict(row)
