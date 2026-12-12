# Rechtstexte & Ortsrecht

**TAKT-Benutzeranleitung · aktualisiert: Dezember 2026**

[← Alle Anleitungen](../../BENUTZERHANDBUCH.md) · [Grundlagen & Anmeldung](../grundlagen.md) · [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Wozu?** Ortsrecht finden, lesen und berechtigte Satzungen veröffentlichen.
>
> **Für wen?** Bürgerinnen und Bürger für veröffentlichte Texte; berechtigte Redaktion für Pflege und Freigaben.

**Im Portal öffnen:** **Wissen & Dokumente → Ortsrecht** (`/recht`) zum Lesen. Berechtigte Redaktionen öffnen **Rechtstexte pflegen** (`/laws`) und dort bei Bedarf den **Ortsrecht-Assistenten**.

![Redaktionelle Rechtstextverwaltung mit den Einstiegen Ortsrecht-Assistent, Dateien hochladen und Neuer Rechtstext](../bilder/wissen-signage/rechtstexte-redaktion.webp)

*Fiktiver, nicht veröffentlichter Mustertext im TAKT-Testportal. Redaktion und öffentliche Leseansicht sind getrennt.*

## Schnellstart: Eine Fassung finden oder einen Entwurf anlegen

- **Lesen:** Unter **Ortsrecht** nach Titel, Stichwort oder Vorschrift suchen; die gewünschte Fassung öffnen und den Stand sowie den Geltungsbereich prüfen. Entwürfe sind keine veröffentlichte Rechtsgrundlage.
- **Vorschrift direkt öffnen:** Im geöffneten Rechtstext kannst du eine genaue Nummer wie `§ 5`, `Art. 2` oder `3.2` eingeben. Der Sprung bleibt in der angezeigten Fassung und funktioniert ohne JavaScript. Bei mehreren Treffern wähle den richtigen Eintrag im Inhaltsverzeichnis.
- **Redigieren:** In der Verwaltung **Neuer Rechtstext** für einen manuellen Entwurf wählen oder einen vorhandenen Eintrag öffnen. Bei einem importierten Original den **Ortsrecht-Assistenten** nutzen. Veröffentlichung und Beginn der Geltung sind getrennt zu prüfen.

## Satzungen mit dem Ortsrecht-Assistenten vorbereiten

![Ortsrecht-Assistent mit ausgewähltem Bereich Import & Original und dem geschützten Dokumentenimport](../bilder/wissen-signage/rechtstexte-assistent.webp)

*Der Import gehört zum geschützten Redaktionsbereich. Er veröffentlicht nichts automatisch.*

1. Wähle unter **Rechtstexte pflegen** den Einstieg **Ortsrecht-Assistent**. Importiere PDF, Word, Bild, Markdown oder Text; bei Bedarf starte die lokale Texterkennung (OCR). Die Originaldatei bleibt unverändert.
2. Prüfe den erkannten Text. Im Bereich **KI-Agenten** stehen – sofern freigeschaltet – Gliederung, Stammdaten und Texttreue zur Verfügung. Du kannst einen Agenten einzeln oder alle gemeinsam ausführen.
3. Wähle **Schnellcheck** (lange Texte in Auszügen) oder **Gesamter Text** (abschnittsweise Übermittlung innerhalb des Zeichenlimits). Kontrolliere Modell, Empfänger und mögliche zusätzliche Anfragen und bestätige erst dann die Übermittlung.
4. Öffne die Ergebnisse. Jeder Agent weist seine eigene Textabdeckung aus; widersprüchliche Stammdaten erfordern manuelle Klärung. Kritische Befunde sind priorisiert und lassen sich durchsuchen und filtern. Die KI schlägt Ausfertigung, Inkrafttreten und Außerkrafttreten nur vor, wenn das Datum im Zitat direkt dem passenden Ereignis zugeordnet ist. Das gilt auch für ausgeschriebene Daten wie „1. März 2026“. Relative Fristen werden nicht in ein Datum umgerechnet. Bedingte Termine erscheinen nicht als feste Stammdaten, auch wenn die Bedingung vor der Datumsstelle oder im vorherigen Textabschnitt steht. Nachgestellte Einschränkungen wie „aber nur …“, „(voraussichtlich)“ oder „– vorbehaltlich …“ gelten ebenfalls nicht als feste Stammdaten. Fristen für Anträge oder Befristungen einzelner Genehmigungen werden nicht als Geltungszeitraum des gesamten Rechtstexts vorgeschlagen. Fehlende Datumsangaben bitte am Original prüfen.
5. Über die Fundstellenmarkierung gelangst du direkt zum Text im eingeblendeten Editor; mit dem Rücksprung kehrst du zum Befund zurück. Bereits bearbeitete Stammdaten werden nicht ohne zusätzliche Bestätigung ersetzt. Mehrdeutige Fundstellen sind manuell zu prüfen. Bei eindeutig zugeordneten Zitaten aus seitenweise erkannten PDFs siehst du die **Dateiseite** des Originals (gezählt ab 1, unabhängig von der gedruckten Seitenzahl). Über **Original herunterladen** kannst du sie in deiner PDF-Ansicht prüfen. Ältere Importe und Konvertierungen ohne nachgewiesene Seitenzuordnung zeigen nur die Textposition. Bei der KI-Gliederung zählt die eigenständige Überschriftenzeile, nicht ihre Erwähnung im Fließtext. Gibt es dieselbe Überschriftenzeile mehrfach, wird keine PDF-Seite zugeordnet. Ein erkanntes Inhaltsverzeichnis bleibt unverändert. Auch durch OCR getrennte Punktreihen vor Seitenzahlen werden als Navigation behandelt, nicht als Vorschrift. Unterscheidet sich die erste Überschrift von ihrem Kurztext im Inhaltsverzeichnis, helfen die übereinstimmende Vorschriftsnummer und ein folgender nummerierter Absatz, den Beginn des Regelungstexts zu erkennen.
   Gliederungsvorschläge beziehen sich auf vollständige Überschriftszeilen. Ein Verweis im Fließtext ist keine zweite Überschrift. Mehrfach vorhandene Überschriftszeilen bitte weiterhin manuell zuordnen.
6. In der **Prüfhistorie** findest du die letzten 30 Aufträge einschließlich Einzelprüfungen, Abbrüchen und Modellzuweisung. Ergebnisse einer veränderten Quellfassung stehen nicht zur Übernahme bereit.
7. Vergleiche Titel, Daten, Wortlaut und Gliederung mit der Originaldatei. Prüfe den Markdown-Text und bestätige die Übernahme als **unveröffentlichten Entwurf**. Die Veröffentlichung erfolgt anschließend separat in der Rechtstextverwaltung.

**Wenn OCR fehlschlägt:** Ist die OCR-Ausgabe beschädigt oder passt sie nicht zum Original, übernimmt TAKT sie nicht. Das Original und bereits vorhandener Entwurfstext bleiben erreichbar. Unter **Import & Original** kannst du die lokale Erkennung erneut starten oder im Texteditor ohne OCR weiterarbeiten.

**Grenzen:** Ein KI-Befund ist keine juristische Prüfung oder amtliche Richtigkeitsbestätigung. Selbst eine vollständige Textübermittlung beweist nicht, dass die KI alle Fehler erkannt hat. Browseränderungen sind bis zur Übernahme nicht dauerhaft gespeichert. Die KI erhält nur den importierten Textvorschlag, nicht das Original als Binärdatei oder deine ungespeicherten Bearbeitungen.

[Technische Dokumentation und administrative Modellzuweisung](../../../portal/docs/law-ai-agents.md).

## Ausführliche Bedienung

Die folgenden ausführlicheren Arbeitsschritte stammen aus dem bisherigen Handbuch und wurden passend zu diesem Modul zusammengestellt.

## Rechtstexte (Ortsrecht online)

Das Modul unterstützt außerdem **interne Dienstanweisungen** für angemeldete Personen. Interne Texte bleiben aus der öffentlichen Suche, Einbettung und öffentlichen Downloads ausgeschlossen und lassen sich in internen Umläufen verknüpfen. Details: [Interne Rechtstexte](../../../portal/docs/internal-laws.md).

**Lesen – für alle, ohne Anmeldung:** über den Link **Rechtstexte** oben auf jeder Portalseite (Adresse `/recht`).

- Die Startseite trennt einen kompakten **Körperschaftsbaum** von der Ergebnisliste. Zweige können einzeln oder gemeinsam ein-/ausgeklappt und nach Namen gesucht werden. Auf dem Handy öffnet die Körperschaftsauswahl als einklappbarer Bereich. Die Zahl an einer Ebene zählt nur unmittelbar dort zugeordnete Texte unter den aktuellen Filtern, keine untergeordneten Ebenen. **Unterebenen einbeziehen** ist für die Ergebnisliste standardmäßig eingeschaltet und kann abgeschaltet werden.
- **Ansicht:** Standard ist die kompakte Tabelle mit umbrechenden Titeln, Körperschaft, Art, Gültigkeit und Aktionen. Alternativ steht eine Blockansicht zur Verfügung. Ansicht und aufgeklappte Zweige werden im Browser gemerkt.
- **Suchen:** Suchbegriffe eingeben; TAKT durchsucht Titel, Überschriften und Text. Eine einzelne Vorschrift lässt sich direkt suchen („§ 3 Hauptsatzung“). Mit „§ 3 Abs. 2 Hauptsatzung“ oder „Art. 4 Absatz 1“ findest du einen tatsächlich als solchen gegliederten Absatz. In der Trefferliste steht sein Textausschnitt; der Link öffnet die ganze Vorschrift. Ist der gesuchte Absatz nicht vorhanden oder nicht als Absatz erkannt, wird kein anderer angezeigt.
- **Volltext** zeigt den ganzen Text in gewohnter Gesetzesform (zentrierte Paragrafenüberschriften, nummerierte Absätze). Links steht die **Inhaltsübersicht** als Baum (Teile und Abschnitte auf-/zuklappbar, Filterfeld); beim Scrollen ist der aktuelle Paragraf markiert.
- **Einzelne Abschnitte** zeigt einen Paragrafen bzw. Abschnitt für sich, mit Vor/Zurück-Blättern.
- Fährt man über eine Paragrafenüberschrift, erscheinen Knöpfe für **„einzeln anzeigen“** und **„Link kopieren“** (z. B. `…/recht/hauptsatzung/p3` für § 3 – ideal für Mails und Bescheide).
- **Zu einem Paragrafen springen:** Nummer ins Feld „§“ tippen (z. B. `5`, `5a` oder `Art 3`); bei Verträgen und Regeln heißt das Feld „Nr.“ (z. B. `3`, `3.2` oder `Ziffer 4`).
- **Schriftgröße** mit A− / A+ (wird im Browser gemerkt). Auf dem Handy lässt sich die Inhaltsübersicht ein- und ausblenden.
- **Verweise**, die die Verwaltung gesetzt hat, sind verlinkt; beim Zeigen (oder ersten Antippen) erscheint eine **Vorschau** des Paragrafen.
- **Fassungen und Stichtag:** Über „Fassungen“ lassen sich frühere Fassungen öffnen und mit **Änderungen vergleichen** gegenüberstellen. **Fassung am Stichtag** funktioniert auch ohne JavaScript. Der dokumentierte Beginn zählt zum Zeitraum, „außer Kraft ab“ nicht. Bei fehlender oder nicht eindeutiger Fassung zeigt TAKT keinen Ersatztext. Das ist keine Aussage darüber, ob die Regelung tatsächlich galt. Über **Lesefassung ohne Stichtag öffnen** kannst du den zuletzt hinterlegten Text bewusst separat aufrufen.
- **Stichtagsfragen im KI-Chat:** Bei einer Frage mit Datum berücksichtigt TAKT nur eindeutig datierbare und für dich freigegebene Ortsrechtsfassungen. Ein ungültiges Datum, eine Geltungslücke oder überlappende Fassungen liefern für das betroffene Werk keinen Ersatztext. Prüfe die Fundstelle im Ortsrecht; eine Antwort ohne solche Quelle bestätigt keine Geltung.
- **Archivfassung teilen:** Die eigene Adresse und der Markdown-Download bleiben bei der gewählten Fassung. Fehlende historische Stammdaten werden nicht aus dem aktuellen Text ergänzt; heutige Anträge und Anlagen werden nicht als historische Nachweise angezeigt. Die Volltextsuche steht für Archivfassungen noch nicht zur Verfügung. Beim Zitieren auch Fassung und Abschnitt prüfen.
- **Gültigkeit:** Standardmäßig erscheinen aktuell geltende Texte. Über den Filter können alle, nur außer Kraft getretene oder nur zukünftig geltende Texte angezeigt werden.
- **Suche:** Filter nach Art (Satzung, Gesetz …) und Ebene; bei Tippfehlern („Hundsteuer“) sucht das Portal automatisch nach dem ähnlichsten Wort; beim Tippen erscheinen Vorschläge (Titel und Paragrafen wie „§ 4 HStS“).
- **Quellen und Anlagen:** Der Hinweis im Lesekopf trennt bereitgestellte Dateien von der amtlichen Bekanntmachung. Bei sichtbaren PDFs führt **Zu den hinterlegten Anlagen** direkt zur Liste unter dem Text, auch ohne JavaScript. Archivfassungen verlinken keine Anlagen des heutigen Stands. Zugehörige Online-Anträge stehen separat unter dem Text.
- **Drucken / PDF** liefert eine saubere Druckfassung ohne Menüs (im Druckdialog „Als PDF speichern“); der Pfeil lädt den Text als Markdown herunter.

**Pflegen – mit dem Recht „Rechtstexte“:** Menü **Rechtstexte › Rechtstexte pflegen**.

1. **Neuer Rechtstext**: Titel (oder leer lassen und den Text mit `# Titel` beginnen), Abkürzung, Art, **Ebene** (z. B. „Ortsgemeinde Katzweiler“), Stand/Fassung, Daten.
2. Text einfügen oder **Datei laden** – **Word (.docx)**, **PDF** (mit Textebene), Markdown oder Text. Bei Word werden Überschriften-Formatvorlagen zu Gliederungsebenen. Die Werkzeugleiste fügt Abschnitt, **Paragraf mit fortlaufender Nummer** und Absatz ein. Gliedern Sie so:

   ```
   # Hauptsatzung der Ortsgemeinde Musterdorf
   Der Gemeinderat hat … beschlossen:          ← Eingangsformel

   ## Erster Abschnitt – Allgemeines            ← Gliederung (##, ###, …)
   ### § 1 Name                                  ← Paragraf mit Überschrift
   (1) Erster Absatz …                           ← nummerierte Absätze
   (2) Zweiter Absatz …
   ```

   Ohne `#` erkennt das Portal Zeilen wie „§ 1 Name“, „Artikel 2“ oder „Zweiter Abschnitt“ selbst. Texte ohne § (Verträge, Hausordnungen) gliedern Sie mit ihrer eigenen Zählung – „## 3. Haftung“, „### 3.2 Schäden“ oder „### Ziffer 3 Haftung“; die tiefste Stufe wird automatisch wie ein Paragraf behandelt (Feld **Unterste Ebene** zum Festlegen), Verweise darauf schreiben Sie als `[[Ziffer 3]]` oder `[[3.2]]`.
3. Die **geteilte Ansicht** zeigt neben dem Text sofort die Vorschau, rechts die erkannte Gliederung mit **Hinweisen** (z. B. „Nach § 4 folgt § 6“, doppelte Nummern, leere Paragrafen).
4. **Öffentlich sichtbar** einschalten, wenn der Text erscheinen soll; sonst bleibt er ein Entwurf, den nur Bearbeiter:innen sehen.
5. Ändert eine Änderungssatzung den Text, beim Speichern **„Als neue Fassung speichern“** ankreuzen und „In Kraft seit“ anpassen – die bisherige Fassung bleibt öffentlich abrufbar. Ohne Haken gilt die Änderung als Korrektur.
6. **Neue Fassung vorbereiten:** Text und Datum des Inkrafttretens eintragen – am Stichtag übernimmt das Portal die Fassung automatisch.
7. **Anlagen** (PDF) laden Sie rechts auf der Bearbeitungsseite hoch.

**Rechtstexte in Formularen und Anträgen:** In Beschreibungen und Hinweistexten verlinkt `[[HStS § 4]]` (Abkürzung oder Adresse des Rechtstexts, optional mit Paragraf) den Paragrafen mit Vorschau. Bei Online-Anträgen wählen Sie im Reiter **Antrag › Rechtsgrundlage** Rechtstexte und Paragrafen aus; sie erscheinen im Antragskatalog und oben im Formular – und der Rechtstext zeigt umgekehrt den Antrag.
**Speichern:** Oben und unten stehen **Speichern** (im Editor bleiben) und **Speichern und schließen** (zur gefilterten Pflegeliste zurückkehren). Das gilt auch für vorbereitete Fassungen. Auf dem Handy bleibt die untere Speicherleiste erreichbar. **Themen** werden als gut getrennte, vollständig anklickbare Checkboxkarten mit Suche und Übersicht der Auswahl dargestellt; freie Themen bleiben möglich.

**Fassungsvergleich:** Angeboten werden nur ausdrücklich angelegte Fassungen und der aktuelle Stand. Automatische Sicherungen einzelner Speichervorgänge bleiben im Editor zur Wiederherstellung verfügbar. Standardmäßig zeigt der Vergleich nur geänderte Abschnitte; unveränderte lassen sich zuschalten. Eine Volltextsuche durchsucht beide Vergleichsstände und zeigt passende unveränderte Abschnitte ebenfalls an. Auf kleinen Bildschirmen stehen die vollständigen alten und neuen Inhalte untereinander.

**In die Homepage einbinden:** **Link & Einbinden** erzeugt den öffentlichen Link und den Code für einen Rahmen (iframe) – für alle Texte, eine Ebene (z. B. nur Ihre Ortsgemeinde) oder einen einzelnen Text, mit Vorschau. Den Code fügt die Webredaktion im CMS als HTML-Baustein ein.

Viele Texte auf einmal: **Dateien hochladen**, Ebene und Art wählen, mehrere Dateien markieren. Unter **Ebenen** legen Sie neue Ebenen an (z. B. einen Zweckverband), benennen um, verschieben und sortieren sie.

---

## Hilfe, Rechte und weiterführende Informationen

- [Allgemeine Bedienung, Sicherheit und Problemlösung](../grundlagen.md)
- [Übersicht aller Module](../../BENUTZERHANDBUCH.md)
- Für administrative Einstellungen: [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Hinweis:** Alle Funktionen hängen von den aktivierten Modulen, deiner Rolle und den einzelnen Freigaben ab. Für externe Gäste gelten nur die ausdrücklich angebotenen Zugangswege.

## Kurz erklärt

Du suchst eine Satzung oder andere Rechtsgrundlage?

1. **Rechtstexte & Ortsrecht** öffnen.
2. Nach Thema oder Titel suchen.
3. Das passende Dokument öffnen.
4. Fassung, Datum und Geltungsbereich prüfen.
5. Nur die tatsächlich geltende Version für deine Arbeit verwenden.

**Für Berechtigte:** Neue Fassungen erst nach den vorgesehenen Prüf- und Veröffentlichungsschritten freigeben.

**Merksatz:** Gefunden heißt nicht automatisch aktuell.
