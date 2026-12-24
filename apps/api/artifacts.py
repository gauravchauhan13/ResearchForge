"""Hash untrusted request bytes without parsing, storing or opening a model."""

import asyncio
import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from threading import BoundedSemaphore

from fastapi import HTTPException
from starlette.requests import ClientDisconnect

from . import db as db_mod, reproducibility
from .experiments import Artifact, SHA256, now


MAX_BYTES = 8 * 1024**2
CHUNK = 64 * 1024
UPLOAD_SECONDS = 60
SLOTS = BoundedSemaphore(4)


class Declaration(Artifact):
    # Historical snapshots may lack a checksum. New result imports still require it.
    sha256: SHA256 | None = None


@contextmanager
def database_errors():
    try:
        yield
    except db_mod.DATABASE_ERRORS as exc:
        if isinstance(exc, sqlite3.OperationalError) and getattr(exc, "sqlite_errorcode", 0) & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        raise HTTPException(503, "Database busy. Retry shortly.", headers={"Retry-After": "1"}) from exc


def declarations(db, scope):
    try:
        manifest = reproducibility.read(db, *scope)
    except ValueError as exc:
        raise HTTPException(409, "Invalid stored manifest.") from exc
    if (not isinstance(manifest, dict)
            or (manifest.get("project_id"), manifest.get("experiment_id"), manifest.get("revision")) != scope
            or not isinstance(manifest.get("reported_result"), dict)):
        raise HTTPException(409, "Stored manifest identity is inconsistent.")
    items = manifest["reported_result"].get("artifacts")
    if items is None:
        items = []
    if not isinstance(items, list) or len(items) > 32:
        raise HTTPException(409, "Invalid artifact list in this revision.")
    checked = []
    names = set()
    for item in items:
        try:
            declared = Declaration.model_validate(item)
            if (declared.name in (".", "..") or declared.name.casefold() in names or declared.name != item["name"]
                    or declared.sha256 != item.get("sha256")):
                raise ValueError
        except ValueError as exc:
            raise HTTPException(409, "Invalid artifact declaration.") from exc
        names.add(declared.name.casefold())
        checked.append({"artifact_index": len(checked), "name": declared.name,
                        "declared_sha256": declared.sha256, "declared_size_bytes": declared.size_bytes})
    return checked, reproducibility.fingerprint(manifest)


def target(connect, scope, index):
    with closing(connect()) as db:
        items, fingerprint = declarations(db, scope)
    if index >= len(items):
        raise HTTPException(404, "Artifact not found in this revision.")
    return items[index], fingerprint


async def measure(request):
    headers = request.headers
    if ([v.lower() for v in headers.getlist("content-type")] != ["application/octet-stream"]
            or [v.lower() for v in headers.getlist("content-encoding")] not in ([], ["identity"])):
        raise HTTPException(415, "Send raw artifact bytes as application/octet-stream.")
    transfer = [v.lower() for v in headers.getlist("transfer-encoding")]
    if transfer and (transfer != ["chunked"] or "content-length" in headers):
        raise HTTPException(400, "Invalid transfer framing.")
    lengths = headers.getlist("content-length") + headers.getlist("x-artifact-size")
    if not lengths:
        raise HTTPException(411, "Supply Content-Length or X-Artifact-Size.")
    if len(set(lengths)) != 1 or not re.fullmatch("[0-9]{1,18}", lengths[0]):
        raise HTTPException(400, "Invalid or conflicting upload lengths.")
    expected = int(lengths[0])
    if expected > MAX_BYTES:
        raise HTTPException(413, "Artifact exceeds 8 MiB.")
    digest = hashlib.sha256()
    count = 0
    try:
        async with asyncio.timeout(UPLOAD_SECONDS) as timeout:
            loop = asyncio.get_running_loop()
            blocks = 0
            async for chunk in request.stream():
                # A buffered ASGI receive can complete without suspending the task.
                if loop.time() >= timeout.when():
                    raise TimeoutError
                count += len(chunk)
                if count > MAX_BYTES:
                    raise HTTPException(413, "Artifact exceeds 8 MiB.")
                if count > expected:
                    return count, None, 400, "Upload length differs from the supplied size."
                view = memoryview(chunk)
                for offset in range(0, len(view), CHUNK):
                    digest.update(view[offset:offset + CHUNK])
                    blocks += 1
                    if blocks % 8 == 0:
                        await asyncio.sleep(0)
                del view
            if loop.time() >= timeout.when():
                raise TimeoutError
    except TimeoutError:
        return count, None, 408, "Upload timed out."
    except (ClientDisconnect, OSError):
        return count, None, 400, "Upload interrupted."
    if count != expected:
        return count, None, 400, "Incomplete upload."
    if not count:
        return 0, None, 422, "The selected file is empty."
    return count, digest.hexdigest(), 201, None


