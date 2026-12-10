"""Hauptmenü im angemeldeten Portal: Einträge, Gruppen und persönliche Anpassung (Favoriten, ausgeblendete Gruppen).

Fachbereiche, feste Arbeitsplatzeinstiege und getrennte Modulnavigation.
Expansion und ausgeblendete Bereiche werden im Benutzerkonto gespeichert.
"""

import json
from dataclasses import dataclass
from typing import Callable

GROUPS = {
    "work": "Zusammenarbeit",
    "schedule": "Termine & Veranstaltungen",
    "service": "Formulare & Vorgänge",
    "operations": "Räume & Betrieb",
    "know": "Wissen & Dokumente",
    "personal": "Personal & Vertretung",
    "kitas": "Kindertagesstätten",
    "admin": "Administration",
}
GROUP_ICONS = {
    "work": "fa-people-group",
    "schedule": "fa-calendar-days",
    "service": "fa-clipboard-list",
    "operations": "fa-building",
    "know": "fa-folder-open",
    "personal": "fa-user-group",
    "kitas": "fa-school",
    "admin": "fa-gear",
}
MAX_FAVORITES = 12


@dataclass
class Ctx:
    user: object
    path: str
    modules: set
    shared: set
    task_badge: int
    dms_nav: bool
    res_nav: bool
    krank_nav: dict
    org_nav: bool = False
    funding_nav: bool = False

    def can(self, perm: str) -> bool:
        return self.user.can(perm)

    @property
    def admin(self) -> bool:
        return bool(self.user.is_admin)


@dataclass
class Item:
    id: str
    group: str
    url: str
    icon: str
    label: str
    show: Callable[[Ctx], bool]
    active: Callable[[str], bool]
    badge: Callable[[Ctx], tuple[int, str]] | None = None


def _pre(*prefixes: str) -> Callable[[str], bool]:
    return lambda p: any(p == x or p.startswith(x.rstrip("/") + "/") for x in prefixes)


def _is(*paths: str) -> Callable[[str], bool]:
    return lambda p: p in paths


def _forms_active(p: str) -> bool:
    return p == "/forms" or (p.startswith("/forms/") and not p.startswith(("/forms/inbox", "/forms/blocks"))
                             and "/applications" not in p)


def _apps(c: Ctx) -> bool:
    return "applications" in c.modules and "forms" in c.modules


def _tasks_badge(c: Ctx) -> tuple[int, str]:
    return c.task_badge, (f"{c.task_badge} offene Aufgaben" if c.task_badge else "")


def _absence_badge(c: Ctx) -> tuple[int, str]:
    from sqlalchemy import func, select
    from .db import Absence, SessionLocal
    with SessionLocal() as db:
        n = db.scalar(select(func.count(Absence.id)).where(Absence.substitute_id == c.user.id, Absence.status == "pending")) or 0
    return n, (f"{n} Bitte(n) um Vertretung" if n else "")


def _prwahl_visible(c: Ctx) -> bool:
    if "prwahl" not in c.modules:
        return False
    if c.can("prwahl_setup"):
        return True
    from sqlalchemy import select
    from .db import SessionLocal
    from .prwahl_models import PRMandate
    with SessionLocal() as db:
        return db.scalar(select(PRMandate.id).where(PRMandate.user_id == c.user.id).limit(1)) is not None


def _krank_badge(c: Ctx) -> tuple[int, str]:
    n = c.krank_nav.get("badge", 0)
    return n, (f"{n} neue Meldungen bzw. offene eAU-Abrufe" if n else "")


