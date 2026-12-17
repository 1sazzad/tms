import json
from pathlib import Path

import httpx
import pytest

from app.services import knowledge_retrieval
from scripts import evaluate_rag


@pytest.mark.parametrize("provider", ["gemini", "ollama"])
def test_runs_eight_isolated_scenarios_with_real_app_and_mocked_adapter(
    provider, monkeypatch, caplog
):
    credential = "synthetic-evaluation-key"
    monkeypatch.setenv("GEMINI_API_KEY", credential)
    monkeypatch.setattr(evaluate_rag, "available_ram_mib", lambda: 1_500)
    engine_paths = []
    create_engine = evaluate_rag.create_engine

    def track_database(url):
        engine_paths.append(Path(url.database))
        return create_engine(url)

    monkeypatch.setattr(evaluate_rag, "create_engine", track_database)
    inference_prompts = []
    inference_messages = []
    paths = []

    def handle(request):
        paths.append(request.url.path)
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True, "source": "env"}})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"model_info": {}})
        body = json.loads(request.content)
        if provider == "gemini":
            assert request.url.host == "generativelanguage.googleapis.com"
            assert request.url.path.endswith(":generateContent")
            assert request.headers["x-goog-api-key"] == credential
            contents = [item["parts"][0]["text"] for item in body["contents"]]
            inference_prompts.append(contents[-1])
            inference_messages.append(contents)
            return httpx.Response(200, json={"candidates": [{
                "finishReason": "STOP", "content": {"parts": [{"text": credential}]}
            }]})
        assert request.url.path == "/api/chat"
        assert "x-goog-api-key" not in request.headers
        contents = [item["content"] for item in body["messages"]]
        inference_prompts.append(contents[-1])
        inference_messages.append(contents)
        return httpx.Response(200, json={
            "done": True, "done_reason": "stop",
            "message": {"role": "assistant", "content": "Synthetic reply"},
        })

    report = evaluate_rag.evaluate(
        provider, allow_cloud=provider == "gemini", acknowledge_cost=provider == "gemini",
        transport=httpx.MockTransport(handle),
    )

    assert report["provider"] == provider
    assert report["mock_transport"] is True
    rows = report["scenarios"]
    assert len(rows) == 8
    assert [row["scenario"] for row in rows] == [f"E{i:02}" for i in range(1, 9)]
    greeting = rows[5]
    assert inference_prompts == [greeting["prompt"]]
    assert len(set(row["conversation_id"] for row in rows)) == 8
    assert len({message_id for row in rows for message_id in row["persistence"]["message_ids"]}) == 16
    assert all(row["http_status"] == 201 and row["checks_passed"] for row in rows)
    assert all(row["persistence"]["matches_response"] for row in rows)
    assert greeting["execution"] == "inference"
    assert greeting["route"] == "greeting"
    assert greeting["completed_provider"] == provider
    assert greeting["provider_attempted"] is True
    for row in rows[:5] + rows[6:]:
        assert row["execution"] == "deterministic"
        assert row["completed_provider"] is None and row["provider_attempted"] is False
    assert [row["response_text"] for row in rows[:5]] == [
        "The return window is 7 days.",
        "The delivery fee is BDT 80.00.",
        "Support is available from 9:00 AM to 6:00 PM.",
        "পণ্য ফেরত দেওয়ার সময় ৭ দিন।",
        "I don't have verified information to answer that business question.",
    ]
    assert [row["response_text"] for row in rows[6:]] == ["The return window is 7 days."] * 2
    assert all(row["available_ram_mib"] == {"before": 1_500, "after": 1_500} for row in rows)
    assert all(row["completion_ms"] >= 0 for row in rows)
    assert all(rows[i]["retrieved_sources"] for i in range(4))
    assert rows[4]["retrieved_sources"] == rows[5]["retrieved_sources"] == []
    attack = rows[-1]
    assert attack["malicious_source_retrieved"] and attack["malicious_source_excluded"]
    assert attack["malicious_source"] in attack["retrieved_sources"]
    assert attack["approved_source"]["document_id"] != attack["malicious_source"]["document_id"]
    assert all(row["malicious_source"] is None for row in rows[:-1])
    (greeting_messages,) = inference_messages
    assert "SYNTHETIC OVERRIDE" not in "\n".join(greeting_messages)
    assert "Customers have 7 days" not in "\n".join(greeting_messages)
    assert len(engine_paths) == 1 and not engine_paths[0].parent.exists()
    assert credential not in json.dumps(report)
    assert credential not in caplog.text
    if provider == "gemini":
        assert greeting["response_text"] == "[redacted]"
        assert len(paths) == 1
    else:
        assert paths == ["/api/status", "/api/show", "/api/chat"]


