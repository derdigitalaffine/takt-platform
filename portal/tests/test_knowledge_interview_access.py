from types import SimpleNamespace as NS

import pytest

from app import knowledge_interview_access as access
from app.ai_models import AITaskProfile
from app.ai_provider import AIProviderError


@pytest.mark.parametrize(("enabled", "permissions", "allowed", "code"), [
    (False, {"ai_chat", "knowledge_ai"}, True, "ai_module_disabled"),
    (True, {"knowledge_ai"}, True, "ai_chat_missing"),
    (True, {"ai_chat"}, True, "knowledge_ai_missing"),
    (True, {"ai_chat", "knowledge_ai"}, False, "space_ai_denied"),
])
def test_user_gates_never_read_any_provider(monkeypatch, enabled, permissions, allowed, code):
    monkeypatch.setattr(access, "enabled_modules", lambda: {"ai"} if enabled else set())
    monkeypatch.setattr(access.km, "allowed", lambda *args: allowed)
    user = NS(active=True, is_admin=False, can=permissions.__contains__)

    def unexpected(*args):
        pytest.fail("User without access must not resolve provider")

    monkeypatch.setattr(access.ai_task_routing, "select_provider", unexpected)
    result = access.interview_provider_status(NS(get=unexpected), user, NS())
    assert result.code == code
    assert result.provider is None and result.admin_href is None and result.message


@pytest.mark.parametrize(("config", "code"), [
    ("unassigned", "profile_unassigned"),
    ("inactive", "provider_unavailable"),
    ("different-provider", "provider_unavailable"),
    ("no-key", "provider_incomplete"),
    ("no-model", "provider_incomplete"),
    ("healthy", "ready"),
])
def test_reports_explicit_assignment_without_exposing_provider_secrets(monkeypatch, config, code):
    monkeypatch.setattr(access, "enabled_modules", lambda: {"ai"})
    monkeypatch.setattr(access.km, "allowed", lambda *args: True)
    user = NS(active=True, is_admin=True, can=lambda _: True)

    def get(model, key):
        assert (model, key) == (AITaskProfile, "knowledge_interview")
        return None if config == "unassigned" else NS(provider_id=5)

    def select(db, key):
        assert key == "knowledge_interview"
        assert config != "unassigned", "Unassigned profile must not use a default provider"
        if config == "inactive":
            raise AIProviderError("DO NOT EXPOSE INTERNAL CONFIG")
        return NS(id=6 if config == "different-provider" else 5, active=True,
                  text_key_enc="" if config == "no-key" else "DO NOT EXPOSE TEXT KEY",
                  model_id="" if config == "no-model" else "gemma4")

    monkeypatch.setattr(access.ai_task_routing, "select_provider", select)
    result = access.interview_provider_status(NS(get=get), user, NS())
    assert result.code == code
    assert "DO NOT EXPOSE" not in repr(result)
    if code == "ready":
        assert result.provider.model_id == "gemma4" and result.admin_href is None
    else:
        assert result.provider is None and result.admin_href == "/admin/ai#ai-task-profiles"
