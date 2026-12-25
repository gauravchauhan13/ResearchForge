"""Local accounts and revocable browser sessions. No external identity provider."""
import argparse
import getpass
import hashlib
import hmac
import os
import secrets
import time
from contextlib import closing

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from . import db as db_mod


COOKIE = "rf_session"
LIFETIME = 12 * 3600


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    password: SecretStr = Field(min_length=12, max_length=256)


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL COLLATE NOCASE,
        salt BLOB NOT NULL, password_hash BLOB NOT NULL,
        failures INTEGER NOT NULL DEFAULT 0, retry_after INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS sessions (
        digest BLOB PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
        expires INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS project_owners (
        project_id INTEGER PRIMARY KEY REFERENCES projects(id),
        account_id INTEGER NOT NULL REFERENCES accounts(id)
    )""")


def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.get_secret_value().encode(), salt, 600_000)


def provision(db, credentials, claim_legacy=False):
    salt = secrets.token_bytes(16)
    account = db.execute("INSERT INTO accounts(username,salt,password_hash) VALUES(?,?,?)",
                         (credentials.username, salt, derive(credentials.password, salt))).lastrowid
    if claim_legacy:
        db.execute("""INSERT INTO project_owners(project_id,account_id)
                      SELECT id, ? FROM projects WHERE id NOT IN (SELECT project_id FROM project_owners)""",
                   (account,))
    return account


def digest(token):
    return hashlib.sha256(token.encode()).digest()


def sign_in(db, credentials):
    row = db.execute("SELECT * FROM accounts WHERE LOWER(username)=LOWER(?)", (credentials.username,)).fetchone()
    now = int(time.time())
    if row and row["retry_after"] > now:
        return None
    check = derive(credentials.password, row["salt"] if row else bytes(16))
    if not row or not hmac.compare_digest(check, row["password_hash"]):
        if row:
            db.execute("""UPDATE accounts SET failures=(failures+1)%5,
                          retry_after=CASE WHEN failures>=4 THEN ? ELSE 0 END WHERE id=?""",
                       (now + 60, row["id"]))
        return None
    db.execute("UPDATE accounts SET failures=0,retry_after=0 WHERE id=?", (row["id"],))
    return create_session(db, row["id"])


def create_session(db, account_id):
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), account_id, now + LIFETIME))
    return token


def check_origin(request):
    configured = os.getenv("RESEARCHFORGE_ORIGIN")
    allowed = {configured} if configured else {"http://localhost:3000", "http://127.0.0.1:3000"}
    if os.getenv("VERCEL"):
        for var in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
            host = os.getenv(var)
            if host:
                allowed.add(f"https://{host}")
    origin = request.headers.get("origin")
    if request.method == "POST" and ((origin is not None and origin not in allowed)
                                     or request.headers.get("sec-fetch-site") == "cross-site"):
        raise HTTPException(403, "Untrusted request origin.")


def authorize(db, request):
    token = request.cookies.get(COOKIE, "")
    user = db.execute("""SELECT a.id, a.username FROM accounts a JOIN sessions s ON a.id=s.account_id
                         WHERE s.digest=? AND s.expires>?""", (digest(token), int(time.time()))).fetchone()
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    if "project_id" in request.path_params:
        value = request.path_params["project_id"]
        if not value.isascii() or not value.isdecimal() or len(value) > 19 or int(value) >= 2**63 or not db.execute(
            "SELECT 1 FROM project_owners WHERE account_id=? AND project_id=?", (user["id"], int(value))
        ).fetchone():
            raise HTTPException(404, "Project not found")
    request.state.account = user


if __name__ == "__main__":
    import sqlite3
    from pydantic import ValidationError
    from . import main

    parser = argparse.ArgumentParser(description="Create a local ResearchForge account.")
    parser.add_argument("username")
    parser.add_argument("--claim-legacy", action="store_true", help="Assign all currently unowned projects")
    args = parser.parse_args()
    password = getpass.getpass("Password (12-256 characters): ")
    if password != getpass.getpass("Confirm password: "):
        parser.error("Passwords did not match.")
    try:
        credentials = Credentials(username=args.username, password=password)
    except ValidationError:
        parser.error("Use a 1-64 character username (letters, digits, dot, dash, underscore) and a 12-256 character password.")
    main.migrate_projects()
    try:
        with closing(main.connect()) as db, db:
            provision(db, credentials, args.claim_legacy)
    except db_mod.INTEGRITY_ERRORS:
        parser.error("Account already exists.")
    print("Account created.")
