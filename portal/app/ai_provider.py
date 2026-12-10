"""Safe OpenAI-compatible backend adapter; intentionally no web search/tool execution.

Provider URLs are administrative configuration only. All outbound requests stay on
the server and use TLS verification, no redirects and no environment proxies.
"""
import asyncio
import ipaddress
import json
import math
import socket
from urllib.parse import urlsplit

import httpx

from .security import decrypt

MAX_RESPONSE_BYTES = 2_000_000
_CONTEXT_LIMIT_MESSAGE = ("Das KI-Modell hat das Eingabekontextlimit überschritten. "
                          "Kürze die Anfrage oder verwende weniger Quellen.")


class AIProviderError(Exception):
    """A deliberately redacted error safe to display to end users."""


class AIOutputTruncated(AIProviderError):
    """Model stopped at token/output limit; partial JSON must never be used."""


class AIOutputBlocked(AIProviderError):
    """The provider refused or filtered the completion; never reuse fragments."""


class AIUnexpectedToolCall(AIProviderError):
    """A text-only request must never be treated as a tool invocation."""


class AIContextLimit(AIProviderError):
    """Provider explicitly rejected the submitted input context length."""


class AIUnsupportedReasoning(AIProviderError):
    """The endpoint explicitly rejected the optional reasoning parameter."""


class AIProviderTimeout(AIProviderError):
    """The provider did not respond within the allotted time."""


class AIProviderUnavailable(AIProviderError):
    """The server could not reach the configured provider."""


