# Kurzlinks & QR-Codes

**TAKT-Benutzeranleitung · aktualisiert: Dezember 2026**

[← Alle Anleitungen](../../BENUTZERHANDBUCH.md) · [Grundlagen & Anmeldung](../grundlagen.md) · [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Wozu?** Lange Internetadressen verkürzen und mit QR-Codes teilen.
>
> **Für wen?** Mitarbeitende mit Freischaltung für Kurzlinks.

**Im Portal öffnen:** `/shortlinks` (sofern für dich freigeschaltet). Wenn du den Eintrag nicht siehst, nutze **Module entdecken** oder frage nach deinen Rechten.

## Schnellstart: Kurzlink mit QR-Code für einen Aushang erstellen

1. Im Hauptmenü **Kurzlinks & QR-Codes** öffnen. Die Seite heißt **Kurzlinks**. Falls der Einstieg fehlt: unter **Module entdecken** nach „Kurzlinks“ suchen.
2. **Neuer Kurzlink** öffnen, **Zieladresse (lange URL)** einfügen und bei Bedarf **Kürzel**, **Titel** und **Schlagwörter** ergänzen. Dann **Kurzlink erzeugen**.
3. Der neue Link öffnet sich in der Detailansicht. Dort auf **QR-Code** wechseln. Für einen Aushang eignet sich **SVG**, für Office oder Web meist **PNG**.
4. Vor dem Aushang sowohl den Kurzlink als auch den gedruckten QR-Code mit einem anderen Gerät testen. Bleibt das Kürzel unverändert, kann das Ziel später im Reiter **Bearbeiten** angepasst werden, ohne den Aushang neu zu drucken.

![Detailansicht eines fiktiven Kurzlinks mit aktivem Reiter QR-Code, Vorschau und Exportoptionen](../bilder/karten-dienste/kurzlinks-qr-code.webp)

*TAKT-Demo: Zieladresse unter example.invalid; der QR-Code ist nicht für einen echten Aushang bestimmt.*

**Wichtig:** Kurzlinks und QR-Codes ersetzen keine Zugriffsrechte. Vertrauliche Gastlinks und andere Zugangstoken gehören nicht auf öffentliche Aushänge. Löschen, Deaktivierung und Änderungen des Kürzels können einen bereits gedruckten QR-Code unbrauchbar machen.

**QR-Code neben einem öffentlichen Portallink:** Gibt es direkt am Link eine QR-Schaltfläche, öffnet sie die Vorschau. Die Formate sind **SVG**, **PNG** und **JPG**. Für eine eigene A4-Druckansicht nutze **Aushang**, ergänze Überschrift und Hinweis und drucke die Seite oder speichere sie als PDF. Der **QR-Generator** oben auf der Kurzlinkseite kann unabhängig davon auch freie Texte oder externe Adressen codieren.

### Einen Kurzlink anlegen

1. **Neuer Kurzlink**.
2. **Zieladresse** (die lange Adresse) einfügen.
3. Optional ein **Kürzel** wählen, z. B. `sommerfest`. Leer lassen ergibt ein zufälliges Kürzel. Erlaubt sind Buchstaben, Ziffern, `-` und `_`; Groß-/Kleinschreibung spielt keine Rolle.
4. Optional **Titel** und **Schlagwörter** (zum Wiederfinden und Filtern).
5. **Kurzlink erzeugen**.

**Weitere Einstellungen** (aufklappen):

| Einstellung | Wirkung |
|---|---|
| Gültig ab / bis | Vorher bzw. danach leitet der Link nicht weiter, sondern zeigt einen Hinweis (oder die Seite, die die Verwaltung dafür festgelegt hat) |
| Max. Aufrufe | Nach so vielen Aufrufen ist Schluss, z. B. für begrenzte Anmeldungen |
| Art der Weiterleitung | 302 (Standard) zählt jeden Aufruf. 301 merken sich Browser – spätere Aufrufe fehlen dann in der Statistik |
| Parameter weitergeben | `…/sommerfest?quelle=flyer` hängt `quelle=flyer` an das Ziel an. So sehen Sie z. B. auf der Zielseite, woher Besucher kamen |

### Liste, Statistik, Bearbeiten

In der Liste kopiert das Kopiersymbol den Kurzlink. Über das Diagramm-Symbol öffnen Sie einen Link:

- **Statistik:** Aufrufe pro Tag (7, 30, 90 oder 365 Tage), Browser, Betriebssystem, Gerät und die verweisende Seite. Aufrufe von Bots und automatischen Link-Prüfern (z. B. Mailserver, die Links vorab öffnen) werden getrennt gezählt; mit dem Roboter-Knopf blenden Sie sie ein. **Datenschutz:** IP-Adressen werden nicht gespeichert. Die Aufrufe gibt es auch als CSV.
- **Bearbeiten:** Ziel, Kürzel, Gültigkeit usw. ändern oder den Link **deaktivieren**. Achtung: Wer das Kürzel ändert, macht die alte Adresse ungültig – auch gedruckte QR-Codes.
- **Löschen:** Der Link funktioniert danach nicht mehr, das Kürzel ist wieder frei.

### QR-Codes

Bei jedem Kurzlink gibt es den Reiter **QR-Code**, außerdem den freien **QR-Generator** (Knopf oben in der Kurzlink-Liste) für beliebige Adressen oder Texte.

- **Vorschau** erscheint sofort.
- **Größe**, **Rand**, **Farbe** und **Hintergrund** einstellbar. Achten Sie auf Kontrast: dunkler Code auf hellem Grund.
- **Fehlerkorrektur:** höher wählen, wenn der Code verschmutzen kann oder ein Logo darüber geklebt wird.
- **Download als SVG** (für Druck und Grafikprogramme, beliebig vergrößerbar), **PNG** (Web, Office) oder **JPG** (für Programme, die nur JPG annehmen).

Tipp: Für gedruckte QR-Codes immer einen **Kurzlink** verwenden. Der Code wird dadurch einfacher und besser lesbar, und Sie können das Ziel später ändern, ohne neu zu drucken.

---

## Hilfe, Rechte und weiterführende Informationen

- [Allgemeine Bedienung, Sicherheit und Problemlösung](../grundlagen.md)
- [Übersicht aller Module](../../BENUTZERHANDBUCH.md)
- Für administrative Einstellungen: [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Hinweis:** Alle Funktionen hängen von den aktivierten Modulen, deiner Rolle und den einzelnen Freigaben ab. Für externe Gäste gelten nur die ausdrücklich angebotenen Zugangswege.

## Für Blöde erklärt:

Du hast einen langen Link, den niemand abtippen möchte?

1. **Kurzlinks & QR-Codes** öffnen.
2. Zieladresse eintragen.
3. Kurzlink erstellen und selbst testen.
4. Falls nötig, einen QR-Code erzeugen und ausprobieren.
5. Erst danach auf Aushang, Brief oder Webseite veröffentlichen.

**Merksatz:** Ein hübscher QR-Code hilft nur, wenn der Link dahinter stimmt.
