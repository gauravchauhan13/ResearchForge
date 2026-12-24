import asyncio
import sys
from contextlib import closing
from pathlib import Path

from apps.api.fixture_client import signed_in_client
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from apps.api import main
from apps.api.test_datasets import archive, picture


def test_dataset_tools_over_stdio(tmp_path, monkeypatch):
    database = tmp_path / "researchforge.db"
    monkeypatch.setattr(main, "DATABASE", database)
    with signed_in_client(main.app) as api:
        for name in ("RoadGuard", "Private", "Empty"):
            api.post("/projects", json={"name": name, "goal": "Inspect", "target_device": "CPU"}).raise_for_status()

        def save(project, filename, entries, kind="classification"):
            response = api.post(f"/projects/{project}/datasets", data={"dataset_type": kind},
                                files={"file": (filename, archive(*entries), "application/zip")})
            return response.raise_for_status().json()

        png = picture()
        old = save(1, "old.zip", [("road/a.png", png), ("curb/b.png", b"broken")])
        new = save(1, "new.zip", [("road/a.png", png), ("road/b.png", png), ("sign/c.png", png)])
        private = save(2, "private.zip", [("private/a.png", png)])
        box = b"0 .5 .5 .2 .2"
        first = save(1, "first.zip", [("classes.txt", b"road\nsign"), ("images/a.png", png),
                                      ("labels/a.txt", box)], "detection")
        second = save(1, "second.zip", [("classes.txt", b"sign\nroad"), ("images/a.png", png),
                                        ("labels/a.txt", box + b"\n" + box)], "detection")

    # Emulate a classification report saved before the type discriminator existed.
    with closing(main.connect()) as db, db:
        db.execute("UPDATE datasets SET summary_json=json_remove(summary_json, '$.dataset_type') WHERE id=?",
                   (old["id"],))

    before = database.read_bytes()
    params = StdioServerParameters(command=sys.executable, args=["-m", "apps.dataset_mcp.server"],
                                   cwd=tmp_path, env={"PYTHONPATH": str(Path(__file__).resolve().parents[2])})

    async def exercise():
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            listing, report, compare = "list_project_datasets", "get_dataset_report", "compare_dataset_versions"
            assert {tool.name for tool in tools} == {listing, report, compare}
            assert all(tool.annotations.readOnlyHint and not tool.annotations.openWorldHint for tool in tools)

            async def call(tool, **kwargs):
                reply = await client.call_tool(tool, {"project_id": 1, **kwargs})
                assert not reply.isError, reply.content
                return reply.structuredContent

            assert await call(listing, project_id=3) == {"datasets": []}
            records = (await call(listing))["datasets"]
            assert len(records) == 4
            for record, saved in zip(records, (second, first, new, old)):
                keys = {"version", "filename", "dataset_type"}
                assert set(record) == keys | {"summary"}
                assert all(record[k] == saved[k] for k in keys)
                assert record["summary"] == {k: v for k, v in saved.items() if k not in keys | {"id"}}
                assert await call(report, version=saved["version"]) == record

            async def diff(a, b):
                return await call(compare, first_version=a["version"], second_version=b["version"])

            result = await diff(old, new)
            assert result["counts"]["image_count"] == {"first": 2, "second": 3, "delta": 1}
            assert result["counts"]["corrupt_images"]["delta"] == -1
            assert result["counts"]["duplicate_images"]["delta"] == 2
            classes = result["class_distribution"]
            assert classes["road"]["valid"]["delta"] == 1
            assert classes["sign"]["membership"] == "added"
            assert classes["curb"]["membership"] == "removed" and classes["curb"]["corrupt"]["delta"] == -1
            result = await diff(first, second)
            assert result["counts"]["box_count"]["delta"] == 1
            assert result["class_distribution"]["road"]["boxes"]["delta"] == -1
            assert result["class_distribution"]["road"]["second_class_id"] == 1
            assert result["class_distribution"]["sign"]["boxes"]["delta"] == 2
            mixed = await diff(new, first)
            assert mixed["counts"]["image_count"]["delta"] == -2
            assert mixed["class_distribution"] is None
            assert {"class_distribution", "class_count", "box_count", "empty_labels"} <= mixed["not_comparable"].keys()
            assert "box_count" not in mixed["counts"]

            for tool, args, message in [
                (listing, {"project_id": 999}, "Project not found"),
                (listing, {"project_id": False}, "validation"),
                (listing, {"project_id": 0}, "validation"),
                (listing, {"project_id": 2**63}, "validation"),
                (listing, {"path": "other.db"}, "validation"),
                (report, {"version": "abc"}, "validation"),
                (report, {"version": "g"*64}, "validation"),
                (report, {"version": "0"*64}, "version not found"),
                (report, {"version": private["version"]}, "version not found"),
                (compare, {"first_version": old["version"], "second_version": private["version"]}, "version not found"),
                (compare, {"first_version": private["version"], "second_version": old["version"]}, "version not found"),
                (compare, {"first_version": old["version"]}, "validation"),
            ]:
                reply = await client.call_tool(tool, {"project_id": 1, **args})
                assert reply.isError and message in reply.content[0].text
                assert "private.zip" not in reply.content[0].text

    asyncio.run(exercise())
    assert database.read_bytes() == before
