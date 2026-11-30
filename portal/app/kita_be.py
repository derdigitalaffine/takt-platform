"""Fachliche Fristlogik nach der gelieferten Referenz vom 19.11.2026."""
from calendar import monthrange
from datetime import date, timedelta
import json
import re

TESTATE = dict([
    ("schutzkonzept", "Schutzkonzept"), ("konzeption", "Konzeption"),
    ("massnahmenplan", "Maßnahmenplan"), ("bauzeichnung", "Bauzeichnung"),
    ("bauaufsicht", "Bauaufsicht"), ("brandschutz", "Brandschutz"),
    ("lebensmittel", "Lebensmittelüberwachung"), ("gesundheitsamt", "Gesundheitsamt"),
    ("unfallkasse", "Unfallkasse"),
])
SCHULUNGEN = {
    "brandschutzhelfer": ("Brandschutzhelfer", 36), "brandschutzbeauftragter": ("Brandschutzbeauftragter", 36),
    "ersthelfer": ("Ersthelfer", 24), "ersthelfer-kind": ("Erste Hilfe am Kind", 24),
    "sicherheitsbeauftragter": ("Sicherheitsbeauftragter", 0), "unterweisung-arbeitsschutz": ("Unterweisung Arbeits- und Brandschutz", 12),
    "ifsg-43": ("Belehrung § 43 IfSG (Küche)", 24), "ifsg-35": ("Belehrung § 35 IfSG (Personal)", 24),
    "hygiene": ("Hygieneplan-Unterweisung", 12), "kinderschutz": ("Kinderschutz § 8a SGB VIII", 36),
    "praevention": ("Prävention sexualisierte Gewalt", 36), "raeumungsuebung": ("Räumungsübung", 6),
    "datenschutz": ("Datenschutz", 12), "gefaehrdungsbeurteilung": ("Gefährdungsbeurteilung", 60), "sonstige": ("Sonstige", 12),
}
STELLEN = ["Bauaufsicht", "Brandschutz", "Arbeitssicherheit", "Unfallkasse", "Gesundheitsamt", "Lebensmittelüberwachung", "Jugendamt", "Landesjugendamt", "Träger", "Sonstige"]
STATUS = ["Liegt vor", "Wird nachgereicht", "In Konzeption enthalten", "Angefragt", "Beim Jugendamt zur Prüfung", "Muss korrigiert werden", "Nicht erforderlich"]
GS = ["Noch nicht beantragt", "Eingereicht", "Wird geprüft", "Beanstandet", "Genehmigt"]
AMPEL = ["Offen", "In Bearbeitung", "Genehmigt", "Abgelehnt"]
AUFLAGEN = ["offen", "in Bearbeitung", "erledigt", "nicht erforderlich"]
COLLECTIONS = ("kitas", "testate", "auflagen", "schulungen", "kontakte", "config")
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
RANK = {"danger": 0, "warning": 1, "info": 2, "success": 3, "secondary": 4}


def day(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def months(d, n):
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, min(d.day, monthrange(y, m + 1)[1]))


def fmt(value):
    d = day(value) if isinstance(value, str) else value
    return d.strftime("%d.%m.%Y") if d else "–"


def state(color, label, due=None):
    return {"color": color, "label": label, "due": due}


def testat(d, now, lead=6):
    st = d.get("status")
    if not st or st == "Nicht erfasst":
        return state("secondary", "Nicht erfasst")
    if st == "Nicht erforderlich":
        return state("secondary", st)
    if st == "In Konzeption enthalten":
        return state("success", st)
    if st == "Liegt vor":
        due = day(d.get("gueltigBis"))
        if not due:
            return state("success", "Liegt vor")
        if due < now:
            return state("danger", "Abgelaufen", due)
        if due <= months(now, lead):
            return state("info" if d.get("neuBeantragt") else "warning", "Neuantrag gestellt" if d.get("neuBeantragt") else "Jetzt kümmern", due)
        return state("success", "Gültig", due)
    due = day(d.get("nachreichenBis"))
    if due and due < now:
        return state("danger", "Nachreichfrist abgelaufen", due)
    if due and due <= now + timedelta(days=30):
        return state("warning", "Bald nachreichen", due)
    if st == "Muss korrigiert werden":
        return state("warning", "Korrektur nötig", due)
    return state("info", st, due)


def schulung(d, now, lead=3):
    last = day(d.get("zuletzt"))
    if not last:
        return state("warning", "Termin fehlt")
    iv = int(d.get("intervall") or 0)
    if not iv:
        return state("success", "Erfasst")
    due = months(last, iv)
    if due < now:
        return state("danger", "Überfällig", due)
    return state("warning" if due <= months(now, lead) else "success", "Jetzt planen" if due <= months(now, lead) else "Aktuell", due)


