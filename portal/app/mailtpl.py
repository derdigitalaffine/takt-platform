"""Bearbeitbare E-Mail-Vorlagen.

Jede Vorlage hat Betreff und Text mit Platzhaltern in geschweiften Klammern, z. B. {name}.
Unbekannte Platzhalter bleiben unverändert stehen (kein Absturz bei Tippfehlern).
Eigene Fassungen liegen in den Einstellungen unter tpl_<schlüssel>_subject/_body;
leer bedeutet: Standardtext verwenden.
"""

import re

from . import branding
from .config import settings
from .db import get_settings

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")

COMMON_VARS = {
    "organisation": "Name der Organisation",
    "produkt": "Produktbezeichnung",
    "portal_link": "Adresse des Portals",
    "fusszeile": "Standard-Signatur (Produkt, Organisation, Portal-Adresse)",
}

_MEETING_VARS = {
    "name": "Name der eingeladenen Person",
    "titel": "Titel der Besprechung",
    "datum": "Datum, z. B. Donnerstag, 01.10.2026",
    "uhrzeit": "Uhrzeit, z. B. 10:00–11:00 Uhr",
    "dauer": "Dauer, z. B. 60 Minuten",
    "link": "Persönlicher Einwahllink der Person",
    "beschreibung": "Beschreibung bzw. Tagesordnung",
    "organisator": "Name der planenden Person",
    "organisator_email": "E-Mail der planenden Person",
    "antwort_link": "Link zum Zu- oder Absagen im Browser (funktioniert in jedem Mailprogramm)",
}

_RES_VARS = {"name": "Name der buchenden Person", "ressource": "Ressource", "teilraeume": "Teilräume", "zeitraum": "Zeitraum", "anlass": "Anlass", "buchungsnummer": "Buchungsnummer", "link": "Link zur Buchung (ansehen, bezahlen, stornieren)", "betrag": "Gesamtbetrag", "positionen": "Einzelposten", "ort": "Ort", "nachricht": "Mitteilung der Verwaltung", "storno": "Stornoregeln", "zahl_link": "Zahlungslink", "zahlbar_bis": "Zahlfrist", "zahl_hinweis": "Zahlungshinweis entsprechend dokumentierter Fälligkeit", "hausmeister": "Ansprechperson vor Ort (wenn an der Ressource eingeschaltet)"}

_RECORDING_VARS = {
    "aufnahme": "Bezeichnung der Aufnahme (Meeting, Datum, Uhrzeit)",
    "link": "Link zur Aufnahme im Portal",
    "fehler": "Fehlermeldung (nur bei Fehlern)",
}

_FORM_VARS = {
    "name": "Name der eingeladenen Person",
    "titel": "Titel des Formulars",
    "beschreibung": "Beschreibung des Formulars",
    "link": "Persönlicher Link zum Ausfüllen",
    "absender": "Name der Person, die einlädt",
    "frist": "Hinweis auf die Frist (leer, wenn keine gesetzt ist)",
}

_APP_VARS = {
    "titel": "Bezeichnung des Antrags",
    "aktenzeichen": "Aktenzeichen, z. B. GEW-2026-00042",
    "status": "Aktueller Stand, z. B. In Bearbeitung",
    "status_link": "Link, unter dem die antragstellende Person den Stand sieht und antwortet",
    "link": "Link zum Antrag im Portal (für die Verwaltung)",
    "zeitpunkt": "Eingang des Antrags",
    "frist": "Bearbeitungsfrist",
    "zustaendig": "Zuständige Person, Gruppe oder Postfach",
}

_POLL_VARS = {
    "name": "Name der eingeladenen Person",
    "titel": "Titel der Umfrage",
    "beschreibung": "Beschreibung",
    "ort": "Ort bzw. Hinweis zum Ort",
    "link": "Persönlicher Link zur Abstimmung",
    "absender": "Name der planenden Person",
    "frist": "Hinweis auf die Frist (leer, wenn keine gesetzt ist)",
    "vorschlaege": "Anzahl der Terminvorschläge",
}

_BOOKING_VARS = {
    "name": "Name des Gastes",
    "titel": "Titel der Buchungsseite",
    "termin": "Termin, z. B. Dienstag, 13.10.2026, 09:00–09:30 Uhr",
    "ort": "Ort (leer bei Videokonferenz)",
    "videolink": "Persönlicher Einwahllink (nur bei Videokonferenz)",
    "verwalten": "Link zum Verschieben oder Absagen",
    "absagefrist": "Bis wann vorher abgesagt werden kann",
    "hinweis": "Zusatztext der Buchungsseite",
    "anbieter": "Name der anbietenden Person",
    "terminart": "Art des Termins oder Anliegen",
    "datum": "Datum des Termins",
    "uhrzeit": "Beginn und Ende des Termins",
    "status": "Status der Buchung (bestätigt, angefragt, abgesagt)",
    "vorher": "Alter Termin bei einer Verschiebung",
    "unterlagen": "Für den Termin mitzubringende Unterlagen",
}

_BOOKING_INVITE_VARS = {
    "name": "Name der eingeladenen Person",
    "titel": "Titel der Buchungsseite",
    "beschreibung": "Beschreibung",
    "link": "Persönlicher Link zur Terminauswahl",
    "absender": "Name der einladenden Person",
    "zeitraum": "Zeitraum der freien Termine",
    "dauer": "Dauer eines Termins",
    "ort": "Ort bzw. Hinweis auf Videokonferenz",
}

_KRANK_VARS = {
    "name": "Name der meldenden Person",
    "art": "Meldeweg, z. B. „eAU (elektronische AU)“",
    "arbeitgeber": "Arbeitgeber",
    "aktenzeichen": "Aktenzeichen, z. B. KM-2026-00042",
    "zeitraum": "Zeitraum bzw. Tag der Abwesenheit",
    "eingang": "Zeitpunkt des Eingangs",
    "angaben": "Alle Angaben der Meldung, eine je Zeile",
    "hinweise": "Prüfhinweise (z. B. Datenlücke bei Folgebescheinigung) – leer, wenn keine",
    "status": "Aktueller Stand, z. B. Abruf offen",
    "status_link": "Persönlicher Link zur Statusseite (Stand, Nachreichen, Antworten)",
    "link": "Link zur Meldung im Portal (für die Personalverwaltung)",
    "praefix": "Betreff-Präfix des Arbeitgebers bzw. aus den Einstellungen",
}

_ABS_VARS = {"name": "Name der empfangenden Person", "abwesend": "Name der abwesenden Person",
             "vertretung": "Name der Vertretung", "zeitraum": "Zeitraum, z. B. 12.10.–16.10.2026",
             "eingetragen_von": "Wer die Abwesenheit eingetragen hat", "notiz": "Notiz zur Übergabe (falls angegeben)",
             "link": "Link zu „Abwesenheiten“ im Portal"}

