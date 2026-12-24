import json

import httpx
import pytest
from apps.api.fixture_client import signed_in_client

from apps.api import main, planning
from apps.api.pdf_fixture import make_pdf


URL = "/projects/1/research/plans"
PROJECT = {"goal": "Detect road damage", "target_device": "Pixel 8",
           "max_latency_ms": 40, "max_model_size_mb": 12.5}
QUOTE = "Road damage detection used MobileNet."
PLAN = {"baseline": "MobileNet", "candidate": "EfficientNet", "metric": "F1",
        "validation": "grouped", "target_device": "Pixel 8", "max_latency_ms": 40,
        "max_model_size_mb": 12.5, "claims": [{"source": 1, "quote": QUOTE}]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "DATABASE", tmp_path / "researchforge.db")
    monkeypatch.setenv("RESEARCH_LLM_URL", "http://fake.invalid/chat")
    monkeypatch.setenv("RESEARCH_LLM_MODEL", "test")
    monkeypatch.delenv("RESEARCH_LLM_KEY", raising=False)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("Unexpected provider call"))
    with signed_in_client(main.app) as api:
        for name in ("First", "Second"):
            api.post("/projects", json=dict(PROJECT, name=name)).raise_for_status()
        yield api


@pytest.fixture
def pages(monkeypatch):
    async def retrieve(*args):
        return [{"document_id": 1, "filename": "study.pdf", "page_number": 2,
                 "source_label": "study.pdf, p. 2", "text": QUOTE}]
    monkeypatch.setattr(planning, "retrieve", retrieve)


@pytest.fixture
def provider(monkeypatch):
    def setup(*plans):
        calls = []

        def post(url, **kwargs):
            body = kwargs["json"]
            assert "tools" not in body and not kwargs["headers"]
            assert len(calls) < len(plans), "Provider call budget exceeded"
            plan = plans[len(calls)]
            calls.append(json.loads(body["messages"][1]["content"]))
            if isinstance(plan, Exception):
                raise plan
            content = json.dumps({"plan": plan})
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"choices": [{"message": {"content": content}}]})
        monkeypatch.setattr(httpx, "post", post)
        return calls
    return setup


def test_plan_with_real_mcp_is_scoped_and_saved(client, provider):
    for project, text in [(1, QUOTE), (2, "Private road damage study.")]:
        client.post(f"/projects/{project}/documents",
                    files={"file": ("study.pdf", make_pdf("", text))}).raise_for_status()
    calls = provider(PLAN)
    run = client.post(URL).raise_for_status().json()
    assert run["status"] == "approved" and run["plan"] == PLAN
    assert run["request"] == PROJECT and run["critique"] == []
    assert run["evidence"] == [{"document_id": 1, "filename": "study.pdf",
                               "page_number": 2, "source_label": "study.pdf, p. 2"}]
    assert calls == [{"project": PROJECT, "sources": [{"source": 1, "text": QUOTE}]}]
    assert client.get("/projects/2/research/plans").json() == []
    with signed_in_client(main.app) as reopened:
        assert reopened.get(URL).json() == [run]


@pytest.mark.parametrize("field,value", [
    ("target_device", "GPU"), ("max_latency_ms", None), ("max_model_size_mb", 18),
])
def test_critic_corrects_constraints(client, pages, provider, field, value):
    calls = provider(dict(PLAN, **{field: value}), PLAN)
    run = client.post(URL).json()
    assert run["status"] == "approved" and run["plan"] == PLAN
    assert field in calls[1]["feedback"][0] and field in run["trace"][2]
    assert calls[1]["sources"] == calls[0]["sources"]


@pytest.mark.parametrize("claims", [
    [], [{"quote": QUOTE}], [{"source": 0, "quote": QUOTE}],
    [{"source": 2, "quote": QUOTE}], [{"source": 1, "quote": "Accuracy reached 99%."}],
])
def test_unsupported_claims_stop_after_one_revision(client, pages, provider, claims):
    invalid = dict(PLAN, claims=claims)
    calls = provider(invalid, invalid)
    run = client.post(URL).json()
    assert run["status"] == "needs_review" and run["critique"]
    assert len(calls) == 2 and "Revision limit" in run["trace"][-1]
    assert client.get(URL).json() == [run]


def test_no_provider_or_pages_preserves_request(client, monkeypatch):
    monkeypatch.delenv("RESEARCH_LLM_MODEL")
    first = client.post(URL).json()
    assert first["status"] == "unconfigured" and first["request"] == PROJECT
    monkeypatch.setenv("RESEARCH_LLM_MODEL", "test")
    second = client.post(URL).json()
    assert second["status"] == "insufficient_evidence" and second["plan"] is None
    assert client.get(URL).json() == [second, first]
    assert client.post("/projects/99/research/plans").status_code == 404


def test_provider_can_decline_insufficient_evidence(client, pages, provider):
    calls = provider(None)
    run = client.post(URL).json()
    assert run["status"] == "insufficient_evidence" and run["plan"] is None
    assert len(calls) == 1 and client.get(URL).json() == [run]


def test_unset_limits_are_not_invented(client, pages, provider):
    client.post("/projects", json={"name": "Free", "goal": "Road", "target_device": "Pixel 8"}).raise_for_status()
    calls = provider(PLAN, dict(PLAN, max_latency_ms=None, max_model_size_mb=None))
    run = client.post("/projects/3/research/plans").json()
    assert run["status"] == "approved" and len(calls[1]["feedback"]) == 2


def test_retrieval_error_saved_without_provider_call(client, monkeypatch):
    async def unavailable(*args):
        raise RuntimeError("Unavailable")
    monkeypatch.setattr(planning, "retrieve", unavailable)
    run = client.post(URL).json()
    assert run["status"] == "retrieval_error" and client.get(URL).json() == [run]


@pytest.mark.parametrize("reply", [httpx.ReadTimeout("private detail"), dict(PLAN, tool="train")])
def test_provider_errors(client, pages, provider, reply):
    provider(reply)
    run = client.post(URL).json()
    assert run["status"] == "provider_error" and run["plan"] is None
    assert "private detail" not in str(run)
    assert client.get(URL).json() == [run]