class AIProviderHTTPError(AIProviderError):
    """The upstream status is safe to report; its response body is not."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


def failure_kind(exc: Exception) -> str:
    """Safe categories shared by model callers; never use exception text."""
    for types, kind in (
        ((TimeoutError, AIProviderTimeout), "timeout"),
        ((AIOutputBlocked,), "blocked"),
        ((AIUnexpectedToolCall,), "unexpected_tool"),
        ((AIOutputTruncated,), "truncated"),
        ((AIContextLimit,), "context_limit"),
        ((AIProviderUnavailable,), "unavailable"),
        ((AIUnsupportedReasoning,), "unsupported_reasoning"),
    ):
        if isinstance(exc, types):
            return kind
    if isinstance(exc, AIProviderHTTPError):
        return {401: "access", 403: "access", 404: "not_found", 429: "rate_limit",
                400: "request_format", 422: "request_format"}.get(exc.status_code, "http")
    return "unknown"


def _host_check(url: str, allow_private: bool = False) -> None:
    try:
        p = urlsplit(url)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.query or p.fragment:
            raise ValueError()
        if not p.path.startswith("/") or "//" in p.path or "\\" in p.path:
            raise ValueError()
        port = p.port or 443
        if port <= 0 or port > 65535:
            raise ValueError()
    except ValueError as exc:
        raise AIProviderError("Es ist eine gültige HTTPS-Basis-URL ohne Parameter erforderlich.") from exc
    if allow_private:
        return
    try:
        addresses = socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(info[4][0]).is_global for info in addresses):
            raise AIProviderError("Der Zielhost ist nicht als öffentlich erreichbarer HTTPS-Host zugelassen.")
    except (OSError, ValueError) as exc:
        raise AIProviderError("Der konfigurierte LLM-Host konnte nicht sicher aufgelöst werden.") from exc


async def validate_destination(url: str, allow_private: bool = False) -> None:
    """Resolve on each request, not only when saving administrative settings."""
    await asyncio.to_thread(_host_check, url, allow_private)


def endpoint(base_url: str, operation: str) -> str:
    """An /api remains /api, never force /v1 or /api/v1."""
    return base_url.rstrip("/") + "/" + operation.lstrip("/")




async def _error_object(response):
    """Read only a bounded JSON error body; never expose or log it."""
    if "json" not in response.headers.get("content-type", "").lower():
        return {}
    pieces = bytearray()
    async for part in response.aiter_bytes():
        if len(pieces) + len(part) > 8192:
            return {}
        pieces.extend(part)
    try:
        parsed = json.loads(pieces)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _context_error(data):
    error = data.get("error")
    return isinstance(error, dict) and any(isinstance(error.get(name), str) and error[name] in {
        "context_length_exceeded", "context_window_exceeded",
        "max_context_length_exceeded", "input_too_long",
    } for name in ("code", "type"))


def _guard_response_error(data: dict) -> None:
    """Fail closed on error envelopes even when the HTTP transport succeeded."""
    error = data.get("error")
    if error is None or error is False:
        return
    if _context_error(data):
        raise AIContextLimit(_CONTEXT_LIMIT_MESSAGE)
    # Error contents may contain configuration, prompts or uploaded text.
    raise AIProviderError("Der KI-Provider meldet einen Fehler in der Antwort.")


def _unsupported_reasoning(data):
    error = data.get("error")
    codes = {"unsupported_parameter", "unsupported_value", "unknown_parameter",
             "unrecognized_request_argument", "extra_forbidden"}
    if isinstance(error, dict) and error.get("param") == "reasoning_effort":
        if any(isinstance(error.get(k), str) and error[k] in codes for k in ("code", "type")):
            return True
    # OpenAI-compatible endpoints backed by Pydantic may use a 422 detail list.
    details = data.get("detail")
    return isinstance(details, list) and any(
        isinstance(item, dict) and item.get("type") == "extra_forbidden"
        and item.get("loc") == ["body", "reasoning_effort"] for item in details
    )


async def _check_response(response, *, payload=None):
    if response.status_code in (301, 302, 303, 307, 308):
        raise AIProviderError("Der Provider hat eine nicht zugelassene Weiterleitung gesendet.")
    if response.status_code == 401:
        raise AIProviderHTTPError(401, "Der KI-Provider hat den API-Schlüssel abgelehnt (401).")
    if response.status_code == 403:
        raise AIProviderHTTPError(403, "Der KI-Provider hat den Zugriff verweigert (403).")
    if response.status_code == 429:
        raise AIProviderHTTPError(429, "Das Anfragelimit des KI-Providers ist erreicht (429).")
    if response.status_code == 413:
        raise AIContextLimit(_CONTEXT_LIMIT_MESSAGE)
    if response.status_code in (400, 422):
        details = await _error_object(response)
        if _context_error(details):
            raise AIContextLimit(_CONTEXT_LIMIT_MESSAGE)
        if payload and "reasoning_effort" in payload and _unsupported_reasoning(details):
            raise AIUnsupportedReasoning("Der KI-Provider unterstützt die angeforderte Thinking-Option nicht.")
    if response.status_code >= 400:
        raise AIProviderHTTPError(response.status_code,
                                  f"Der KI-Provider meldet einen Fehler (HTTP {response.status_code}).")


async def _request(provider, operation: str, key_enc: str, *, payload: dict | None = None,
                   timeout_seconds: int | None = None) -> dict:
    if not provider.active:
        raise AIProviderError("Der gewählte KI-Provider ist deaktiviert.")
    token = decrypt(key_enc)
    if not token:
        raise AIProviderError("Für den KI-Provider ist kein API-Zugang eingerichtet.")
    await validate_destination(provider.base_url, provider.allow_private)
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    timeout = max(5, min(int(timeout_seconds if timeout_seconds is not None
                             else (provider.timeout_seconds or 180)), 1800))
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            async with client.stream(
                "POST" if payload is not None else "GET",
                endpoint(provider.base_url, operation),
                headers=headers,
                json=payload,
            ) as response:
                await _check_response(response, payload=payload)
                if "json" not in response.headers.get("content-type", "").lower():
                    raise AIProviderError("Der KI-Provider hat kein JSON geliefert (API-Pfad prüfen).")
                chunks = bytearray()
                async for part in response.aiter_bytes():
                    if len(chunks) + len(part) > MAX_RESPONSE_BYTES:
                        raise AIProviderError("Die Antwort des KI-Providers ist zu groß.")
                    chunks.extend(part)
                try:
                    result = json.loads(chunks)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise AIProviderError("Die Antwort des KI-Providers ist kein gültiges JSON.") from exc
                if not isinstance(result, dict):
                    raise AIProviderError("Die Antwort des KI-Providers hat ein ungültiges Format.")
                _guard_response_error(result)
                return result
    except AIProviderError:
        raise
    except httpx.TimeoutException as exc:
        raise AIProviderTimeout("Der KI-Provider hat nicht rechtzeitig geantwortet.") from exc
    except httpx.TransportError as exc:
        raise AIProviderUnavailable("Der KI-Provider ist nicht erreichbar.") from exc


async def list_models(provider, *, image: bool = False) -> list[str]:
    result = await _request(provider, "models", provider.image_key_enc if image else provider.text_key_enc)
    data = result.get("data")
    if not isinstance(data, list):
        raise AIProviderError("Der Modellkatalog hat ein unerwartetes Format.")
    if len(data) > 5000:
        raise AIProviderError("Der Modellserver meldet mehr als 5.000 Modelle; bitte Katalog eingrenzen.")
    return [item["id"] for item in data if isinstance(item, dict)
            and isinstance(item.get("id"), str) and 1 <= len(item["id"]) <= 200]


async def list_model_details(provider) -> list[dict]:
    """Sanitize provider-reported model capabilities for the admin model picker.

    OpenAI-compatible /models typically has *no* reliable capabilities. Unknown
    values remain unknown, never inferred from model names. This is deliberately
    a bounded, read-only call with the same destination restrictions as completions.
    """
    result = await _request(provider, "models", provider.text_key_enc)
    data = result.get("data")
    if not isinstance(data, list):
        raise AIProviderError("Der Modellkatalog hat ein unerwartetes Format.")

    # Show the complete returned catalog instead of silently truncating at
    # 200 entries. The upstream response is already bounded to 2 MB.
    if len(data) > 5000:
        raise AIProviderError("Der Modellserver meldet mehr als 5.000 Modelle; bitte Katalog eingrenzen.")
    models = []
    seen = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        identifier = row.get("id")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 200:
            continue
        if identifier in seen:
            continue
        seen.add(identifier)
        capabilities = row.get("capabilities")
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        modalities = row.get("modalities")
        modalities = modalities if isinstance(modalities, list) else []
        features = {}
        for feature, aliases in (
            ("vision", ("vision", "supports_vision")),
            ("tools", ("tools", "tool_calling", "supports_tool_calls")),
            ("json", ("json", "structured_output", "supports_json")),
            ("streaming", ("streaming", "stream", "supports_streaming")),
        ):
            evidence = next((capabilities[key] for key in aliases
                             if type(capabilities.get(key)) is bool), None)
            if evidence is None:
                evidence = next((row[key] for key in aliases
                                 if type(row.get(key)) is bool), None)
            if evidence is None and feature == "vision" and "image" in modalities:
                evidence = True
            features[feature] = ("reported" if evidence else "unsupported") if evidence is not None else "unknown"
        context = next((row[key] for key in ("context_length", "context_window", "max_context_tokens")
                        if type(row.get(key)) is int and 0 < row[key] <= 100_000_000), None)
        models.append({
            "id": identifier,
            "owner": str(row.get("owned_by") or "")[:100],
            "context_tokens": context,
            "features": features,
            "source": "provider",
        })
    return models


def _check_text_choice(choice: dict, message: object) -> bool:
    """Reject explicit non-text terminal states in both transport modes."""
    reason = choice.get("finish_reason")
    fields = message if isinstance(message, dict) else {}
    if reason in ("content_filter", "safety", "refusal") or fields.get("refusal"):
        raise AIOutputBlocked("Der KI-Provider hat die Antwort abgelehnt oder gefiltert.")
    if reason in ("tool_calls", "function_call") or fields.get("tool_calls") or fields.get("function_call"):
        raise AIUnexpectedToolCall("Das Modell hat statt einer Textantwort einen Werkzeugaufruf zurückgegeben.")
    if reason in ("length", "max_tokens"):
        raise AIOutputTruncated("Das KI-Modell hat die Antwort am Tokenlimit abgeschnitten.")
    if reason is None or reason == "":
        return False  # Legacy JSON and streaming role/usage packets can omit it.
    if reason == "stop":
        return True
    raise AIProviderError("Der KI-Provider meldet keinen erkannten Abschluss der Textantwort.")


def _has_thinking(message: object) -> bool:
    return isinstance(message, dict) and any(
        isinstance(message.get(key), str) and message[key].strip()
        for key in ("reasoning", "reasoning_content", "thinking")
    )


async def complete(provider, messages: list[dict], *, image: bool = False,
                   max_tokens: int = 1024, timeout_seconds: int | None = None,
                   reasoning_effort: str | None = None) -> str:
    payload = {
        "model": provider.model_id,
        "stream": False,  # OpenWebUI/Gemma profiles may require this.
        "max_tokens": max(64, min(int(max_tokens), 4096)),
        "messages": messages,
    }
    if reasoning_effort is not None:
        if reasoning_effort not in {"low", "medium", "high"}:
            raise ValueError("Unsupported reasoning effort")
        payload["reasoning_effort"] = reasoning_effort
    # Preserve the previous request contract when no per-call timeout is
    # supplied. Existing callers and adapters must not receive an extra kwarg.
    request_kw = {"payload": payload}
    if timeout_seconds is not None:
        request_kw["timeout_seconds"] = timeout_seconds
    result = await _request(provider, "chat/completions",
                            provider.image_key_enc if image else provider.text_key_enc,
                            **request_kw)
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIProviderError("Der KI-Provider hat keine Textantwort zurückgegeben.")
    choice = choices[0] if isinstance(choices[0], dict) else {}
    msg = choice.get("message")
    _check_text_choice(choice, msg)
    content = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(content, str) or not content.strip():
        if _has_thinking(msg):
            raise AIOutputTruncated("Der Provider hat nur Denktext und keine fertige Antwort geliefert.")
        raise AIProviderError("Der KI-Provider hat keinen Antworttext geliefert.")
    if len(content) > 40_000:
        raise AIOutputTruncated("Die KI-Antwort hat das sichere Ausgabelimit überschritten.")
    return content



async def stream_completion(provider, messages: list[dict], *, image: bool = False,
                            max_tokens: int = 1024, timeout_seconds: int | None = None):
    """Yield OpenAI-compatible SSE content tokens from a streaming provider.

    The caller is responsible for saving the complete answer. Non-streaming
    providers continue to use complete() with stream=False.
    """
    if not provider.active:
        raise AIProviderError("Der gewählte KI-Provider ist deaktiviert.")
    token = decrypt(provider.image_key_enc if image else provider.text_key_enc)
    if not token:
        raise AIProviderError("Für den KI-Provider ist kein API-Zugang eingerichtet.")
    await validate_destination(provider.base_url, provider.allow_private)
    payload = {"model": provider.model_id, "stream": True,
               "max_tokens": max(64, min(int(max_tokens), 4096)), "messages": messages}
    headers = {"Authorization": "Bearer " + token,
               "Accept": "text/event-stream", "Content-Type": "application/json"}
    timeout = max(5, min(int(timeout_seconds if timeout_seconds is not None
                             else (provider.timeout_seconds or 180)), 1800))
    total = 0
    wire_chars = 0
    event_chars = 0
    has_text = False
    has_thinking = False
    done = False
    data_lines = []
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            async with client.stream(
                "POST", endpoint(provider.base_url, "chat/completions"),
                headers=headers, json=payload,
            ) as response:
                await _check_response(response)
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    raise AIProviderError(
                        "Dieser Provider liefert keinen SSE-Stream. Streaming in der KI-Verwaltung deaktivieren."
                    )
                async for line in response.aiter_lines():
                    wire_chars += len(line) + 1
                    if len(line) > 100_000 or wire_chars > MAX_RESPONSE_BYTES:
                        raise AIProviderError("Der KI-Provider hat zu viele Streaming-Daten geliefert.")
                    if line.startswith("data:"):
                        event_chars += len(line) + 1
                        if event_chars > 100_000:
                            raise AIProviderError("Der KI-Provider hat eine zu große Streaming-Nachricht geliefert.")
                        data_lines.append(line[5:].lstrip())
                    elif not line.strip():
                        if not data_lines:
                            continue
                        payload_text = "\n".join(data_lines)
                        data_lines.clear()
                        event_chars = 0
                        if payload_text == "[DONE]":
                            done = True
                            break
                        try:
                            obj = json.loads(payload_text)
                        except ValueError as exc:
                            raise AIProviderError("Ungültige Streaming-Nachricht des KI-Providers.") from exc
                        if not isinstance(obj, dict):
                            raise AIProviderError("Ungültiges Streaming-Format.")
                        _guard_response_error(obj)
                        choices = obj.get("choices")
                        if choices is None:
                            continue  # Some providers send metadata without choices.
                        if not isinstance(choices, list):
                            raise AIProviderError("Ungültiges Streaming-Format des KI-Providers.")
                        if not choices:
                            continue  # Usage-only event.
                        choice = choices[0]
                        if not isinstance(choice, dict):
                            raise AIProviderError("Ungültiges Streaming-Format des KI-Providers.")
                        delta = choice.get("delta")
                        terminal = _check_text_choice(choice, delta)
                        if delta is not None and not isinstance(delta, dict):
                            raise AIProviderError("Ungültiges Streaming-Format des KI-Providers.")
                        has_thinking |= _has_thinking(delta)
                        content = delta.get("content") if isinstance(delta, dict) else None
                        if content is not None and not isinstance(content, str):
                            # A later stop cannot repair lost text in an invalid chunk.
                            raise AIProviderError("Ungültiges Streaming-Format des KI-Providers.")
                        if content:
                            if done:
                                raise AIProviderError("Der KI-Provider hat nach dem Abschluss weiteren Text gesendet.")
                            total += len(content)
                            if total > 40_000:
                                raise AIOutputTruncated("Die Streaming-Antwort überschreitet das Ausgabelimit.")
                            has_text |= bool(content.strip())
                            yield content
                        done |= terminal
                if data_lines or not done:
                    raise AIProviderError("Die Streaming-Verbindung wurde unvollständig beendet.")
                if not has_text:
                    if has_thinking:
                        raise AIOutputTruncated("Der Provider hat nur Denktext und keine fertige Antwort geliefert.")
                    raise AIProviderError("Der KI-Provider hat keinen Antworttext geliefert.")
    except AIProviderError:
        raise
    except httpx.TimeoutException as exc:
        raise AIProviderTimeout("Der KI-Provider hat nicht rechtzeitig geantwortet.") from exc
    except httpx.TransportError as exc:
        raise AIProviderUnavailable("Der KI-Provider ist nicht erreichbar.") from exc


async def embed(provider, texts: list[str], model_id: str) -> list[list[float]]:
    """OpenAI-compatible embeddings; reject malformed dimensions and non-finite values.

    Admin-configured provider and model only; no URL from untrusted documents.
    """
    if not texts or len(texts) > 16 or any(not isinstance(t, str) or not t or len(t) > 4000 for t in texts):
        raise AIProviderError("Ungültige Embedding-Eingaben.")
    if not model_id or len(model_id) > 200:
        raise AIProviderError("Bitte ein Embedding-Modell konfigurieren.")
    result = await _request(provider, "embeddings", provider.text_key_enc,
                            payload={"model": model_id, "input": texts})
    items = result.get("data")
    if not isinstance(items, list) or len(items) != len(texts):
        raise AIProviderError("Der Embedding-Provider lieferte eine unvollständige Antwort.")
    vectors = [None] * len(texts)
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("index"), int):
            raise AIProviderError("Ungültiger Embedding-Index.")
        pos = item["index"]
        values = item.get("embedding")
        if pos < 0 or pos >= len(vectors) or vectors[pos] is not None or not isinstance(values, list):
            raise AIProviderError("Ungültige Embedding-Daten.")
        if not 2 <= len(values) <= 4096 or not all(
                isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in values):
            raise AIProviderError("Embedding-Dimension oder Zahlenwerte ungültig.")
        vectors[pos] = [float(x) for x in values]
    if any(v is None for v in vectors) or len({len(v) for v in vectors}) != 1:
        raise AIProviderError("Die Embedding-Dimensionen stimmen nicht überein.")
    return vectors
