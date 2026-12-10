# TAKT Ortsrecht – mehrstufige LLM-Redaktionsagenten

**Stand: Dezember 2026 (bis einschließlich PR #518).** Der Ortsrecht-Assistent verbindet geschützten Originalimport, lokale Texterkennung mit MarkItDown, PyMuPDF und Tesseract sowie drei spezialisierte KI-Redaktionsagenten. Die fachliche Veröffentlichung bleibt von der KI-Analyse getrennt.

## Wie die Analyse startet

1. In **Administration → KI** müssen unter *Agenten und Modellzuweisungen* die gewünschten Aufgaben `law_structure`, `law_metadata`, `law_verify` **explizit** mit aktiven freigegebenen Providern und Modellen belegt sein. Ein Einzelauftrag benötigt nur sein eigenes Modellprofil; ein Gesamtauftrag alle drei. Anders als ein allgemeiner Chat verwendet die Ortsrecht-Prüfung absichtlich **keinen stillen Standardprovider**.
2. Ortsrecht- und KI-Modul müssen aktiviert sein. Bearbeiter benötigen beide Rechte: `laws` und `ai_chat`. Nur die Eigentümerin/der Eigentümer eines Importentwurfs darf ihn KI-analysieren und die Ergebnisse sehen.
3. Nach Markdown-/Textimport oder OCR-Abschluss einen eigenen Entwurf unter **`/laws-assistant`** öffnen. Die KI erhält **nur den zuvor extrahierten Markdown-/Textvorschlag**, nicht das binäre Original, und ruft keine externe Websuche und kein Fachtool auf.
4. Die tatsächlich konfigurierten Serveradressen, Providernamen und Modelle werden **vor dem Start sichtbar** angezeigt. Mit der ausdrücklichen Zustimmungscheckbox wird nur diese einzelne Analyseautorisation erteilt.
5. **Schnellcheck (einfach)** versendet je ausgewählter Stufe eine Anfrage; bei langen Dokumenten verwendet die KI ausdrücklich gekennzeichnete Stichproben. **Erweitert** übermittelt den vollständigen importierten Text in bis zu **10 lückenlos aufeinanderfolgenden Abschnitten** von maximal 14.000 Zeichen an **jeden ausgewählten Agenten** (maximal **30 reguläre Modellaufrufe** beim Gesamtauftrag). Die UI nennt die Anzahl und möglichen Mehrkosten **vor** der Zustimmung.
6. Nach Analyse: vorgeschlagene **Gliederung**, **Stammdaten** (jeweils wortgetreue Belegstelle) und **Prüfhinweise** ansehen. Bei Volltextprüfung erscheinen Abdeckung und die präzisen Textzeichenpositionen. Metadaten und optische Überschriften werden ausschließlich **nach einem zusätzlichen Klick** in den bearbeitbaren Formularentwurf übernommen.

## Agenten und Sicherheitsverträge

| Aufgabe | Erwartete Ausgabe | Verhalten |
|---|---|---|
| `law_structure` | `headings`: exakte Quellzeile + Überschriftenebene | Keine Änderung am Original, keine erfundenen Überschriften; nur optische Vorschläge |
| `law_metadata` | `fields`: zulässiger Feldname, Wert, exakt belegtes Quellzitat | Unbelegte Werte und Statusfelder wie `published` werden verworfen; Daten nur bei tatsächlichem Beleg |
| `law_verify` | `findings`: Schwere, Quellzitat, Grund, Prüfempfehlung | Prüft Auffälligkeiten bei Fristen, Beträgen, Verneinungen und Verweisen; **keine** Rechtswirksamkeitsbehauptung |

Alle Antworten müssen **maschinenlesbare JSON-Objekte** mit eng begrenzten Arrays und Textgrößen liefern. Fremde Tool-/Action-Felder werden nicht weitergereicht. Zitate werden gegen den aktuellen Importtext geprüft; erfundene Fundstellen werden verworfen. Die Originaldatei verbleibt mit SHA-256 im geschützten Ortsrecht-Archiv.

**Wichtig:** Die KI-Zitatprüfung beweist nur, dass eine Passage im *extrahierten* Text vorkommt. Sie ersetzt **nicht** den Abgleich mit dem Original-PDF, Scan, Bekanntmachungsblatt oder sonstigem amtlichen Nachweis.

## Dauerhafte Aufträge und Modelle

- Additives Tabellenmodell `law_ai_analyses`, mit Entwurfs- und Nutzerbezug, Quelltext-Hash, Modus, Start-/Fertigstellungsstatus und **konkretem Modell-/Provider-Snapshot**.
- Drei sequenzielle Schritte in einem **separaten asynchronen Task der Portal-Laufzeit** (nicht im HTTP-Request); ein Auftragsstatus `queued/running/done/failed/cancelled`. Die Verarbeitung schickt Quelltext nur an **die bei der Bestätigung angezeigten Provider**. Wenn ein Profil geändert oder gesperrt wird, bricht der Auftrag sicher ab.
- **Einfach:** drei Modellaufrufe. Im bisherigen Modus wird Text bis 19.000 Zeichen ohne Kürzung analysiert, längere Quellen werden mit klarer Stichprobenkennzeichnung untersucht.
- **Erweitert:** deterministische, quellengetreue Aufteilung in maximal 10 Abschnitte von höchstens 14.000 Zeichen. Aneinandergehängte Abschnitte ergeben **byte-/zeichengenau den ursprünglichen extrahierten Text**, ohne Auslassungen oder eingefügte KI-Markierungen. Je Agent werden alle Abschnitte durchlaufen, maximal 30 Modellaufrufe, strikt sequentiell. Ein Lauf besitzt ein Zeitbudget von höchstens acht Stunden; ein überschrittenes Zeitbudget führt zu **Fehler statt unvollständig als erfolgreich gekennzeichneter Analyse**.
- Pro Modellaufruf mindestens zehn Minuten konfigurierte Zeitgrenze, höchstens 30 Minuten und begrenzt durch das verbleibende Auftragsbudget, normalerweise bis zu 3.072 generierte Tokens (einmalige JSON-Nachprüfung bis 4.096); keine Multi-Provider-Fallbacks, keine autonom ausgeführten Aktionen, kein Chatkontext.
- Eingabe weiterhin maximal **120.000 Zeichen**. Der Volltextmodus verwendet einen Abschnittsrahmen von 14.000 Zeichen; damit entfällt die bisherige Beschränkung auf bloße Kopf-/End-/Risikostichproben. Jedes Zitat wird **im tatsächlich übermittelten Abschnitt** überprüft, mit zugehöriger Abschnittsnummer und Textoffset dauerhaft festgehalten. Bei unklaren mehrfachen Stammdatenwerten wird ein Konflikt angezeigt.
- **Vollständige Textübermittlung bedeutet keineswegs vollständige juristische Prüfung**. Jedes Modell kann Fehler übersehen; Eingangsquelle ist der OCR-/MarkItDown-Text, nicht notwendig eine geprüfte amtliche Fassung. Bei Abbruch, Serverfehler, Änderung von Rechten/Modellen oder fehlender Textabdeckung darf nie ein scheinbar vollständiges Ergebnis entstehen.
- Der asynchrone Task startet automatisch mit dem Portal. **Anders als der abgeschottete MarkItDown-/Tesseract-OCR-Container** findet die LLM-Orchestrierung derzeit im Portalprozess statt; sie führt dort aber keine schwere OCR aus. Horizontale Skalierung, umfassende Leases und separater KI-Worker bleiben spätere Betriebsaufgaben.

## Diagnose und automatische JSON-Fehlerbehandlung

**Problem vor dem Hotfix:** Die Prüfung brach bereits dann mit der Meldung „KI lieferte keine gültige strukturierte JSON-Antwort“ ab, wenn das Modell ein gültiges JSON mit Einleitung oder Markdown-Zäunen ausgab. Außerdem wurde die Provider-Antwort bei einem Tokenlimit (finish_reason=length) bisher nicht als abgeschnitten erkannt. Dies sind nachweisbare Codeprobleme; ohne Produktionslogs lässt sich nicht feststellen, welche Ursache im Einzelfall vorlag.

**Neues Verhalten:**

1. Ein vollständiges, eindeutiges und zur jeweiligen Stufe passendes JSON-Objekt wird auch mit einer kurzen Einleitung erkannt. Mehrdeutige oder unvollständige Daten werden nicht als Rechtsbefund akzeptiert.
2. Streaming- und Nicht-Streaming-Adapter melden ein erreichten Token-/Ausgabelimit ausdrücklich, statt stillschweigend abgeschnittene Ergebnisse weiterzugeben.
3. Nur bei fehlerhaftem JSON-Schema, abgeschnittener Ausgabe oder einem vom Provider ausdrücklich gemeldeten **Kontextfenster-Überlauf** (HTTP 413 oder bekannter Fehlercode bei HTTP 400) wird im Volltextmodus der betroffene Textabschnitt einmal **verlustfrei in zwei kleinere Teile** zerlegt. Sehr kurze Passagen werden stattdessen **einmal mit kompaktem JSON-Prompt** an **denselben freigegebenen Anbieter und dasselbe Modell** erneut übergeben. Im Schnellcheck wird nicht geteilt: genau ein kompakter Korrekturversuch mit maximal 6.000 Zeichen wird an dasselbe Modell gesendet, um tatsächlich kleinere Modellkontexte zu verwenden.
4. Bei einem Korrekturversuch werden höchstens drei Fundstellen und bis zu 4.096 Ausgabetokens angefordert; regulär höchstens sechs Vorschläge und 3.072 Tokens. Der Korrekturpfad ist auf eine Stufe begrenzt. Kein unbegrenztes Wiederholen, keine automatische Provider-Umschaltung.
5. Die Oberfläche informiert **vor Zustimmung** über mögliche zusätzliche Anfragen und zeigt die Anzahl erfolgter Korrekturversuche. Alle Modelle bleiben durch Rechte, Datenempfänger-Snapshot und Quelltext-Hash geschützt.
6. Die zusammengefügten Quellabschnitte müssen weiterhin vollständig und exakt dem Importtext entsprechen, und jedes KI-Zitat wird gegen den tatsächlich geprüften Text validiert. Bei einem erneuten Fehler wird abgebrochen, ohne ungültige Rechtsvorschläge oder Änderungen zu veröffentlichen.

**Betriebsgrenze:** Maximal acht Stunden pro Analyseauftrag. Bei langsamen lokal betriebenen LLMs können große Rechtsakte weiterhin ein Zeitbudget ausschöpfen. In diesem Fall ist eine Modellkonfiguration mit ausreichendem Kontext-/Ausgabelimit erforderlich; eine vollständige rechtliche Gewährleistung kann die KI nicht liefern.

## Redaktioneller Arbeitsplatz – geführte Benutzeroberfläche

Der Ortsrecht-Assistent unter `/laws-assistant` bietet einen responsiven, auf TAKT/Bootstrap abgestimmten Prüfplatz. Ein Vier-Schritte-Leitfaden unterscheidet Originalschutz, Text-/OCR-Erfassung, optionale KI-Prüfung und die ausschließlich menschliche Übernahme als unveröffentlichter Entwurf.

- **Import:** PDF, DOCX, Bilder und Text über Dateiauswahl oder Drag-and-drop bereitstellen. Dateigröße wird vor dem Upload angezeigt; das Backend bleibt für die tatsächliche Sicherheitsprüfung maßgeblich.
- **Meine Entwürfe:** private, nach Dateinamen durchsuchbare und nach Status filterbare Liste, mit aktivem Dokument und nächsten Aktionen.
- **KI:** verständliche Auswahl zwischen Stichproben-Schnellcheck und Volltextprüfung, vor Bestätigung sichtbare Modellprovider und Aufruf-/Kostenhinweise, Fundstellen-Zusammenfassung und ausführliche Befunde nur bei Bedarf.
- **Prüfeditor:** Markdown-Text mit Dokumentnavigation, Zeilen- und Zeichenzähler, gezielter Fundstellenmarkierung und ausdrücklich bestätigter Übernahme. Für Rechtstext und Metadaten findet **keine automatische Speicherung** statt.
- **Schutz vor Datenverlust:** Bei ungespeicherten Änderungen warnt der Browser vor Navigation. Ein während der Bearbeitung fertig gewordener OCR-/KI-Auftrag löst **keine automatische Neuladung mit Verlust der Eingaben** aus; statt dessen erscheint ein Hinweis mit bewusstem Neuladen.
- **Datenschutz:** Der Browser nutzt nur die aktuelle Seite und speichert weder Original- noch KI-Texte in LocalStorage/SessionStorage. Vorschläge werden nicht eigenständig in die Rechtstextdatenbank oder veröffentlichten Fassungen geschrieben.

Hinweis: Anders als ein echter serverseitiger Zwischenstand ist die aktuelle Browserbearbeitung **bis zur expliziten Übernahme flüchtig**. Vor längerem Verlassen des Prüfplatzes entweder die geprüfte Fassung übernehmen oder den Text anderweitig sicher dokumentieren. Eine spätere echte private Zwischenstandspeicherung muss versioniert und getrennt vom OCR-Original implementiert werden, damit die Original-SHA und die bereits freigegebenen KI-Fundstellen nicht unbeabsichtigt verändert werden.

## Fundstellen, Konflikte und Prüfhistorie

- Alle drei Agenten prüfen Zitate sowohl gegen den importierten Text als auch gegen den tatsächlich übermittelten Ausschnitt. Die Abdeckung wird pro Agent angezeigt.
- Mehrfach vorkommende Zitate werden dokumentweit erkannt. Mehrdeutige Gliederungs- und Fundstellenaktionen werden nicht unmittelbar angewendet. Überschriften werden nach Quellposition sortiert.
- Unterschiedliche belegte Stammdatenwerte werden als Konflikt markiert; die direkte Übernahme wird gesperrt. Kritische Befunde werden vor niedrigeren Prioritäten angezeigt und vor dem Anzeigelimit berücksichtigt.
- Die private Historie listet die letzten 30 Prüfaufträge dieses Entwurfs mit Agentenumfang, Modus und Status. Alte Ergebnisse sind auswählbar, solange der Quelltext unverändert ist. Das Prüfprotokoll verwendet den historischen Anbieter-/Modellsnapshot, nicht die aktuelle Konfiguration.
- Fundstellen aller drei Agenten öffnen den Editor ohne Seitenwechsel; der Rücksprung erhält ungespeicherte Eingaben. Die Gegenprüfung bietet Suche und Prioritätsfilter. Mehrdeutige Offsets nach Textänderungen werden nicht blind übernommen; das Ersetzen bearbeiteter Stammdaten erfordert eine Bestätigung.
- Auftragsbezogene SSE- und JSON-Statusabfragen halten mehrere Prüfungen auseinander. Ein abgebrochener Auftrag darf nicht nachträglich als erfolgreich markiert werden.

## Live-Feedback und Streaming-Modelle

Im KI-Provider unter **Administration → KI** kann Streaming ausdrücklich aktiviert werden (`stream_enabled`). Die Ortsrecht-Agenten erkennen diese vorhandene Provider-Einstellung je zugewiesenem Aufgabenmodell:

- **Streaming aktiv:** Der jeweilige Agent empfängt die OpenAI-kompatible Antwort über `stream_completion()`; die Oberfläche zeigt über eine besitzergeschützte **Server-Sent-Events-Verbindung (SSE)** den Agenten, den Textabschnitt, den Fortschritt, empfangene Zeichen/Antwortteile und die Anzahl bereits quellengeprüfter Vorschläge. Die Streaming-Ausgabe bleibt nur während der Anfrage im Arbeitsspeicher des Workers.
- **Streaming nicht aktiv:** Der Agent nutzt die vorhandene `complete()`-Schnittstelle und dieselbe Fortschrittsanzeige, ohne eine nicht unterstützte Streaming-Fähigkeit zu unterstellen.
- **Sicherheit:** Weder unvollständige JSON-Schnipsel noch ungeprüfte KI-Behauptungen werden im Status-Endpunkt, im SSE-Kanal oder in der Datenbank veröffentlicht. Zunächst sind ausschließlich numerische Fortschrittswerte sichtbar; Vorschlagszahlen werden erst nach Schema- und wörtlicher Fundstellenprüfung erhöht. Nur validierte strukturierte Vorschläge werden in die getrennten Ergebnisfelder übernommen; Rohantworten werden nicht gespeichert.
- **Fallback:** Wenn SSE im Browser oder Reverse-Proxy nicht verfügbar ist, verwendet die Anzeige automatisch den geschützten JSON-Statusabruf. Streaming-Provider, die trotz aktivierter Einstellung kein echtes SSE liefern, verursachen einen klaren Analysefehler: keine automatische Doppelübertragung durch stillen Fallback auf `complete()`.
- **Abbruch und Datenschutz:** Status und SSE prüfen Eigentümer- und KI-Rechte; ein Widerruf, Providerwechsel oder Abbruch wird auch ohne neue Streaming-Tokens durch eine zusätzliche Auftragsprüfung im Abstand von drei Sekunden erkannt. Die lokale Modellanfrage wird abgebrochen; eine bereits gestartete Berechnung beim Anbieter kann weiterlaufen. Eine bereits versendete externe Anfrage kann nicht rückgängig gemacht werden.
- **Datenbankschema:** Zusätzliche additive, wiederholbare Migration für `law_ai_analyses` erhält alte KI-Befunde und ergänzt nur `progress_total`, `progress_done`, `retry_attempts`, `stream_characters`, `stream_chunks`, `stream_active`, `validated_items`. Die Statusübertragung enthält keinen Rechtstext und keine API-Schlüssel.

Die technische Antwortmenge ist kein Tokenzähler oder eine Garantie für den Aussagewert der KI. **Die Anzeige „Streaming“ bedeutet ausschließlich, dass eine Antwort technisch eintrifft** – sie bestätigt nicht die Richtigkeit des Rechtsdokuments.

## Fehler, Widerruf und Datenschutz

- Berechtigungen, aktive Module, Quelltext-SHA und die ausgewählten Modellprofile werden **vor jedem einzelnen Abschnittsaufruf und bei Rückgabe** erneut geprüft. Änderungen eines KI-Anbieters während einer Verarbeitung blockieren die weitere Übermittlung.
- Benutzer können einen noch nicht abgeschlossenen Prüfauftrag abbrechen. Das verhindert weitere Agentenschritte und das Speichern eines erfolgreich abgeschlossenen Befunds; eine bereits versandte Anfrage ist jedoch **nicht rückholbar**.
- Gescheiterte / abgebrochene Aufträge verändern weder `LawText`, geplante Fassung noch Veröffentlichungsstatus. Ein neuer Auftrag ist nach ausdrücklicher Zustimmung möglich.
- Nur validierte, auf den Quelltext belegte strukturierte Ergebnisse und Modellkennungen werden gespeichert; **keine Rohprompts, fremden Chats, API-Keys oder unvalidierten LLM-Rohantworten** im Analyseprotokoll.
- Rechtlich erforderliche Aufbewahrungsfristen, technische Löschfristen, Backup, 4-Augen-Prüfung und echte Nachweise der amtlichen Bekanntmachung sind weiterhin in #120, #428 und #431 gesondert zu klären. Der vorhandene Editor darf nicht mit einer fachlichen Veröffentlichungsgenehmigung verwechselt werden.

## Tests

```bash
cd portal
python -m pytest -q tests/test_law_ai_agents.py tests/test_law_ai_coverage.py tests/test_law_ai_controls.py tests/test_law_ai_slow_models.py tests/test_law_ai_workspace_ux.py tests/test_law_ai_staging.py tests/test_law_ocr_queue.py
```

Die Agententests verwenden **Fake-LLM-Modelle** und senden keine echten Daten; geprüft werden getrennte Modellrouten, JSON-Schemas, erfundene Belegstellen, Rollenkontrolle, Providerwechsel, Quelltext-Fingerabdruck und Nichtveröffentlichung. Die gesamte Portal-Suite und die vorhandenen OCR-Image-Smokes bleiben Merge-Gates. Zusätzlich prüft der UI-Workflow fünf JavaScript-Verhaltensfälle mit `node --test portal/tests/test_law_agent_review_client.js` (vom Repository-Stamm aus).

## Nicht Bestandteil dieses Slices

- Direkte multimodale OCR-Korrektur `law_ocr_vision` mit rechtssicherer Bildübermittlung.
- Dokumente über 120.000 Zeichen, adaptive oder parallele Kontextverteilung, juristische Synopsenprüfung und Verifikation rechtsverbindlicher Originalfassungen. Die neue Volltextanalyse ist für Texte innerhalb der genannten Obergrenze nutzbar, nicht für beliebig lange Anlagen.
- Automatische Rechtskraftprüfung oder KI-gesteuerte Veröffentlichung – **ausdrücklich nicht erlaubt**.
- Eigenständiger horizontal skalierter LLM-Prozess mit fortgeschrittenem Rate-/Kostenbudget.


### Erkannten Text, Gliederung und Prüfbefunde öffnen

Nach erfolgreicher OCR öffnet sich die Textbearbeitung mit dem erkannten Inhalt.
Unter „Import & Original“ ist der unveränderte OCR-Text zusätzlich direkt
lesbar. Ohne JavaScript führt der Link zur Textbearbeitung auf dieselbe Ansicht.
„Gliederung vorschlagen (ohne KI)“ prüft den aktuellen Editorinhalt lokal auf
klar erkennbare Teile und Einzelvorschriften, auch bei OCR-Zeilen ohne
Leerzeilen. Erst die bestätigte Anwendung setzt Markdown-Marker im Editor;
der übernommene Wortlaut muss weiter mit dem Original abgeglichen werden.

Die optionale KI prüft nach ausdrücklicher Freigabe den gespeicherten
Importtext. Ein fehlgeschlagener Gesamtauftrag zeigt nur Ergebnisse vollständig
abgeschlossener, geprüfter Agenten und kennzeichnet sie als Teilergebnisse.
Unvollständige Antworten sowie Ergebnisse einer anderen Textfassung werden
nicht angezeigt. Fehlgeschlagene Agenten lassen sich einzeln erneut starten.
Keine dieser Aktionen übernimmt oder veröffentlicht einen Rechtstext.
