import json
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from io import BytesIO
from pathlib import PureWindowsPath
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfReader

from . import artifacts, auth, db as db_mod, evidence, experiments, reproducibility
from .answers import answer_question
from .datasets import MAX_DETECTION_UPLOAD, MAX_UPLOAD, inspect_archive
from .planning import create_run
from .research import WORD, search_pages
from .splits import PARTS, FixedSettings, SplitRequest, build_manifest, checked_manifest, export_zip, fingerprint

DATABASE = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "researchforge.db"


def connect():
    return db_mod.connect(DATABASE)


def migrate_projects():
    with closing(connect()) as db, db:
        if db_mod.is_postgres_target(DATABASE):
            db_mod.migrate_postgres(db)
            return
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            goal TEXT NOT NULL
        )""")
        auth.migrate(db)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(projects)")}
        if "target_device" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN target_device TEXT NOT NULL DEFAULT 'Unspecified'")
        if "max_latency_ms" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN max_latency_ms REAL CHECK (max_latency_ms > 0)")
        if "max_model_size_mb" not in columns:
            db.execute("ALTER TABLE projects ADD COLUMN max_model_size_mb REAL CHECK (max_model_size_mb > 0)")
        db.execute("""CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id),
            filename TEXT NOT NULL,
            page_count INTEGER NOT NULL,
            status TEXT NOT NULL,
            pdf BLOB NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS documents_by_project ON documents(project_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS document_pages (
            document_id INTEGER NOT NULL REFERENCES documents(id),
            page_number INTEGER NOT NULL,
            text TEXT NOT NULL,
            PRIMARY KEY (document_id, page_number)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS research_answers (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id),
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            citations TEXT NOT NULL,
            status TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS answers_by_project ON research_answers(project_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS research_plans (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id),
            run_json TEXT NOT NULL
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS plans_by_project ON research_plans(project_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS datasets (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id),
            filename TEXT NOT NULL,
            version TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            archive BLOB NOT NULL,
            UNIQUE(project_id, version)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS dataset_splits (
            id INTEGER PRIMARY KEY,
            dataset_id INTEGER NOT NULL REFERENCES datasets(id),
            settings TEXT NOT NULL,
            manifest TEXT NOT NULL,
            UNIQUE(dataset_id, settings)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS experiments (
            id TEXT PRIMARY KEY,
            split_id INTEGER NOT NULL REFERENCES dataset_splits(id),
            specification TEXT NOT NULL,
            history TEXT NOT NULL,
            result TEXT,
            imported_at TEXT
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS experiments_by_split ON experiments(split_id)")
        db.execute("""CREATE TABLE IF NOT EXISTS experiment_manifests (
            project_id INTEGER NOT NULL REFERENCES projects(id),
            experiment_id TEXT NOT NULL REFERENCES experiments(id),
            revision INTEGER NOT NULL CHECK (revision > 0),
            payload TEXT NOT NULL,
            PRIMARY KEY(project_id, experiment_id, revision)
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS artifact_verifications (
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL,
            experiment_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            payload TEXT NOT NULL,
            FOREIGN KEY(project_id, experiment_id, revision)
                REFERENCES experiment_manifests(project_id, experiment_id, revision)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS verifications_by_revision
                      ON artifact_verifications(project_id, experiment_id, revision)""")


@asynccontextmanager
async def lifespan(app):
    migrate_projects()
    yield


def guard(request: Request, response: Response):
    auth.check_origin(request)
    response.headers["Cache-Control"] = "private, no-store"
    if request.scope["endpoint"] not in (login, signup):
        with artifacts.database_errors(), closing(connect()) as db:
            auth.authorize(db, request)


app = FastAPI(title="ResearchForge", lifespan=lifespan, dependencies=[Depends(guard)])


async def read_credentials(request: Request, *, registering=False):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Account request too large.")
        body.extend(chunk)
    try:
        return auth.Credentials.model_validate_json(body)
    except ValueError:
        if registering:
            raise HTTPException(422, "Use a username of 1-64 letters (A-Z or a-z), digits, dots, "
                                     "dashes or underscores and a password of 12-256 characters.") from None
        raise HTTPException(401, "Invalid username or password.") from None


def set_session_cookie(response: Response, token: str):
    response.set_cookie(auth.COOKIE, token, max_age=auth.LIFETIME, httponly=True, samesite="strict",
                        secure=os.getenv("RESEARCHFORGE_ORIGIN", "").startswith("https://") or os.getenv("VERCEL") == "1")


@app.post("/auth/signup", status_code=201)
async def signup(request: Request, response: Response):
    credentials = await read_credentials(request, registering=True)

    def register():
        with closing(connect()) as db, db:
            try:
                account_id = auth.provision(db, credentials)
            except db_mod.INTEGRITY_ERRORS:
                raise HTTPException(409, "Username unavailable. Choose another or sign in.") from None
            return auth.create_session(db, account_id)

    token = await run_in_threadpool(register)
    set_session_cookie(response, token)
    return {"username": credentials.username}


@app.post("/auth/login")
async def login(request: Request, response: Response):
    credentials = await read_credentials(request)

    def authenticate():
        with closing(connect()) as db, db:
            return auth.sign_in(db, credentials)

    token = await run_in_threadpool(authenticate)
    if not token:
        raise HTTPException(401, "Invalid credentials or temporarily locked. Retry in a minute.")
    set_session_cookie(response, token)
    return {"username": credentials.username}


@app.get("/auth/session")
def session(request: Request):
    return {"username": request.state.account["username"]}


@app.post("/auth/logout")
def logout(request: Request, response: Response):
    with closing(connect()) as db, db:
        db.execute("DELETE FROM sessions WHERE digest=?", (auth.digest(request.cookies[auth.COOKIE]),))
    response.delete_cookie(auth.COOKIE)
    return {"signed_out": True}


class ProjectInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    goal: str = Field(min_length=1, max_length=1000)
    target_device: str = Field(min_length=1, max_length=100)
    max_latency_ms: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)
    max_model_size_mb: float | None = Field(default=None, gt=0, strict=True, allow_inf_nan=False)


PROJECT_FIELDS = "id, name, goal, target_device, max_latency_ms, max_model_size_mb"


@app.post("/projects", status_code=201)
def create(project: ProjectInput, request: Request):
    with closing(connect()) as db, db:
        cursor = db.execute(
            f"""INSERT INTO projects(name, goal, target_device, max_latency_ms, max_model_size_mb)
                VALUES (:name, :goal, :target_device, :max_latency_ms, :max_model_size_mb)
                RETURNING {PROJECT_FIELDS}""",
            project.model_dump(),
        )
        created = dict(cursor.fetchone())
        db.execute("INSERT INTO project_owners(project_id,account_id) VALUES(?,?)",
                   (created["id"], request.state.account["id"]))
        return created


@app.get("/projects")
def projects(request: Request):
    with closing(connect()) as db:
        rows = db.execute(
            f"""SELECT {PROJECT_FIELDS} FROM projects WHERE id IN
                (SELECT project_id FROM project_owners WHERE account_id=?) ORDER BY id DESC""",
            (request.state.account["id"],),
        ).fetchall()
        return [dict(row) for row in rows]


@app.get("/projects/{project_id}")
def get_project(project_id: int):
    if not -(2**63) <= project_id < 2**63:
        raise HTTPException(status_code=404, detail="Project not found")
    with closing(connect()) as db:
        row = db.execute(
            f"SELECT {PROJECT_FIELDS} FROM projects WHERE id = ?", (project_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return dict(row)


@app.post("/projects/{project_id}/datasets", status_code=201)
def upload_dataset(project_id: int, file: list[UploadFile] = File(...),
                   dataset_type: Literal["classification", "detection"] = Form("classification")):
    get_project(project_id)
    if len(file) != 1:
        raise HTTPException(400, "Upload one dataset ZIP at a time.")
    upload = file[0]
    filename = PureWindowsPath(upload.filename or "").name
    if not filename.lower().endswith(".zip"):
        raise HTTPException(415, "Choose a .zip archive.")
    limit = MAX_DETECTION_UPLOAD if dataset_type == "detection" else MAX_UPLOAD
    content = upload.file.read(limit + 1)
    if not content:
        raise HTTPException(400, "The ZIP file is empty.")
    if len(content) > limit:
        raise HTTPException(413, f"The ZIP exceeds the {limit // 1024**2} MiB upload limit.")
    summary = inspect_archive(content, dataset_type)
    version = summary.pop("version")
    with closing(connect()) as db, db:
        cursor = db.execute(
            """INSERT INTO datasets(project_id, filename, version, summary_json, archive)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT(project_id, version) DO NOTHING""",
            (project_id, filename, version, json.dumps(summary), content),
        )
        if not cursor.rowcount:
            raise HTTPException(409, "This exact dataset ZIP is already saved in this project.")
        return {"id": cursor.lastrowid, "filename": filename, "version": version, **summary}


@app.get("/projects/{project_id}/datasets")
def list_datasets(project_id: int):
    get_project(project_id)
    with closing(connect()) as db:
        rows = db.execute(
            "SELECT id, filename, version, summary_json FROM datasets WHERE project_id = ? ORDER BY id DESC",
            (project_id,),
        )
        return [{"id": row["id"], "filename": row["filename"], "version": row["version"],
                 "dataset_type": "classification", **json.loads(row["summary_json"])} for row in rows]


@app.post("/projects/{project_id}/splits")
def create_split(project_id: int, request: SplitRequest):
    return save_split(project_id, request)


@app.post("/projects/{project_id}/splits/import")
def import_split(project_id: int, manifest: UploadFile, freeze: UploadFile):
    """Import a fixed-v1 manifest with independent, label-aware partition pins."""
    def decode(upload):
        data = upload.file.read(1024**2 + 1)
        if len(data) > 1024**2:
            raise HTTPException(413, "Each split JSON file must be at most 1 MiB.")
        return json.loads(data, object_pairs_hook=reproducibility.unique_keys)

    try:
        split, pins = decode(manifest), decode(freeze)
        if set(split["proportions"]) != set(PARTS) or fingerprint(split) != pins["canonical_manifest"]:
            raise HTTPException(422, "Check the split proportions and canonical manifest fingerprint.")
        settings = FixedSettings(format="fixed-v1", version=pins["dataset"], seed=split["seed"],
                                 canonical_manifest=pins["canonical_manifest"],
                                 partitions={k: pins["partitions"][k] for k in PARTS},
                                 **split["proportions"])
        if split["source_sha256"] != settings.version:
            raise HTTPException(422, "Manifest and freeze identify different datasets.")
        return save_split(project_id, settings, split)
    except (TypeError, KeyError, IndexError, ValueError, RecursionError) as exc:
        raise HTTPException(422, "Invalid fixed split. Check coverage, duplicates, paths, labels, "
                                 "summary and partition fingerprints.") from exc


def save_split(project_id, request, fixed=None):
    get_project(project_id)
    settings = request.model_dump_json() if fixed is None else json.dumps(request.model_dump(), sort_keys=True)
    with closing(connect()) as db, db:
        dataset = db.execute(
            "SELECT id, summary_json, archive FROM datasets WHERE project_id=? AND version=?",
            (project_id, request.version),
        ).fetchone()
        if dataset is None:
            raise HTTPException(404, "Dataset version not found in this project.")
        key = (dataset["id"], settings)
        select = "SELECT id, manifest FROM dataset_splits WHERE dataset_id=? AND settings=?"
        row = db.execute(select, key).fetchone()
        if row is None or fixed is not None:
            kind = json.loads(dataset["summary_json"]).get("dataset_type", "classification")
            manifest = build_manifest(dataset["archive"], kind, request, fixed)
            db.execute("""INSERT INTO dataset_splits(dataset_id,settings,manifest)
                          VALUES(?,?,?) ON CONFLICT(dataset_id,settings) DO NOTHING""",
                       (*key, json.dumps(manifest)))
            row = db.execute(select, key).fetchone()
        if fixed is not None and fingerprint(json.loads(row["manifest"])) != request.canonical_manifest:
            raise HTTPException(409, "The stored split differs from its original import.")
        return {"id": row["id"], **json.loads(row["manifest"])}


@app.get("/projects/{project_id}/splits")
def list_splits(project_id: int):
    get_project(project_id)
    with closing(connect()) as db:
        rows = db.execute("""SELECT s.id, s.manifest FROM dataset_splits s
                             JOIN datasets d ON d.id=s.dataset_id
                             WHERE d.project_id=? ORDER BY s.id DESC""", (project_id,))
        results = []
        for row in rows:
            manifest = json.loads(row["manifest"])
            del manifest["assignments"]
            results.append({"id": row["id"], **manifest})
        return results


@app.get("/projects/{project_id}/splits/{split_id}/export")
def download_split(project_id: int, split_id: int):
    get_project(project_id)
    if not 0 < split_id < 2**63:
        raise HTTPException(404, "Split not found in this project.")
    with closing(connect()) as db:
        row = db.execute("""SELECT s.manifest, s.settings, d.version, d.summary_json, d.archive FROM dataset_splits s
                            JOIN datasets d ON d.id=s.dataset_id
                            WHERE d.project_id=? AND s.id=?""", (project_id, split_id)).fetchone()
    if row is None:
        raise HTTPException(404, "Split not found in this project.")
    content = export_zip(row["archive"], dict(checked_manifest(row), split_id=split_id))
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="researchforge-split-{split_id}.zip"'
    })


@app.post("/projects/{project_id}/experiments", status_code=201)
def create_experiment(project_id: int, spec: experiments.Specification):
    get_project(project_id)
    with closing(connect()) as db, db:
        return experiments.register(db, project_id, spec)


@app.get("/projects/{project_id}/experiments")
def list_experiments(project_id: int, include_manifest: bool = False):
    get_project(project_id)
    with closing(connect()) as db:
        if include_manifest:
            db.execute("BEGIN")  # Read the registry and latest snapshots at the same point in time.
        items = experiments.records(db, project_id)
        if include_manifest:
            rows = db.execute(
                """SELECT m.experiment_id, m.payload FROM experiment_manifests m
                   WHERE m.project_id=? AND m.revision=(
                       SELECT MAX(revision) FROM experiment_manifests
                       WHERE project_id=m.project_id AND experiment_id=m.experiment_id)""", (project_id,))
            latest = {row["experiment_id"]: json.loads(row["payload"]) for row in rows}
            for item in items:
                item["manifest"] = latest.get(item["specification"]["experiment_id"])
        return items


@app.get("/projects/{project_id}/experiments/{experiment_id}/specification")
def download_specification(project_id: int, experiment_id: UUID):
    get_project(project_id)
    with closing(connect()) as db:
        spec = experiments.records(db, project_id, str(experiment_id))[0]["specification"]
    return Response(json.dumps(spec, indent=2, ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="experiment.json"'})


@app.post("/projects/{project_id}/experiments/{experiment_id}/manifest", status_code=201,
          openapi_extra={"requestBody": {"required": True, "content": {
              "application/json": {"schema": reproducibility.Metadata.model_json_schema()}}}})
def create_manifest(project_id: int, experiment_id: UUID,
                    metadata: reproducibility.Metadata = Depends(reproducibility.read_metadata)):
    get_project(project_id)
    try:
        with closing(connect()) as db, db:
            return reproducibility.create(db, project_id, str(experiment_id), metadata)
    except db_mod.DATABASE_ERRORS as exc:
        if isinstance(exc, sqlite3.OperationalError) and exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        raise HTTPException(503, "Database busy. Retry saving the manifest.", headers={"Retry-After": "1"}) from exc


@app.get("/projects/{project_id}/experiments/{experiment_id}/manifest")
def get_manifest(project_id: int, experiment_id: UUID, revision: int | None = Query(None, gt=0, lt=2**63),
                 download: bool = False):
    get_project(project_id)
    with closing(connect()) as db:
        value = reproducibility.read(db, project_id, str(experiment_id), revision)
    headers = {"Cache-Control": "no-store"}
    if download:
        name = f"reproducibility-{experiment_id}-r{value['revision']}.json"
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return Response(json.dumps(value, indent=2, ensure_ascii=False), media_type="application/json", headers=headers)


VERIFICATIONS = "/projects/{project_id}/experiments/{experiment_id}/verifications"


@app.post(VERIFICATIONS, status_code=201, openapi_extra={"requestBody": {"required": True, "content": {
    "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}})
async def verify_artifact(request: Request, project_id: int, experiment_id: UUID,
                          revision: int = Query(gt=0, lt=2**63), artifact_index: int = Query(ge=0, lt=32)):
    scope = project_id, str(experiment_id), revision
    if not artifacts.SLOTS.acquire(blocking=False):
        raise HTTPException(429, "All verification slots are busy. Retry shortly.")
    try:
        with artifacts.database_errors():
            await run_in_threadpool(get_project, project_id)
            item, fingerprint = await run_in_threadpool(artifacts.target, connect, scope, artifact_index)
        measurement = await artifacts.measure(request)
        evidence, status = await run_in_threadpool(artifacts.save, connect, scope, item, fingerprint, measurement)
    finally:
        artifacts.SLOTS.release()
    if status != 201:
        return JSONResponse({"detail": evidence["failure"], "evidence": evidence}, status_code=status)
    return evidence


@app.get(VERIFICATIONS)
def verification_history(project_id: int, experiment_id: UUID, revision: int = Query(gt=0, lt=2**63),
                         verification_id: int | None = Query(None, gt=0, lt=2**63), download: bool = False):
    with artifacts.database_errors():
        get_project(project_id)
        with closing(connect()) as db:
            value = artifacts.read(db, (project_id, str(experiment_id), revision), verification_id)
    headers = {"Cache-Control": "no-store"}
    if download:
        name = f"evidence-{experiment_id}-r{revision}-{verification_id or 'history'}.json"
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return JSONResponse(value, headers=headers)


@app.get("/projects/{project_id}/experiments/{experiment_id}/evidence-bundle")
def download_evidence(project_id: int, experiment_id: UUID, revision: int = Query(gt=0, lt=2**63)):
    with artifacts.database_errors():
        get_project(project_id)
        with closing(connect()) as db:
            content = evidence.export(db, (project_id, str(experiment_id), revision))
    name = f"experiment-evidence-{experiment_id}-r{revision}.zip"
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
    })


@app.get("/projects/{project_id}/experiments/{experiment_id}/bundle")
def download_experiment_bundle(project_id: int, experiment_id: UUID):
    get_project(project_id)
    with closing(connect()) as db:
        content = experiments.bundle(db, project_id, str(experiment_id))
    return Response(content, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="experiment-{experiment_id}.zip"',
        "Cache-Control": "no-store",
    })


@app.post("/projects/{project_id}/experiments/{experiment_id}/status")
def update_experiment(project_id: int, experiment_id: str, change: experiments.StatusChange):
    get_project(project_id)
    with closing(connect()) as db, db:
        return experiments.change_status(db, project_id, experiment_id, change)


@app.post("/projects/{project_id}/experiments/{experiment_id}/result", status_code=201)
def import_result(project_id: int, experiment_id: str, result: experiments.Result):
    get_project(project_id)
    with closing(connect()) as db, db:
        return experiments.import_result(db, project_id, experiment_id, result)


MAX_PDF_BYTES = 8 * 1024 * 1024
DOCUMENT_FIELDS = "id, project_id, filename, page_count, status"


def extract_pages(content: bytes) -> list[str]:
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            raise HTTPException(422, "Encrypted PDFs are not supported.")
        if not len(reader.pages):
            raise HTTPException(422, "The PDF has no pages.")
        return [page.extract_text() or "" for page in reader.pages]
    except HTTPException:
        raise
    except Exception as exc:
        # Malformed PDF objects can also raise built-in exceptions during extraction.
        raise HTTPException(422, "Cannot read this PDF. Check that it is not damaged.") from exc


@app.post("/projects/{project_id}/documents", status_code=201)
def upload_document(project_id: int, file: list[UploadFile] = File(...)):
    get_project(project_id)
    if len(file) != 1:
        raise HTTPException(400, "Upload one PDF at a time.")
    upload = file[0]
    filename = PureWindowsPath(upload.filename or "").name
    content = upload.file.read(MAX_PDF_BYTES + 1)
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(content) > MAX_PDF_BYTES:
        raise HTTPException(413, "The PDF exceeds the 8 MiB limit.")
    if not filename.lower().endswith(".pdf") or not content.startswith(b"%PDF-"):
        raise HTTPException(415, "Choose a PDF file with a .pdf extension.")

    pages = extract_pages(content)
    status = "ready" if any(text.strip() for text in pages) else "no_text"
    with closing(connect()) as db, db:
        document = db.execute(
            f"""INSERT INTO documents(project_id, filename, page_count, status, pdf)
                VALUES (?, ?, ?, ?, ?) RETURNING {DOCUMENT_FIELDS}""",
            (project_id, filename, len(pages), status, content),
        ).fetchone()
        db.executemany(
            "INSERT INTO document_pages(document_id, page_number, text) VALUES (?, ?, ?)",
            ((document["id"], number, text) for number, text in enumerate(pages, 1)),
        )
        return dict(document)


@app.get("/projects/{project_id}/documents")
def list_documents(project_id: int):
    get_project(project_id)
    with closing(connect()) as db:
        rows = db.execute(
            f"SELECT {DOCUMENT_FIELDS} FROM documents WHERE project_id = ? ORDER BY id DESC",
            (project_id,),
        )
        return [dict(row) for row in rows]


@app.get("/projects/{project_id}/research/search")
def search_research(project_id: int, q: str = Query(min_length=1, max_length=200)):
    get_project(project_id)
    with closing(connect()) as db:
        return search_pages(db, project_id, q)


class Question(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=200)


@app.post("/projects/{project_id}/research/answers", status_code=201)
def ask(project_id: int, body: Question):
    get_project(project_id)
    if not WORD.search(body.question):
        raise HTTPException(422, "Enter a question containing a word or number.")
    status, answer, citations = answer_question(DATABASE, project_id, body.question)
    with closing(connect()) as db, db:
        cursor = db.execute(
            """INSERT INTO research_answers(project_id, question, answer, citations, status)
               VALUES (?, ?, ?, ?, ?)""",
            (project_id, body.question, answer, json.dumps(citations), status),
        )
        return {"id": cursor.lastrowid, "question": body.question, "answer": answer,
                "citations": citations, "status": status}


@app.get("/projects/{project_id}/research/answers")
def answer_history(project_id: int):
    get_project(project_id)
    with closing(connect()) as db:
        rows = db.execute(
            """SELECT id, question, answer, citations, status FROM research_answers
               WHERE project_id = ? ORDER BY id DESC""", (project_id,),
        )
        return [dict(row, citations=json.loads(row["citations"])) for row in rows]


@app.post("/projects/{project_id}/research/plans", status_code=201)
def plan_research(project_id: int):
    run = create_run(DATABASE, get_project(project_id))
    with closing(connect()) as db, db:
        cursor = db.execute("INSERT INTO research_plans(project_id, run_json) VALUES (?, ?)",
                            (project_id, run.model_dump_json()))
        return {"id": cursor.lastrowid, **run.model_dump()}


@app.get("/projects/{project_id}/research/plans")
def plan_history(project_id: int):
    get_project(project_id)
    with closing(connect()) as db:
        rows = db.execute("SELECT id, run_json FROM research_plans WHERE project_id = ? ORDER BY id DESC",
                          (project_id,))
        return [{"id": row["id"], **json.loads(row["run_json"])} for row in rows]
