import re
import sqlite3

from fastapi import HTTPException


PAGES = """
    SELECT p.document_id, d.filename, p.page_number, p.text
    FROM documents AS d JOIN document_pages AS p ON p.document_id = d.id
    WHERE d.project_id = ? AND p.text != ''
"""
WORD = re.compile(r"[^\W_]+")


def search_pages(db: sqlite3.Connection, project_id: int, query: str):
    terms = set(WORD.findall(query.casefold()))
    if not terms:
        raise HTTPException(422, "Enter at least one word or number.")

    # Keep BM25 statistics scoped to this project, including PDFs uploaded before search existed.
    if getattr(db, "is_postgres", False):
        rows = scan_pages(db, project_id, terms)
    else:
        try:
            db.execute("""CREATE VIRTUAL TABLE temp.page_search USING fts5(
                document_id UNINDEXED, filename UNINDEXED, page_number UNINDEXED, text
            )""")
        except sqlite3.OperationalError as exc:
            if "no such module: fts5" not in str(exc):
                raise
            rows = scan_pages(db, project_id, terms)
        else:
            db.execute("INSERT INTO page_search " + PAGES, (project_id,))
            # Only literal words enter MATCH, even when the user types FTS operators.
            match = " OR ".join(f'"{word}"' for word in sorted(terms))
            rows = db.execute("""
                SELECT document_id, filename, page_number,
                       snippet(page_search, 3, '', '', '…', 30) AS excerpt
                FROM page_search WHERE page_search MATCH ?
                ORDER BY bm25(page_search), document_id, page_number LIMIT 20
            """, (match,))

    results = []
    for document_id, filename, page_number, excerpt in rows:
        excerpt = " ".join(excerpt.split())
        results.append({
            "document_id": document_id,
            "filename": filename,
            "page_number": page_number,
            "excerpt": excerpt if len(excerpt) <= 300 else excerpt[:299] + "…",
            "source_label": f"{filename}, p. {page_number}",
        })
    return results


def scan_pages(db, project_id, terms):
    """Fallback for SQLite builds without FTS5. Rank by whole-word hit count."""
    hits = []
    for document_id, filename, page_number, text in db.execute(PAGES, (project_id,)):
        count = 0
        for word in WORD.finditer(text):
            if word.group().casefold() in terms:
                if not count:
                    start = max(0, word.start() - 80)
                count += 1
        if count:
            excerpt = ("…" if start else "") + text[start:start + 301]
            hits.append((-count, document_id, page_number, filename, excerpt))
    return [(doc, name, page, excerpt) for _, doc, page, name, excerpt in sorted(hits)[:20]]
