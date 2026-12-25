"""Dual-mode SQLite and PostgreSQL database adapter."""

import re
import sqlite3
from collections.abc import Sequence

try:
    import psycopg
    from psycopg import pq
except ImportError:  # pragma: no cover - local SQLite-only fallback
    psycopg = None
    pq = None


POSTGRES_PREFIXES = ("postgres://", "postgresql://")
IDENTITY_TABLES = frozenset({
    "projects", "accounts", "documents", "research_answers",
    "research_plans", "datasets", "dataset_splits", "artifact_verifications",
})
DATABASE_ERRORS = (sqlite3.OperationalError,) + (
    (psycopg.OperationalError, psycopg.errors.TransactionRollback) if psycopg else ()
)
INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + ((psycopg.IntegrityError,) if psycopg else ())
ALL_DB_ERRORS = (sqlite3.Error,) + ((psycopg.Error,) if psycopg else ())


def is_postgres_target(target) -> bool:
    return isinstance(target, str) and target.startswith(POSTGRES_PREFIXES)


def translate_sql(sql: str) -> str:
    """Convert SQLite ? and :name parameters to psycopg placeholders outside string literals."""
    out = []
    i = 0
    n = len(sql)
    in_quote = False
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_quote = not in_quote
            i += 1
        elif in_quote:
            out.append("%" * (ch == "%") + ch)
            i += 1
        elif ch == "?":
            out.append("%s")
            i += 1
        elif ch == ":" and (i == 0 or sql[i - 1] != ":") and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            out.append(f"%({sql[i + 1:j]})s")
            i = j
        elif ch == "%":
            out.append("%%")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


class PgRow:
    """sqlite3.Row-compatible row supporting both positional and column-name access."""

    __slots__ = ("_keys", "_values", "_index")

    def __init__(self, keys: tuple[str, ...], values: Sequence):
        self._keys = keys
        self._values = tuple(bytes(v) if isinstance(v, memoryview) else v for v in values)
        self._index = {k: i for i, k in enumerate(keys)}

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._values[key]
        return self._values[self._index[key]]

    def keys(self):
        return list(self._keys)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        if isinstance(other, PgRow):
            return self._keys == other._keys and self._values == other._values
        if isinstance(other, tuple):
            return self._values == other
        return NotImplemented

    def __repr__(self):
        return f"PgRow({dict(zip(self._keys, self._values))!r})"


class PgCursor:
    """sqlite3.Cursor-compatible wrapper around eager psycopg query results."""

    def __init__(self, rows: list[PgRow], rowcount: int = -1, lastrowid: int | None = None):
        self._rows = rows
        self._pos = 0
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self):
        rows = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rows

    def __iter__(self):
        while self._pos < len(self._rows):
            yield self._rows[self._pos]
            self._pos += 1


class PgConnection:
    """sqlite3.Connection-compatible wrapper around a psycopg connection."""

    is_postgres = True

    def __init__(self, dsn: str, readonly: bool = False):
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL connections")
        self._conn = psycopg.connect(dsn)
        if readonly:
            # Set read-only on each transaction, even behind a transaction pooler.
            self._conn.read_only = True

    def _begin_if_idle(self):
        if self._conn.info.transaction_status == pq.TransactionStatus.IDLE:
            self._conn.execute("BEGIN")

    def execute(self, sql: str, params=None) -> PgCursor:
        stripped = " ".join(sql.strip().split())
        upper = stripped.upper()
        if upper.startswith("PRAGMA FOREIGN_KEYS"):
            return PgCursor([])
        if upper.startswith("PRAGMA QUERY_ONLY"):
            if "ON" in upper:
                self._begin_if_idle()
                self._conn.execute("SET TRANSACTION READ ONLY")
            return PgCursor([])
        if upper == "PRAGMA TABLE_INFO(PROJECTS)":
            return self.execute(
                "SELECT column_name AS name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = 'projects'"
            )
        if upper in ("BEGIN", "BEGIN IMMEDIATE"):
            self._begin_if_idle()
            return PgCursor([])

        pg_sql = translate_sql(sql)
        appended_returning = False
        if upper.startswith("INSERT INTO ") and "RETURNING" not in upper:
            match = re.match(r"^INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\b", stripped, re.IGNORECASE)
            if match and match.group(1).lower() in IDENTITY_TABLES:
                pg_sql = pg_sql.rstrip().rstrip(";") + " RETURNING id"
                appended_returning = True

        with self._conn.cursor() as cur:
            cur.execute(pg_sql, params)
            rowcount = cur.rowcount
            if cur.description is None:
                return PgCursor([], rowcount=rowcount)
            keys = tuple(desc.name for desc in cur.description)
            rows = [PgRow(keys, row) for row in cur.fetchall()]
            lastrowid = None
            if rows and (appended_returning or ("RETURNING" in upper and "id" in keys)):
                lastrowid = rows[0]["id"]
            if appended_returning:
                return PgCursor([], rowcount=rowcount, lastrowid=lastrowid)
            return PgCursor(rows, rowcount=rowcount, lastrowid=lastrowid)

    def executemany(self, sql: str, seq_of_params):
        pg_sql = translate_sql(sql)
        with self._conn.cursor() as cur:
            cur.executemany(pg_sql, list(seq_of_params))
            return PgCursor([], rowcount=cur.rowcount)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self._conn.rollback()
        else:
            self._conn.commit()


