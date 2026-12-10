# TAKT Agent

**TAKT-Benutzeranleitung · aktualisiert: Dezember 2026**

[← Alle Anleitungen](../../BENUTZERHANDBUCH.md) · [Grundlagen & Anmeldung](../grundlagen.md) · [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Wozu?** Fragen stellen und Portalaktionen als überprüfbare Vorschläge vorbereiten.
>
> **Für wen?** Mitarbeitende mit freigegebenem Chat. Aktionen benötigen zusätzlich die Rechte im betroffenen Fachmodul.

**Im Portal öffnen:** **TAKT Agent** im Seitenkopf oder über **Module entdecken** (`/agent`).

![TAKT Agent mit einem expliziten Portalauftrag und dem Link zur Prüfung im Fachbereich](../bilder/wissen-signage/takt-agent-portalauftrag.webp)

*Beispielauftrag im TAKT-Testmodus: Der Chat schlägt eine Aktion vor und verweist zur Prüfung. Es wurde noch keine Aufgabe gespeichert.*

## Schnellstart: Fragen stellen oder Portalaktion vorbereiten?

| Ziel | So gehst du vor |
| --- | --- |
| Eine Frage beantworten oder einen Text entwerfen | **Neuer Chat** öffnen und die Nachricht normal absenden. Eine Formulierung wie „Erstelle eine Aufgabe“ ist ohne `/takt` kein Portalauftrag. |
| Einen Vorgang in TAKT vorbereiten | Die Nachricht mit **`/takt`** beginnen. Beispielsweise: `/takt Bereite eine Aufgabe „Unterlagen prüfen“ vor.` |

## Vom Vorschlag zum gespeicherten Vorgang

1. Sende den Portalauftrag ab. Prüfe im Chat, ob der Vorschlag zum richtigen Vorgang gehört.
2. Klicke den Link zur Prüfung im Fachbereich. TAKT öffnet eine vorausgefüllte Fachmaske; sie ist noch nicht gespeichert.
3. Kontrolliere oder ändere die Angaben und wähle **Vorschlag prüfen**. Prüfe die endgültige Vorschau und wähle erst dann **Diesen Schritt verbindlich speichern**. Bei mehreren Schritten wiederholst du die Prüfung und Bestätigung für jeden Schritt.
4. Prüfe das Ergebnis im Fachmodul, nicht nur den Chatverlauf. Wenn der Vorschlag falsch ist, speichere ihn nicht.

## Seminare finden

Mit `/takt Suche Seminar Datenschutz` findest du veröffentlichte Seminare nach Titel.
Gleichnamige Treffer bleiben getrennt. Klicke auf das gewünschte Seminar, um Termine
und Anmeldemöglichkeiten auf der Fachseite zu prüfen. Die Suche meldet niemanden an
und übergibt weder die Suchanfrage noch Treffer an ein Sprachmodell.

## Quellen, Datenschutz und Fehlersuche

- Sofern freigeschaltet, kannst du in den Chat-Optionen die **freigegebene interne TAKT-Wissensdatenbank** einbeziehen und eine verfügbare **Websuche** zuschalten. Prüfe wichtige Aussagen gegen die Originalquelle.
- Wechselt die Unterhaltung oder das Modellprofil für **Portalaufträge**, wird der allein für diese Planung zwischengespeicherte Gesprächskontext nicht übernommen. Formuliere den Auftrag dann erneut mit den nötigen Angaben. Ändert sich Modellzuweisung, Verbindung oder Quellenfreigabe mitten in der Planung, stoppt TAKT. Es übernimmt keinen Entwurf und sendet nicht automatisch an ein anderes Modell.
- Im **temporären Chat** bleibt der Verlauf im Browser-Tab. Bei einem Wechsel des Modells oder seiner Verbindung wird nichts an das neue Ziel gesendet. Wähle das vorherige Modell oder klicke **Ohne bisherigen Verlauf beginnen**. Deine aktuelle Eingabe bleibt stehen, bis du sie selbst sendest.
- Der Agent hebt keine Rechte auf. Wenn eine Maske oder eine Aktion nicht erreichbar ist, prüfe den Modulzugriff. Nutze sensible Daten nur in den dafür vorgesehenen Fachmasken.
- Bei einem Modellfehler nennt TAKT einen passenden nächsten Schritt. Ein unvollständiger Plan wird nicht ausgeführt. Meldet das Modell ein überschrittenes Kontextlimit, kürze die Anfrage oder wähle weniger Quellen. Eine während des Schreibens abgebrochene Modellantwort wird nicht als fertige Antwort gespeichert. Bei Zugangs- oder Formatfehlern hilft die KI-Administration.
- Wenn kein Modell verfügbar ist, wende dich an die KI-Administration. Bestehende Fachmasken bleiben auch ohne Agent der richtige Weg, um einen Vorgang manuell zu bearbeiten.

[Technische Agenten-Workflows](../../../portal/docs/agent-workflows.md) · [Wissensmanagement](wissensmanagement.md)