TEMPLATES: dict[str, dict] = {
    "seminar": {
        "group": "Seminare", "label": "Seminar: Einladung und Status",
        "vars": {"name":"Teilnehmername", "titel":"Seminar", "aktion":"Aktion / Anlass", "nachricht":"Handlungsaufforderung", "status":"Anmeldestand", "termine":"Termine und Orte", "link":"Persönlicher Link"},
        "subject": "{aktion} – {titel}",
        "body": "Hallo {name},\n\n{titel}\n{nachricht}\n\nStatus: {status}\n\n{termine}\n\nAnmeldung, Abmeldung und Unterlagen: {link}\n\nDieser Link ist persönlich. Bitte nicht weitergeben.\n\n{fusszeile}",
    },
    "account_invite": {
        "group": "Konten", "label": "Einladung zum Konto",
        "vars": {"name": "Name der Person", "email": "E-Mail-Adresse (Benutzername)",
                 "link": "Link zum Festlegen des Passworts", "gueltig_stunden": "Gültigkeit des Links in Stunden"},
        "subject": "Einladung zum {produkt} der {organisation}",
        "body": ("Guten Tag {name},\n\n"
                 "für Sie wurde ein Konto im {produkt} der {organisation} angelegt. "
                 "Über den folgenden Link legen Sie Ihr Passwort fest und melden sich an:\n\n{link}\n\n"
                 "Der Link ist {gueltig_stunden} Stunden gültig und kann nur einmal verwendet werden.\n"
                 "Ihr Benutzername ist Ihre E-Mail-Adresse: {email}\n\n{fusszeile}"),
    },
    "password_reset": {
        "group": "Konten", "label": "Passwort zurücksetzen",
        "vars": {"name": "Name der Person", "email": "E-Mail-Adresse",
                 "link": "Link zum Festlegen des Passworts", "gueltig_stunden": "Gültigkeit des Links in Stunden"},
        "subject": "Passwort zurücksetzen – {produkt}",
        "body": ("Guten Tag {name},\n\n"
                 "für Ihr Konto wurde das Zurücksetzen des Passworts angefordert. Über diesen Link "
                 "vergeben Sie ein neues Passwort:\n\n{link}\n\n"
                 "Der Link ist {gueltig_stunden} Stunden gültig. Haben Sie das nicht angefordert, "
                 "können Sie diese Nachricht ignorieren.\n\n{fusszeile}"),
    },
    "login_code": {
        "group": "Konten", "label": "Anmeldecode (Zwei-Faktor per E-Mail)",
        "vars": {"name": "Name der Person", "code": "Sechsstelliger Einmalcode", "minuten": "Gültigkeit in Minuten"},
        "subject": "Ihr Anmeldecode: {code}",
        "body": ("Guten Tag {name},\n\n"
                 "Ihr Code für die Anmeldung im {produkt} lautet:\n\n    {code}\n\n"
                 "Er ist {minuten} Minuten gültig und kann nur einmal verwendet werden. Haben Sie sich nicht gerade "
                 "angemeldet, ändern Sie bitte Ihr Passwort – jemand kennt es.\n\n{fusszeile}"),
    },
    "meeting_invite": {
        "group": "Besprechungen", "label": "Einladung zur Besprechung",
        "vars": _MEETING_VARS,
        "subject": "Einladung: {titel} – {datum}, {uhrzeit}",
        "body": ("Guten Tag {name},\n\n"
                 "{organisator} lädt Sie zur Videokonferenz „{titel}“ ein.\n\n"
                 "Wann:      {datum}, {uhrzeit}\n"
                 "Einwahl:   {link}\n"
                 "(persönlicher Link, bitte nicht weitergeben)\n\n"
                 "Zu- oder absagen: {antwort_link}\n\n"
                 "{beschreibung}\n\n"
                 "So nehmen Sie teil: Öffnen Sie kurz vor Beginn den Einwahllink im Browser "
                 "(Chrome, Edge, Firefox oder Safari). Eine Installation ist nicht nötig.\n"
                 "Der Termin hängt als Kalendereintrag an dieser Mail.\n\n{fusszeile}"),
    },
    "meeting_update": {
        "group": "Besprechungen", "label": "Geänderte Besprechung",
        "vars": _MEETING_VARS,
        "subject": "Geändert: {titel} – {datum}, {uhrzeit}",
        "body": ("Guten Tag {name},\n\n"
                 "die Videokonferenz „{titel}“ wurde geändert. Es gilt jetzt:\n\n"
                 "Wann:      {datum}, {uhrzeit}\n"
                 "Einwahl:   {link}\n\n"
                 "Bitte antworten Sie erneut: {antwort_link}\n\n"
                 "{beschreibung}\n\n"
                 "Der aktualisierte Kalendereintrag hängt an dieser Mail.\n\n{fusszeile}"),
    },
    "meeting_cancel": {
        "group": "Besprechungen", "label": "Abgesagte Besprechung",
        "vars": {**_MEETING_VARS, "nachricht": "Optionale Nachricht der planenden Person zur Absage"},
        "subject": "Abgesagt: {titel} – {datum}, {uhrzeit}",
        "body": ("Guten Tag {name},\n\n"
                 "die Videokonferenz „{titel}“ am {datum}, {uhrzeit} wurde abgesagt.\n"
                 "Der Termin wird aus Ihrem Kalender entfernt, wenn Sie die angehängte Absage übernehmen.\n\n"
                 "{nachricht}\n\n"
                 "{fusszeile}"),
    },
    "meeting_rsvp": {
        "group": "Besprechungen", "label": "Antwort auf Einladung (an die planende Person)",
        "vars": {"name": "Name der planenden Person", "teilnehmer": "Name und Adresse der antwortenden Person",
                 "antwort": "Zugesagt, Abgesagt, Mit Vorbehalt …", "kommentar": "Kommentar aus der Antwort",
                 "titel": "Titel der Besprechung", "datum": "Datum", "uhrzeit": "Uhrzeit",
                 "stand": "Übersicht aller Antworten", "link": "Link zur Besprechung im Portal"},
        "subject": "{antwort}: {teilnehmer} – {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "{teilnehmer} hat auf Ihre Einladung zu „{titel}“ ({datum}, {uhrzeit}) geantwortet: {antwort}.\n\n"
                 "{kommentar}\n\n"
                 "Stand der Antworten: {stand}\n"
                 "Übersicht: {link}\n\n{fusszeile}"),
    },
    "recording_new": {
        "group": "Aufnahmen", "label": "Neue Aufnahme liegt vor",
        "vars": _RECORDING_VARS,
        "subject": "Neue Aufnahme: {aufnahme}",
        "body": ("Die Aufnahme „{aufnahme}“ ist abgeschlossen und liegt als MP3 vor.\n\n"
                 "Dort können Sie die MP3 herunterladen oder die Transkription in SpeechMind starten:\n"
                 "{link}\n\n{fusszeile}"),
    },
    "recording_done": {
        "group": "Aufnahmen", "label": "Transkript fertig",
        "vars": _RECORDING_VARS,
        "subject": "Transkript fertig: {aufnahme}",
        "body": "SpeechMind hat die Aufnahme „{aufnahme}“ verarbeitet.\n\nProtokoll und Wortlaut:\n{link}\n\n{fusszeile}",
    },
    "recording_failed": {
        "group": "Aufnahmen", "label": "Verarbeitung fehlgeschlagen",
        "vars": _RECORDING_VARS,
        "subject": "Transkription fehlgeschlagen: {aufnahme}",
        "body": ("Bei der Aufnahme „{aufnahme}“ ist ein Fehler aufgetreten:\n\n{fehler}\n\n"
                 "Details und erneuter Versuch:\n{link}\n\n{fusszeile}"),
    },
    "recording_silent": {
        "group": "Aufnahmen", "label": "Aufnahme ohne Ton",
        "vars": _RECORDING_VARS,
        "subject": "Aufnahme ohne Ton: {aufnahme}",
        "body": "Die Aufnahme „{aufnahme}“ enthält keinen hörbaren Ton.\n\n{fehler}\n\nDetails:\n{link}\n\n{fusszeile}",
    },
    "form_invite": {
        "group": "Formulare", "label": "Einladung zum Ausfüllen",
        "vars": _FORM_VARS,
        "subject": "Bitte ausfüllen: {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "{absender} bittet Sie, das Formular „{titel}“ auszufüllen.\n\n"
                 "{beschreibung}\n\n"
                 "Zum Formular (persönlicher Link):\n{link}\n\n"
                 "{frist}\n\n{fusszeile}"),
    },
    "form_reminder": {
        "group": "Formulare", "label": "Erinnerung zum Ausfüllen",
        "vars": _FORM_VARS,
        "subject": "Erinnerung: {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "das Formular „{titel}“ ist noch nicht ausgefüllt. Hier geht es direkt dazu:\n{link}\n\n"
                 "{frist}\n\n{fusszeile}"),
    },
    "form_response": {
        "group": "Formulare", "label": "Neue Antwort (an die Verantwortlichen)",
        "vars": {"titel": "Titel des Formulars", "nummer": "Laufende Nummer der Antwort",
                 "zeitpunkt": "Eingang der Antwort", "von": "Wer geantwortet hat (oder „anonym“)",
                 "antworten": "Die Antworten als Text (abschaltbar in den Formular-Einstellungen)",
                 "anzahl": "Anzahl aller Antworten", "link": "Link zur Antwort im Portal"},
        "subject": "Neue Antwort Nr. {nummer}: {titel}",
        "body": ("Zum Formular „{titel}“ ist eine neue Antwort eingegangen ({zeitpunkt}, von {von}).\n\n"
                 "{antworten}\n\n"
                 "Antworten insgesamt: {anzahl}\nIm Portal ansehen: {link}\n\n{fusszeile}"),
    },
    "form_confirmation": {
        "group": "Formulare", "label": "Eingangsbestätigung (an die ausfüllende Person)",
        "vars": {"name": "Name der Person", "titel": "Titel des Formulars", "zeitpunkt": "Eingang der Antwort",
                 "antworten": "Kopie der Antworten als Text"},
        "subject": "Eingangsbestätigung: {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "vielen Dank, Ihre Angaben zum Formular „{titel}“ sind am {zeitpunkt} eingegangen. "
                 "Zur Kontrolle eine Kopie:\n\n{antworten}\n\n{fusszeile}"),
    },
    "poll_invite": {
        "group": "Terminumfragen", "label": "Einladung zur Terminumfrage",
        "vars": _POLL_VARS,
        "subject": "Terminumfrage: {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "{absender} sucht einen Termin für „{titel}“ und bittet Sie, anzugeben, wann Sie können "
                 "({vorschlaege} Vorschläge).\n\n{beschreibung}\n\n"
                 "Zur Abstimmung (persönlicher Link, Ihre Antwort lässt sich später ändern):\n{link}\n\n"
                 "{frist}\n\n{fusszeile}"),
    },
    "poll_distribution_invite": {
        "group": "Terminumfragen", "label": "Einladung an einen Verteiler (öffentlicher Link)",
        "vars": _POLL_VARS,
        "subject": "Terminumfrage: {titel}",
        "body": ("Guten Tag,\n\n"
                 "{absender} sucht einen Termin für „{titel}“ ({vorschlaege} Vorschläge).\n\n"
                 "{beschreibung}\n\n"
                 "Dieser öffentliche Link ist für alle Empfänger bestimmt. Jede Person kann eine eigene Antwort abgeben:\n"
                 "{link}\n\n{frist}\n\n"
                 "Nach der Teilnahme erhält jede Person einen eigenen Bearbeitungslink. Bitte nicht weitergeben.\n\n{fusszeile}"),
    },
    "poll_reminder": {
        "group": "Terminumfragen", "label": "Erinnerung zur Terminumfrage",
        "vars": _POLL_VARS,
        "subject": "Erinnerung: Terminumfrage {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "für die Terminumfrage „{titel}“ fehlt noch Ihre Antwort. Hier geht es direkt dazu:\n{link}\n\n"
                 "{frist}\n\n{fusszeile}"),
    },
    "poll_vote": {
        "group": "Terminumfragen", "label": "Neue Antwort (an die planende Person)",
        "vars": {"name": "Name der planenden Person", "titel": "Titel der Umfrage",
                 "teilnehmer": "Name und Adresse der antwortenden Person", "aktion": "„hat abgestimmt“ oder „hat die Antwort geändert“",
                 "antworten": "Antworten je Termin", "kommentar": "Kommentar der Person",
                 "stand": "Termine mit den meisten Zusagen", "anzahl": "Anzahl Antworten",
                 "link": "Link zur Umfrage im Portal"},
        "subject": "{teilnehmer} {aktion}: {titel}",
        "body": ("Guten Tag {name},\n\n{teilnehmer} {aktion} („{titel}“):\n\n{antworten}\n\n{kommentar}\n\n"
                 "Bisher {anzahl} Antwort(en). Am besten passt: {stand}\n\nÜbersicht: {link}\n\n{fusszeile}"),
    },
    "poll_suggestion_owner": {
        "group": "Terminumfragen", "label": "Neuer freigegebener Terminvorschlag (Ersteller)",
        "vars": {"name": "Name", "titel": "Titel der Umfrage", "termin": "Neuer Termin", "link": "Link zur Verwaltung"},
        "subject": "Neuer Terminvorschlag: {titel}",
        "body": "Guten Tag {name},\n\nFür „{titel}“ ist ein weiterer Termin verfügbar:\n{termin}\n\n{link}\n\n{fusszeile}",
    },
    "poll_suggestion_participant": {
        "group": "Terminumfragen", "label": "Neuer freigegebener Terminvorschlag (Teilnehmende)",
        "vars": {**_POLL_VARS, "termin": "Neuer Termin"},
        "subject": "Neuer Termin zur Auswahl: {titel}",
        "body": "Guten Tag {name},\n\nFür „{titel}“ steht ein weiterer Termin zur Auswahl:\n{termin}\n\nBitte ergänzen Sie Ihre Antwort über Ihren persönlichen Link:\n{link}\n\n{frist}\n\n{fusszeile}",
    },
    "poll_final": {
        "group": "Terminumfragen", "label": "Termin steht fest (an die Teilnehmenden)",
        "vars": {**_POLL_VARS, "termin": "Der festgelegte Termin"},
        "subject": "Termin steht fest: {titel} – {termin}",
        "body": ("Guten Tag {name},\n\n"
                 "vielen Dank fürs Abstimmen. Für „{titel}“ steht der Termin fest:\n\n    {termin}\n\n"
                 "{ort}\n\nDen Termin können Sie mit der angehängten Datei in Ihren Kalender übernehmen.\n\n"
                 "{fusszeile}"),
    },
    "booking_confirm": {
        "group": "Terminbuchung", "label": "Termin bestätigt – Bürger",
        "vars": _BOOKING_VARS,
        "subject": "Ihr Termin ist bestätigt: {terminart} am {datum}",
        "body": ("Guten Tag {name},\n\n"
                 "Ihr Termin ist verbindlich bestätigt. Wir freuen uns auf Ihren Besuch.\n\n"
                 "TERMINÜBERSICHT\n"
                 "Anliegen: {terminart}\nDatum: {datum}\nUhrzeit: {uhrzeit}\n{ort}\n{videolink}\n\n"
                 "{hinweis}\n\n"
                 "Termin ansehen, verschieben oder absagen:\n{verwalten}\n\n"
                 "Die Kalenderdatei im Anhang lässt sich in Outlook, Apple Kalender, Thunderbird oder andere Kalender übernehmen. "
                 "Bitte beachten Sie die Absagefrist von {absagefrist}.\n\n{fusszeile}"),
    },
    "booking_update": {
        "group": "Terminbuchung", "label": "Termin verschoben – Bürger",
        "vars": _BOOKING_VARS,
        "subject": "Ihr Termin wurde verschoben: {terminart} am {datum}",
        "body": ("Guten Tag {name},\n\n"
                 "Ihr Termin wurde verschoben. Maßgeblich ist ab sofort die neue Uhrzeit.\n\n"
                 "Bisheriger Termin: {vorher}\n\n"
                 "TERMINÜBERSICHT\n"
                 "Anliegen: {terminart}\nDatum: {datum}\nUhrzeit: {uhrzeit}\n{ort}\n{videolink}\n\n"
                 "{hinweis}\n\n"
                 "Termin ansehen oder erneut ändern:\n{verwalten}\n\n"
                 "Die aktualisierte Kalenderdatei im Anhang hat dieselbe Termin-ID und ersetzt bei unterstützten Kalenderprogrammen die bisherige Einladung.\n\n{fusszeile}"),
    },
    "booking_cancelled": {
        "group": "Terminbuchung", "label": "Termin abgesagt – Bürger",
        "vars": {**_BOOKING_VARS, "wer": "„Sie haben“ oder „<Anbieter> hat“", "grund": "Begründung (falls angegeben)"},
        "subject": "Termin abgesagt: {terminart} am {datum}",
        "body": ("Guten Tag {name},\n\n{wer} den folgenden Termin abgesagt. Er findet nicht mehr statt.\n\n"
                 "Anliegen: {terminart}\nTermin: {termin}\n{grund}\n\n"
                 "Für einen neuen Termin nutzen Sie bitte die Terminbuchung der anbietenden Stelle. "
                 "Eine Kalender-Absage liegt im Anhang, sofern der Termin zuvor bestätigt war.\n\n{fusszeile}"),
    },
    "booking_requested": {
        "group": "Terminbuchung", "label": "Terminanfrage eingegangen – Bürger",
        "vars": _BOOKING_VARS,
        "subject": "Ihre Terminanfrage ist eingegangen: {terminart} am {datum}",
        "body": ("Guten Tag {name},\n\n"
                 "Ihre Terminanfrage ist eingegangen. Wichtig: Der Termin ist noch nicht bestätigt.\n\n"
                 "Anliegen: {terminart}\nDatum: {datum}\nUhrzeit: {uhrzeit}\n\n"
                 "Sobald die zuständige Stelle die Anfrage geprüft hat, informieren wir Sie per E-Mail.\n\n"
                 "{hinweis}\n\nAnfrage ansehen oder zurückziehen:\n{verwalten}\n\n{fusszeile}"),
    },
    "booking_declined": {
        "group": "Terminbuchung", "label": "Terminanfrage abgelehnt – Bürger",
        "vars": {**_BOOKING_VARS, "grund": "Begründung (falls angegeben)"},
        "subject": "Terminanfrage nicht bestätigt: {terminart} am {datum}",
        "body": ("Guten Tag {name},\n\n"
                 "Ihre Terminanfrage konnte leider nicht bestätigt werden.\n\n"
                 "Anliegen: {terminart}\nAngefragter Termin: {termin}\n{grund}\n\n"
                 "Sie können bei der anbietenden Stelle einen neuen Termin anfragen.\n\n{fusszeile}"),
    },
    "booking_reminder": {
        "group": "Terminbuchung", "label": "Terminerinnerung – Bürger",
        "vars": _BOOKING_VARS,
        "subject": "Erinnerung an Ihren Termin: {terminart} am {datum}",
        "body": ("Guten Tag {name},\n\n"
                 "wir erinnern Sie an Ihren bevorstehenden Termin.\n\n"
                 "TERMINÜBERSICHT\n"
                 "Anliegen: {terminart}\nDatum: {datum}\nUhrzeit: {uhrzeit}\n{ort}\n{videolink}\n\n"
                 "{unterlagen}\n\nFalls Sie verhindert sind, können Sie Ihren Termin hier verwalten:\n"
                 "{verwalten}\n\n{fusszeile}"),
    },
    "booking_owner": {
        "group": "Terminbuchung", "label": "Neue Buchung, Anfrage, Verschiebung, Absage – Mitarbeitende",
        "vars": {**_BOOKING_VARS, "ereignis": "Neue Buchung, Anfrage, Verschiebung, Bestätigung oder Absage",
                 "gast": "Kontaktangaben des Gastes", "nachricht": "Nachricht und Zusatzfelder des Gastes",
                 "frei": "Noch freie Plätze", "link": "Link zum Buchungsvorgang in TAKT"},
        "subject": "{ereignis}: {titel} – {datum}",
        "body": ("Guten Tag {name},\n\n{ereignis} auf der Buchungsseite „{titel}“.\n\n"
                 "TERMINÜBERSICHT\n"
                 "Anliegen: {terminart}\nDatum: {datum}\nUhrzeit: {uhrzeit}\nStatus: {status}\n"
                 "Bisheriger Termin (nur bei Verschiebung): {vorher}\n\n"
                 "Kontaktdaten (nur für die Terminbearbeitung):\n{gast}\n\n"
                 "{nachricht}\n\n"
                 "In TAKT ansehen und ggf. bestätigen oder bearbeiten:\n{link}\n\n"
                 "{fusszeile}"),
    },
    "booking_invite": {
        "group": "Terminbuchung", "label": "Einladung zur Terminbuchung",
        "vars": _BOOKING_INVITE_VARS,
        "subject": "Bitte wählen Sie Ihren Termin: {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "{absender} lädt Sie ein, einen Termin für „{titel}“ zu buchen.\n\n"
                 "{beschreibung}\n\n{ort}\n"
                 "Dauer: {dauer}\nBuchungszeitraum: {zeitraum}\n\n"
                 "Jetzt einen passenden Termin auswählen:\n{link}\n\n"
                 "Dieser Link ist persönlich und sollte nicht weitergegeben werden.\n\n{fusszeile}"),
    },
    "booking_invite_reminder": {
        "group": "Terminbuchung", "label": "Erinnerung an die Terminwahl",
        "vars": _BOOKING_INVITE_VARS,
        "subject": "Erinnerung: Bitte wählen Sie Ihren Termin – {titel}",
        "body": ("Guten Tag {name},\n\n"
                 "für „{titel}“ wurde noch kein Termin ausgewählt. Nutzen Sie Ihren persönlichen Link:\n"
                 "{link}\n\n{fusszeile}"),
    },
    "app_received": {
        "group": "Online-Anträge", "label": "Eingangsbestätigung mit Aktenzeichen (an die antragstellende Person)",
        "vars": _APP_VARS | {"name": "Name der antragstellenden Person", "antworten": "Kopie der Angaben",
                             "hinweise": "Hinweise zum Antrag (Unterlagen, Gebühr, Bearbeitungsdauer)"},
        "subject": "Eingangsbestätigung {aktenzeichen}: {titel}",
        "body": ("Guten Tag {name},\n\nIhr Antrag „{titel}“ ist am {zeitpunkt} bei uns eingegangen.\n\n"
                 "    Aktenzeichen: {aktenzeichen}\n\nBitte geben Sie das Aktenzeichen bei Rückfragen an. Den Stand der "
                 "Bearbeitung sehen Sie jederzeit hier:\n{status_link}\n\n{hinweise}\n\nIhre Angaben:\n\n{antworten}\n\n"
                 "{fusszeile}"),
    },
    "app_new": {
        "group": "Online-Anträge", "label": "Neuer Antrag (an die Zuständigen)",
        "vars": _APP_VARS | {"von": "Antragsteller:in", "antworten": "Angaben (abschaltbar in den Formular-Einstellungen)"},
        "subject": "Neuer Antrag {aktenzeichen}: {titel}",
        "body": ("Ein neuer Antrag ist eingegangen ({zeitpunkt}).\n\n    Aktenzeichen: {aktenzeichen}\n"
                 "    Antragsteller:in: {von}\n    Zuständig: {zustaendig}\n    Frist: {frist}\n\n{antworten}\n\n"
                 "Bearbeiten: {link}\n\n{fusszeile}"),
    },
    "app_status": {
        "group": "Online-Anträge", "label": "Statusänderung oder Nachricht (an die antragstellende Person)",
        "vars": _APP_VARS | {"name": "Name der antragstellenden Person", "nachricht": "Nachricht der Verwaltung"},
        "subject": "{aktenzeichen}: {status} – {titel}",
        "body": ("Guten Tag {name},\n\nzu Ihrem Antrag „{titel}“ (Aktenzeichen {aktenzeichen}) gibt es Neuigkeiten.\n\n"
                 "    Stand: {status}\n\n{nachricht}\n\nAlle Einzelheiten und – bei Rückfragen – die Möglichkeit zu antworten:\n"
                 "{status_link}\n\n{fusszeile}"),
    },
    "app_reply": {
        "group": "Online-Anträge", "label": "Antwort oder Rückzug durch die antragstellende Person (an die Zuständigen)",
        "vars": _APP_VARS | {"von": "Antragsteller:in", "nachricht": "Text der Antwort"},
        "subject": "Antwort zu {aktenzeichen}: {titel}",
        "body": ("{von} hat zum Antrag {aktenzeichen} („{titel}“) geschrieben:\n\n{nachricht}\n\nStand: {status}\n"
                 "Bearbeiten: {link}\n\n{fusszeile}"),
    },
    "app_assigned": {
        "group": "Online-Anträge", "label": "Antrag zugewiesen (an die neu Zuständigen)",
        "vars": _APP_VARS | {"absender": "Wer zugewiesen hat"},
        "subject": "Ihnen zugewiesen: {aktenzeichen} – {titel}",
        "body": ("{absender} hat Ihnen den Antrag {aktenzeichen} („{titel}“) zugewiesen.\n\nStand: {status}\n"
                 "Frist: {frist}\n\nBearbeiten: {link}\n\n{fusszeile}"),
    },
    "app_overdue": {
        "group": "Online-Anträge", "label": "Frist überschritten (an die Zuständigen)",
        "vars": _APP_VARS,
        "subject": "Frist überschritten: {aktenzeichen} – {titel}",
        "body": ("Die Bearbeitungsfrist für den Antrag {aktenzeichen} („{titel}“) ist am {frist} abgelaufen.\n\n"
                 "Stand: {status}\nZuständig: {zustaendig}\n\nBearbeiten: {link}\n\n{fusszeile}"),
    },
    "app_task": {
        "group": "Online-Anträge", "label": "Neuer Arbeitsschritt (an die Zuständigen)",
        "vars": _APP_VARS | {"schritt": "Name des Arbeitsschritts", "anleitung": "Hinweise zum Schritt aus dem Prozess",
                             "schritt_frist": "Frist des Arbeitsschritts", "aufgaben_link": "Link zu „Meine Aufgaben“"},
        "subject": "Neue Aufgabe: {schritt} – {aktenzeichen}",
        "body": ("Für den Antrag {aktenzeichen} („{titel}“) ist ein Arbeitsschritt für Sie bereit:\n\n"
                 "    {schritt}\n    Frist: {schritt_frist}\n\n{anleitung}\n\nVorgang öffnen: {link}\n"
                 "Alle Ihre Aufgaben: {aufgaben_link}\n\n{fusszeile}"),
    },
    "app_task_overdue": {
        "group": "Online-Anträge", "label": "Arbeitsschritt überfällig / Eskalation",
        "vars": _APP_VARS | {"schritt": "Name des Arbeitsschritts", "schritt_frist": "Frist des Arbeitsschritts",
                             "bearbeiter": "Bisher zuständig für den Schritt", "eskalation": "Hinweis bei Eskalation"},
        "subject": "Überfällig: {schritt} – {aktenzeichen}",
        "body": ("Der Arbeitsschritt „{schritt}“ im Antrag {aktenzeichen} („{titel}“) ist seit {schritt_frist} "
                 "überfällig.\n\nZuständig: {bearbeiter}\n{eskalation}\n\nVorgang öffnen: {link}\n\n{fusszeile}"),
    },
    "app_request": {
        "group": "Online-Anträge", "label": "Nachforderung (an die antragstellende Person)",
        "vars": _APP_VARS | {"name": "Name der antragstellenden Person", "nachricht": "Text der Nachforderung",
                             "angefordert": "Liste der angeforderten Angaben und Dateien",
                             "nachreichen_bis": "Frist zum Nachreichen"},
        "subject": "Bitte ergänzen Sie Ihren Antrag {aktenzeichen}",
        "body": ("Guten Tag {name},\n\nfür die Bearbeitung Ihres Antrags „{titel}“ ({aktenzeichen}) benötigen wir "
                 "noch folgende Angaben:\n\n{angefordert}\n\n{nachricht}\n\nBitte reichen Sie diese {nachreichen_bis} "
                 "über Ihre Antragsseite nach:\n{status_link}\n\n{fusszeile}"),
    },
    "app_request_reminder": {
        "group": "Online-Anträge", "label": "Erinnerung an eine Nachforderung",
        "vars": _APP_VARS | {"name": "Name der antragstellenden Person", "angefordert": "Liste der angeforderten Angaben",
                             "nachreichen_bis": "Frist zum Nachreichen"},
        "subject": "Erinnerung: Angaben zu Ihrem Antrag {aktenzeichen} fehlen noch",
        "body": ("Guten Tag {name},\n\nwir warten noch auf folgende Angaben zu Ihrem Antrag „{titel}“ "
                 "({aktenzeichen}):\n\n{angefordert}\n\nBitte reichen Sie diese {nachreichen_bis} nach:\n{status_link}\n\n"
                 "Ohne diese Angaben können wir Ihren Antrag nicht weiter bearbeiten.\n\n{fusszeile}"),
    },
    "app_request_answered": {
        "group": "Online-Anträge", "label": "Nachforderung beantwortet (an die Zuständigen)",
        "vars": _APP_VARS | {"von": "Antragsteller:in", "antworten": "Nachgereichte Angaben"},
        "subject": "Nachgereicht: {aktenzeichen} – {titel}",
        "body": ("{von} hat zum Antrag {aktenzeichen} („{titel}“) die angeforderten Angaben nachgereicht:\n\n"
                 "{antworten}\n\nVorgang öffnen: {link}\n\n{fusszeile}"),
    },
    "app_confirm": {
        "group": "Online-Anträge", "label": "E-Mail-Adresse bestätigen (Double-Opt-in)",
        "vars": _APP_VARS | {"name": "Name der antragstellenden Person", "bestaetigen_link": "Link zum Bestätigen",
                             "bestaetigen_bis": "Frist zum Bestätigen", "nachricht": "Hinweis aus dem Prozess"},
        "subject": "Bitte bestätigen Sie Ihren Antrag {aktenzeichen}",
        "body": ("Guten Tag {name},\n\nbitte bestätigen Sie, dass der Antrag „{titel}“ ({aktenzeichen}) von Ihnen stammt "
                 "und diese E-Mail-Adresse Ihnen gehört. Klicken Sie dazu bis zum {bestaetigen_bis} auf diesen Link:\n\n"
                 "{bestaetigen_link}\n\n{nachricht}\n\nErst danach wird Ihr Antrag bearbeitet. Wenn Sie keinen Antrag gestellt "
                 "haben, ignorieren Sie diese Nachricht bitte.\n\n{fusszeile}"),
    },
    "pay_request": {
        "group": "Zahlungen", "label": "Zahlungsaufforderung",
        "vars": {"name": "Name der zahlenden Person", "zweck": "Wofür (z. B. Buchung Grillplatz)", "betrag": "Gesamtbetrag",
                 "positionen": "Einzelposten", "verwendungszweck": "Verwendungszweck / Zahlungsnummer",
                 "zahl_link": "Link zur Zahlseite", "zahlbar_bis": "Zahlfrist", "ueberweisung": "Bankverbindung (falls angeboten)"},
        "subject": "Bitte bezahlen: {zweck} ({betrag})",
        "body": ("Guten Tag {name},\n\nfür „{zweck}“ bitten wir um Zahlung von {betrag} bis zum {zahlbar_bis}.\n\n{positionen}\n\n"
                 "Bequem online bezahlen:\n{zahl_link}\n\n{ueberweisung}\n\nVerwendungszweck: {verwendungszweck}\n\n{fusszeile}"),
    },
    "pay_reminder": {
        "group": "Zahlungen", "label": "Zahlungserinnerung (kurz vor Ablauf der Frist)",
        "vars": {"name": "Name der zahlenden Person", "zweck": "Wofür", "betrag": "Betrag", "zahl_link": "Link zur Zahlseite",
                 "zahlbar_bis": "Zahlfrist", "verwendungszweck": "Verwendungszweck"},
        "subject": "Erinnerung: Zahlung für {zweck} bis {zahlbar_bis}",
        "body": ("Guten Tag {name},\n\nwir haben Ihre Zahlung über {betrag} für „{zweck}“ noch nicht erhalten. Bitte bezahlen "
                 "Sie bis zum {zahlbar_bis}:\n{zahl_link}\n\nVerwendungszweck: {verwendungszweck}\n\nHaben Sie bereits überwiesen, "
                 "ist diese Mail gegenstandslos.\n\n{fusszeile}"),
    },
    "pay_receipt": {
        "group": "Zahlungen", "label": "Zahlungseingang bestätigt",
        "vars": {"name": "Name der zahlenden Person", "zweck": "Wofür", "betrag": "Betrag", "zahlart": "Zahlart",
                 "verwendungszweck": "Verwendungszweck", "positionen": "Einzelposten"},
        "subject": "Zahlung erhalten: {zweck}",
        "body": ("Guten Tag {name},\n\nvielen Dank – Ihre Zahlung über {betrag} ({zahlart}) für „{zweck}“ ist eingegangen.\n\n"
                 "{positionen}\n\nZahlungsnummer: {verwendungszweck}\n\n{fusszeile}"),
    },
    "pay_refund": {
        "group": "Zahlungen", "label": "Erstattung",
        "vars": {"name": "Name der zahlenden Person", "zweck": "Wofür", "erstattet": "Erstatteter Betrag", "grund": "Hinweis",
                 "zahlart": "Ursprüngliche Zahlart", "verwendungszweck": "Verwendungszweck"},
        "subject": "Erstattung: {zweck}",
        "body": ("Guten Tag {name},\n\nwir haben Ihnen {erstattet} für „{zweck}“ ({verwendungszweck}) erstattet. Bei PayPal-Zahlungen "
                 "erscheint der Betrag in wenigen Tagen auf Ihrem PayPal-Konto, sonst auf dem angegebenen Konto.\n\n{grund}\n\n{fusszeile}"),
    },
    "vote_invite": {
        "group": "Abstimmungen", "label": "Einladung zur Abstimmung",
        "vars": {"name": "Name", "titel": "Titel der Abstimmung", "beschreibung": "Beschreibung", "link": "Persönlicher Link",
                 "frist": "Abstimmen bis …", "geheim": "Art (geheim/offen/anonym) mit Erklärung", "absender": "Einladende Person"},
        "subject": "Abstimmung: {titel}",
        "body": ("Guten Tag {name},\n\nSie sind eingeladen, an der Abstimmung „{titel}“ teilzunehmen.\n\n{beschreibung}\n\n"
                 "Ihr persönlicher Link (bitte nicht weitergeben):\n{link}\n\n{frist}\n{geheim}\n\n{fusszeile}"),
    },
    "vote_confirm": {
        "group": "Abstimmungen", "label": "Bestätigung der E-Mail-Adresse (öffentliche Abstimmung)",
        "vars": {"name": "Name", "titel": "Titel der Abstimmung", "link": "Persönlicher Link zum Abstimmen", "frist": "Abstimmen bis …",
                 "geheim": "Art (geheim/offen/anonym) mit Erklärung"},
        "subject": "Ihr Link zur Abstimmung „{titel}“",
        "body": ("Guten Tag {name},\n\nüber diesen persönlichen Link geben Sie Ihre Stimme ab – damit ist auch Ihre "
                 "E-Mail-Adresse bestätigt:\n{link}\n\n{frist}\n{geheim}\n\nWenn Sie sich nicht angemeldet haben, "
                 "ignorieren Sie diese Nachricht bitte.\n\n{fusszeile}"),
    },
    "vote_reminder": {
        "group": "Abstimmungen", "label": "Erinnerung an die Abstimmung",
        "vars": {"name": "Name", "titel": "Titel der Abstimmung", "link": "Persönlicher Link", "frist": "Abstimmen bis …",
                 "absender": "Erinnernde Person"},
        "subject": "Erinnerung: Abstimmung „{titel}“",
        "body": ("Guten Tag {name},\n\nSie haben bei der Abstimmung „{titel}“ noch nicht abgestimmt.\n\n{link}\n\n{frist}\n\n{fusszeile}"),
    },
    "res_confirm_email": {
        "group": "Ressourcen", "label": "E-Mail-Adresse bestätigen (Buchung)",
        "vars": _RES_VARS | {"bestaetigen_link": "Link zum Bestätigen"},
        "subject": "Bitte bestätigen: Buchung {ressource} ({zeitraum})",
        "body": ("Guten Tag {name},\n\nbitte bestätigen Sie Ihre Buchung innerhalb von 24 Stunden – sonst wird der Zeitraum wieder "
                 "freigegeben:\n{bestaetigen_link}\n\n{ressource} {teilraeume}\n{zeitraum}\nAnlass: {anlass}\n\n{positionen}\n"
                 "Summe: {betrag}\n\nWenn Sie nichts gebucht haben, ignorieren Sie diese Nachricht.\n\n{fusszeile}"),
    },
    "res_received": {
        "group": "Ressourcen", "label": "Anfrage eingegangen (wird geprüft)",
        "vars": _RES_VARS,
        "subject": "Ihre Anfrage {buchungsnummer}: {ressource}",
        "body": ("Guten Tag {name},\n\nvielen Dank – Ihre Anfrage für {ressource} am {zeitraum} ist eingegangen. Der Zeitraum ist für Sie "
                 "vorgemerkt; wir melden uns, sobald die Anfrage geprüft ist.\n\nIhre Buchung ansehen oder zurückziehen:\n{link}\n\n{fusszeile}"),
    },
    "res_confirmed": {
        "group": "Ressourcen", "label": "Buchung bestätigt (mit PDF)",
        "vars": _RES_VARS,
        "subject": "Bestätigt: {ressource} am {zeitraum} ({buchungsnummer})",
        "body": ("Guten Tag {name},\n\nIhre Buchung ist bestätigt.\n\n{ressource} {teilraeume}\n{zeitraum}\nAnlass: {anlass}\n\n"
                 "{positionen}\nSumme: {betrag}\n\n{nachricht}\n\n{zahl_hinweis}\n\n"
                 "Stornierung: {storno}\nIhre Buchung: {link}\n\nDie Bestätigung finden Sie auch im Anhang.\n\n{fusszeile}"),
    },
    "res_rejected": {
        "group": "Ressourcen", "label": "Anfrage abgelehnt",
        "vars": _RES_VARS,
        "subject": "Ihre Anfrage {buchungsnummer} konnte nicht bestätigt werden",
        "body": ("Guten Tag {name},\n\nleider können wir Ihre Anfrage für {ressource} am {zeitraum} nicht bestätigen.\n\n{nachricht}\n\n{fusszeile}"),
    },
    "res_cancelled": {
        "group": "Ressourcen", "label": "Buchung storniert",
        "vars": _RES_VARS | {"grund": "Grund", "erstattung": "Hinweis zur Erstattung"},
        "subject": "Storniert: {ressource} am {zeitraum} ({buchungsnummer})",
        "body": ("Guten Tag {name},\n\ndie Buchung {buchungsnummer} ({ressource}, {zeitraum}) ist storniert.\n\n{grund}\n{erstattung}\n\n{fusszeile}"),
    },
    "res_expired": {
        "group": "Ressourcen", "label": "Reservierung verfallen (nicht bezahlt)",
        "vars": _RES_VARS,
        "subject": "Reservierung verfallen: {ressource} am {zeitraum}",
        "body": ("Guten Tag {name},\n\nda bis zum {zahlbar_bis} keine Zahlung eingegangen ist, ist Ihre Reservierung {buchungsnummer} "
                 "verfallen und der Zeitraum wieder frei. Haben Sie inzwischen bezahlt, melden Sie sich bitte bei uns.\n\n{fusszeile}"),
    },
    "res_changed": {
        "group": "Ressourcen", "label": "Buchung geändert oder verschoben (mit PDF)",
        "vars": _RES_VARS | {"vorher": "Bisheriger Zeitraum", "grund": "Grund bzw. Mitteilung", "erstattung": "Hinweis zu Zahlung/Erstattung"},
        "subject": "Geändert: {ressource} am {zeitraum} ({buchungsnummer})",
        "body": ("Guten Tag {name},\n\nIhre Buchung {buchungsnummer} wurde geändert.\n\nBisher: {vorher}\nJetzt: {ressource} {teilraeume}, "
                 "{zeitraum}\n\n{grund}\n\n{positionen}\nSumme: {betrag}\n{erstattung}\n\nIhre Buchung: {link}\n\n{fusszeile}"),
    },
    "res_reminder": {
        "group": "Ressourcen", "label": "Erinnerung vor Beginn",
        "vars": _RES_VARS | {"hinweis": "Hinweistext der Ressource (z. B. Schlüsselabholung)"},
        "subject": "Erinnerung: {ressource} am {zeitraum}",
        "body": ("Guten Tag {name},\n\nwir erinnern an Ihre Buchung:\n\n{ressource} {teilraeume}\n{zeitraum}\nAnlass: {anlass}\nOrt: {ort}"
                 "\n\n{hinweis}\n{hausmeister}\n\nIhre Buchung (ansehen, Bestätigung als PDF): {link}\n\n{fusszeile}"),
    },
    "res_priority_confirm": {
        "group": "Ressourcen", "label": "Vorrangprüfung: E-Mail-Adresse bestätigen",
        "vars": {"name":"Name","ressource":"Ressource","zeitraum":"Gewünschter Zeitraum","bestaetigen_link":"Link zum Bestätigen","link":"Eintrag ansehen oder zurückziehen"},
        "subject": "Bitte bestätigen: Vorrangprüfung {ressource} ({zeitraum})",
        "body": ("Guten Tag {name},\n\nbitte bestätigen Sie Ihre Anfrage zur Vorrangprüfung für {ressource} am {zeitraum}:\n{bestaetigen_link}\n\nDie Verwaltung prüft die Grundlage und Belegung. Es ist keine Buchung, Reservierung oder Preiszusage.\n\nEintrag ansehen oder zurückziehen: {link}\n\n{fusszeile}"),
    },
    "res_priority_closed": {
        "group":"Ressourcen","label":"Vorrangprüfung: Entscheidung beendet",
        "vars":{"name":"Name","ressource":"Ressource","zeitraum":"Zeitraum","link":"Eintrag ansehen"},
        "subject":"Vorrangprüfung abgeschlossen: {ressource} am {zeitraum}",
        "body":("Guten Tag {name},\n\ndie Verwaltung hat die Vorrangprüfung für {ressource} am {zeitraum} beendet. Es besteht keine Reservierung oder Buchung. Den Stand finden Sie hier:\n{link}\n\nBei Rückfragen wenden Sie sich an die zuständige Verwaltung.\n\n{fusszeile}"),
    },
    "res_priority_offer": {
        "group":"Ressourcen","label":"Vorrangprüfung: Angebot nach Prüfung",
        "vars":{"name":"Name","ressource":"Ressource","zeitraum":"Zeitraum","link":"Link zur Anfrage","frist":"Reserviert bis"},
        "subject":"Anfrage möglich: {ressource} am {zeitraum}",
        "body":("Guten Tag {name},\n\ndie Verwaltung hat Ihre Vorrangprüfung bearbeitet. Der Zeitraum ist bis {frist} für eine neue Anfrage vorgemerkt. Bitte den aktuellen Preis und die Bedingungen prüfen:\n{link}\n\nDies ist noch keine bestätigte Buchung oder Zahlungsforderung.\n\n{fusszeile}"),
    },
    "res_wait_confirm": {
        "group": "Ressourcen", "label": "Warteliste: E-Mail-Adresse bestätigen",
        "vars": {"name": "Name", "ressource": "Ressource", "zeitraum": "Gewünschter Zeitraum", "bestaetigen_link": "Link zum Bestätigen",
                 "link": "Eintrag ansehen oder zurückziehen"},
        "subject": "Bitte bestätigen: Warteliste {ressource} ({zeitraum})",
        "body": ("Guten Tag {name},\n\nbitte bestätigen Sie Ihren Eintrag auf der Warteliste für {ressource} am {zeitraum}:\n"
                 "{bestaetigen_link}\n\nWird der Zeitraum frei, bekommen Sie der Reihe nach eine Nachricht und können 24 Stunden "
                 "lang exklusiv buchen.\n\nEintrag ansehen oder zurückziehen: {link}\n\n{fusszeile}"),
    },
    "res_wait_offer": {
        "group": "Ressourcen", "label": "Warteliste: Zeitraum ist frei geworden",
        "vars": {"name": "Name", "ressource": "Ressource", "zeitraum": "Zeitraum", "link": "Link zum Buchen", "frist": "Reserviert bis"},
        "subject": "Frei geworden: {ressource} am {zeitraum}",
        "body": ("Guten Tag {name},\n\ngute Nachricht: {ressource} ist am {zeitraum} frei geworden. Der Zeitraum ist bis {frist} "
                 "exklusiv für Sie reserviert. Jetzt buchen:\n{link}\n\nDanach geht das Angebot an die nächste Person auf der "
                 "Warteliste.\n\n{fusszeile}"),
    },
    "res_club_login": {
        "group": "Ressourcen", "label": "Vereinszugang: Anmeldelink",
        "vars": {"name": "Ansprechperson", "verein": "Verein / Dauernutzer", "link": "Anmeldelink (30 Minuten gültig)"},
        "subject": "Ihr Anmeldelink für die Raumbuchung ({verein})",
        "body": ("Guten Tag {name},\n\nmit diesem Link melden Sie sich für {verein} an (gültig 30 Minuten, danach bleiben Sie 30 Tage "
                 "angemeldet):\n{link}\n\nWenn Sie das nicht angefordert haben, ignorieren Sie diese Nachricht.\n\n{fusszeile}"),
    },
    "res_club_statement": {
        "group": "Ressourcen", "label": "Vereinszugang: Sammelrechnung",
        "vars": {"name": "Ansprechperson", "verein": "Verein / Dauernutzer", "monat": "Abrechnungsmonat", "positionen": "Buchungen",
                 "betrag": "Summe", "zahl_link": "Zahlungslink", "zahlbar_bis": "Zahlfrist"},
        "subject": "Sammelrechnung {monat}: {verein}",
        "body": ("Guten Tag {name},\n\nhier die Abrechnung Ihrer Buchungen im {monat}:\n\n{positionen}\n\nSumme: {betrag}\n\n"
                 "Bitte bis {zahlbar_bis} bezahlen: {zahl_link}\n\n{fusszeile}"),
    },
    "res_caretaker_link": {
        "group": "Ressourcen", "label": "Hausmeister:in: persönlicher Link",
        "vars": {"name": "Name der Hausmeisterin / des Hausmeisters", "link": "Persönlicher Link (Termine, Übergabe, Abnahme)",
                 "ressourcen": "Zugeordnete Ressourcen"},
        "subject": "Ihr Zugang für Übergaben und Abnahmen",
        "body": ("Guten Tag {name},\n\nüber diesen persönlichen Link sehen Sie die anstehenden Termine und halten Übergabe und "
                 "Abnahme fest – ohne Anmeldung:\n\n{link}\n\nZugeordnet: {ressourcen}\n\nBitte geben Sie den Link nicht weiter. "
                 "Ein neuer Link macht den bisherigen ungültig.\n\n{fusszeile}"),
    },
    "res_caretaker_reminder": {
        "group": "Ressourcen", "label": "Hausmeister:in: Erinnerung vor Beginn",
        "vars": {"name": "Name der Hausmeisterin / des Hausmeisters", "ressource": "Ressource", "zeitraum": "Zeitraum",
                 "beginn": "Beginn", "buchende": "Name der buchenden Person", "telefon": "Telefon der buchenden Person",
                 "anlass": "Anlass", "personen": "Personenzahl", "link": "Persönlicher Link"},
        "subject": "Übergabe: {ressource} ab {beginn}",
        "body": ("Guten Tag {name},\n\ndemnächst steht eine Übergabe an:\n\n{ressource}\n{zeitraum}\nBuchende Person: {buchende}, "
                 "Telefon {telefon}\nAnlass: {anlass} ({personen} Personen)\n\nÜbergabe und Abnahme festhalten: {link}\n\n{fusszeile}"),
    },
    "res_protocol": {
        "group": "Ressourcen", "label": "Übergabe-/Abnahmeprotokoll an Buchende",
        "vars": _RES_VARS,
        "subject": "Abnahmeprotokoll: {ressource} ({buchungsnummer})",
        "body": ("Guten Tag {name},\n\nvielen Dank – die Rückgabe von {ressource} ({zeitraum}) ist festgehalten. Das Protokoll "
                 "finden Sie im Anhang.\n\nIhre Buchung: {link}\n\n{fusszeile}"),
    },
    "res_staff": {
        "group": "Ressourcen", "label": "Hinweis an die Zuständigen",
        "vars": _RES_VARS | {"ereignis": "Was ist passiert", "verwalten_link": "Link zur Buchung in der Verwaltung", "kontakt": "Kontakt der buchenden Person"},
        "subject": "{ereignis}: {ressource}, {zeitraum}",
        "body": ("{ereignis}\n\n{ressource} {teilraeume}\n{zeitraum}\nAnlass: {anlass}\n{kontakt}\n\n{positionen}\nSumme: {betrag}\n\n"
                 "Bearbeiten: {verwalten_link}\n\n{fusszeile}"),
    },
    # --- BlueOtter Krankmelder (krank.py) ---------------------------------------------------------
    "krank_staff_notice": {
        "group": "Krankmelder", "label": "Neue Krankmeldung – nur Hinweis mit Link (Standard, ohne Gesundheitsdaten in der Mail)",
        "vars": _KRANK_VARS,
        "subject": "{praefix}: neue Meldung {aktenzeichen} ({arbeitgeber})",
        "body": ("Guten Tag,\n\nim Krankmelder ist eine neue Meldung eingegangen:\n\n"
                 "Aktenzeichen: {aktenzeichen}\nArt: {art}\nArbeitgeber: {arbeitgeber}\nEingang: {eingang}\n\n"
                 "Die Angaben stehen aus Datenschutzgründen nicht in dieser E-Mail. Bitte im Portal öffnen:\n{link}\n\n{fusszeile}"),
    },
    "krank_staff_full": {
        "group": "Krankmelder", "label": "Neue Krankmeldung – mit Angaben und PDF (Arbeitgeber mit „Anhänge in Mails“)",
        "vars": _KRANK_VARS,
        "subject": "{praefix}: {name} – {arbeitgeber}",
        "body": ("NEUE MELDUNG – {art}\n\nName: {name}\nArbeitgeber: {arbeitgeber}\nZeitraum: {zeitraum}\n"
                 "Aktenzeichen: {aktenzeichen}\nEingang: {eingang}\n\n{angaben}\n\n{hinweise}\n\n"
                 "Das PDF der Meldung (mit Nachweis, falls hochgeladen) ist angehängt.\nIm Portal: {link}\n\n{fusszeile}"),
    },
    "krank_staff_update": {
        "group": "Krankmelder", "label": "Nachweis nachgereicht oder Antwort (an die Zuständigen)",
        "vars": _KRANK_VARS | {"ereignis": "Was ist passiert, z. B. „Nachweis nachgereicht“"},
        "subject": "{praefix}: {ereignis} – {aktenzeichen}",
        "body": ("Guten Tag,\n\nzur Meldung {aktenzeichen} ({art}, {arbeitgeber}): {ereignis}.\n\n"
                 "Bitte im Portal öffnen:\n{link}\n\n{fusszeile}"),
    },
    "krank_confirm": {
        "group": "Krankmelder", "label": "Eingangsbestätigung (an die meldende Person)",
        "vars": _KRANK_VARS,
        "subject": "Bestätigung Ihrer Meldung {aktenzeichen}",
        "body": ("Guten Tag {name},\n\nIhre Meldung ist eingegangen. Bitte bewahren Sie diese E-Mail auf.\n\n"
                 "Aktenzeichen: {aktenzeichen}\nArt: {art}\nArbeitgeber: {arbeitgeber}\nZeitraum: {zeitraum}\n"
                 "Eingang: {eingang}\n\n{angaben}\n\n{hinweise}\n\n"
                 "Stand ansehen, Nachweis nachreichen oder auf Rückfragen antworten:\n{status_link}\n"
                 "Der Link ist persönlich – bitte nicht weitergeben.\n\n{fusszeile}"),
    },
    "krank_proof_reminder": {
        "group": "Krankmelder", "label": "Erinnerung: Nachweis fehlt (an die meldende Person)",
        "vars": _KRANK_VARS,
        "subject": "Erinnerung: Nachweis zu Ihrer Meldung {aktenzeichen} fehlt",
        "body": ("Guten Tag {name},\n\nzu Ihrer Meldung {aktenzeichen} ({zeitraum}) liegt uns noch keine ärztliche "
                 "Bescheinigung vor. Bitte reichen Sie sie über folgenden Link nach (PDF, JPG oder PNG):\n{status_link}\n\n"
                 "Haben Sie den Nachweis bereits auf anderem Weg abgegeben, ist diese Erinnerung gegenstandslos.\n\n{fusszeile}"),
    },
    "krank_message": {
        "group": "Krankmelder", "label": "Nachricht oder Rückfrage der Personalverwaltung (an die meldende Person)",
        "vars": _KRANK_VARS | {"nachricht": "Text der Personalverwaltung"},
        "subject": "Rückfrage zu Ihrer Meldung {aktenzeichen}",
        "body": ("Guten Tag {name},\n\nzu Ihrer Meldung {aktenzeichen} ({art}) hat die Personalverwaltung eine Nachricht:\n\n"
                 "{nachricht}\n\nAntworten oder Unterlagen nachreichen:\n{status_link}\n\nStand: {status}\n\n{fusszeile}"),
    },
    "absence_request": {
        "group": "Abwesenheiten", "label": "Bitte um Vertretung (an die Vertretung, mit Zustimmung)",
        "vars": _ABS_VARS,
        "subject": "Bitte um Vertretung für {abwesend} ({zeitraum})",
        "body": ("Guten Tag {name},\n\n{eingetragen_von} bittet Sie, {abwesend} im Zeitraum {zeitraum} zu vertreten.\n\n"
                 "{notiz}\n\nBitte stimmen Sie zu oder lehnen Sie ab:\n{link}\n\n"
                 "Während der Vertretung sehen Sie die Aufgaben von {abwesend} unter „Meine Aufgaben“ und erhalten "
                 "Benachrichtigungen in Kopie.\n\n{fusszeile}"),
    },
    "absence_info": {
        "group": "Abwesenheiten", "label": "Vertretung eingetragen (an die Vertretung)",
        "vars": _ABS_VARS,
        "subject": "Sie vertreten {abwesend} ({zeitraum})",
        "body": ("Guten Tag {name},\n\n{eingetragen_von} hat Sie als Vertretung für {abwesend} im Zeitraum {zeitraum} "
                 "eingetragen.\n\n{notiz}\n\nWährend der Vertretung sehen Sie die Aufgaben von {abwesend} unter "
                 "„Meine Aufgaben“ und erhalten Benachrichtigungen in Kopie.\n\nÜbersicht: {link}\n\n{fusszeile}"),
    },
    "absence_answer": {
        "group": "Abwesenheiten", "label": "Antwort der Vertretung (an die eintragende Person)",
        "vars": _ABS_VARS | {"antwort": "„zugestimmt“ oder „abgelehnt“"},
        "subject": "Vertretung {antwort}: {vertretung} für {abwesend}",
        "body": ("Guten Tag {name},\n\n{vertretung} hat die Vertretung für {abwesend} im Zeitraum {zeitraum} {antwort}."
                 "\n\nÜbersicht: {link}\n\n{fusszeile}"),
    },
}