ITEMS: list[Item] = [
    # Mein Arbeitsplatz
    Item("prwahl", "work", "/personalratswahl", "fa-check-to-slot", "Personalratswahl",
         _prwahl_visible, _pre("/personalratswahl")),
    Item("anliegen", "work", "/anliegen", "fa-inbox", "Interne Anliegen",
         lambda c: "anliegen" in c.modules, _pre("/anliegen")),
    Item("internal_assets", "operations", "/interne-ressourcen", "fa-boxes-stacked", "Interne Ressourcen",
         lambda c: "internal_assets" in c.modules and (c.can("internal_assets_book") or c.can("internal_assets_manage")),
         _pre("/interne-ressourcen")),
    Item("tasks", "work", "/tasks", "fa-list-check", "Meine Aufgaben",
         lambda c: _apps(c) or c.res_nav or bool(c.modules & {"circulations", "tasks", "forms", "polls", "anliegen"}), lambda p: _pre("/tasks", "/aufgaben")(p) and not p.startswith("/tasks/boards"), _tasks_badge),
    Item("kanban", "work", "/tasks/boards", "fa-table-columns", "Aufgabenboards",
         lambda c: "tasks" in c.modules, _pre("/tasks/boards")),
    Item("inbox", "work", "/forms/inbox", "fa-inbox", "Zum Ausfüllen", lambda c: "forms" in c.modules, _pre("/forms/inbox")),
    Item("absences", "work", "/abwesenheiten", "fa-umbrella-beach", "Abwesenheiten", lambda c: True,
         _pre("/abwesenheiten"), lambda c: _absence_badge(c)),
    Item("kita_be", "kitas", "/kita-betriebserlaubnisse", "fa-school", "Kita-Betriebserlaubnisse",
         lambda c: "kita_be" in c.modules and (c.can("kita_be_read") or c.can("kita_be_edit")), _pre("/kita-betriebserlaubnisse")),
    Item("verbandbuch", "personal", "/verbandbuch", "fa-kit-medical", "Digitales Verbandbuch",
         lambda c: "verbandbuch" in c.modules and (c.admin or bool(c.user.perms & {"verbandbuch_capture", "verbandbuch_review"})), _pre("/verbandbuch")),
    Item("krank_me", "work", "/krank", "fa-notes-medical", "Krank melden", lambda c: bool(c.krank_nav),
         lambda p: p == "/krank" or (p.startswith("/krank/") and not p.startswith("/krank/meine"))),
    Item("krank_mine", "work", "/krank/meine", "fa-folder-open", "Meine Krankmeldungen", lambda c: bool(c.krank_nav),
         _pre("/krank/meine")),
    # Bürgerservice
    Item("app_inbox", "service", "/forms/applications", "fa-file-signature", "Antragseingang", _apps,
         lambda p: "/applications" in p),
    Item("processes", "service", "/processes", "fa-diagram-project", "Prozesse",
         lambda c: _apps(c) and c.can("processes"), _pre("/processes")),
    Item("forms", "service", "/forms", "fa-clipboard-list", "Formulare", lambda c: "forms" in c.modules, _forms_active),
    Item("blocks", "service", "/forms/blocks", "fa-cubes", "Datenblöcke",
         lambda c: "forms" in c.modules and c.can("formblocks"), _pre("/forms/blocks")),
    Item("resources", "operations", "/resources", "fa-building", "Räume & Vermietung", lambda c: c.res_nav,
         lambda p: p == "/resources" or (p.startswith("/resources/") and not p.startswith(("/resources/bookings", "/resources/planner", "/resources/intern")))),
    Item("res_planner", "schedule", "/resources/planner", "fa-table-cells", "Belegungsplaner", lambda c: c.res_nav,
         _pre("/resources/planner")),
    Item("signage", "operations", "/signage/screens", "fa-display", "Anzeigen & Wegweiser",
         lambda c: "signage" in c.modules and c.can("signage_manage"), _pre("/signage")),
    Item("res_bookings", "schedule", "/resources/bookings", "fa-calendar-check", "Raumbuchungen", lambda c: c.res_nav,
         _pre("/resources/bookings")),
    Item("bookings", "schedule", "/bookings", "fa-calendar-plus", "Terminbuchung",
         lambda c: "bookings" in c.modules and (c.can("bookings") or "bookings" in c.shared), _pre("/bookings")),
    Item("krank_staff", "service", "/krankmelder", "fa-user-nurse", "Krankmeldungen",
         lambda c: bool(c.krank_nav.get("staff")), _pre("/krankmelder"), _krank_badge),
    # Kommunikation
    Item("circulations", "comm", "/umlaeufe", "fa-bullhorn", "Umläufe & Aushänge",
         lambda c: "circulations" in c.modules, lambda p: p.startswith(("/umlaeufe", "/sammelmappen"))),
    Item("meetings", "comm", "/meetings", "fa-video", "Meetings", lambda c: c.can("video"),
         lambda p: (p == "/meetings" or p.startswith("/meetings/")) and p != "/meetings/plan"),
    Item("meeting_plan", "comm", "/meetings/plan", "fa-calendar-plus", "Besprechung planen", lambda c: c.can("video"),
         _is("/meetings/plan")),
    Item("surveys", "comm", "/umfragen", "fa-square-poll-vertical", "Umfragen & Abstimmungen",
         lambda c: "polls" in c.modules,
         _pre("/umfragen", "/meine-umfragen", "/votes", "/polls")),
    Item("polls", "comm", "/polls", "fa-calendar-check", "Terminumfragen",
         lambda c: "polls" in c.modules and (c.can("polls") or "polls" in c.shared), _pre("/polls")),
    Item("votes", "comm", "/votes", "fa-check-to-slot", "Abstimmungen",
         lambda c: "polls" in c.modules and (c.can("votes") or "votes" in c.shared), _pre("/votes")),
    Item("shortlinks", "comm", "/shortlinks", "fa-link", "Kurzlinks & QR-Codes",
         lambda c: "shortlinks" in c.modules and c.can("shortlinks"), _pre("/shortlinks")),
    # Wissen & Ablage
    Item("knowledge", "know", "/wissen", "fa-book-open", "Wissensmanagement",
         lambda c: "knowledge" in c.modules and c.can("knowledge_read"), _pre("/wissen")),
    Item("dms", "know", "/dms", "fa-box-archive", "Ablage: Recherche",
         lambda c: "dms" in c.modules and (c.admin or c.can("dms_admin") or c.dms_nav),
         lambda p: p == "/dms" or p.startswith(("/dms/r/", "/dms/new"))),
    Item("dms_persons", "know", "/dms/persons", "fa-address-book", "Ablage: Personen",
         lambda c: "dms" in c.modules and (c.admin or c.can("dms_admin") or c.dms_nav), _pre("/dms/persons")),
    Item("dms_areas", "know", "/dms/areas", "fa-sitemap", "Aktenplan",
         lambda c: "dms" in c.modules and (c.admin or c.can("dms_admin")), _pre("/dms/areas", "/dms/retention")),
    Item("recht", "know", "/recht", "fa-scale-balanced", "Ortsrecht", lambda c: "laws" in c.modules, _pre("/recht")),
    Item("laws", "know", "/laws", "fa-pen-to-square", "Rechtstexte pflegen",
         lambda c: "laws" in c.modules and c.can("laws"), _pre("/laws")),
    Item("map", "know", "/karte", "fa-map-location-dot", "Kartenbrowser", lambda c: "maps" in c.modules, _pre("/karte")),
    Item("maps", "know", "/maps", "fa-folder-open", "Meine Karten", lambda c: "maps" in c.modules,
         _pre("/maps")),
    # Verwaltung
    Item("users", "admin", "/admin/users", "fa-users", "Benutzer & Gruppen", lambda c: c.can("users"), _is("/admin/users")),
    Item("orgs", "admin", "/admin/organization", "fa-sitemap", "Organisation", lambda c: c.org_nav or c.can("orgs"), _pre("/admin/organization", "/admin/orgs")),
    Item("payments", "admin", "/payments", "fa-euro-sign", "Zahlungen", lambda c: c.can("payments"), _pre("/payments")),
    Item("expense_rules", "admin", "/settings/expense-rules", "fa-calculator", "Reisekostensätze", lambda c: c.admin, _pre("/settings/expense-rules")),
    Item("locations", "know", "/settings/locations", "fa-location-dot", "Orte und Fahrtstrecken", lambda c: "forms" in c.modules, _pre("/settings/locations")),
    Item("map_layers", "admin", "/admin/maps", "fa-layer-group", "Kartenlayer", lambda c: c.can("maps_admin"),
         _pre("/admin/maps")),
    Item("recordings", "admin", "/admin/recordings", "fa-file-audio", "Aufnahmen", lambda c: c.admin,
         lambda p: p == "/admin/recordings" or p.startswith("/recordings")),
    Item("modules", "admin", "/admin/modules", "fa-puzzle-piece", "Module", lambda c: c.admin, _is("/admin/modules")),
    Item("design", "admin", "/admin/design", "fa-palette", "Design & Branding", lambda c: c.admin, _is("/admin/design")),
    Item("public_nav", "admin", "/admin/oeffentlich", "fa-signs-post", "Öffentliches Menü", lambda c: c.admin,
         _is("/admin/oeffentlich")),
    Item("notifications", "admin", "/admin/notifications", "fa-envelope", "Benachrichtigungen", lambda c: c.admin,
         _pre("/admin/notifications")),
    Item("mail_templates", "admin", "/admin/templates", "fa-envelope-open-text", "E-Mail-Vorlagen", lambda c: c.admin,
         _is("/admin/templates")),
    Item("pay_settings", "admin", "/admin/payments", "fa-credit-card", "PayPal & Bankverbindung", lambda c: c.admin,
         _is("/admin/payments")),
    Item("sessions", "admin", "/admin/sessions", "fa-user-clock", "Sitzungen & Cookies", lambda c: c.admin,
         _is("/admin/sessions")),
    Item("https", "admin", "/admin/https", "fa-shield-halved", "HTTPS & Zertifikat", lambda c: c.admin, _pre("/admin/https")),
    Item("domains", "admin", "/admin/domains", "fa-globe", "Domains", lambda c: c.admin, _pre("/admin/domains")),
    Item("speechmind", "admin", "/admin/speechmind", "fa-wand-magic-sparkles", "SpeechMind", lambda c: c.admin,
         _is("/admin/speechmind")),
    Item("trash", "admin", "/admin/loeschen", "fa-trash-can", "Löschen & Papierkorb", lambda c: c.admin,
         _pre("/admin/loeschen")),
]
ITEMS.append(Item("ai", "know", "/agent", "fa-wand-magic-sparkles", "TAKT Agent",
                  lambda c: "ai" in c.modules and c.can("ai_chat"), lambda path: path == "/agent" or path.startswith("/agent/") or path == "/ki" or path.startswith("/ki/")))
