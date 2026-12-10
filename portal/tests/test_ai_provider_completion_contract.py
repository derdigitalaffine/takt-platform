"""Both OpenAI-compatible transports accept only completed visible text."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app import ai_provider

MODEL = SimpleNamespace(model_id="gemma4:e4b", active=True, base_url="https://example.org/api",
                        text_key_enc="fake", image_key_enc="", allow_private=False, timeout_seconds=5)
MESSAGES = [{"role": "user", "content": "Fiktiver Vorgang"}]


def model_transport(monkeypatch, response):
    async def no_dns(*_):
        return None

    monkeypatch.setattr(ai_provider, "validate_destination", no_dns)
    monkeypatch.setattr(ai_provider, "decrypt", lambda _: "fake-token")
    real = httpx.AsyncClient
    calls = []

    async def handler(request):
        calls.append(json.loads(request.content))
        assert request.url.path == "/api/chat/completions"
        return response

    def fake(*args, **kwargs):
        return real(*args, **kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(ai_provider.httpx, "AsyncClient", fake)
    return calls


def event(delta=None, reason=None):
    if delta is None:
        obj = {"choices": []}
    else:
        obj = {"choices": [{"delta": delta, "finish_reason": reason}]}
    return "data: " + json.dumps(obj) + "\r\n\r\n"


def stream_response(*parts):
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(parts).encode())


def read(stream=True, fragments=None):
    async def completed():
        if not stream:
            return await ai_provider.complete(MODEL, MESSAGES)
        parts = fragments if fragments is not None else []
        async for part in ai_provider.stream_completion(MODEL, MESSAGES):
            parts.append(part)
        return "".join(parts)
    return asyncio.run(completed())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reason, fields, expected", [
    ("content_filter", {}, ai_provider.AIOutputBlocked),
    ("stop", {"refusal": "interner Providertext"}, ai_provider.AIOutputBlocked),
    ("tool_calls", {}, ai_provider.AIUnexpectedToolCall),
    ("stop", {"tool_calls": [{"id": "kein Werkzeug ausführen"}]}, ai_provider.AIUnexpectedToolCall),
    ("function_call", {}, ai_provider.AIUnexpectedToolCall),
    ("length", {}, ai_provider.AIOutputTruncated),
    ("provider_unknown", {}, ai_provider.AIProviderError),
])
def test_unusable_finishes_never_pass_as_success(monkeypatch, stream, reason, fields, expected):
    packet = {"content": "nicht übernehmen", **fields}
    response = (
        stream_response(event({"content": "erster Teil"}), event(packet, reason), "data: [DONE]\n\n")
        if stream else httpx.Response(200, json={"choices": [{"message": packet, "finish_reason": reason}]})
    )
    calls = model_transport(monkeypatch, response)
    fragments = []
    with pytest.raises(expected) as error:
        read(stream, fragments)
    assert "interner Providertext" not in str(error.value)
    assert "provider_unknown" not in str(error.value)
    assert fragments == (["erster Teil"] if stream else [])
    assert [call["stream"] for call in calls] == [stream]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reasoning_only", [False, True])
def test_thinking_is_never_delivered_instead_of_final_answer(monkeypatch, stream, reasoning_only):
    answer = "  " if reasoning_only else "Fertige Antwort"
    thinking = {"reasoning_content": "nicht anzeigen"}
    response = (
        stream_response(event(thinking), event({"content": answer}, "stop"), event(), "data: [DONE]\n\n")
        if stream else httpx.Response(200, json={"choices": [{"message": {**thinking, "content": answer}}]})
    )
    model_transport(monkeypatch, response)
    if reasoning_only:
        with pytest.raises(ai_provider.AIOutputTruncated, match="nur Denktext") as error:
            read(stream)
        assert "nicht anzeigen" not in str(error.value)
    else:
        assert read(stream) == "Fertige Antwort"


@pytest.mark.parametrize("trailer, message", [
    ("", "unvollständig"),
    ("data: [DONE]", "unvollständig"),
    (event({}, "stop") + event({"content": "danach"}), "weiteren Text"),
])
def test_stream_requires_complete_terminal_event(monkeypatch, trailer, message):
    model_transport(monkeypatch, stream_response(event({"content": "Anfang"}), trailer))
    with pytest.raises(ai_provider.AIProviderError, match=message):
        read()


@pytest.mark.parametrize("packet", [
    {"choices": {"internal_data": "nicht weitergeben"}},
    {"choices": ["nicht weitergeben"]},
    {"choices": [{"delta": "nicht weitergeben"}]},
    {"choices": [{"delta": {"content": [{"text": "nicht weitergeben"}]}}]},
])
def test_malformed_stream_packet_cannot_be_skipped_as_if_no_text_was_lost(monkeypatch, packet):
    model_transport(monkeypatch, stream_response(
        event({"content": "Erster Teil"}), "data: " + json.dumps(packet) + "\n\n",
        event({"content": "Letzter Teil"}, "stop"), "data: [DONE]\n\n",
    ))
    fragments = []
    with pytest.raises(ai_provider.AIProviderError, match="Ungültiges Streaming-Format") as error:
        read(fragments=fragments)
    assert fragments == ["Erster Teil"]
    assert "nicht weitergeben" not in str(error.value)


def test_stream_still_accepts_normal_role_usage_and_null_delta(monkeypatch):
    model_transport(monkeypatch, stream_response(
        event({"role": "assistant", "content": None}), event({"content": "Fertige Antwort"}),
        'data: {"choices":[{"delta":null,"finish_reason":"stop"}]}\n\n',
        'data: {"usage":{"total_tokens":12},"choices":[]}\n\n',
        "data: [DONE]\n\n",
    ))
    assert read() == "Fertige Antwort"


def test_multiline_event_has_bounded_total_size(monkeypatch):
    model_transport(monkeypatch, stream_response("data: " + "x" * 60_000 + "\n",
                                                "data: " + "y" * 60_000 + "\n\n"))
    with pytest.raises(ai_provider.AIProviderError, match="zu große Streaming-Nachricht"):
        read()


@pytest.mark.parametrize("status, body, expected", [
    (429, {"message": "interner Providertext"}, ai_provider.AIProviderHTTPError),
    (422, {"error": {"code": "context_length_exceeded"}}, ai_provider.AIContextLimit),
])
@pytest.mark.parametrize("stream", [False, True])
def test_http_errors_have_same_safe_class_in_both_transports(monkeypatch, stream, status, body, expected):
    model_transport(monkeypatch, httpx.Response(status, json=body))
    with pytest.raises(expected) as error:
        read(stream)
    assert "interner Providertext" not in str(error.value)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("envelope, expected, message", [
    ({"error": {"code": "context_length_exceeded", "message": "interner Providertext"}},
     ai_provider.AIContextLimit, "Eingabekontextlimit"),
    ({"error": {"type": "some_provider_failure", "message": "interner Providertext"}},
     ai_provider.AIProviderError, "einen Fehler"),
    ({"error": {}}, ai_provider.AIProviderError, "einen Fehler"),
])
def test_model_error_inside_success_response_stops_both_transports(monkeypatch, stream, envelope, expected, message):
    # A simultaneous text choice or later terminator cannot turn an error into a success.
    choice = {"content": "diesen Text nicht übernehmen"}
    if stream:
        failure = {**envelope, "choices": [{"delta": choice, "finish_reason": "stop"}]}
        response = stream_response(event({"content": "erster Teil"}), "data: " + json.dumps(failure) + "\n\n",
                                   "data: [DONE]\n\n")
    else:
        response = httpx.Response(200, json={**envelope, "choices": [{"message": choice, "finish_reason": "stop"}]})
    calls = model_transport(monkeypatch, response)
    fragments = []
    with pytest.raises(expected, match=message) as error:
        read(stream, fragments)
    assert "interner Providertext" not in str(error.value)
    assert "some_provider_failure" not in str(error.value)
    assert fragments == (["erster Teil"] if stream else [])
    assert [call["stream"] for call in calls] == [stream]


@pytest.mark.parametrize("stream", [False, True])
def test_no_error_marker_can_coexist_with_a_normal_completion(monkeypatch, stream):
    packet = {"error": None, "choices": [{"delta" if stream else "message": {"content": "Fertige Antwort"},
                                        "finish_reason": "stop"}]}
    response = stream_response("data: " + json.dumps(packet) + "\n\n") if stream else httpx.Response(200, json=packet)
    model_transport(monkeypatch, response)
    assert read(stream) == "Fertige Antwort"


@pytest.mark.parametrize(("last_event", "notice"), [
    (event({"content": "nicht weitergeben"}, "content_filter"), "gefiltert"),
    (event({"content": ["nicht weitergeben"]}), "Ungültiges Streaming-Format"),
    ('data: {"error":{"code":"context_length_exceeded","message":"nicht weitergeben"}}\n\n', "Eingabekontextlimit"),
])
def test_chat_does_not_save_partial_answer_when_provider_fails_at_end(monkeypatch, last_event, notice):
    from sqlalchemy import select

    from app.ai_models import AIMessage, AIProvider
    from app.db import SessionLocal
    from conftest import csrf_of, login
    from test_ai import _enable, _provider, _user

    _enable()
    email = f"ai-contract-partial-{notice.lower()}@example.org"
    _user(email)
    pid = _provider()
    with SessionLocal() as db:
        db.get(AIProvider, pid).stream_enabled = True
        db.commit()

    calls = model_transport(monkeypatch, stream_response(
        event({"content": "Unvollständige Modellantwort"}),
        last_event, "data: [DONE]\n\n",
    ))
    client = login(email, "passwort-123")
    csrf = csrf_of(client.get("/ki").text)
    cid = int(client.post("/ki/new", data={"csrf": csrf, "provider_id": pid})
              .headers["location"].split("=")[1])
    response = client.post(f"/ki/{cid}/message/updates", data={"csrf": csrf, "message": "Test"})
    assert len(calls) == 1
    assert "event: error" in response.text and notice in response.text
    assert "event: done" not in response.text and "nicht weitergeben" not in response.text
    with SessionLocal() as db:
        assert not db.scalar(select(AIMessage.id).where(
            AIMessage.conversation_id == cid, AIMessage.role == "assistant"))