def auflage(d, now):
    st = d.get("status")
    due = day(d.get("frist"))
    if st == "erledigt":
        return state("success", "Erledigt")
    if st == "nicht erforderlich":
        return state("secondary", "Nicht erforderlich")
    if due and due < now:
        return state("danger", "Frist überschritten", due)
    if due and due <= now + timedelta(days=30):
        return state("warning", "Frist naht", due)
    return state("info" if st == "in Bearbeitung" else "warning", "In Bearbeitung" if st == "in Bearbeitung" else "Offen", due)


def latest(rows):
    result = {}
    for key, d in rows.items():
        group = (d.get("kita"), d.get("typ"), d.get("person", ""), d.get("bezeichnung", ""))
        old = result.get(group)
        if old is None or (d.get("zuletzt") or "", key) > (old[1].get("zuletzt") or "", old[0]):
            result[group] = (key, d)
    return dict(result.values())


def next_year(now):
    return now.year + int(now > date(now.year, 5, 31))


def warnings(a):
    result = []
    for left, right, text in [("kinder", "plaetze", "Mehr Kinder als genehmigte Plätze"), ("personalSoll", "personalIst", "Personal unter Soll")]:
        try:
            if float(a[left]) > float(a[right]):
                result.append(text)
        except (KeyError, ValueError, TypeError):
            pass
    return result


def adjustment(k, year):
    saved = (k.get("anpassungen") or {}).get(str(year))
    if saved is not None:
        return saved
    legacy = k.get("anpassung") or {}
    return legacy if legacy.get("jahr") == year else {}


def adjustments(k, now, lead):
    y = next_year(now)
    for year in (y - 1, y):
        actual = adjustment(k, year)
        st = actual.get("status", "Offen")
        due = date(year, 5, 31)
        if st == "Erledigt":
            continue
        if year < y and actual:
            yield state("danger", "Frist 31.05. verpasst", due)
        elif year == y and due <= months(now, lead):
            yield state("info" if st == "Beantragt" else "warning", "Beantragt" if st == "Beantragt" else "Jetzt kümmern", due)


def dashboard(data, now):
    cfg = data["config"].get("settings", {})
    tl = int(cfg.get("vorlaufTestate", 6))
    sl = int(cfg.get("vorlaufSchulungen", 3))
    items = []
    matrix = {}
    def add(k, kind, key, title, s):
        if s["color"] in {"danger", "warning", "info"}:
            items.append(dict(s, kita=k, kind=kind, key=key, title=title))
    for k, d in data["kitas"].items():
        matrix[k] = {}
        for typ, label in TESTATE.items():
            key = k + "__" + typ
            s = testat(data["testate"].get(key, {}), now, tl)
            target = day(d.get("antragZiel"))
            if s["label"] == "Nicht erfasst" and target and not d.get("beGueltigBis") and target <= months(now, tl):
                s = state("danger" if target < now else "warning", "Fehlt", target)
            matrix[k][typ] = s
            add(k, "testate", key, label, s)
        if d.get("beGueltigBis"):
            add(k, "kitas", k, "Betriebserlaubnis", testat({"status": "Liegt vor", "gueltigBis": d["beGueltigBis"], "neuBeantragt": d.get("beNeuBeantragt")}, now, tl))
        for s in adjustments(d, now, tl):
            add(k, "anpassung", k, f"Anpassung zum 31.05.{s['due'].year}", s)
    for key, d in latest(data["schulungen"]).items():
        add(d["kita"], "schulungen", key, d.get("bezeichnung") or SCHULUNGEN.get(d.get("typ"), ("Schulung", 0))[0], schulung(d, now, sl))
    for key, d in data["auflagen"].items():
        add(d["kita"], "auflagen", key, d.get("text", ""), auflage(d, now))
    return sorted(items, key=lambda x: (RANK[x["color"]], x["due"] or date.max)), matrix


# Field schemas are shared by native HTML forms and validation.
def field(key, label, kind="text", options=()):
    return (key, label, kind, options)


