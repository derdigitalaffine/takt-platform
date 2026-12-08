# TAKT Wissensmanagement

**Status:** Umsetzung in Phasen. Interviewentscheidungen 1–16 und empfohlene technische
Fortsetzung: [Epic #296](https://github.com/derdigitalaffine/takt-platform/issues/296).
Die P2-Redaktionsausbaustufe ergänzt den Grundbaustein. Die geplante Prozess- und KI-Suite ist weiterhin nicht vollständig umgesetzt.

## Aktivierung

Admin → Module → **Wissensmanagement** einschalten (Standard: aus).
Benutzerrechte separat zuweisen: \`knowledge_read\` (Lesen),
\`knowledge_edit\` (Entwürfe), \`knowledge_publish\` (zweite Freigabeperson),
\`knowledge_manage\` (Raum anlegen), \`knowledge_ai\` (für zukünftige
gesonderte KI-Freigaben; **aktuell kein automatischer Index**).
Auch mit KI-Modul aus funktionieren Räume, Artikel, Suche, Versionierung und Freigabe.

## Datenmodell und Autorisierung

\`knowledge_spaces\` referenziert eine bestehende Organisationseinheit oder
ist ohne Organisationsbindung zunächst nur für Admins/direkt Berechtigte sichtbar.
\`knowledge_articles\` enthält getrennte bearbeitbare Entwürfe und freigegebene
Inhalte. \`knowledge_grants\` bildet pro Raum oder Artikel direkte Nutzer-,
Gruppen- oder Organisationsregeln (allow/deny) ab. Verweigern gewinnt auch gegen
geerbte Erlaubnis; für nicht freigegebene Artikel reicht Lesen allein nicht aus.
Ein eingeschränkter Artikel ignoriert allgemeine Raumfreigaben, nicht aber
explizite Sperren. Nutzer benötigen zusätzlich das passende **globale** Fachrecht.
Administratoren können ACLs auch nach einem versehentlichen Entzug reparieren.

Org-Zugang folgt aktiver Mitgliedschaft bzw. dem fachlichen, vererbbaren
Organisationsrollen-Scope, **nicht** der generellen Einsicht in Benutzerprofile.
Die Berechtigung wird bei jeder Listen-/Detail-/Schreiboperation neu geprüft.
Der Modulgate sperrt auch bestehende Links nach Deaktivierung. Bereits gespeicherte
Inhalte bleiben dabei erhalten.

Im dritten Bauabschnitt erfolgt **delegierte Raumverwaltung**: Ein Nutzer mit
dem **globalen** Recht `knowledge_manage` und einer aktuellen, ausdrücklich
erteilten Raum-Verwaltungsfreigabe (oder als Raum-Eigentümer) darf den eigenen
Bereich verwalten. Die Fachadministration darf **ausschließlich Lesen und
Bearbeiten** für aktive Personen mit **direkter** Mitgliedschaft in genau dieser
Organisationseinheit freigeben, sperren oder zurücknehmen. Sie darf weder
Fachfreigaben, KI-Rechte noch andere Verwalter vergeben; auch keine
Gruppen-, Organisations- oder Artikelregeln ändern. Die zentrale Administration
behält die weitreichende Kontrolle und die Wiederherstellung nach Sperren.
Der Zugriff ist serverseitig abgesichert; bloße UI-Ausblendung reicht nie.

Die Rechtevorschau `/wissen/raum/<id>/verwaltung` erklärt die zum
Abfragezeitpunkt wirksamen Raumrechte für jeweils sichtbare Personen;
die verbindliche Entscheidung trifft immer dieselbe `knowledge.allowed()`-
Logik. Artikel können zusätzliche Sperren, Entwurfs- und Freigaberegeln haben.
Globale Benutzer- und Gruppenverzeichnisse dürfen delegierte Redakteure
nicht durchsuchen. Erweiterte Artikelrechte und eine artikelspezifische
Rechtevorschau bleiben der zentralen Administration bzw. einem Folgeausbau
vorbehalten.
Zugriffsentscheidungen dürfen niemals über bloße Navigationsausblendung erfolgen.

## Redaktionsprozess in P1

1. Berechtigte Person legt einen Raum und darin einen Artikel an.
2. Der Artikel startet als Entwurf. Änderungen erzeugen eine versionierte Momentaufnahme.
3. Die Redaktion reicht ihn zur Prüfung ein; Rückgabe zum Entwurf ist möglich.
4. Nur eine **andere** Person mit Veröffentlichungsrecht darf den geprüften
   Beitrag freigeben. Veröffentlichte Beiträge werden nicht direkt überschrieben: Ein separater,
   berechtigungsgeschützter Änderungsentwurf wird bearbeitet, verglichen und
   erst nach unabhängiger Freigabe zur neuen veröffentlichten Fassung.
5. Änderungen von Zugriffsrechten werden als metadatenbasierte Ereignisse protokolliert.
   Es gibt keinen öffentlichen Zugriff und keinen automatischen KI-Export.

## Sicherheitsgrenzen und noch offene Arbeiten

- **KI/RAG:** Wissensartikel werden *nicht* dem bisherigen globalen
  \`AIKnowledge\`-Index zugemischt. Zuerst muss eine Objekt-ACL-geprüfte,
  widerrufbare Quellenintegration mit Provider-/Index-Freigabe folgen (#299,
  #196, #219). Die bloße Anzeige von „KI-Freigabe“ ist **keine Indexierung**.
- **Prozessnotationen:** BPMN/CMMN/DMN/EPK und Prozessrekonstruktion sind
  geplante Ausbaustufen (#300, #301), noch keine Editoren.
- **Governance:** P2 enthält voneinander getrennte Änderungsentwürfe,
  revisionsbezogene Historie, einen Prüftermin und eingeschränkte fachliche
  Qualitätsstufen. Delegierte Rollen, konfigurierbare mehrstufige Freigaben,
  Erinnerungs-Worker, verknüpfte Dienstanweisungen/Umläufe und Wissenstransfer
  bleiben Aufgaben von #298 / #302.
- **Suche:** Das Modul durchsucht Titel und Markdown-Text ohne KI. Die ACL
  wird geprüft, bevor maximal 60 sichtbare Ergebnisse ausgegeben werden.
  Datenbank-Kandidaten werden in begrenzten Batches gelesen; Treffer aus
  nicht sichtbaren Räumen und Entwürfen verdrängen keine lesbaren Ergebnisse.
  Eine Einzelartikelfreigabe zeigt weder den Namen noch den Link eines
  nicht freigegebenen Raums. Für große Datenbestände bleiben Volltextindex
  und gegebenenfalls Hybrid-/Vektorsuche Folgearbeiten.
- **Betrieb:** Keine externen Text-/Embedding-Dienste oder automatischen
  Mitarbeiterinterviews. Vor einer Aktivierung solcher Funktionen sind
  Datenschutz, Personalvertretung, Dienstvereinbarung und Aufbewahrungsfristen
  gesondert zu prüfen.
- **Inhaltspflege:** Freigegebene Texte bleiben während einer Überarbeitung
  unverändert. Nach fachlicher Freigabe wird eine neue Fassung angelegt;
  frühere Versions-Snapshots bleiben erhalten. Einfache Prüfbestätigungen
  ändern nur geprüfte Metadaten. Löschen/Exportieren ist bewusst weiterhin
  nicht implementiert; Aufbewahrungsregeln und Backup-/Restore-Gates folgen.
- **Regelwerksverbindlichkeit:** Die Stufen „offiziell freigegeben“ und
  „verbindliche Regelung“ sind vorbereitet, bleiben in dieser Phase jedoch
  über das Wissensformular gesperrt. Es entsteht keine Dienstanweisung ohne
  einen gesonderten, zuständigen Regelwerksfreigabeprozess.


## Widerruf, Aufbewahrung und Löschfälle

- **Widerruf:** Die zuständige Raumverwaltung oder Administration entfernt
  die direkte Freigabe und prüft, ob die Person durch Gruppe, Organisation
  oder Eigentümerschaft weiter Zugriff hätte. Wenn Zugriff trotz Vererbung
  ausgeschlossen werden muss, setzt die zuständige Stelle eine ausdrückliche
  Lesesperre am passenden Raum oder Artikel. Die Sperre gilt für neue
  Anfragen, einschließlich Suche, Direktlinks und zugehöriger BPMN-Dateien;
  bereits bewusst heruntergeladene Kopien werden nicht zurückgerufen.
  Deaktivieren des Moduls entzieht den Zugriff, löscht aber keine Daten.
- **Was gespeichert wird:** Revisionshistorien enthalten notwendige
  Inhaltsfassungen. Der getrennte Auditpfad protokolliert Aktion, Zeitpunkt
  und Referenzen auf Verantwortliche und Objekte mit kurzen Metadaten,
  keine vollständigen Texte, Modell-Prompts oder Lesebewegungen. Ein
  normaler Leser sieht keine Entwurfs- oder Prüfungsfassungen im Verlauf.
- **Lösch- und Aufbewahrungsfall:** Das Basismodul bietet keinen allgemeinen
  Lösch- oder Massenexportdialog. Die betroffene Fachstelle klärt mit
  Datenschutz/Registratur die Berechtigung und Aufbewahrungsfristen und
  kann bis zur Klärung fachlich erforderlichen Zugriff entziehen. Ein
  späteres autorisiertes Löschverfahren muss Artikel und Fassungen,
  damit verbundene Änderungsentwürfe/Prozessartefakte sowie die nicht
  per Fremdschlüssel gekoppelten Zugriffsregeln berücksichtigen. Auditdaten
  sind separat auf notwendige, ggf. zu entpersonalisierende Nachweise
  zu begrenzen. Sicherungen folgen der lokalen Aufbewahrungsregel; bei
  Wiederherstellung muss der Widerruf vor erneuter Bereitstellung geprüft
  werden. Eine physische Löschung oder Wiederherstellungsprüfung wird
  vom Basismodul nicht behauptet.

## Tests

\`portal/tests/test_knowledge.py\` testet Modul-Deaktivierung, Organisations-
isolation, Entwurfsvertraulichkeit, expliziten Entzug, Vier-Augen-Freigabe,
Versionskonflikte und CSRF-Sperre. Der Gesamtportal-Testlauf muss ebenfalls grün
sein, bevor ein PR gemergt wird.


## P2 – sichere Redaktionsfortsetzung, Vorlagen und Wiedervorlagen

- **Dokumenteditor:** Der modulare, visuelle Blockeditor wird auf den
  vorhandenen Markdown-Feldern aufgebaut (Artikel, Prozessbeschreibungen und
  getrennte Änderungsentwürfe). Absätze, Überschriften, Aufzählungen,
  nummerierte Listen, Checklisten, Zitate, Hinweise, Links, Code und Tabellen
  werden als individuell bearbeitbare Blöcke dargestellt. Blöcke lassen
  sich anlegen, duplizieren, entfernen und per Pfeiltasten, Alt+Pfeil oder
  Drag-and-drop verschieben. Die zugängliche Markdown-Ansicht ist jederzeit
  verfügbar und bleibt ohne JavaScript vollständig bedienbar.
- **Datenhaltung und Sicherheit:** Der Blockeditor speichert weiterhin
  ausschließlich das vorhandene Feld `body_md` und benötigt keine
  Datenbankmigration, keinen KI-Provider und kein neues API.
  Bei jedem Wechsel in die visuelle Ansicht bleiben unveränderte Teile
  des Markdown-Quelltexts **bytegenau** erhalten, einschließlich fremder
  Erweiterungen, Codeblöcken und Leerzeilen. Komplexe Strukturen lassen sich
  als `Markdown-Original` editieren, nicht stillschweigend löschen. Eine
  bewusste Neuanordnung normalisiert lediglich die Leerzeilen zwischen
  den verschobenen Blöcken. Aufwändigere Rich-Text-Inlines bearbeitet man
  weiterhin in Markdown innerhalb des jeweiligen Inhaltsblocks.
- **Ausgabe:** Der serverseitige Markdown-Renderer lässt rohes HTML
  deaktiviert, rendert jetzt zusätzlich einfache Markdown-Tabellen.
  Der Client erzeugt keine ausführbaren HTML-Abschnitte und gestattet bei
  neuen Links nur HTTPS, HTTP, Mailto oder lokale Pfade. Die vorhandene
  Vorschau prüft CSRF, Rechte und Modulschalter weiterhin serverseitig.
- **Veröffentlichte Fassungen:** Die Tabelle `knowledge_amendments` hält
  pro Artikel den aktuellen Änderungsentwurf. `knowledge_amendment_revisions`
  enthält jede Entwurfs-/Statusänderung. Leser sehen weiterhin ausschließlich
  `knowledge_articles`; Änderungsentwürfe und Textvergleiche sind ausschließlich
  für jeweils berechtigte Bearbeiter/Freigebende erreichbar.
- **Freigabe:** Nur eine andere berechtigte Person als Entwurfsverfasser
  **und** letzte Bearbeitung darf den eingereichten Vorschlag freigeben.
  Versionsabgleich verhindert, dass ein veralteter Entwurf eine parallel
  publizierte Fassung überschreibt. Veröffentlichung erzeugt eine neue
  `knowledge_revisions`-Momentaufnahme und behält vorherige Fassungen.
- **Wissensqualität:** `authority`, `review_due_on`, `last_reviewed_at`
  und `published_at` werden mit einer idempotenten, additiven Migration
  nachgerüstet. Prüfrechte gelten je Objekt. Für neu veröffentlichte Artikel
  wird ein Standard-Prüftermin ein Jahr später vorgeschlagen. Ein berechtigter,
  unabhängiger Prüfer kann Stufe und Termin später erneut bestätigen.
  Verbindliche Dienstanweisungen werden dadurch nicht eigenmächtig erlassen.
- **Datenfluss:** Aus Wissensartikeln erfolgt weiterhin **keine** automatische
  Übernahme in KI-/RAG-Indizes, kein externer API-Aufruf, keine Mitarbeiteransprache.
- **Abgrenzung:** Der visuelle Blockeditor ist ein blockbasierter,
  Markdown-kompatibler Editor, aber kein freies HTML-/Layout-Canvas und
  keine Rich-Text-WYSIWYG-Oberfläche für alle möglichen Plugins.
  Automatisierte Erinnerungen, mehrstufige fachliche Freigaben und
  Quellverknüpfungen bleiben spätere Aufgaben von #298.


## P2 – delegierte Fachredaktion und Prüfungsübersicht

- Der Wissensraum zeigt einen **Rechte verwalten**-Einstieg nur bei
  berechtigtem Managementzugriff. Statt numerischer Personen-IDs gibt es
  eine Suche und Auswahlliste mit maximal 120 Treffern pro Suchlauf,
  auf direkte Mitglieder des Fachbereichs begrenzt.
- Ein zweites, getrenntes Verfahren ermöglicht Admins die Vergabe an
  Gruppen und andere Organisationseinheiten. Die entsprechenden globalen
  Rechte bleiben zusätzlich erforderlich.
- `/wissen/pruefungen` stellt berechtigten Personen mit
  `knowledge_publish` eine **aktuell ACL-geprüfte** Übersicht zur
  Verfügung: neue Beiträge in Prüfung, Änderungsentwürfe, fällige und
  innerhalb von 30 Tagen anstehende Reviews. Beiträge, die die
  prüfende Person selbst fachlich verfasst hat, werden nicht als
  freigebbar angeboten.
- Keine automatischen E-Mails oder Intervieweinladungen; Reminder-
  Automatisierung ist ein **separater späterer Schritt**. Keine
  personenbezogenen Leistungskennzahlen.
- **Tests:** Organisationsisolierung, Rechteentzugswirkung, verbotene
  delegierte Rechteausweitung, CSRF, Review-Filter und Modulabschaltung.


## Browser- und JavaScript-Prüfungen des Blockeditors

- `portal/tests/test_knowledge_blocks_client.js`: verlustfreie
  Roundtrips inklusive CRLF, Codefences, Spezialsyntax, Roh-HTML,
  sichere Linkziele, Checklisten, Tabellenänderungen und Neuordnung.
- `portal/tests/browser/knowledge_blocks_smoke.py`: echte Bedienung
  im Chromium (Moduswechsel, editierbare Blöcke, Tabelle, Checkliste,
  Tastaturverschiebung, sichere Formularübertragung, Verweigerung
  gefährlicher Links und mobile Bildschirmbreite).
- `portal/tests/test_knowledge.py`: Markdown-Tabellenausgabe und
  Schutz vor untrusted HTML, zusätzlich alle bisherigen serverseitigen
  Autorisierungs-, CSRF-, Versions- und Vier-Augen-Tests.
- Auslösung im CI-Job `tasks-browser` zusätzlich zu allen bisherigen
  Tests. Ein PR darf bei Fehlern nicht gemergt werden.

## Fällige Prüfungen und laufende Überarbeitungen

Die Prüfungsübersicht zeigt Wiedervorlagen bis einschließlich 30 Tage im
Voraus. Überfällige Termine stehen zuerst. TAKT verwendet den lokalen
Portal-Kalendertag und kennzeichnet heute fällige Beiträge gesondert. Die
Seitengröße wird erst nach der Rechteprüfung angewendet. Auch ältere Beiträge
mit einem fälligen Termin bleiben dadurch auffindbar.

Bei einer Prüfbestätigung kann die prüfende Person einen neuen Termin ab heute
setzen oder das Datumsfeld leeren, um die Wiedervorlage zu entfernen. Eine
Bestätigung ändert nur die Qualitäts- und Terminmetadaten der aktuellen
Fassung. Ein laufender Änderungsentwurf auf dieser Fassung kann weiter
bearbeitet und nach der Vier-Augen-Prüfung veröffentlicht werden.

Für die Freigabe verwenden Prüfungsübersicht, Artikelseite und Statuswechsel
dieselben Regeln zu Zugriffsrechten und Mitwirkung an der Fassung.
Parallele Änderungen an derselben Version führen zu einem Konflikt mit
Aufforderung zum Neuladen. Die Übersicht arbeitet ohne Versand oder KI.

## Prozessinterviews

Unter **Wissen → Prozessinterviews** oder direkt im Wissensraum kannst du einen
Ablauf im Gespräch dokumentieren. Du brauchst Bearbeitungsrechte im Zielraum.
Das Interview fragt nach Auslöser, Prozessverantwortung, Ergebnis und Ausnahmen.
Für jeden Schritt werden Tätigkeit, Ausführung, fachliche Zuständigkeit,
Freigabe und Übergabe getrennt erfasst. Unbekannte Antworten lassen sich
offenlassen und später erneut aufrufen. Die Vorschau nennt diese Lücken gezielt.

Das geführte Interview funktioniert ohne KI. Für die zusätzliche Auswertung
freier Antworten muss ein Admin unter **Administration → KI & Sprachmodelle →
Aufgabenprofile** das Profil **Wissen · Prozessinterviews** ausdrücklich einem
Provider zuweisen. Außerdem müssen das KI-Modul und der KI-Chat verfügbar
sein und die Person die KI-Berechtigung im gewählten Wissensraum haben. Es
gibt keinen automatischen Rückgriff auf das allgemeine Chatprofil.

Mit **KI-Interview starten** wählst du den KI-Modus; **Antwort mit KI auswerten**
speichert belegte Angaben und lässt das Modell die nächste offene Frage
formulieren. **Antwort speichern und weiter** bleibt im geführten Modus ohne
KI. **Ohne Antwort weiter** markiert diesen Punkt als Lücke. Bereits
gespeicherte Antworten bleiben beim Verlassen des Interviews erhalten.
Bei widersprüchlichen Angaben fragt TAKT nach und übernimmt keine der beiden
als bestätigt, bis du dich entschieden hast. Ungeklärte Widersprüche bleiben
als Lücken sichtbar. Bei einem Ausfall kannst du ohne KI weiterarbeiten.

Für **Gemma 4 Thinking** weise dem Aufgabenprofil beispielsweise ein
`gemma4:e4b`-Modell in Ollama oder ein `google/gemma-4-…-it`-Modell in vLLM
zu. TAKT fordert für erkannte Gemma-4-Modellnamen `reasoning_effort: low` an
und reserviert ein höheres Ausgabebudget. Bei einem selbst gewählten Alias
ohne „gemma4“/„gemma-4“ aktiviere Thinking am Provider. Die Antwort muss als
JSON im finalen Text vorliegen; Denktext wird nicht als Interviewantwort
angezeigt oder gespeichert. Siehe [Gemma Thinking](https://gemma.ai/get-started/capabilities/thinking/),
[Ollama OpenAI-Kompatibilität](https://docs.ollama.com/api/openai-compatibility)
und [vLLM Gemma 4](https://docs.vllm.ai/projects/recipes/en/stable/Google/Gemma4.html).

An den konfigurierten Provider gehen der Prozesstitel, der aktuelle Beitrag
und bereits bestätigte Ausschnitte zum Prozessrahmen und aktuellen Schritt.
Wenn du die Positionsangaben ausdrücklich einbeziehst, kommen die in TAKT
hinterlegte eigene Stellenbezeichnung, Hauptzuordnung und scoped Rollen im
Zielbereich hinzu. Das sind Hinweise für Rückfragen, keine Prozessbelege
oder neuen Rechte. Andere Artikel, Profilfelder und vollständige
Gesprächsprotokolle werden nicht übermittelt. Nur wörtlich belegte Ausschnitte
können Felder füllen. Die Schaltflächen ohne KI senden nichts an den Provider.

Das laufende Interview ist privat. Unter **Ablauf prüfen und übernehmen**
kannst du die Textfassung und das Diagramm ansehen oder eine BPMN-Datei
herunterladen. Das allein ändert keine Wissensbeiträge. Erst
**Unveröffentlichten Entwurf anlegen** erstellt eine reguläre
Prozessbeschreibung im Zielraum und schließt das Interview ab; die
vorläufigen Interviewnotizen werden dabei geleert. Fehlende Angaben müssen ausdrücklich
als Lücken übernommen werden. Bearbeitung, fachliche Prüfung und unabhängige
Freigabe laufen anschließend über den bestehenden Wissensprozess. Genannte
Rollen sind Interviewangaben, keine Änderungen am Organigramm oder an
Berechtigungen.


### BPMN-2.0-Modell

Aus den im Interview belegten Schritten erzeugt TAKT eine nicht ausführbare
BPMN-2.0-Datei mit Diagrammlayout und Verantwortlichkeitsbahnen anhand der
erfassten ausführenden Rollen. Hinweise auf Ausnahmen und offene Angaben
bleiben sichtbar; es werden keine Verzweigungen hinzuerfunden. Das Diagramm ist direkt im privaten Interview sowie am gespeicherten
Entwurf sichtbar. An beiden Stellen ist die BPMN-Datei herunterladbar. Der Download übernimmt dessen Zugriffsrechte. Ändert sich
der fachliche Inhalt des Artikels später, wird das alte Modell nicht mehr als
aktuelle Fassung angeboten.


### Verzweigungen und KI-Status

Zeigt das Interview **KI-Interviewer nicht verfügbar**, steht der konkrete
Grund direkt am Einstieg: deaktiviertes KI-Modul, fehlende Kontoberechtigung,
fehlende KI-Freigabe im Wissensraum oder eine unvollständige Modellzuweisung.
Ein Chat-Standardmodell allein aktiviert keine vertraulichen Interviews.
Administratoren können von dort zur passenden Konfiguration wechseln.

Unter **Entscheidungen und alternative Wege** lassen sich nach einem
bestätigten Schritt zwei benannte Ausgänge mit festen Zielen hinterlegen.
BPMN zeigt daraus exklusive Entscheidungen mit beschrifteten Pfaden. Ein
Ausgang kann zurück zu einer Prüfung oder direkt zum Prozessende führen.
Für Folgeschritte ohne Entscheidung lässt sich der Weg ebenfalls explizit
festlegen, etwa damit ein erfolgreicher Zweig nicht in die Nachforderung
weiterläuft. KI-Hinweise ergänzen keine Pfade ohne Bestätigung. Nicht
erreichbare Schritte und Pfade ohne Weg zum Ende erscheinen als offene
Prüfpunkte. Das Modell ist Dokumentation und wird nicht automatisch ausgeführt.

### Wenn die KI-Auswertung abbricht

Das Interview zeigt die konkrete Fehlerklasse (zum Beispiel Zeitlimit,
Anfragelimit, Modellpfad oder Zugriff verweigert). Anbieterantworten,
Zugangsdaten und interne Details werden dabei nicht angezeigt. Eine nicht
übernommene Antwort bleibt im Eingabefeld und wird nicht als Interviewbeleg
gespeichert. Du kannst dieselbe Auswertung erneut versuchen oder bis zu
500 Zeichen für die aktuelle Frage ohne KI speichern.

Lehnt die OpenAI-kompatible Schnittstelle `reasoning_effort` ausdrücklich ab,
versucht TAKT genau einen weiteren Aufruf desselben freigegebenen Modells
ohne diese Vorgabe. Ein Anbieter- oder Modellwechsel passiert nicht automatisch.
Bei abgebrochener Gemma-Ausgabe kann TAKT einmal mit mehr Ausgabetokens
nachfragen. Beide Versuche teilen sich das Zeitfenster des Interviews; beim
Gemma-Interview sind maximal 120 Sekunden möglich und kürzere konfigurierte
Provider-Timeouts bleiben wirksam.