SAMPLE = {
    "name": "Erika Mustermann", "email": "erika.mustermann@example.org", "link": "https://meet.example.org/teamrunde",
    "gueltig_stunden": "72", "titel": "Teamrunde Bauamt", "datum": "Donnerstag, 01.10.2026",
    "uhrzeit": "10:00–11:00 Uhr", "dauer": "60 Minuten",
    "beschreibung": "Tagesordnung:\n1. Bericht\n2. Termine", "organisator": "Max Muster",
    "organisator_email": "max.muster@example.org", "aufnahme": "Teamrunde Bauamt, 01.10.2026 10:00 Uhr",
    "fehler": "Beispiel einer Fehlermeldung",
    "antwort_link": "https://portal.example.org/rsvp/beispiel",
    "teilnehmer": "Erika Mustermann <erika.mustermann@example.org>", "antwort": "Zugesagt",
    "kommentar": "Ich komme etwas später.", "stand": "3 zugesagt, 1 abgesagt, 2 offen",
    "absender": "Max Muster", "frist": "Bitte bis Freitag, 09.10.2026, 12:00 Uhr ausfüllen.",
    "code": "482913", "minuten": "10", "nummer": "17", "zeitpunkt": "01.10.2026, 14:32 Uhr", "von": "Erika Mustermann <erika.mustermann@example.org>",
    "antworten": "Teilnahme: Ja\nEssen: Vegetarisch", "anzahl": "17", "ort": "Rathaus, Sitzungssaal",
    "vorschlaege": "6", "termin": "Dienstag, 13.10.2026, 14:00–15:30 Uhr", "aktion": "hat abgestimmt",
    "videolink": "Teilnahme per Videokonferenz:\nhttps://portal.example.org/join/beispiel",
    "verwalten": "https://portal.example.org/b/m/beispiel", "absagefrist": "24 Stunden",
    "hinweis": "Bitte bringen Sie Ihre Zeugnisse mit.", "anbieter": "Max Muster", "wer": "Sie haben",
    "terminart": "Bauberatung", "vorher": "Dienstag, 13.10.2026, 09:00–09:45 Uhr",
    "unterlagen": "Bitte Lageplan und Ausweis mitbringen.",
    "abwesend": "Max Muster", "vertretung": "Erika Mustermann",
    "eingetragen_von": "Max Muster", "notiz": "Notiz: Akten liegen im Schrank links.",
    "grund": "", "ereignis": "Neue Buchung", "gast": "Erika Mustermann <erika@example.org>", "nachricht": "",
    "frei": "11", "zeitraum": "13.10.2026 bis 15.10.2026",
    "aktenzeichen": "GEW-2026-00042", "status": "In Bearbeitung", "status_link": "https://portal.example.org/a/beispiel",
    "zustaendig": "Max Muster, Gruppe Ordnungsamt", "hinweise": "Bitte halten Sie Ihren Personalausweis bereit.\nGebühr: 26 €",
    "schritt": "Fachliche Prüfung", "anleitung": "Bitte Vollständigkeit und Zuständigkeit prüfen.",
    "schritt_frist": "12.10.2026", "aufgaben_link": "https://portal.example.org/tasks",
    "bearbeiter": "Gruppe Ordnungsamt", "eskalation": "Die Aufgabe wurde an Sie als Vertretung weitergeleitet.",
    "bestaetigen_link": "https://portal.example.org/a/beispiel/confirm/abc", "bestaetigen_bis": "12.10.2026",
    "angefordert": "– Lageplan (Datei)\n– Telefonnummer", "nachreichen_bis": "bis zum 19.10.2026",
    "zweck": "Buchung Grillplatz Am Weiher, 13.06.2026", "betrag": "85,00 €",
    "positionen": "– Grillplatz (Einheimische), 1 Tag: 45,00 €\n– Endreinigung: 25,00 €\n– Kaution: 15,00 €",
    "verwendungszweck": "Z-2026-00012", "zahl_link": "https://portal.example.org/pay/beispiel", "zahlbar_bis": "20.10.2026", "zahl_hinweis": "Bezahlen bis 20.10.2026: https://portal.example.org/pay/beispiel",
    "ueberweisung": "Per Überweisung: Verbandsgemeindekasse, IBAN DE12 3456 7890 1234 5678 90, Verwendungszweck Z-2026-00012",
    "zahlart": "PayPal", "erstattet": "15,00 €",
    "geheim": "Geheim: Wer abgestimmt hat, ist sichtbar – wie, nicht.",
    "ressource": "Grillplatz Am Weiher", "teilraeume": "", "anlass": "Geburtstagsfeier",
    "buchungsnummer": "RB-2026-00007", "storno": "Bis 14 Tage vor Beginn kostenlos.", "erstattung": "Erstattet werden 85,00 €.",
    "art": "eAU (elektronische AU)", "arbeitgeber": "Verbandsgemeindeverwaltung", "eingang": "05.10.2026, 07:12 Uhr",
    "angaben": "Arbeitsunfähig seit: 05.10.2026\nVoraussichtlich bis: 09.10.2026\nFestgestellt am: 05.10.2026\nErstbescheinigung",
    "praefix": "Krankmeldung",
    "vorher": "Grillplatz Am Weiher, 12.06.2026", "verein": "TSV Otterberg", "monat": "06/2026",
    "verwalten_link": "https://portal.example.org/resources/bookings/7", "kontakt": "Erika Mustermann <erika@example.org>",
}


def common_vars() -> dict[str, str]:
    b = branding.load()
    return {
        "organisation": b["name"], "produkt": b["product"], "portal_link": settings.portal_base_url,
        "fusszeile": f"--\n{b['product']} der {b['name']}\n{settings.portal_base_url}",
    }


def fill(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)


def current(cfg: dict[str, str], key: str) -> tuple[str, str]:
    """Aktueller Betreff und Text (eigene Fassung oder Standard)."""
    t = TEMPLATES[key]
    return (cfg.get(f"tpl_{key}_subject") or t["subject"], cfg.get(f"tpl_{key}_body") or t["body"])


def render(db, key: str, values: dict[str, str], cfg: dict[str, str] | None = None) -> tuple[str, str]:
    subject, body = current(cfg or get_settings(db), key)
    data = {**common_vars(), **{k: ("" if v is None else str(v)) for k, v in values.items()}}
    # Betreff ist eine Zeile; überflüssige Leerzeilen im Text (z. B. leere Beschreibung) zusammenziehen
    subject = " ".join(fill(subject, data).split())
    body = re.sub(r"\n{3,}", "\n\n", fill(body, data)).strip() + "\n"
    return subject, body
