"""Build metadata-only ZIPs from one read snapshot, without consulting live results."""

import re
from io import BytesIO
from urllib.parse import unquote
from zipfile import ZipFile, ZipInfo

from fastapi import HTTPException

from . import artifacts, reproducibility, validate_evidence as format_v1
from .experiments import now


SECRET = re.compile(
    r"(?i)(?:api[_ -]?key|password|passwd|secret|access[_ -]?key|token|authorization|private[_ -]?key)"
    r"\s*['\"]?\s*[:=]|\bbearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\beyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|\b(?:gh[pousr]_|github_pat_|sk-|AKIA|AIza)[\w-]{12,}"
)
PATH = re.compile(r"(?i)\b[a-z]:[\\/]|\\\\|(?:^|[\s='\"(\[{,;])/[^\s]|:/(?!/)|file://")
URL = re.compile(r"(?i)\b\w+://[^\s]*(?:@|\?|#)")


def check_text(value):
    if isinstance(value, dict):
        for key, child in value.items():
            check_text(key)
            if SECRET.search(unquote(key) + "="):
                raise HTTPException(409, "Potential secret field in snapshot. Export blocked without redaction.")
            check_text(child)
    elif isinstance(value, list):
        for child in value:
            check_text(child)
    elif isinstance(value, str):
        # Decoding a URL can introduce spaces before the userinfo delimiter.
        for text in (value, unquote(value)):
            if SECRET.search(text) or PATH.search(text) or URL.search(text):
                raise HTTPException(409, "Potential credential or absolute path in metadata. Export blocked without redaction.")


def export(db, scope):
    db.execute("PRAGMA query_only=ON")
    # artifacts.read starts BEGIN and reads the exact declarations and ordered attempts.
    evidence = artifacts.read(db, scope, None, max_records=format_v1.MAX_ATTEMPTS)
    manifest = reproducibility.read(db, *scope)
    exported_at = now()
    db.rollback()  # Release the read snapshot before serialization and ZIP validation.
    check_text(manifest)
    check_text(evidence)
    try:
        files = {
            "bundle.json": format_v1.encode(format_v1.header(manifest, evidence, exported_at)),
            "manifest.json": format_v1.encode(manifest),
            "reported-result.json": format_v1.encode(format_v1.reported(manifest)),
            "artifact-verifications.json": format_v1.encode(evidence),
            "README.txt": format_v1.README,
        }
        files[format_v1.INDEX] = format_v1.encode(format_v1.checksum_index(files))
        if (max(map(len, files.values())) > format_v1.MAX_FILE
                or sum(map(len, files.values())) > format_v1.MAX_TOTAL):
            raise HTTPException(413, "Complete evidence exceeds the bundle size limit. No partial ZIP was created.")
        output = BytesIO()
        with ZipFile(output, "w") as archive:
            for name, data in files.items():
                archive.writestr(ZipInfo(name), data)
        data = output.getvalue()
        format_v1.validate(data)
        return data
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
        raise HTTPException(409, "Stored snapshot or verification evidence is inconsistent.") from exc
