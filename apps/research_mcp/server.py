"""Local read-only access to ResearchForge via MCP over stdio."""

import os
from contextlib import closing, contextmanager
from typing import Annotated

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from apps.api.db import ALL_DB_ERRORS, connect as db_connect
from apps.api.research import search_pages


READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
Identifier = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


class Citation(BaseModel):
    document_id: int
    filename: str
    page_number: int
    source_label: str


class SearchHit(Citation):
    excerpt: str


class SearchResults(BaseModel):
    results: list[SearchHit]


class DocumentPage(Citation):
    text: str


@contextmanager
def project_database(project_id: int, target):
    try:
        # The FTS index is connection-local. Only the main database must be read-only.
        with closing(db_connect(target, readonly=True)) as db:
            if not db.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise ValueError("Project not found.")
            yield db
    except ALL_DB_ERRORS as exc:
        raise ValueError("Cannot read the research database. Check the working directory and run FastAPI setup.") from exc


def create_server(target):
    """Bind the database on the server side. MCP callers cannot select a registry."""
    server = FastMCP("ResearchForge")

    @server.tool(annotations=READ_ONLY)
    def search_project_pages(
        project_id: Identifier,
        query: Annotated[str, Field(strict=True, min_length=1, max_length=200)],
        limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 5,
    ) -> SearchResults:
        """Search one project's PDF pages in relevance order. Returns results with excerpts and source labels."""
        with project_database(project_id, target) as db:
            try:
                return SearchResults(results=search_pages(db, project_id, query)[:limit])
            except HTTPException as exc:
                raise ValueError(exc.detail) from exc

    @server.tool(annotations=READ_ONLY)
    def get_document_page(project_id: Identifier, document_id: Identifier, page_number: Identifier) -> DocumentPage:
        """Read one project's full extracted page text and citation. PDF pages start at 1."""
        with project_database(project_id, target) as db:
            row = db.execute(
                """SELECT d.filename, p.text FROM documents AS d
                   JOIN document_pages AS p ON p.document_id = d.id
                   WHERE d.project_id = ? AND d.id = ? AND p.page_number = ?""",
                (project_id, document_id, page_number),
            ).fetchone()
        if row is None:
            raise ValueError("Document or page not found in this project.")
        filename, text = row
        return DocumentPage(
            document_id=document_id, filename=filename, page_number=page_number,
            source_label=f"{filename}, p. {page_number}", text=text,
        )

    return server


if __name__ == "__main__":
    target = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or "researchforge.db"
    create_server(target).run(transport="stdio")