ITEMS.append(Item("ai_admin", "admin", "/admin/ai", "fa-brain", "KI & Sprachmodelle",
                  lambda c: c.admin, _pre("/admin/ai")))
ITEMS.append(Item("oidc", "admin", "/admin/oidc", "fa-key", "Nextcloud / OIDC-Anmeldung", lambda c: c.admin, _pre("/admin/oidc")))
ITEMS.append(Item("seminars", "schedule", "/seminare", "fa-chalkboard-user", "Seminare & Lehrgänge", lambda c: "seminars" in c.modules, _pre("/seminare")))
ITEMS.append(Item("circulation_reports", "work", "/umlaeufe/auswertung", "fa-chart-column", "Meine Umläufe & Rückmeldungen", lambda c: "circulations" in c.modules, _pre("/umlaeufe/auswertung")))
ITEMS.append(Item("calendars", "schedule", "/kalender", "fa-calendar-days", "Kalender", lambda c: "calendars" in c.modules, _pre("/kalender")))
ITEMS.append(Item("leave", "schedule", "/urlaub", "fa-umbrella-beach", "Urlaub", lambda c: "calendars" in c.modules, _pre("/urlaub")))
ITEMS.append(Item("funding", "service", "/foerdercockpit", "fa-hand-holding-dollar", "Fördercockpit",
                  lambda c: "funding" in c.modules and c.funding_nav, _pre("/foerdercockpit")))
