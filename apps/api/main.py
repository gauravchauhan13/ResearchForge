import os
from contextlib import asynccontextmanager

import sqlite3
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field


def connect():
    db = sqlite3.connect("researchforge.db")
    db.row_factory = sqlite3.Row
    return db


@asynccontextmanager
async def lifespan(app):
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            goal TEXT NOT NULL
        )""")
    yield


app = FastAPI(title="ResearchForge", lifespan=lifespan)


class ProjectInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1, max_length=1000)


@app.post("/projects", status_code=201)
def create(project: ProjectInput):
    with connect() as db:
        cursor = db.execute(
            "INSERT INTO projects(name, goal) VALUES (?, ?) RETURNING id, name, goal",
            (project.name, project.goal),
        )
        return dict(cursor.fetchone())


@app.get("/projects")
def projects():
    with connect() as db:
        rows = db.execute(
            "SELECT id, name, goal FROM projects ORDER BY id DESC"
        ).fetchall()
        return [dict(row) for row in rows]


@app.get("/projects/{project_id}")
def get_project(project_id: int):
    if not -(2**63) <= project_id < 2**63:
        raise HTTPException(status_code=404, detail="Project not found")
    with connect() as db:
        row = db.execute(
            "SELECT id, name, goal FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return dict(row)
