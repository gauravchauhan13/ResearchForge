"""Authenticated test client for disposable fixture and evaluation databases."""
import secrets
import time
from contextlib import closing, contextmanager

from fastapi.testclient import TestClient

from . import auth, main


_token = secrets.token_urlsafe(32)


@contextmanager
def signed_in_client(app):
    # Seed a session directly in the disposable fixture. Login is tested separately.
    with TestClient(app) as client:
        with closing(main.connect()) as db, db:
            if not db.execute("SELECT 1 FROM accounts").fetchone():
                db.execute("INSERT INTO accounts(username, salt, password_hash) VALUES ('fixture', X'', X'')")
                db.execute("INSERT INTO project_owners SELECT id, 1 FROM projects")
                db.execute("INSERT INTO sessions VALUES (?, 1, ?)", (auth.digest(_token), int(time.time()) + 3600))
        client.cookies.set(auth.COOKIE, _token)
        yield client