BY_ID = {it.id: it for it in ITEMS}
# Stable entry IDs preserve bookmarks and personal favorites.
FAMILIES = [
    ("calendars",), ("leave",),
    ("prwahl",), ("anliegen",), ("internal_assets",), ("tasks",), ("kanban",), ("circulations", "circulation_reports"),
    ("surveys", "polls", "votes"), ("shortlinks",),
    ("meetings", "meeting_plan"), ("seminars",),
    ("resources", "res_planner", "res_bookings"), ("signage",), ("bookings",),
    ("forms", "inbox", "blocks", "locations"), ("app_inbox",), ("processes",),
    ("funding",), ("knowledge",), ("ai",), ("dms", "dms_persons", "dms_areas"), ("recht", "laws"), ("map", "maps"),
    ("absences",), ("kita_be",), ("verbandbuch",), ("krank_me", "krank_mine", "krank_staff"),
]
CONTEXTS = [family for family in FAMILIES if len(family) > 1 and family[0] not in {"surveys", "resources"}]
CONTEXT_ONLY = {i for family in FAMILIES for i in family[1:]}
ADMIN_SECTIONS = {
    "Menschen & Organisation": ["users", "orgs"],
    "Finanzen": ["payments", "expense_rules", "pay_settings"],
    "Inhalte & Fachkonfiguration": ["map_layers", "recordings"],
    "Integrationen & Versand": ["oidc", "notifications", "mail_templates", "speechmind", "ai_admin"],
    "Portal & Betrieb": ["modules", "design", "public_nav", "sessions", "https", "domains", "trash"],
}
DESCRIPTIONS = {
    "funding": ("Fördervorhaben und Förderverfahren der eigenen Mandatsbereiche intern erfassen.", "Vorhaben finden · Verfahren ergänzen", "Fördermittel Förderverfahren Förderprogramm Körperschaft Kämmerei"),
    "kita_be": ("Betriebserlaubnisse, Testate, Auflagen und Schulungen der Einrichtungen mit Fristen und Nachweisen verwalten.", "Handlungsbedarf prüfen · Nachweise pflegen", "Kita Kindergarten Betriebserlaubnis Testat Jugendamt Schulung Auflage KiDz"),
    "prwahl": ("Wahlvorbereitung und den Wahlvorstand fachlich getrennt organisieren. DIN-A4-Mustervordrucke als geschützte, versionierte Prüfentwürfe erzeugen.", "Wahl organisieren · Vordrucke erstellen", "Personalratswahl Wahlvorstand Wahlorganisation Wahlunterlagen Wahlausschreiben RLP"),
    "anliegen": ("Interne Mängel, Beschaffungen, Wünsche und vertrauliche Beschwerden erfassen und an zuständige Personen leiten.", "Anliegen einreichen · Bearbeitungsstand verfolgen", "Anliegen Mangel Bestellung Beschwerde Büromaterial Möbel"),
    "knowledge": ("Organisationswissen, Arbeitsanleitungen und Prozesse strukturiert dokumentieren, sicher teilen und ohne KI durchsuchen.", "Wissensräume öffnen · Prozesse und Beiträge finden", "Wissen Wissensmanagement Prozess Organisationsatlas Dokumentation FAQ Anleitung"),
    "ai": ("Der zentrale KI-Arbeitsplatz: Fragen beantworten, freigegebenes Wissen nutzen und vorausgefüllte Fachvorschläge prüfen.", "TAKT Agent öffnen · Wissen und Fachabläufe", "KI LLM AI Chat Gemma Wissen"),
    "tasks": ("Sehen Sie, was Sie als Nächstes erledigen können. Eigene Aufgaben und Aufgaben aus Ihren Fachbereichen an einem Ort.", "Aufgaben bearbeiten · Zuständigkeiten prüfen", "Aufgaben Arbeitsplatz"),
    "kanban": ("Organisieren Sie gemeinsame Arbeit in übersichtlichen Spalten. Verknüpfte Aufgaben und Umfragen zeigen ihren aktuellen Status.", "Boards öffnen · Arbeit organisieren", "Board Projekt"),
    "circulations": ("Teilen Sie Informationen und verfolgen Sie Rückmeldungen und Kenntnisnahmen.", "Aushänge lesen · Rückmeldungen geben", "Umlauf Sammelmappe Kenntnisnahme"),
    "surveys": ("Persönliche Umfragen, Terminumfragen und Abstimmungen an einem Ort. Berechtigte Personen können außerdem neue Umfragen verwalten.", "Meine Umfragen ansehen · Teilnehmen · Umfragen verwalten", "Meine Umfragen Poll Vote Live Feedback Teilnahmehistorie Terminumfrage"),
    "shortlinks": ("Machen Sie lange Links leichter teilbar und erstellen Sie passende QR-Codes.", "Links verwalten · QR-Codes erstellen", "Link verkürzen QR"),
    "calendars": ("Sehen Sie persönliche, freigegebene und organisatorische Kalender. Geräte verbinden Sie mit eigenen widerrufbaren Zugängen.", "Kalender öffnen · Gerät verbinden", "Jahreskalender CalDAV Termine"),
    "leave": ("Planen Sie eigenen Urlaub, sehen Sie die Personenzeitachse und bearbeiten Sie berechtigte Genehmigungen oder Schließzeiten.", "Urlaubsplaner öffnen · Mein Urlaub · Genehmigungen", "Urlaub Abwesenheit Besetzung"),
    "meetings": ("Planen und nutzen Sie Online-Besprechungen. Verfügbare Aufnahmen und Transkripte finden Sie beim jeweiligen Meeting.", "Besprechungen öffnen · Meetings planen", "Video Konferenz Videokonferenz Transkript Aufnahme"),
    "seminars": ("Finden Sie Veranstaltungen und verwalten Sie Ihre Teilnahmen. Zugewiesene Planer und Dozenten finden hier ihre Planung und Durchführung.", "Angebot ansehen · Teilnahmen öffnen", "Seminar Lehrgang Reihe Veranstaltung Dozent"),
    "signage": ("Gestalten und veröffentlichen Sie digitale Raumdisplays, Wegweiser und Besucherinformationen.", "Designstudio öffnen · Anzeigen verwalten", "Digital Signage Display Bildschirm Monitor Türschild Raum Wegweiser"),
    "internal_assets": ("Buchen und verwalten Sie internes Inventar, Beamer, Pavillons, Biertische und Fahrzeuge unabhängig von der Vermietung.", "Inventar ansehen · Material reservieren · Aus- und Rückgaben dokumentieren", "Gerätepool Interne Ressourcen Lagerort Material Beamer Fahrzeuge Inventar"),
    "resources": ("Finden Sie Räume, Plätze und Geräte. Prüfen Sie die Belegung und bearbeiten Sie freigegebene Buchungen.", "Ressourcen ansehen · Belegung prüfen", "Raumbuchung Ressourcen Belegungsplan Geräte"),
    "bookings": ("Organisieren Sie buchbare Gesprächs- und Sprechstundentermine über Buchungsseiten.", "Buchungsseiten öffnen · Termine organisieren", "Sprechstunde Terminbuchung"),
    "forms": ("Füllen Sie bereitgestellte Formulare aus. Berechtigte Personen erstellen Formulare und bearbeiten Antworten.", "Formulare öffnen · Zum Ausfüllen", "Formular Datenblock Antworten"),
    "app_inbox": ("Bearbeiten Sie freigegebene Anträge, prüfen Sie Rückfragen und verfolgen Sie den Bearbeitungsstand.", "Antragseingang öffnen · Vorgänge bearbeiten", "Antrag Eingang Vorgang"),
    "processes": ("Gestalten Sie Bearbeitungsschritte und Zuständigkeiten für Antragsverfahren.", "Prozesse öffnen · Abläufe gestalten", "Workflow Verfahren"),
    "dms": ("Recherchieren und bearbeiten Sie Dokumente in Ihren freigegebenen Ablagebereichen.", "Dokumente suchen · Ablage öffnen", "DMS Ablage Recherche Aktenplan"),
    "recht": ("Lesen und durchsuchen Sie Satzungen und Rechtstexte. Berechtigte Personen pflegen die Inhalte.", "Ortsrecht lesen · Rechtstexte suchen", "Gesetz Satzung Recht"),
    "map": ("Nutzen Sie geografische Informationen im Kartenbrowser und arbeiten Sie mit Ihren Karten.", "Kartenbrowser öffnen · Karten ansehen", "Karte Maps Geografie"),
    "absences": ("Planen Sie Abwesenheiten und stimmen Sie Vertretungen ab.", "Abwesenheiten öffnen · Vertretung abstimmen", "Urlaub Vertretung"),
    "verbandbuch": ("Erste-Hilfe-Leistungen mobil vertraulich dokumentieren und nur mit eigenem Fachmandat prüfen. QR-Standorte, Berichtigungen und Löschfristen geschützt verwalten.", "Erste Hilfe erfassen · Meine Nachweise · Standorte & QR-Codes", "Verbandbuch Erste Hilfe DGUV Unfall Verbandkasten Verbandskasten Arbeitsschutz QR"),
    "krank_me": ("Erstellen und verfolgen Sie eigene Krankmeldungen. Zuständige Personen finden hier die freigegebene Bearbeitung.", "Krankmeldung erstellen · Eigene Meldungen", "Krank melden Krankmelder"),
}
for family in FAMILIES:
    head = BY_ID[family[0]]
    group = ("personal" if head.id in {"absences", "krank_me"} else
             "schedule" if head.id in {"meetings", "seminars", "bookings", "calendars"} else
             "work" if head.id in {"tasks", "kanban", "circulations", "surveys", "shortlinks"} else head.group)
    for key in family:
        BY_ID[key].group = group