F = field
FIELDS = {
    "kitas": [F("name", "Einrichtung"), F("strasse", "Straße"), F("ort", "PLZ und Ort"), F("nr", "Einrichtungsnummer"), F("traeger", "Träger"), F("aktenzeichen", "Aktenzeichen"), F("standortVon", "Übergeordneter Standort", "kita"), F("gesamtstatus", "Gesamtstatus", "select", GS), F("tr", "Träger-Ampel", "select", AMPEL), F("ja", "Jugendamt", "select", AMPEL), F("lja", "Landesjugendamt", "select", AMPEL), F("beGueltigAb", "Betriebserlaubnis ab", "date"), F("beGueltigBis", "Betriebserlaubnis bis", "date"), F("beNeuBeantragt", "Neuer Antrag am", "date"), F("antragZiel", "Antrag geplant am", "date"), F("fertigstellung", "Gebäude fertig bis", "date"), F("bemerkung", "Bemerkung", "textarea")],
    "testate": [F("status", "Status", "select", STATUS), F("ausgestellt", "Ausgestellt am", "date"), F("gueltigBis", "Gültig bis", "date"), F("nachreichenBis", "Nachreichfrist", "date"), F("neuBeantragt", "Neuer Antrag am", "date"), F("anfrageAm", "Angefragt am", "date"), F("elternausschuss", "Elternausschuss beteiligt", "select", ["Ja", "Nein"]), F("bemerkung", "Bemerkung", "textarea")],
    "auflagen": [F("stelle", "Stelle", "select", STELLEN), F("testat", "Testat", "select", TESTATE), F("text", "Auflage", "textarea"), F("status", "Status", "select", AUFLAGEN), F("frist", "Frist", "date"), F("verantwortlich", "Zuständig"), F("beteiligte", "Beteiligte (E-Mail)"), F("bemerkung", "Bemerkung", "textarea")],
    "schulungen": [F("typ", "Schulung", "select", {k: v[0] for k, v in SCHULUNGEN.items()}), F("bezeichnung", "Eigene Bezeichnung"), F("person", "Person / Einrichtung"), F("zuletzt", "Zuletzt absolviert", "date"), F("intervall", "Intervall (Monate, 0 = keine feste Frist)", "number"), F("bemerkung", "Bemerkung", "textarea")],
    "kontakte": [F("name", "Name"), F("stelle", "Stelle"), F("email", "E-Mail"), F("tel", "Telefon"), F("bemerkung", "Bemerkung", "textarea")],
    "config": [F("vorlaufTestate", "Vorlauf Testate (Monate)", "number"), F("vorlaufSchulungen", "Vorlauf Schulungen (Monate)", "number")],
    "anpassung": [F("status", "Stand", "select", ["Offen", "In Vorbereitung", "Beantragt", "Erledigt"]), F("plaetze", "Genehmigte Plätze", "decimal"), F("kinder", "Voraussichtliche Kinder", "decimal"), F("personalSoll", "Personal Soll", "decimal"), F("personalIst", "Personal Ist", "decimal"), F("beantragtAm", "Beantragt am", "date"), F("bemerkung", "Bemerkung", "textarea")],
}


def clean(collection, raw):
    result = {}
    for key, _, typ, options in FIELDS[collection]:
        v = raw.get(key, "")
        if v is None:
            v = ""
        if not isinstance(v, (str, int, float)) or isinstance(v, bool):
            raise ValueError("Ungültiges Feld: " + key)
        v = str(v).strip()
        if len(v) > 16000:
            raise ValueError("Feld zu lang: " + key)
        if v and typ == "date" and (not day(v) or day(v).isoformat() != v):
            raise ValueError("Ungültiges Datum: " + key)
        if v and typ == "select" and v not in options:
            raise ValueError("Ungültige Auswahl: " + key)
        if typ == "number":
            v = int(v or 0)
            if not (0 <= v <= 120) or (collection == "config" and not 1 <= v <= 24):
                raise ValueError("Ungültiges Intervall")
        if v and typ == "decimal":
            v = float(v)
            if not 0 <= v <= 100000:
                raise ValueError("Ungültige Zahl")
        result[key] = v
    for required in {"kitas": ["name"], "testate": ["status"], "auflagen": ["text", "status"], "schulungen": ["typ"], "kontakte": ["name"]}.get(collection, []):
        if not result[required]:
            raise ValueError("Pflichtfeld fehlt: " + required)
    return result


