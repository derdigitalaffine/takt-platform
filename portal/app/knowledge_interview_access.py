"""Server-side diagnostic for the explicitly assigned interview model."""

from dataclasses import dataclass, field

from . import ai_provider, ai_task_routing, knowledge as km
from .ai_models import AITaskProfile
from .main import enabled_modules

PROFILE = "knowledge_interview"
_PROFILE_URL = "/admin/ai#ai-task-profiles"


@dataclass(frozen=True)
class InterviewProviderStatus:
    code: str
    message: str
    admin_href: str | None = None
    provider: object | None = field(default=None, repr=False, compare=False)


def interview_provider_status(db, user, space) -> InterviewProviderStatus:
    """Resolve the interview model only after all user and space gates pass.

    The provider is for server-side completion only. Only code, message and
    admin_href may be passed to any UI or serialized.
    """
    def status(code, message, href=None, provider=None):
        return InterviewProviderStatus(code, message, href if user and user.is_admin else None, provider)

    if "ai" not in enabled_modules():
        return status("ai_module_disabled",
                      "Das KI-Modul ist ausgeschaltet. Die Administration kann es unter Module aktivieren.",
                      "/admin/modules")
    if not user or not user.active or not user.can("ai_chat"):
        return status("ai_chat_missing",
                      "Für dein Konto fehlt die Berechtigung KI-Chat. Bitte die Administration um Freigabe.")
    if not user.can("knowledge_ai"):
        return status("knowledge_ai_missing",
                      "Für dein Konto fehlt das Recht zur KI-Nutzung im Wissensmanagement. Bitte die Administration um Freigabe.")
    if not km.allowed(db, user, space, "ai"):
        return status("space_ai_denied",
                      "In diesem Wissensraum darfst du KI nicht verwenden. Bitte die Fachredaktion prüfen, ob sie den Raum für dich freigeben kann.")
    # Keep a reference to the explicit profile throughout provider resolution.
    # An unassigned interview must never use the generic default provider.
    profile = db.get(AITaskProfile, PROFILE)
    if profile is None:
        return status("profile_unassigned",
                      "Dem Aufgabenprofil „Wissen · Prozessinterviews“ ist kein Modell zugewiesen. Die Administration kann es unter Agenten und Modellzuweisungen einrichten.",
                      _PROFILE_URL)
    try:
        provider = ai_task_routing.select_provider(db, PROFILE)
    except ai_provider.AIProviderError:
        return status("provider_unavailable",
                      "Der dem Interviewprofil zugewiesene KI-Anbieter ist nicht verfügbar. Die Administration kann die Zuweisung und den Status prüfen.",
                      _PROFILE_URL)
    if provider.id != profile.provider_id or not provider.active:
        return status("provider_unavailable",
                      "Der dem Interviewprofil zugewiesene KI-Anbieter ist nicht verfügbar. Die Administration kann die Zuweisung und den Status prüfen.",
                      _PROFILE_URL)
    if not provider.text_key_enc or not provider.model_id:
        return status("provider_incomplete",
                      "Für das Interviewprofil fehlen ein Textmodell oder die Zugangsdaten des KI-Anbieters. Die Administration kann die Konfiguration vervollständigen.",
                      _PROFILE_URL)
    return status("ready", "Der Interview-Agent ist eingerichtet.", provider=provider)
