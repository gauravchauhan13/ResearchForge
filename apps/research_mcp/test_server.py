import asyncio
import sys
from pathlib import Path

from apps.api.fixture_client import signed_in_client
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from apps.api import main
from apps.api.pdf_fixture import make_pdf


def test_research_stdio(tmp_path, monkeypatch):
    database = tmp_path / "researchforge.db"
    monkeypatch.setattr(main, "DATABASE", database)
    with signed_in_client(main.app) as api:
        def project(name):
            data = {"name": name, "goal": "Test retrieval", "target_device": "CPU"}
            return api.post("/projects", json=data).raise_for_status().json()["id"]

        def upload(project_id, name, *pages):
            files = {"file": (name, make_pdf(*pages), "application/pdf")}
            return api.post(f"/projects/{project_id}/documents", files=files).raise_for_status().json()["id"]

        first, second = project("First"), project("Second")
        full_text = "Battery battery battery. " + "Measurements. " * 30
        document = upload(first, "paper.pdf", "Battery", full_text, "")
        private = upload(second, "private.pdf", "Battery secret")
        expected = api.get(f"/projects/{first}/research/search", params={"q": "battery"}).raise_for_status().json()
        assert len(expected) == 2

    before = database.read_bytes()
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "apps.research_mcp.server"], cwd=tmp_path,
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[2])},
    )

    async def check():
        async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            assert {tool.name for tool in tools} == {"search_project_pages", "get_document_page"}
            assert all(tool.annotations.readOnlyHint for tool in tools)

            async def call(name, args):
                response = await client.call_tool(name, args)
                assert not response.isError, response.content
                return response.structuredContent

            search = {"project_id": first, "query": "battery"}
            assert await call("search_project_pages", search) == {"results": expected}
            assert await call("search_project_pages", dict(search, limit=1)) == {"results": expected[:1]}
            assert await call("search_project_pages", dict(search, query="secret")) == {"results": []}
            page = {"project_id": first, "document_id": document, "page_number": 2}
            result = await call("get_document_page", page)
            assert result["text"].strip() == full_text.strip()
            assert result["source_label"] == "paper.pdf, p. 2"
            assert result["document_id"] == document and result["page_number"] == 2
            assert (await call("get_document_page", dict(page, page_number=3)))["text"] == ""

            for tool, args, message in [
                ("get_document_page", dict(page, document_id=private, page_number=1), "not found"),
                ("get_document_page", dict(page, page_number=99), "not found"),
                ("get_document_page", dict(page, project_id=999), "Project not found"),
                ("get_document_page", dict(page, page_number=0), "page_number"),
                ("get_document_page", dict(page, document_id=False), "document_id"),
                ("search_project_pages", dict(search, project_id=999), "Project not found"),
                ("search_project_pages", dict(search, project_id=2**63), "project_id"),
                ("search_project_pages", dict(search, query="   "), "word or number"),
                ("search_project_pages", dict(search, query="x" * 201), "query"),
                ("search_project_pages", dict(search, limit=21), "limit"),
                ("search_project_pages", dict(search, limit=0), "limit"),
            ]:
                response = await client.call_tool(tool, args)
                assert response.isError
                assert message in response.content[0].text

    asyncio.run(check())
    assert database.read_bytes() == before


def test_embedded_mcp_uses_authenticated_api_registry(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    # The API and MCP must share the same target even outside the default directory.
    database = tmp_path / "isolated.sqlite"
    monkeypatch.setattr(main, "DATABASE", database)
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "wrong.sqlite"))
    for name in ("RESEARCH_LLM_URL", "RESEARCH_LLM_MODEL", "RESEARCH_LLM_KEY"):
        monkeypatch.delenv(name, raising=False)

    with TestClient(main.app) as client:
        credentials = {"username": "reader", "password": "synthetic test password"}
        client.post("/auth/signup", json=credentials).raise_for_status()
        project = {"name": "Paper", "goal": "Latency", "target_device": "CPU"}
        pid = client.post("/projects", json=project).raise_for_status().json()["id"]
        base = f"/projects/{pid}"
        client.post(base + "/documents", files={
            "file": ("study.pdf", make_pdf("", "Latency is 42 ms."), "application/pdf")
        }).raise_for_status()
        url = base + "/research/answers"
        result = client.post(url, json={"question": "latency"}).raise_for_status().json()
        assert result["status"] == "provider_error" and "RESEARCH_LLM_URL" in result["answer"]
        missing = client.post(url, json={"question": "battery"}).raise_for_status().json()
        assert missing["status"] == "insufficient_evidence"
        client.post("/auth/logout").raise_for_status()
        assert client.post(url, json={"question": "latency"}).status_code == 401
        client.post("/auth/signup", json=dict(credentials, username="other")).raise_for_status()
        assert client.post(url, json={"question": "latency"}).status_code == 404
        assert client.post(base + "/research/plans").status_code == 404
    assert not (tmp_path / "wrong.sqlite").exists()