def mail_text(data, kid, typ, signature=""):
    """Wording and contact selection from the supplied original mailTestat."""
    k = data["kitas"][kid]
    label = TESTATE[typ]
    prefixes = {"bauaufsicht": "Bauaufsicht", "brandschutz": "Brandschutz (", "lebensmittel": "Lebensmittel", "unfallkasse": "Unfallkasse", "gesundheitsamt": "Gesundheitsamt"}
    contacts = [c for c in data["kontakte"].values() if typ in prefixes and str(c.get("stelle", "")).startswith(prefixes[typ])]
    internal = typ in {"schutzkonzept", "konzeption", "massnahmenplan", "bauzeichnung"}
    names = []
    for c in contacts:
        n = str(c.get("name", ""))
        if n.startswith("Frau "):
            names.append("Sehr geehrte " + n)
        elif n.startswith("Herr "):
            names.append("Sehr geehrter " + n)
    greeting = "Hallo," if internal else (", ".join(n if i == 0 else n[0].lower() + n[1:] for i, n in enumerate(names)) + "," if names and len(names) == len(contacts) else "Sehr geehrte Damen und Herren,")
    target = day(k.get("antragZiel"))
    new = bool(target and not k.get("beGueltigBis"))
    place = re.sub(r"^\d+\s*", "", k.get("ort") or "") or re.sub(r"^(Kindertagesstätte|Kita)\s+", "", k["name"])
    deadline = fmt(target - timedelta(days=14)) if target else "[Datum]"
    finish = day(k.get("fertigstellung"))
    what = {"bauaufsicht": "die Baugenehmigung beziehungsweise den Abnahmeschein (Bescheinigung über die Bauzustandsbesichtigung nach Fertigstellung)", "brandschutz": "die Brandschutzabnahme beziehungsweise die Stellungnahme zum Brandschutz", "lebensmittel": "das Testat der Lebensmittelüberwachung für den Verpflegungsbereich", "gesundheitsamt": "das Testat des Gesundheitsamtes (Hygiene und Infektionsschutz)", "unfallkasse": "das Testat der Unfallkasse"}.get(typ, f"die Unterlage „{label}“")
    if new:
        intro = f"für die neue Kindertagesstätte in {place} stellen wir den Antrag auf Betriebserlaubnis zum {fmt(target)}. Dafür benötigen wir {what}."
        if finish and not internal:
            intro += f" Die Fertigstellung des Gebäudes ist bis {fmt(finish)} vorgesehen."
    else:
        intro = f"für die Betriebserlaubnis der {k['name']} benötigen wir {what}."
    if internal:
        request = f"Bitte stellen Sie die Unterlage bis zum {deadline} bereit."
    elif new:
        request = f"Für die Begehung bitten wir um zwei Termine Anfang Januar {target.year}: einen festen Termin und einen Ausweichtermin für den Fall, dass der erste kurzfristig nicht stattfinden kann. Nach der Begehung benötigen wir das Testat spätestens bis zum {deadline}, damit wir den Antrag fristgerecht stellen können."
    else:
        request = f"Wir bitten um Rückmeldung, wann ein Termin möglich ist, und um Zusendung der Unterlage spätestens bis zum {deadline}."
    body = f"{greeting}\n\n{intro}\n\n{request}\n\nBei Rückfragen erreichen Sie mich unter der unten stehenden Telefonnummer.\n\nVielen Dank und freundliche Grüße\n{signature}"
    subject = f"Neue Kita {place}: Terminanfrage Begehung ({label})" if new and not internal else (f"Neue Kita {place}: " if new else f"{k['name']}: ") + label + " für die Betriebserlaubnis"
    settled = data["testate"].get(kid + "__" + typ, {}).get("status") in {"Liegt vor", "In Konzeption enthalten", "Nicht erforderlich"}
    return {"to": ", ".join(str(c["email"]) for c in contacts if c.get("email")), "subject": subject, "body": body, "settled": settled, "mark": not settled, "missing_contact": not contacts and not internal}


def auflage_mail(data, key, signature=""):
    a = data["auflagen"][key]
    k = data["kitas"][a["kita"]]
    frist = f"Bitte erledigen Sie den Punkt bis zum {fmt(a['frist'])}.\n\n" if a.get("frist") else ""
    point = (a["stelle"] + ": " if a.get("stelle") else "") + a["text"]
    body = f"Sehr geehrte Damen und Herren,\n\nim Rahmen des Betriebserlaubnisverfahrens für die {k['name']} ist folgender Punkt noch offen:\n\n{point}\n\n{frist}Bitte geben Sie mir Bescheid, sobald der Punkt erledigt ist, und senden Sie mir gegebenenfalls einen Nachweis.\n\nMit freundlichen Grüßen\n{signature}"
    return {"to": a.get("beteiligte", ""), "subject": "Offener Punkt Betriebserlaubnis: " + k["name"], "body": body, "mark": True}


def reminder_date(due, lead_kind, cfg):
    if lead_kind == "days30":
        return due - timedelta(days=30)
    lead = int(cfg.get("vorlaufSchulungen", 3) if lead_kind == "school" else cfg.get("vorlaufTestate", 6))
    nominal = months(due, -lead)
    while months(nominal, lead) < due:
        nominal += timedelta(days=1)
    while months(nominal - timedelta(days=1), lead) >= due:
        nominal -= timedelta(days=1)
    return nominal
