"""Run the synthetic retrieval benchmark with python -m apps.api.evaluate."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from apps.api.fixture_client import signed_in_client

from . import main
from .pdf_fixture import make_pdf


PAPERS = {
    "notes.pdf": (
        "Latency budget template. Latency budget pending.",
        "Battery testing starts tomorrow.",
        "Throughput reached forty frames per second.",
    ),
    "results.pdf": (
        "The approved latency budget is fifty milliseconds per frame.",
        "Battery tests measured battery life and battery temperature.",
        "The camera weighs thirty grams.",
    ),
}

# Each positive label identifies the page answering the intended information need.
QUERIES = {
    "throughput": ("notes.pdf", 3),
    "battery": ("results.pdf", 2),  # Measurements, not the test schedule.
    "latency budget": ("results.pdf", 1),  # Approved limit, not the template.
    "volcano": None,
}


def first_rank(results, expected):
    for rank, row in enumerate(results, 1):
        if (row["filename"], row["page_number"]) == expected:
            return rank
    return None


def metrics(ranks):
    """One rank per answerable query. None represents a missed relevant page."""
    if not ranks:
        raise ValueError("At least one answerable query is required")
    recall = sum(rank is not None and rank <= 5 for rank in ranks) / len(ranks)
    mrr = sum(1 / rank for rank in ranks if rank is not None) / len(ranks)
    return recall, mrr


def evaluate():
    # Override the database before FastAPI startup and keep it isolated through shutdown.
    with TemporaryDirectory() as folder, patch.object(main, "DATABASE", Path(folder) / "evaluation.sqlite3"):
        with signed_in_client(main.app) as client:
            project = client.post("/projects", json={
                "name": "Synthetic evaluation", "goal": "Retrieve evidence", "target_device": "CPU",
            }).raise_for_status().json()
            base = f"/projects/{project['id']}"
            for filename, pages in PAPERS.items():
                client.post(
                    f"{base}/documents",
                    files={"file": (filename, make_pdf(*pages), "application/pdf")},
                ).raise_for_status()

            ranks = {}
            negatives = {}
            for query, expected in QUERIES.items():
                results = client.get(
                    f"{base}/research/search", params={"q": query}
                ).raise_for_status().json()
                if expected is None:
                    negatives[query] = not results
                else:
                    ranks[query] = first_rank(results, expected)
            return ranks, negatives


if __name__ == "__main__":
    ranks, negatives = evaluate()
    for query, rank in ranks.items():
        filename, page = QUERIES[query]
        print(f"{query!r} -> {filename}, p. {page} | rank {rank or 'miss'}")
    for query, passed in negatives.items():
        print(f"{query!r} -> expected no results | {'PASS' if passed else 'FAIL'}")
    recall, mrr = metrics(list(ranks.values()))
    print(f"Recall@5 = {recall:.4f}   MRR = {mrr:.4f}   ({len(ranks)} answerable queries)")
    print(f"No-match checks passed = {sum(negatives.values())}/{len(negatives)}")
