import sqlite3
from pathlib import Path

import pytest

from apps.api import main
from apps.api.evaluate import evaluate, first_rank, metrics


def test_metrics_cutoff_and_miss():
    recall, mrr = metrics([1, 5, 6, None])
    assert recall == 0.5
    assert mrr == pytest.approx((1 + 1 / 5 + 1 / 6) / 4)
    assert metrics([None]) == (0, 0)
    with pytest.raises(ValueError):
        metrics([])


def test_rank_requires_both_document_and_page():
    results = [
        {"filename": "other.pdf", "page_number": 2},
        {"filename": "paper.pdf", "page_number": 1},
        {"filename": "paper.pdf", "page_number": 2},
    ]
    assert first_rank(results, ("paper.pdf", 2)) == 3
    assert first_rank(results, ("paper.pdf", 3)) is None


def test_reproducible_isolated_evaluation(monkeypatch, tmp_path):
    original = main.DATABASE
    connect = sqlite3.connect
    paths = set()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))

    def guarded_connect(database, *args, **kwargs):
        path = Path(database).resolve()
        assert path.is_relative_to(tmp_path.resolve())
        assert path.name == "evaluation.sqlite3"
        paths.add(path)
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", guarded_connect)
    for _ in range(2):
        ranks, negatives = evaluate()
        assert ranks == {"throughput": 1, "battery": 1, "latency budget": 2}
        assert negatives == {"volcano": True}
        assert metrics(list(ranks.values())) == pytest.approx((1, 5 / 6))
        assert main.DATABASE == original
        assert all(not path.exists() for path in paths)
    assert len(paths) == 2