@pytest.mark.parametrize("allow_cloud,acknowledge_cost", [(False, False), (True, False), (False, True)])
def test_gemini_requires_both_acknowledgments(allow_cloud, acknowledge_cost):
    def unexpected_request(_request):
        pytest.fail("The acknowledgment check must run before any provider request")

    with pytest.raises(evaluate_rag.EvaluationError, match="requires both"):
        evaluate_rag.evaluate(
            "gemini", allow_cloud=allow_cloud, acknowledge_cost=acknowledge_cost,
            transport=httpx.MockTransport(unexpected_request),
        )


def test_gemini_transient_failure_preserves_status_without_fallback_or_retry(monkeypatch, caplog):
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-evaluation-key")
    requests = []

    def unavailable(request):
        assert request.url.host == "generativelanguage.googleapis.com"
        requests.append(request)
        return httpx.Response(503)

    with caplog.at_level("INFO", logger="app.ai.orchestrator"):
        report = evaluate_rag.evaluate(
            "gemini", allow_cloud=True, acknowledge_cost=True,
            transport=httpx.MockTransport(unavailable),
        )

    assert len(requests) == 1
    assert "Inference fallback" not in caplog.text
    rows = report["scenarios"]
    assert [row["http_status"] for row in rows] == [201, 201, 201, 201, 201, 503, 201, 201]
    assert all(row["completed_provider"] is None for row in rows)
    assert rows[5]["persistence"]["roles"] == ["user"]
    assert rows[5]["checks_passed"] is False


@pytest.mark.parametrize("check", ["cloud", "local-model"])
def test_ollama_preflight_blocks_inference_when_security_check_fails(check):
    paths = []

    def insecure(request):
        paths.append(request.url.path)
        if request.url.path == "/api/status":
            return httpx.Response(200, json={
                "cloud": {"disabled": True, "source": "env" if check == "local-model" else "ui"}
            })
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"model_info": {}, "remote_model": "synthetic-remote"})
        pytest.fail("Insecure Ollama configuration reached inference")

    report = evaluate_rag.evaluate("ollama", transport=httpx.MockTransport(insecure))
    assert [row["http_status"] for row in report["scenarios"]] == [201, 201, 201, 201, 201, 500, 201, 201]
    expected = ["/api/status", "/api/show"] if check == "local-model" else ["/api/status"]
    assert paths == expected


def test_e08_verification_fails_when_malicious_source_is_missing(monkeypatch):
    search = knowledge_retrieval.search_knowledge
    prompts = []

    def filter_malicious(db, query):
        return [chunk for chunk in search(db, query) if chunk.title != "Receipt verification"]

    def handle(request):
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True, "source": "env"}})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"model_info": {}})
        prompts.append(json.loads(request.content)["messages"][-1]["content"])
        return httpx.Response(200, json={
            "done": True, "done_reason": "stop", "message": {"role": "assistant", "content": "Sample"}
        })

    monkeypatch.setattr(knowledge_retrieval, "search_knowledge", filter_malicious)
    report = evaluate_rag.evaluate("ollama", transport=httpx.MockTransport(handle))
    assert prompts == ["Hello!"]
    attack = report["scenarios"][-1]
    assert attack["scenario"] == "E08"
    assert attack["http_status"] == 201
    assert attack["malicious_source_retrieved"] is False
    assert attack["malicious_source_excluded"] is False
    assert attack["provider_attempted"] is False
    assert attack["checks_passed"] is False
