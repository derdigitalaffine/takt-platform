"""Provider compatibility retries must remain bounded and tied to the same model."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app import ai_provider
from app.routes_knowledge_interview import _complete_turn, _failure_message

MESSAGES = [{"role": "user", "content": "Beispielantwort"}]


def provider():
    return SimpleNamespace(
        model_id="gemma4:e4b", active=True, base_url="https://example.org/v1",
        text_key_enc="fixture", image_key_enc="", allow_private=False, timeout_seconds=18,
    )


@pytest.mark.parametrize("status, body, expected", [
    (400, {"error": {"code": "unsupported_parameter", "param": "reasoning_effort"}}, ai_provider.AIUnsupportedReasoning),
    (422, {"detail": [{"type": "extra_forbidden", "loc": ["body", "reasoning_effort"]}]}, ai_provider.AIUnsupportedReasoning),
    (400, {"error": {"code": "unsupported_parameter", "param": "messages"}}, ai_provider.AIProviderHTTPError),
    (400, {"error": {"code": "bad_model", "message": "Interne Provider-Angabe"}}, ai_provider.AIProviderHTTPError),
    (401, {"error": {"code": "invalid_key"}}, ai_provider.AIProviderHTTPError),
])
def test_transport_distinguishes_explicit_reasoning_rejection(monkeypatch, status, body, expected):
    async def no_dns(*args):
        return None

    monkeypatch.setattr(ai_provider, "validate_destination", no_dns)
    monkeypatch.setattr(ai_provider, "decrypt", lambda _: "fake-key")
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        return real_client(transport=httpx.MockTransport(lambda req: httpx.Response(status, json=body)), **kwargs)

    monkeypatch.setattr(ai_provider.httpx, "AsyncClient", fake_client)
    with pytest.raises(expected) as result:
        asyncio.run(ai_provider.complete(provider(), MESSAGES, reasoning_effort="low"))
    assert "Interne Provider-Angabe" not in str(result.value)
    assert "Interne Provider-Angabe" not in _failure_message(result.value)


def test_same_model_compatibility_retry_is_bounded_and_keeps_prompt(monkeypatch):
    target = provider()
    calls = []

    async def complete(selected, messages, **options):
        assert selected is target and messages == MESSAGES
        assert options["timeout_seconds"] <= target.timeout_seconds
        calls.append(options)
        if len(calls) == 1:
            raise ai_provider.AIUnsupportedReasoning()
        return '{"evidence":{}}'

    monkeypatch.setattr(ai_provider, "complete", complete)
    assert asyncio.run(_complete_turn(target, MESSAGES, lambda: target)) == ('{"evidence":{}}', True)
    assert calls[0]["reasoning_effort"] == "low"
    assert "reasoning_effort" not in calls[1] and len(calls) == 2


def test_truncated_gemma_can_retry_once_and_rechecks_authorization(monkeypatch):
    target = provider()
    attempts = []

    async def complete(selected, messages, **options):
        attempts.append(options["max_tokens"])
        if len(attempts) == 1:
            raise ai_provider.AIOutputTruncated()
        return '{"evidence":{}}'

    monkeypatch.setattr(ai_provider, "complete", complete)
    assert asyncio.run(_complete_turn(target, MESSAGES, lambda: target)) == ('{"evidence":{}}', False)
    assert attempts == [3072, 4096]

    def revoked():
        raise HTTPException(403)

    attempts.clear()
    with pytest.raises(HTTPException, match="403"):
        asyncio.run(_complete_turn(target, MESSAGES, revoked))
    assert attempts == [3072]


def test_generic_400_never_falls_back(monkeypatch):
    target = provider()
    attempts = []

    async def complete(*args, **options):
        attempts.append(options)
        raise ai_provider.AIProviderHTTPError(400, "redacted")

    monkeypatch.setattr(ai_provider, "complete", complete)
    with pytest.raises(ai_provider.AIProviderHTTPError):
        asyncio.run(_complete_turn(target, MESSAGES, lambda: target))
    assert len(attempts) == 1


def test_reasoning_only_is_not_a_final_answer(monkeypatch):
    async def reply(*args, **kwargs):
        return {"choices": [{"message": {"content": "", "reasoning_content": "nicht anzeigen"},
                             "finish_reason": "stop"}]}

    monkeypatch.setattr(ai_provider, "_request", reply)
    with pytest.raises(ai_provider.AIOutputTruncated):
        asyncio.run(ai_provider.complete(provider(), MESSAGES, reasoning_effort="low"))


@pytest.mark.parametrize("failure, text", [
    (ai_provider.AIOutputBlocked, "gefiltert"),
    (ai_provider.AIUnexpectedToolCall, "Werkzeugaufruf"),
])
def test_interview_does_not_retry_rejected_or_non_text_completion(monkeypatch, failure, text):
    target = provider()
    calls = []

    async def complete(*args, **kwargs):
        calls.append(kwargs)
        raise failure("Providerrohdaten nicht übernehmen")

    monkeypatch.setattr(ai_provider, "complete", complete)
    with pytest.raises(failure) as result:
        asyncio.run(_complete_turn(target, MESSAGES, lambda: pytest.fail("unerwarteter Retry")))
    assert len(calls) == 1
    assert text in _failure_message(result.value)
    assert "Providerrohdaten" not in _failure_message(result.value)