def connect(target, readonly: bool = False):
    if is_postgres_target(target):
        return PgConnection(target, readonly=readonly)
    if readonly:
        return sqlite3.connect(f"file:{target}?mode=ro", uri=True)
    db = sqlite3.connect(target)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def migrate_postgres(db: PgConnection):
    """Create all ResearchForge tables and indexes in PostgreSQL."""
    db.execute("SELECT pg_advisory_xact_lock(72491042)")
    statements = [
        """CREATE TABLE IF NOT EXISTS projects (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            name TEXT NOT NULL,
            goal TEXT NOT NULL,
            target_device TEXT NOT NULL DEFAULT 'Unspecified',
            max_latency_ms DOUBLE PRECISION CHECK (max_latency_ms > 0),
            max_model_size_mb DOUBLE PRECISION CHECK (max_model_size_mb > 0)
        )""",
        """CREATE TABLE IF NOT EXISTS accounts (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            salt BYTEA NOT NULL,
            password_hash BYTEA NOT NULL,
            failures INTEGER NOT NULL DEFAULT 0,
            retry_after BIGINT NOT NULL DEFAULT 0
        )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS accounts_username_lower ON accounts (LOWER(username))",
        """CREATE TABLE IF NOT EXISTS sessions (
            digest BYTEA PRIMARY KEY,
            account_id BIGINT NOT NULL REFERENCES accounts(id),
            expires BIGINT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS project_owners (
            project_id BIGINT PRIMARY KEY REFERENCES projects(id),
            account_id BIGINT NOT NULL REFERENCES accounts(id)
        )""",
        """CREATE TABLE IF NOT EXISTS documents (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id),
            filename TEXT NOT NULL,
            page_count INTEGER NOT NULL,
            status TEXT NOT NULL,
            pdf BYTEA NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS documents_by_project ON documents(project_id)",
        """CREATE TABLE IF NOT EXISTS document_pages (
            document_id BIGINT NOT NULL REFERENCES documents(id),
            page_number INTEGER NOT NULL,
            text TEXT NOT NULL,
            PRIMARY KEY (document_id, page_number)
        )""",
        """CREATE TABLE IF NOT EXISTS research_answers (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id),
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            citations TEXT NOT NULL,
            status TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS answers_by_project ON research_answers(project_id)",
        """CREATE TABLE IF NOT EXISTS research_plans (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id),
            run_json TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS plans_by_project ON research_plans(project_id)",
        """CREATE TABLE IF NOT EXISTS datasets (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            project_id BIGINT NOT NULL REFERENCES projects(id),
            filename TEXT NOT NULL,
            version TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            archive BYTEA NOT NULL,
            UNIQUE(project_id, version)
        )""",
        """CREATE TABLE IF NOT EXISTS dataset_splits (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            dataset_id BIGINT NOT NULL REFERENCES datasets(id),
            settings TEXT NOT NULL,
            manifest TEXT NOT NULL,
            UNIQUE(dataset_id, settings)
        )""",
        """CREATE TABLE IF NOT EXISTS experiments (
            seq BIGINT GENERATED ALWAYS AS IDENTITY,
            id TEXT PRIMARY KEY,
            split_id BIGINT NOT NULL REFERENCES dataset_splits(id),
            specification TEXT NOT NULL,
            history TEXT NOT NULL,
            result TEXT,
            imported_at TEXT
        )""",
        "CREATE INDEX IF NOT EXISTS experiments_by_split ON experiments(split_id)",
        """CREATE TABLE IF NOT EXISTS experiment_manifests (
            project_id BIGINT NOT NULL REFERENCES projects(id),
            experiment_id TEXT NOT NULL REFERENCES experiments(id),
            revision INTEGER NOT NULL CHECK (revision > 0),
            payload TEXT NOT NULL,
            PRIMARY KEY(project_id, experiment_id, revision)
        )""",
        """CREATE TABLE IF NOT EXISTS artifact_verifications (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            project_id BIGINT NOT NULL,
            experiment_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            payload TEXT NOT NULL,
            FOREIGN KEY(project_id, experiment_id, revision)
                REFERENCES experiment_manifests(project_id, experiment_id, revision)
        )""",
        """CREATE INDEX IF NOT EXISTS verifications_by_revision
           ON artifact_verifications(project_id, experiment_id, revision)""",
    ]
    for stmt in statements:
        db.execute(stmt)
