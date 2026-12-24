"""Read saved ResearchForge dataset inspections over local MCP stdio."""

import asyncio
import json
import os
from contextlib import closing
from typing import Annotated

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from apps.api.db import ALL_DB_ERRORS, connect as db_connect


server = Server("ResearchForge datasets")
Version = Annotated[str, Field(pattern=r"^[0-9a-fA-F]{64}$", max_length=64,
                               description="Full SHA-256 archive version (64 hex digits)")]


class Project(BaseModel):
    """List saved dataset versions and inspection summaries, newest first."""

    model_config = ConfigDict(strict=True, extra="forbid")
    project_id: int = Field(ge=1, le=2**63 - 1)


class Report(Project):
    """Read the inspection report for an exact version in this project."""

    version: Version


class Compare(Project):
    """Compare two saved versions in one project. Deltas are second minus first."""

    first_version: Version
    second_version: Version


TOOLS = {
    "list_project_datasets": Project,
    "get_dataset_report": Report,
    "compare_dataset_versions": Compare,
}
IMAGE_COUNTS = ("valid_images", "corrupt_images", "duplicate_images")
LABEL_COUNTS = ("box_count", "empty_labels", "missing_labels", "invalid_labels", "unmatched_labels")
SELECT_REPORT = "SELECT version, filename, summary_json FROM datasets WHERE project_id = ?"


def report(row):
    version, filename, raw = row
    saved = json.loads(raw)
    kind = saved.get("dataset_type", "classification")
    fields = (*IMAGE_COUNTS, "class_count", "class_distribution")
    if kind == "detection":
        fields += ("image_count", "class_names", *LABEL_COUNTS)
    return {"version": version, "filename": filename, "dataset_type": kind,
            "summary": {key: saved[key] for key in fields}}


def lookup(db, project_id, version):
    row = db.execute(SELECT_REPORT + " AND version = ?", (project_id, version.lower())).fetchone()
    if row is None:
        raise ValueError("Dataset version not found in this project.")
    return report(row)


def difference(first, second):
    return {"first": first, "second": second, "delta": second - first}


def compare(first, second):
    a, b = first["summary"], second["summary"]
    counts = {key: difference(a[key], b[key]) for key in IMAGE_COUNTS}
    counts["image_count"] = difference(a["valid_images"] + a["corrupt_images"],
                                       b["valid_images"] + b["corrupt_images"])
    result = {
        "first": {key: first[key] for key in ("version", "dataset_type", "filename")},
        "second": {key: second[key] for key in ("version", "dataset_type", "filename")},
        "counts": counts, "class_distribution": None, "not_comparable": {},
    }
    if first["dataset_type"] != second["dataset_type"]:
        result["not_comparable"] = {
            "class_count": "Image folders and declared detection classes have different definitions.",
            "class_distribution": "Classification counts images. Detection counts bounding boxes.",
            "class_names": "Only detection defines ordered class IDs.",
            **{key: "Detection only." for key in LABEL_COUNTS},
        }
        return result

    detection = first["dataset_type"] == "detection"
    counts["class_count"] = difference(a["class_count"], b["class_count"])
    if detection:
        counts.update({key: difference(a[key], b[key]) for key in LABEL_COUNTS})
        old_ids = {name: i for i, name in enumerate(a["class_names"])}
        new_ids = {name: i for i, name in enumerate(b["class_names"])}
    old, new = a["class_distribution"], b["class_distribution"]
    distribution = {}
    for name in sorted(old.keys() | new.keys()):
        change = "added" if name not in old else "removed" if name not in new else "present_in_both"
        item = {"membership": change}
        if detection:
            item["boxes"] = difference(old.get(name, 0), new.get(name, 0))
            item["first_class_id"] = old_ids.get(name)
            item["second_class_id"] = new_ids.get(name)
        else:
            for key in ("valid", "corrupt"):
                item[key] = difference(old.get(name, {}).get(key, 0), new.get(name, {}).get(key, 0))
        distribution[name] = item
    result["class_distribution"] = distribution
    return result


@server.list_tools()
async def list_tools():
    return [
        Tool(name=name, description=model.__doc__, inputSchema=model.model_json_schema(),
             annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
        for name, model in TOOLS.items()
    ]


@server.call_tool()
async def call_tool(name, arguments):
    if name not in TOOLS:
        raise ValueError("Unknown dataset tool.")
    args = TOOLS[name].model_validate(arguments)
    project_id = args.project_id
    try:
        db_url = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
        target = db_url if db_url else "researchforge.db"
        with closing(db_connect(target, readonly=True)) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise ValueError("Project not found.")
            if isinstance(args, Report):
                return lookup(db, project_id, args.version)
            if isinstance(args, Compare):
                return compare(lookup(db, project_id, args.first_version),
                               lookup(db, project_id, args.second_version))
            rows = db.execute(SELECT_REPORT + " ORDER BY id DESC", (project_id,))
            return {"datasets": [report(row) for row in rows]}
    except ALL_DB_ERRORS as exc:
        raise ValueError("Cannot read the dataset database. Check the working directory and FastAPI setup.") from exc


async def main():
    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