for key, label in {"resources": "Räume & Ressourcen", "dms": "Dokumentenablage",
                   "map": "Karten", "absences": "Abwesenheiten & Vertretung",
                   "krank_me": "Krankmeldungen", "modules": "Modulverwaltung",
                   "app_inbox": "Anträge & Vorgänge"}.items():
    BY_ID[key].label = label


def catalog(c: Ctx) -> list[dict]:
    """Available module families, independent of sidebar preferences; no new permissions."""
    allowed = {it.id for it in visible(c)}
    pinned = set(prefs(c.user)["fav"])
    result = []
    for family in FAMILIES:
        members = [BY_ID[key] for key in family if key in allowed]
        if not members:
            continue
        head = members[0]
        description, examples, keywords = DESCRIPTIONS[family[0]]
        result.append(dict(id=head.id, label=("Geteilte Formulare" if head.id == "forms" and not c.can("forms") else head.label), url=head.url, icon=head.icon,
                           group=head.group, category=GROUPS[head.group], description=description,
                           examples=examples, keywords=keywords, fav=head.id in pinned,
                           links=[dict(label=it.label, url=it.url) for it in members[1:]]))
    return result


def prefs(user) -> dict:
    """Persönliche Einstellungen: {"fav": [Eintrag, …], "hidden": [Gruppe, …]}."""
    try:
        data = json.loads(getattr(user, "nav_json", "") or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in ('fav','hidden','closed'):
        if key in data and not isinstance(data[key],list): data.pop(key)
        elif key in data: data[key]=[v for v in data[key] if isinstance(v,str)]
    fav = [i for i in data.get("fav", []) if i in BY_ID][:MAX_FAVORITES]
    # Legacy communication group was split across work and schedule: keep both discoverable.
    hidden = [g for g in data.get("hidden", []) if g in GROUPS and g != "admin"]
    return {"fav": list(dict.fromkeys(fav)), "hidden": hidden, "closed": [g for g in data.get("closed", [g for g in GROUPS if g != "work"]) if g in GROUPS]}


def dump(fav: list[str], hidden: list[str], closed=None, user=None) -> str:
    fav = list(dict.fromkeys(i for i in fav if i in BY_ID))[:MAX_FAVORITES]
    data = {"fav": fav, "hidden": [g for g in dict.fromkeys(hidden) if g in GROUPS]}
    if closed is not None: data["closed"] = list(dict.fromkeys(g for g in closed if g in GROUPS))
    # Preserve independent display/context preferences when the existing
    # favorites or menu-settings endpoint updates nav_json.
    if user is not None:
        try:
            current = json.loads(user.nav_json or "{}")
        except ValueError:
            current = {}
        if isinstance(current, dict):
            for key in ("ui_density", "org_view", "last_org_unit"):
                if key in current:
                    data[key] = current[key]
    return json.dumps(data)


def _entry(it: Item, c: Ctx, fav: set) -> dict:
    badge, title = it.badge(c) if it.badge else (0, "")
    label = "Geteilte Formulare" if it.id == "forms" and not c.can("forms") else it.label
    return {"id": it.id, "url": it.url, "icon": it.icon, "label": label, "active": it.active(c.path),
            "keywords": next((DESCRIPTIONS[f[0]][2] for f in FAMILIES if it.id in f), ""), "context_only": it.id in CONTEXT_ONLY, "badge": badge, "badge_title": title, "fav": it.id in fav}


def visible(c: Ctx) -> list[Item]:
    return [it for it in ITEMS if it.show(c)]


def build(c: Ctx) -> dict:
    """Menü für die Vorlage: Favoriten, sichtbare Gruppen (nur mit Einträgen), Zahl ausgeblendeter Gruppen."""
    p = prefs(c.user)
    fav = set(p["fav"])
    allowed = visible(c)
    items = sorted((it for it in allowed if it.id != "ai"), key=lambda it: next((n for n, f in enumerate(FAMILIES) if it.id in f), len(FAMILIES)))
    entries = {it.id: _entry(it, c, fav) for it in items}
    # Bei mehreren passenden Einträgen nur den genauesten markieren (z. B. /forms/inbox nicht auch /forms)
    hits = [e for e in entries.values() if e["active"]]
    if len(hits) > 1:
        best = max(hits, key=lambda e: len(e["url"]))
        for e in hits:
            e["active"] = e is best
    if "surveys" in entries and entries["surveys"]["active"]:
        for key in ("polls", "votes"):
            if key in entries:
                entries[key]["active"] = False
    groups, hidden = [], 0
    for key, label in GROUPS.items():
        rows = [entries[it.id] for it in items if it.group == key and it.id != "tasks"]
        if not rows:
            continue
        if key in p["hidden"] and not any(r["active"] for r in rows):
            hidden += 1
        groups.append({"key": key, "label": label, "icon": GROUP_ICONS[key], "items": rows, "hidden": key in p["hidden"] and not any(r["active"] for r in rows), "sections": [{"label": title, "items": [r for r in rows if r["id"] in ids]} for title, ids in ADMIN_SECTIONS.items()] if key == "admin" else []})
    # The saved tasks favorite remains in the account but its fixed shortcut
    # already occupies the first position, so don't render a duplicate.
    favorites = [entries[i] for i in p["fav"] if i in entries and i != "tasks"]
    context = []
    for family in CONTEXTS:
        if any(entries[i]["active"] for i in family if i in entries):
            context = [entries[i] for i in family if i in entries]
            break
    active_id = next((key for key, entry in entries.items() if entry["active"]), None)
    for family in FAMILIES:
        if any(entries[i]["active"] for i in family if i in entries):
            for i in family:
                if i in entries:
                    entries[i]["active"] = i == next((j for j in family if j in entries), None)
    admin_active = any(entries[it.id]["active"] for it in items if it.group == "admin")
    breadcrumb = next((dict(entries[family[0]]) for family in FAMILIES if family[0] in entries and active_id in family), None)
    for it in items:
        if it.group == "admin":
            entries[it.id]["active"] = False
    # Index only entries that already passed the same visibility gates.
    # This includes collapsed/hidden groups and child views, but never
    # advertises a module or action that the person cannot access.
    families = {key: family[0] for family in FAMILIES for key in family}
    search = []
    for it in items:
        parent = entries.get(families.get(it.id))
        trail = (parent["label"] if parent and parent["id"] != it.id else GROUPS[it.group])
        # A family alias can qualify a child destination, but is not a
        # destination name in its own right (e.g. DMS + Aktenplan).
        entry = entries[it.id]
        is_child = parent is not None and parent["id"] != it.id
        search.append(dict(entry, trail=trail, keywords="" if is_child else entry["keywords"],
                           scope=parent["keywords"] if is_child else ""))
    if "signage" in entries:
        search.extend(
            {"label": label, "url": url, "icon": icon, "trail": entries["signage"]["label"],
             "keywords": keywords, "scope": entries["signage"]["keywords"]}
            for label, url, icon, keywords in (
                ("Standorte", "/signage/buildings", "fa-building", "Gebäude Räume Geschosse"),
                ("Raumzuordnung", "/signage/rooms", "fa-door-open", "Büros Mitarbeitende"),
                ("Wegenetz", "/signage/wayfinding", "fa-route", "Route Weg Barrierefreiheit"),
                ("Sonderanzeigen", "/signage/campaigns", "fa-calendar-check", "Sonderbetrieb Veranstaltung"),
                ("Geräte", "/signage/fleet", "fa-desktop", "Player Monitor Gerätekopplung"),
            )
        )
    return {"groups": groups, "tasks": entries.get("tasks"), "search": search,
            "breadcrumb": breadcrumb, "admin_active": admin_active,
            "admin_available": any(it.group == "admin" for it in items), "favorites": favorites,
            "hidden": hidden, "closed": p["closed"],
            "context": [dict(it, active=it["id"] == active_id) for it in context]}


def options(c: Ctx) -> list[dict]:
    """Für „Menü anpassen“: alle Gruppen mit ihren für die Person sichtbaren Einträgen."""
    p = prefs(c.user)
    items = visible(c)
    out = []
    for key, label in GROUPS.items():
        rows = [{"id": it.id, "label": it.label, "icon": it.icon, "fav": it.id in p["fav"]} for it in items if it.group == key]
        if rows:
            out.append({"key": key, "label": label, "hidden": key in p["hidden"], "items": rows})
    return out