def comparison(item, digest):
    if digest is None:
        return "unavailable"
    if item["declared_sha256"] is None:
        return "missing_checksum"
    return "matched" if digest == item["declared_sha256"] else "mismatch"


def save(connect, scope, item, fingerprint, measurement):
    count, digest, status, failure = measurement
    outcome = comparison(item, digest)
    with database_errors():
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            items, current = declarations(db, scope)
            if current != fingerprint or item not in items:
                raise HTTPException(409, "Manifest changed during upload. Reload before retrying.")
            payload = dict(item, schema_version=1, project_id=scope[0], experiment_id=scope[1],
                           manifest_revision=scope[2], manifest_sha256=fingerprint,
                           computed_sha256=digest, observed_size_bytes=count, outcome=outcome,
                           verified_at=now(), method="sha256-stream-v1", failure=failure)
            cursor = db.execute(
                """INSERT INTO artifact_verifications(project_id, experiment_id, revision, payload)
                   VALUES(?,?,?,?)""", (*scope, json.dumps(payload)))
            return dict(payload, verification_id=cursor.lastrowid), status


def read(db, scope, verification_id, *, max_records=None):
    db.execute("BEGIN")
    items, fingerprint = declarations(db, scope)
    query = """SELECT id, payload FROM artifact_verifications
               WHERE project_id=? AND experiment_id=? AND revision=?"""
    args = scope
    if verification_id is not None:
        query += " AND id=?"
        args = (*scope, verification_id)
    records = []
    query += " ORDER BY id DESC"
    if max_records is not None:
        query += " LIMIT ?"
        args = (*args, max_records + 1)
    for row in db.execute(query, args):
        if max_records is not None and len(records) >= max_records:
            raise HTTPException(413, f"Evidence bundle exceeds {max_records} attempts. No history was truncated.")
        try:
            evidence = json.loads(row["payload"])
            index = evidence["artifact_index"]
            if type(index) is not int or not 0 <= index < len(items):
                raise ValueError
            item = items[index]
            digest = evidence["computed_sha256"]
            if (evidence["manifest_sha256"] != fingerprint
                    or (evidence["project_id"], evidence["experiment_id"], evidence["manifest_revision"]) != scope
                    or any(evidence[k] != v for k, v in item.items())
                    or (digest is not None and not re.fullmatch("[a-f0-9]{64}", digest))
                    or evidence["outcome"] != comparison(item, digest)):
                raise ValueError
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Evidence disagrees with the stored manifest.") from exc
        records.append(dict(evidence, verification_id=row["id"]))
    if verification_id is not None:
        if not records:
            raise HTTPException(404, "Verification not found in this revision.")
        return records[0]
    latest = {}
    for record in records:
        latest.setdefault(record["artifact_index"], record)
    summary = []
    for item in items:
        attempt = latest.get(item["artifact_index"])
        initial = "unverified" if item["declared_sha256"] else "missing_checksum"
        summary.append(dict(item, outcome=attempt["outcome"] if attempt else initial,
                            latest_verification_id=attempt["verification_id"] if attempt else None))
    return {"manifest_revision": scope[2], "summary": summary, "history": records}
