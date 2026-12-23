# TAKT – die modulare Verwaltungsplattform für Kommunen

**Digitale Zusammenarbeit, Verwaltungsprozesse und Bürgerservice in einer gemeinsamen, selbst gehosteten Plattform.**

TAKT bündelt kommunale Fach- und Querschnittsaufgaben, die häufig über einzelne Anwendungen, E-Mail, Tabellen und Papier abgewickelt werden. Ein gemeinsames Benutzer- und Organisationsmodell verbindet Aufgaben, Vorgänge, Dokumente, Termine, Wissen und öffentliche Angebote. Die Verwaltung entscheidet, welche Module sie aktiviert, welche Personen Zugriff erhalten und welche externen Dienste sie einbindet.

Entwickelt und herausgegeben von der **Verbandsgemeinde Otterbach-Otterberg** in Rheinland-Pfalz, als freie Software unter der [MIT-Lizenz](LICENSE) für Verbandsgemeinden, Städte, Gemeinden, Landkreise, Zweckverbände und andere öffentliche Einrichtungen. TAKT ist aus einer Videokonferenzlösung hervorgegangen; Videokonferenzen sind heute ein Teilbereich der Plattform, nicht ihr Hauptzweck.

> **Entwicklungsfokus 2027 Q1: Produktreife vor Funktionswachstum.** Siehe [übergreifenden Fahrplan](ROADMAP.md) und [Konsolidierungs-Epic #734](https://github.com/derdigitalaffine/takt-platform/issues/734). Vorhandene Funktionen sind keine pauschale Produktivfreigabe; neue Module werden bis zur dokumentierten Freigabeentscheidung zurückgestellt.

## Auf einen Blick

| Arbeitsbereich | Beispiele |
|---|---|
| Zusammenarbeit und Arbeitsplatz | Aufgaben, Boards, interne Anliegen, Umläufe, Sammelmappen, Aushänge, Wissensmanagement |
| Digitale Verwaltungsverfahren | Formulare, Online-Anträge, Zuständigkeiten, Workflows, Nachforderungen, Bescheidentwürfe, DMS, Zahlungen |
| Termine und Ressourcen | Kalender, Terminfindung, Terminbuchung, Raumvermietung, interne Ressourcen, Seminare und Lehrgänge |
| Personal und Organisation | Urlaub, Abwesenheit und Vertretung, Krankmeldungen, digitales Verbandbuch, Personalratswahl, Organisationshierarchie |
| Bürgerservice und Beteiligung | Öffentliche Formulare, Buchungsseiten, Umfragen und Abstimmungen, Kurzlinks, QR-Codes, digitale Wegweiser |
| Wissen, Recht und Geoinformation | Ortsrecht und interne Regelwerke, Fassungen, OCR- und KI-Redaktionsassistent, Kartenbrowser und GIS-Dienste |
| KI und Kommunikation | TAKT Agent mit freigegebenen Wissensquellen und bestätigungspflichtigen Aktionen; Jitsi-Besprechungen und optionale Transkription |

**Gemeinsame Grundlage:** modulare Freischaltung, Rechte und Gruppen, Organisationszuordnungen, persönliche Navigation, Zwei-Faktor-Anmeldung, OIDC, Benachrichtigungen, Branding und Datenhaltung auf der eigenen Infrastruktur. Die Produktbezeichnung, der Name der Organisation, Farben und Logo lassen sich unter Design & Branding anpassen. Neue Installationen verwenden standardmäßig die Produktbezeichnung TAKT. Bestehende individuelle Branding-Einstellungen bleiben unverändert.

TAKT ist keine pauschal zertifizierte E-Akte, kein Ersatz für sämtliche Fachverfahren und keine automatische Rechtsprüfung. Die Eignung eines Moduls für verbindliche Verwaltungsabläufe, Aufbewahrung, Datenschutz und rechtliche Anforderungen ist vor dem produktiven Einsatz fachlich zu prüfen. Konfigurierte KI-, Karten-, Zahlungs-, Mail- und Transkriptionsdienste können externe Datenverarbeitung erfordern.

## Einstieg

- [Installation und Betrieb](#installation-in-11-schritten) – Docker Compose und Einrichtungsassistent.
- [Benutzerhandbuch](docs/BENUTZERHANDBUCH.md) – Einstieg nach Arbeitsaufgaben und Modulen.
- [Admin-Handbuch](docs/ADMIN-HANDBUCH.md) – Einrichtung, Berechtigungen, Betrieb und Sicherung.
- [Ortsrecht-Assistent](docs/handbuch/module/rechtstexte.md) · [TAKT Agent](docs/handbuch/module/takt-agent.md) · [Entwicklung](#entwicklung).

## Architektur

```text
 Browser / öffentliche Modul-Domains
                │ HTTPS
             Caddy
                │
          TAKT-Portal (FastAPI)
                ├── SQLite + persistente Dokumente / Uploads
                ├── Fachmodule, Rollen, Organisation, öffentliche Dienste
                ├── Hintergrundverarbeitung / SMTP / IMAP
                ├── optionale KI-Anbieter und interner Vektorcache (Qdrant)
                ├── optionale lokale OCR und SearXNG
                └── Besprechungsintegration: Jitsi / Prosody / Jibri
                                      └── optionale SpeechMind-Transkription
```

Die Standardinstallation startet **Portal, Caddy und Qdrant**. Qdrant ist nur für das Portal im internen Compose-Netz erreichbar und hat keinen Host-Port. Der Start aktiviert weder KI-Anbieter noch die Indexierung nicht freigegebener Inhalte. Videokonferenzen (Profil `conference`), serverseitige Aufzeichnung (Profil `recording`), SearXNG und der OCR-Worker bleiben getrennt zuschaltbar. Das frühere Profil `rag` ist für Qdrant nicht mehr nötig.

> **Wichtig bei Updates aus älteren Versionen:** Vor dem ersten Compose-Neustart nach diesem Update `bash scripts/setup.sh </dev/null` ausführen. Der Assistent übernimmt vorhandene Konferenzdienste in die neuen Profile und erhält Secrets und Daten. Ein bloßes `docker compose up` ohne Profilmigration reicht bei Altinstallationen nicht aus.

## Funktionen

### Kalender und Urlaub – getrennte Arbeitsbereiche (Modul zunächst deaktiviert)

- **Kalender** ist ein eigenständiger Menüpunkt unter „Termine & Veranstaltungen“: persönliche, gemeinsame und Organisationskalender, freie Termine und berechtigt sichtbare Fachtermine. CalDAV-Gerätezugänge und ICS-Abonnements bleiben mit ihren bestehenden Rechten und Links erhalten.
- **Urlaub** besitzt eigenständige Unterseiten und URLs: **Planer**, **Mein Urlaub**, **Genehmigungen**, **Schließzeiten & Notbesetzung** und **Verwaltung**. Die Verwaltung gliedert **Urlaubsverfahren & Genehmigungen**, **Besetzungsregeln**, **Arbeitsmodelle**, **Feiertage** und **Urlaubskonten** jeweils gesondert. Ein unerlaubter Konfigurationsbereich wird nicht durch eine versteckte Schaltfläche geschützt, sondern serverseitig abgewiesen.
- **Zeitachse und Bearbeitung:** Monat/Quartal/Jahr mit fixierter Namensspalte, Halbtag-Auswahl, Maus- und Tastaturbedienung, übersichtlichen Besetzungszeilen und separatem Detail-/Bearbeitungsbereich. Gespeicherte Zeiten erscheinen unmittelbar im passenden Zeitraum. Ausschnitt und Zoom bleiben beim Speichern je Einheit innerhalb der Browser-Sitzung erhalten.
- **Benutzer & Organisation verbunden:** Gemeinsamer Seitenpanel-Editor für Haupt- und Zusatzzuordnungen, Besetzungsrelevanz und Mehrfachrollen, zugänglich aus beiden Verwaltungsbereichen. Je Rolle ist die Geltung für Untereinheiten separat einstellbar. Mehrfachzuweisungen und gezieltes Entziehen erhalten eine Vorschau und werden transaktional geprüft. Jede Person wird pro Einheit nur einmal gelistet. **Leitung** und **stellvertretende Leitung** sind gleichberechtigte fachliche Rollen, jeweils mit eigenem sichtbaren Tag und ohne automatische globale Benutzerrechte. Organisations-Explorer und Tabelle sind umschaltbar; der ruhige, kompakte Darstellungsmodus wird persönlich gespeichert.
- **Genehmigungswege:** Gemeinsame Planung, optionale interne Genehmigung (Leitungen genehmigen ihren eigenen Urlaub nicht; Standardweg zur übergeordneten Einheit) oder eine **externe ZE-Software** ohne technische Integration. Die ausdrücklich als **Selbstauskunft** gekennzeichnete Bestätigung „Extern genehmigt“ kann pro Bereich abgeschaltet werden; es werden weder ein externer Genehmigungsstatus verifiziert noch fiktive Resturlaubskonten angezeigt.
- **Bestehende Datenquellen statt Doppelpflege:** Urlaubseinträge und ihre gebundenen Abwesenheiten werden nicht doppelt gezählt. Vorhandene bestätigte **Abwesenheiten & Vertretungen**, eindeutig benutzerverknüpfte **Krankmeldungen** und bestätigte **Seminarteilnahmen** werden für die Verfügbarkeit lesend herangezogen. Kolleginnen und Kollegen ohne Zuständigkeit sehen neutral **„Abwesend“**; berechtigte Leitungen sehen die notwendige Art, bei Krankmeldungen höchstens den Status „Krank“, **keine Diagnose, Atteste oder Gesundheitsdetails**. Unzugeordnete Meldungen werden nicht über Namen geraten.
- **Schließzeiten & Notbesetzung:** Leitungseinteilung, freiwillige Meldung oder beide Wege gemeinsam; Konflikte und vorhandene verbindliche Zeiten bleiben maßgeblich. Interne Feiertagskalender sind von den Preisregeln der Ressourcenbuchung getrennt.
- **Einrichtung:** Admins aktivieren das bestehende Modul „Kalender & Urlaub“ unter **Administration → Module**, ordnen Personen und Bereichsrollen zu und konfigurieren je Einheit die Verfahren. Die Datenbankergänzungen sind additiv, bestehende Fach-IDs und ICS-Pfade bleiben erhalten. Geräte-Zugangswege und Token-URLs brauchen HTTPS, und persönliche ICS-Pfade sind aus Proxy-Zugriffslogs auszunehmen.

Die integrierte Neugestaltung wurde in [PR #185](https://github.com/derdigitalaffine/takt-platform/pull/185) dokumentiert. Dokumentation: [Benutzerhandbuch](docs/BENUTZERHANDBUCH.md#12e-kalender--urlaubsplanung), [Admin-Handbuch](docs/ADMIN-HANDBUCH.md#kalender--urlaubsplanung-konfigurieren), [Organisationsverwaltung](docs/organisationsverwaltung.md), [Umsetzung und Grenzen](docs/kalender-urlaub-umsetzungsstand.md), [Security- und Datenschutzreview PR #185](docs/SECURITY-REVIEW-PR185.md), [UI-Polish Kalender & Urlaub](docs/kalender-urlaub-ui-polish.md), [einfache Jahresplanung & Fachkalender](docs/KALENDER-EINFACHE-JAHRESPLANUNG.md). Auf realen iOS-/Android-/Outlook-Geräten ist weiterhin keine vollständige Geräteabnahme dokumentiert.

### Einheitliche Umfragen & Abstimmungen

- **Kommunikation → Umfragen & Abstimmungen**: gemeinsame Übersicht für Live-Umfragen, Abstimmungen und Terminfindung; Suche, Art, eigene/geteilte Einträge, Archiv und Papierkorb kombinierbar.
- **Neu erstellen → Live-Umfrage vorbereiten** führt direkt zur ersten Frage. Kein Titel- oder Einstellungsformular im Dropdown; der Entwurf ist noch nicht für Antworten geöffnet.
- Gemeinsame Bereiche **Fragen · Teilnahme · Durchführung · Ergebnisse · Einstellungen**. Live startet moderiert, lässt sich aber auf freien Ablauf umstellen. Moderation mit aktueller Frage, Live-Ergebnis und nächster Frage; Präsentation separat für den Beamer.
- Abstimmungen können mit anonymen, sofort sichtbaren Ergebnissen beginnen. Wahlberechtigte, Geheimhaltung, Zugangscodes und weitere Wahlregeln bleiben verfügbar; der öffentliche Abstimmungslink erfordert weiterhin E-Mail-Bestätigung.
- Formulare und Online-Anträge bleiben eigenständige Bereiche. Bestehende öffentliche Links und Daten bleiben erhalten.
- Details: [Umfragenanleitung](docs/UMFRAGEN.md), [UX-Review](docs/UX-REVIEW-UMFRAGEN.md).

### Terminumfragen wie Doodle (abschaltbares Modul)

- Terminvorschläge (ganztägig oder mit Uhrzeit) mit Generator „Tage × Uhrzeiten“.
- Abstimmen mit **Ja / Wenn nötig / Nein** per öffentlichem Link (ohne Konto) oder persönlicher Einladung an Benutzer, Gruppen und Gäste; Antworten jederzeit änderbar, Erinnerungen, Frist.
- Optionen: nur ein Termin, **Plätze je Termin** (Terminbuchung, z. B. Sprechstunden), verdeckte Umfrage, E-Mail-Pflicht.
- Ergebnis-Raster mit besten Terminen, CSV-Export; **Termin festlegen** mit Mail und Kalenderdatei an alle oder **direkt als Besprechung mit Outlook-Einladungen**.
- **Im Portal teilen** mit Personen oder Gruppen in drei Stufen: Ergebnisse einsehen · zusätzlich einladen · zusätzlich bearbeiten. Archivieren und Löschen bleiben Eigentümer:innen und Admins vorbehalten.

- **Archiv und Papierkorb:** Nur ungenutzte Umfrageentwürfe sind 30 Tage wiederherstellbar löschbar. Verwendete Terminumfragen, Abstimmungen und Live-Umfragen werden geschlossen und archiviert; Antworten und Ergebnisse bleiben erhalten.

### Abstimmungen und Wahlen (im Modul „Umfragen & Abstimmungen“)

- Mehrere Fragen je Abstimmung: **eine Antwort**, **mehrere Antworten** (mindestens/höchstens), **Rangfolge** (Borda-Wertung) und **Punkte verteilen** (z. B. Bürgerhaushalt) – jeweils mit Enthaltung.
- **Offen, geheim oder anonym:** Bei geheimen Abstimmungen sind Wählerverzeichnis und Stimmzettel getrennt gespeichert (zufällige Stimmzettel-ID, kein Zeitstempel); jede Person bekommt eine **Quittung** zum Nachprüfen.
- **Zugang:** persönliche Einladung (Benutzer, Gruppen, Gäste), **öffentlicher Link mit E-Mail-Bestätigung** (eine Stimme je Adresse) und **Zugangscodes zum Ausdrucken** mit QR-Code.
- Ergebnis sichtbar live, nach der eigenen Stimme, nach dem Ende oder nur intern. **Live-Modus** für Sitzungen (Beamer, QR-Code, Balken in Echtzeit, starten/anhalten/beenden).
- Beim Beenden wird das Ergebnis mit **SHA-256-Prüfsumme** festgeschrieben; **Ergebnisprotokoll als PDF** (auch direkt in die Ablage), Stimmzettel als CSV. Eigenes Recht „Abstimmungen“, Teilen in drei Stufen.

### Terminbuchung wie Calendly (abschaltbares Modul)

- Zeitbereiche im **Wochenkalender aufziehen** (oder wöchentlich wiederholt per Formular); daraus entstehen Zeitfenster aus **Dauer + Pause** mit Plätzen je Fenster.
- Gäste buchen **selbst** freie Zeitfenster – öffentlich oder **nur mit persönlicher Einladung** (ideal für Vorstellungsgespräche; Bewerberliste einfach einfügen).
- Bestätigung mit Kalendereintrag, **Verschieben und Absagen** durch Gast oder Anbieter, automatische **Erinnerungen**, optional **eigene Videokonferenz je Termin**.
- **Terminliste mit Filter und Sortierung**, Export als **iCal, CSV, JSON und Markdown**, **Kalender-Abo** für Outlook & Co.
- **Im Portal teilen** in drei Stufen: Buchungen einsehen · zusätzlich einladen · zusätzlich Zeitbereiche, Termine und Einstellungen bearbeiten.

### Kurzlinks und QR-Codes (abschaltbares Modul)

- Wie [Shlink](https://shlink.io/), aber in der Oberfläche: eigenes oder zufälliges Kürzel, Titel, Schlagwörter, Gültigkeitszeitraum, Aufruf-Limit, Parameter-Weitergabe, Art der Weiterleitung.
- **Statistik ohne IP-Adressen** (Aufrufe pro Tag, Browser, System, Gerät, Herkunft), Bots und Link-Prüfer getrennt, CSV-Export.
- Optional **eigene Kurz-Domain** – das Portal trägt sie selbst in den Proxy ein.
- **QR-Generator** für Kurzlinks und beliebige Inhalte: Vorschau, Farben, Größe, Fehlerkorrektur, Download als **SVG, PNG und JPG**.

### Formulare (abschaltbares Modul)

- **Baukasten** mit den Feldtypen von Nextcloud Forms: kurze Antwort (Text, E-Mail, Telefon, Zahl, eigenes Muster), langer Text, Einfach-/Mehrfachauswahl (mit „Sonstiges“), Auswahlliste, Datum, Uhrzeit, Datum+Uhrzeit, lineare Skala, Farbe, Datei-Upload.
- **Gliederung** mit Überschriften, Zwischenüberschriften, Hinweistexten, Trennlinien und **mehrseitigen Formularen**. Ziehen und Ablegen, Duplizieren, Vorschau.
- **Verteilen:** öffentlicher Link (mit QR-Code und Kurzlink), persönliche Einladungen an Benutzer, **Gruppen** und Gäste per Mail, Erinnerungen, Frist, anonym, Mehrfachantworten, Eingangsbestätigung.
- **Auswerten:** Zusammenfassung mit Diagrammen, Einzelansicht, Export **CSV** (Excel) und **JSON**.
- **Benachrichtigung** bei neuen Antworten, wahlweise mit PDF, CSV, JSON und hochgeladenen Originaldateien; CSV/JSON für die neue Antwort oder jeweils alle. Auch bei Online-Anträgen und Nachforderungen, getrennte Auswahl für Eingangsbestätigungen; ab 10 MB Gesamtmail sichere Downloads (7 Tage).
- **Im Portal teilen** mit Personen oder Gruppen in drei Stufen: Ergebnisse einsehen · zusätzlich einladen · zusätzlich bearbeiten und löschen.
- **Bedingte Felder:** Anzeige und Pflicht eines Feldes hängen auf Wunsch von Antworten anderer Felder ab – mehrere Regeln mit UND/ODER (ist gleich, ist nicht, enthält, ausgefüllt, leer, größer, kleiner); live beim Ausfüllen und auf dem Server geprüft.
- **Datenblöcke:** zentrale Bibliothek wiederkehrender Feldgruppen (Antragsteller:in, Firma, Adresse, Bankverbindung, Hund, Fahrzeug als Startvorlagen, eigene frei anlegbar). In Formularen **verknüpft** eingefügt – Änderungen am Block wirken in allen Formularen. Eigenes Recht „Formularbausteine“.
- **Adressfeld mit Komfort:** Straße, Hausnummer, PLZ, Ort (optional Ortsteil und Koordinaten); **Adresssuche** und **eigener Standort als Adresse** über Nominatim; alternativ nur **PLZ → Ort** automatisch. Alles je Feld einstellbar.
- **Ausfüllen:** Feldbreiten (ganz, halb, Drittel), **Schrittanzeige** mit Seitennamen, **Zusammenfassung vor dem Absenden**, **Entwurf** wird im Browser gesichert, Datum wahlweise mit Uhrzeit.
- **Fragetyp „Ort in der Karte“:** je Frage wählbar, ob **Punkte, Linien und/oder Flächen** eingezeichnet werden dürfen (auch mehrere Objekte); Punkte per Klick, GPS oder Eingabe, Linien und Flächen mit verschiebbaren Eckpunkten. Optional zusätzlich der **eigene Standort** der ausfüllenden Person (GPS mit Genauigkeit). Länge und Fläche werden berechnet; Auswertung als Karte, Export als GeoJSON-Geometrie.

### Benutzerprofile und Formularvorbelegung

- Freiwillige persönliche Angaben, Kontakt, Privat-/Dienstanschrift, Beschäftigung, Bankverbindung, Sprache und Zeitzone; verschlüsselt gespeichert, eigener Export und eigene Löschung.
- Gruppierte Vorbelegung für Text, Datum und Anschrift im Formular- und Datenblockbaukasten. Neue freiwillige Angaben benötigen Zustimmung; bestehende Antworten bleiben vorrangig.
- Freiwillige Profile und gezielte Übernahme von Anbieter-Claims bei OIDC-Anmeldung; SCIM-Provisionierung ist nicht implementiert. [Umfang und Zuordnungen](docs/BENUTZERPROFILE.md).

### Aushänge, Umläufe und Sammelmappen (abschaltbares Modul)

- Blogartiges Schwarzes Brett und persönliche Kenntnisnahmen, optional Freigaben/Ablehnungen, Einzelbestätigungen und Stationsfolgen.
- Eigenständige, wiederverwendbare Sammelmappen aus Dateien, Markdowntexten, Rechtstexten, Formularen und DMS-Dokumenten; eigene oder gemeinsame Vorlagen. Auswahl und direkter Wechsel zum Mappeneditor aus dem Umlauf.
- Durchsuchbare Auswahl statt Mehrfach-Dropdowns, Inhaltskarten und zugängliche Reihenfolge; verbesserter Markdowneditor mit Werkzeugleiste und Vorschau.
- Unabhängige Übernahmen, fassungsgebundene Nachweise und bestehende Quellrechte; Portalbenutzer, Gruppen und Gäste per persönlichem E-Mail-Link. [Anleitung](docs/UMLAEUFE-UND-SAMMELMAPPEN.md).

### Aufgaben & Zusammenarbeit (abschaltbares Modul)

- Gemeinsamer Arbeitsplatz **Meine Aufgaben** für eigene Aufgaben und Fachaufgaben aus Anträgen, Umläufen und Ressourcen.
- **Schnellfeld mit deutscher Kurzsyntax oder vollständiges Formular**; Beschreibung, Verantwortlichkeit, Frist, Checkliste und Dateien können vor dem Anlegen festgelegt werden. Anschließend geht es zur bisherigen Übersicht zurück.
- Delegation, Mitwirkende, Kommentare, sichere Anhänge, optionale Abschlussfreigabe und nachvollziehbarer Verlauf.
- Liste, Board, Wochen-/Monatskalender und einfache Zeitachse mit gemeinsamen Filtern; Wiederholungen, Erinnerungen, Abhängigkeiten und begrenzte Aufgabenregeln.
- Persönliche externe Aufgabenlinks sowie kontrollierte Übernahme aus Aufzeichnungen und DMS-Verknüpfung. [Bedienung, Rechte und Einrichtung](docs/AUFGABEN.md).

### Dienstreisen und Reisekostensätze

- Interne Dienstreisevorlage auf Basis allgemeiner Formulare und Prozesse, Reisekostenabrechnung mit Personalabteilungs-PDF und optionalen CSV-/JSON-Exporten.
- Lesbare Satzübersicht, Profilfilter und vorausgefüllter Editor mit Einheiten, Prozentangaben und Änderungsübersicht. Bearbeiten speichert neue geprüfte Fassungen; vorhandene Abrechnungen behalten ihre Sätze. [Einrichtung und Fachprüfung](docs/DIENSTREISEN.md).

### Online-Anträge (abschaltbares Modul, Teil des Formularservers)

- Jedes Formular lässt sich zum **Online-Antrag** machen: jede Einsendung bekommt ein **Aktenzeichen** (z. B. `GEW-2026-00042`), einen **Status** (eingegangen, in Bearbeitung, Rückfrage, genehmigt, abgelehnt, erledigt, zurückgezogen) und eine **Bearbeitungsfrist**.
- **Zuständigkeit und Weiterleitung:** Person, Gruppe oder Funktionspostfach als Vorgabe, dazu Regeln nach Antworten (z. B. Ortsgemeinde „Otterberg“ → Sachbearbeitung Otterberg). Zuweisen, übernehmen, Frist ändern, **Erinnerung bei Fristüberschreitung**.
- **Antragseingang** mit Filtern (offen, mir zugewiesen, überfällig, Rückfrage) und Vorgangsansicht mit Verlauf, internen Notizen und Nachrichten an die antragstellende Person.
- **Statusseite für Antragsteller:innen** über einen geheimen Link: Stand und Verlauf ansehen, auf Rückfragen antworten, Antrag zurückziehen, PDF herunterladen.
- **PDF des Antrags** (mit Prüfsumme gegen nachträgliche Änderungen) **samt hochgeladener PDFs und Bilder** mit Anlagenverzeichnis und Seitenzahlen, als Anhang der Eingangsbestätigung und der Mail an Zuständige bzw. Funktionspostfach – für die E-Akte.
- **Workflow-Engine mit Prozesseditor:** wiederverwendbare Bearbeitungsprozesse aus Arbeitsschritten – **Aufgabe** (Checkliste, interne Felder wie Gebühr), **Freigabe** (genehmigen/ablehnen, Vier-Augen-Prinzip, Rücksprung), **Nachforderung** an die antragstellende Person und **Automatik** (Mail, Status, Zuständigkeit, **Bescheid als PDF** aus Textvorlage mit Platzhaltern). Je Schritt Zuständigkeit (Person, Gruppe, Vorgang, Vorbearbeiter), Frist mit Erinnerung und **Eskalation**, Bedingungen (nach Antworten, internen Feldern oder Ergebnis früherer Schritte). **Versionen:** laufende Vorgänge bleiben auf ihrer Version. Vorlagen, Export/Import. Eigenes Recht „Prozesse“.
- **Double-Opt-in** als Prozessschritt: Der Prozess wartet, bis die antragstellende Person den Link in der Mail bestätigt hat (Frist, Erinnerung, danach Hinweis oder Vorgang beenden).
- **Nachforderung durch die Sachbearbeitung zusammenstellen:** Der Prozess hält an, die Sachbearbeitung wählt aus, was nachgefordert wird – frei, aus gespeicherten **Vorlagen** oder aus den im Prozess vorgeschlagenen Feldern – und speichert Neues auf Wunsch als Vorlage.
- **Meine Aufgaben:** offene Schritte für mich und meine Gruppen nach Frist, Übernehmen mit einem Klick, Zähler in der Navigation.
- **Nachforderungen:** Sachbearbeitung fordert zusätzliche Angaben und **Dateien** (Felder wie im Baukasten, auch Kartenfragen) oder die **Korrektur von Antragsfeldern** an – ad hoc oder aus Vorlagen; die antragstellende Person reicht über ihre Statusseite nach, Erinnerung bei Fristablauf. Ursprüngliche Angaben bleiben unverändert (Prüfsumme), Korrekturen werden daneben angezeigt.
- **Fortschritt für Antragsteller:innen:** öffentliche Schrittnamen als Fortschrittsleiste auf der Statusseite, Bescheide zum Herunterladen.
- **Öffentlicher Antragskatalog** unter `/antraege` mit Kategorien, Suche, Gebühren, Unterlagen und Bearbeitungsdauer – auch per iframe in die Homepage einbettbar.

### Ressourcenbuchung (abschaltbares Modul)

- **Bürgerhäuser, Veranstaltungsräume, Grillplätze, Spülmobile, Geräte** mit Fotos, Ausstattung, Nutzungsordnung (PDF) und Standort; öffentlicher **Katalog mit Karte und Verfügbarkeitssuche** („Was ist am 14.06. frei?“), auch per iframe.
- Buchen **tageweise (auch mehrere Tage), in Zeitblöcken oder stundenweise**; **Teilräume** einzeln, die ganze Ressource belegt alle. Buchungszeiten je Wochentag, Sperrzeiten, Vorlauf, Rüst- und Reinigungszeiten.
- **Preise** je Ressource bzw. Teilraum mit eigenen **Wochenend- und Feiertagspreisen** (gesetzliche Feiertage je Bundesland automatisch, eigene Tage wie die Kerwe), **Tarifgruppen** (Einheimische, Auswärtige, Vereine – optional mit Nachweis), **Zusatzleistungen** (pauschal, je Tag/Stunde/Stück, mit Bestand, auch Pflicht wie Endreinigung) und **Kaution**. Der Preis wird beim Buchen live berechnet.
- Ablauf: **E-Mail-Bestätigung**, dann je Ressource **Sofortbuchung** oder **Anfrage mit Freigabe** (Zeitraum vorgemerkt); Bezahlen mit Frist, sonst verfällt die Reservierung. **Stornieren** nach Regeln (kostenlos bis X Tage, danach Gebühr) mit automatischer Erstattung. **Übergabe und Abnahme** mit Kautionserstattung, **interne und Serienbuchungen** (z. B. Verein jeden Dienstag), Bestätigung als PDF, Ablage im DMS.
- **Belegungskalender teilen** in drei Stufen – nur frei/belegt, mit Anlass/Veranstalter, vollständig mit Kontaktdaten – als **iCal-Abo**, Web-Ansicht oder iframe, auch als Sammelkalender; im Portal über Freigaben (z. B. Hausmeisterei).

### Zahlungen

- **PayPal Checkout** (Orders API v2) serverseitig: Weiterleitung zu PayPal und zurück, keine PayPal-Skripte im Portal, Webhook mit Signaturprüfung, Sandbox zum Testen. Dazu **Überweisung** (Bankverbindung und Verwendungszweck) und **Barzahlung**.
- Für **Ressourcenbuchungen**, **Gebühren in Formularen und Online-Anträgen** (Grundbetrag und Zuschläge nach Antworten, z. B. je Hund; auf Wunsch gilt ein Antrag erst nach Zahlung als eingegangen) und den Prozessschritt **„Zahlung anfordern“** (Betrag fest oder aus einem internen Feld).
- **Zahlungsübersicht** mit Filtern, Summen und CSV-Export für die Kasse (Kostenstelle je Ressource/Formular), Erstattungen (PayPal automatisch), Zahlungserinnerung und Fristablauf. Eigenes Recht „Zahlungen“.

### Ablage (DMS, abschaltbares Modul)

- **Aktenplan** als Baum (z. B. `1 Ordnung › 1.2 Hundesteuer`) mit **Lese- und Schreibrechten** für Personen und Gruppen, die nach unten vererbt werden. Jede:r sieht nur die eigenen Bereiche, Admins alles.
- **Online-Anträge** landen ab Eingang automatisch im Bereich ihres **Prozesses** (sonst ihres Formulars, sonst unter **„Nicht einsortiert“**) – laufend und abgeschlossen; beim Abschluss wird das **Antrags-PDF mit Anlagen** samt erzeugten Bescheiden als Abschlussstand abgelegt. Dazu Ressourcenbuchungen, Ergebnisprotokolle von Abstimmungen und **manuelle Ablage** von Vorgängen mit Dateien.
- Einträge einzeln oder gesammelt **verschieben**, Bereiche im Aktenplan umhängen.
- **Personenbezug:** Jeder Eintrag gehört zu einer Bürgerin bzw. einem Bürger (automatisch über E-Mail, sonst Name und PLZ); Personenseite mit allen Vorgängen, Kontaktdaten, Doppelungen zusammenführen.
- **Recherche** nach Volltext, Antragsteller:in, Aktenzeichen, Ort/PLZ/Straße, Antragsart, Status, Art und Eingangsdatum; **gespeicherte Suchen**, CSV-Export.
- **Archiv und 30-Tage-Papierkorb** für Ablageeinträge und eigene Uploads, mit Eigentümerrechten und Schutz bestehender Verknüpfungen. Löschfristen je Bereich sind vererbbar; Entfernen wird protokolliert und erhält den Quellantrag. Admins können ungeschützte Ordnerbäume nach gesicherter Vorschau rekursiv entfernen.

### BlueOtter Krankmelder (abschaltbares Modul, standardmäßig aus)

- Beschäftigte melden sich **krank**: **ohne AU** (nur heute, Mo–Fr), **mit AU-Upload** (PDF/JPG/PNG), per **eAU** – keine Bescheinigung, die Personalverwaltung ruft sie bei der Krankenkasse ab; erfasst werden die Daten **exakt wie auf dem Ausdruck** (arbeitsunfähig seit, voraussichtlich bis, festgestellt am, Erst-/Folgebescheinigung) mit Prüfregeln; privat Versicherte werden zum Upload geleitet – und **Kind krank (§ 45 SGB V)**. Meldewege einzeln abschaltbar. Übernommen aus dem eigenständigen [BlueOtter Krankmelder](https://github.com/Verbandsgemeinde-Otterbach-Otterberg/blueotter-krankmelder).
- Zugang **ohne Konto mit Passwort oder geheimem Zugangslink/QR-Code** (`/krank`, per iframe einbettbar) oder **angemeldet** (Angaben vorbefüllt). Angemeldete können ihre Meldungen freiwillig unter **„Meine Krankmeldungen“** führen (verschlüsselt).
- Bestätigung per Mail, **PDF-Download** und **Statusseite** über geheimen Link: Stand sehen, **Nachweis nachreichen**, Rückfragen beantworten; einmalige **Erinnerung**, wenn der Nachweis fehlt.
- **Personalverwaltung:** Arbeitgeber mit Empfängern und **Zuständigen (Personen, Gruppen)** – jede:r sieht nur die eigenen Arbeitgeber. Status *Neu, In Bearbeitung, Nachweis fehlt, Bearbeitet*, bei eAU *Abruf offen, eAU abgerufen, Abruf erfolglos*; interne Notizen, Nachrichten an die meldende Person, Verlauf, Heute-Ansicht, Statistik, Filter, **CSV-Export**, Sammellöschen, Zähler im Menü, Kachel auf der Startseite. Optional Ablage im DMS.
- **Datenschutz:** Gesundheitsdaten und Nachweise **verschlüsselt gespeichert**, **Zugriffsprotokoll**, Mails standardmäßig **nur Hinweis mit Link** (Angaben/PDF je Arbeitgeber zuschaltbar), Mailinhalte nach dem Versand aus der Warteschlange gelöscht, **automatische Löschfrist**. Rechte „Krankmeldungen“ und „Krankmelder verwalten“.
- **Import** aus dem eigenständigen Krankmelder (ZIP mit `krankmeldungen.db` und `uploads/`, in der Oberfläche oder per `python -m app.cli krank-import`).

### Eigene Domains je Modul

- Jedes Modul mit öffentlichen Seiten kann **zusätzlich eine eigene Domain** bekommen (z. B. `krank.example.de`, `antraege.example.de`) – Verwaltung › Domains. Es bleibt außerdem unter der Portal-Domain erreichbar (`/krank`, `/antraege` …).
- Das Portal trägt die Domain selbst in den Proxy ein; das **Zertifikat holt Caddy automatisch** (Let's Encrypt, sobald eingeschaltet) und erneuert es selbstständig. Links in Mails, QR-Codes und Einbettungscodes nutzen die Modul-Domain; Anmeldung und Verwaltung bleiben auf der Portal-Domain.

### Startseite

Die persönliche **[Modulübersicht](docs/MODULE-HUB-REDESIGN.md)** unter `/module` zeigt ausschließlich erlaubte Funktionen als durchsuchbare, nach Fachbereichen gruppierte Karten. Favoriten sind mit der Hauptnavigation synchronisiert; Suche, Sortierung und Favoriten funktionieren auch ohne JavaScript. Berechtigungen, abgeschaltete Module und vorhandene Ziel-URLs bleiben serverseitig maßgeblich.

- Nach der Anmeldung steht **Handlungsbedarf – Jetzt bearbeiten** mit den aktuell bearbeitbaren persönlichen Prozess-, Umlauf- und Ressourcenaufgaben immer oben. **Meine Aufgaben** trennt persönliche Arbeit, Gruppenpool, Vertretung und wartende Schritte. Termine, Favoriten und weitere berechtigte Inhalte ergänzen die Übersicht. **Optionale Kacheln per Ziehen oder Auf-/Ab-Schaltflächen sortieren und ausblenden.**

### Kartenbrowser und Kartenlayer (abschaltbares Modul)

- **Kartenbrowser** mit MapLibre GL unter `/karte` für alle, auch ohne Anmeldung (einbettbar): Grundkarten (basemap.de farbig/grau/Vektor, OpenStreetMap), Fachdaten als **WMS, WMS-T (Zeitregler), WFS, WMTS/XYZ** und GeoJSON, Transparenz, Reihenfolge per Ziehen, Legende, Sachinformation per Klick, **Zeichnen und Messen** von Punkten, Linien und Flächen (benennen, einfärben, Eckpunkte verschieben, GeoJSON laden und herunterladen), Koordinaten in WGS84 und UTM 32, **Orts- und Adresssuche** (Nominatim, über den Server) und Koordinatensuche, Kartenbild als PNG, Link auf den Ausschnitt.
- Alle angemeldeten Portalnutzer fügen **eigene Dienste** komfortabel hinzu („Dienst abfragen“ liest die Layer aus GetCapabilities), **speichern Karten** samt Zeichnungen und **teilen** sie intern für Benutzer/Gruppen oder öffentlich per Link beziehungsweise iframe.
- **Eigene Karten:** 30-Tage-Papierkorb; Wiederherstellung zunächst privat, interne Freigaben ausdrücklich bestätigen und öffentliche Links neu erzeugen.
- **Systemweite Layerverwaltung** für Admins: Layer anlegen (mit Dienstabfrage), Grundkarte oder Überlagerung, Gruppen, Reihenfolge per Ziehen, öffentlich/intern, Startsichtbarkeit, Verwendung in Formularen, WMS-T-Zeitwerte, Legende, Erreichbarkeit prüfen, Duplizieren, Export/Import als JSON, Übernahme von Benutzer-Layern, Startausschnitt, Zwischenspeicher.
- Je Layer wählbar: **über das Portal laden** (Proxy mit Kachel-Zwischenspeicher, keine IP-Adressen an Dritte, keine CORS-Probleme) oder direkt beim Anbieter. Eigene Layer von Benutzer:innen laufen immer über den Proxy – mit Schutz vor Zugriffen ins interne Netz.

### Rechtstexte – Ortsrecht online (abschaltbares Modul)

- Gesetze, **Satzungen** und Verordnungen als **Markdown** einfügen oder hochladen (auch viele Dateien auf einmal); aus Word oder Webseiten kopierter Text wird ebenfalls gegliedert.
- **Rechtsbaum** mit frei bearbeitbaren Ebenen: Europäische Union › Bund › Land › Landkreis › Verbandsgemeinde › Ortsgemeinden (beliebig verschachtelt, sortierbar).
- Öffentliche Ansicht unter `/recht` in **gesetzestypischer Formatierung** (zentrierte §-Überschriften, nummerierte Absätze): wahlweise **Volltext** oder **Paragraf für Paragraf**, mit **Baum-Inhaltsverzeichnis**, Permalinks je §, Druckansicht und Markdown-Download.
- **Öffentlicher Link und Einbinden per iframe** in die Homepage (`/recht-embed`, ganz, je Ebene oder je Text, automatische Höhe, Farbschema), auf Wunsch nur für freigegebene Webseiten; öffentliche Ansicht ganz ohne Cookies.
- **Volltextsuche** über alle Texte, einzelne Ebenen oder einen Text, mit Fundstellen und Hervorhebung; § direkt suchbar („§ 3 Hauptsatzung“).
- Entwürfe, Stand/Fassung, Ausfertigungs- und Inkrafttretensdaten, **frühere Fassungen** mit Wiederherstellen. Pflege mit eigenem Recht „Rechtstexte“.

### KI, Wissensmanagement und redaktionelle Assistenz

- **TAKT Agent:** Chat, freigegebene Wissensquellen, optional Websuche und ausdrücklich bestätigte Portalaktionen. Siehe [Benutzeranleitung](docs/handbuch/module/takt-agent.md) und [Agenten-Workflows](portal/docs/agent-workflows.md).
- **Ortsrecht-Assistent:** geschützter Originalimport, lokale OCR, drei getrennt konfigurierbare Prüfagenten für Gliederung, Stammdaten und Texttreue, Schnellcheck oder Volltext, quellenbezogene Vorschläge und private Prüfhistorie. Keine automatische Veröffentlichung. [Technische Dokumentation](portal/docs/law-ai-agents.md).
- Weitere Fachmodule und Anleitungen: [Wissensmanagement](docs/handbuch/module/wissensmanagement.md), [Personalratswahl](docs/handbuch/module/personalratswahl.md), [Digitales Verbandbuch](docs/handbuch/module/digitales-verbandbuch.md), [Kita-Betriebserlaubnisse](docs/handbuch/module/kita-betriebserlaubnisse.md), [Digital Signage](docs/handbuch/module/digital-signage.md), [Interne Anliegen](docs/handbuch/module/interne-anliegen.md).

### Videokonferenzen

- **Portal-Räume** (im Portal angelegt) sind nur mit Anmeldung oder per **Gastlink / persönlichem Einladungslink** erreichbar. Gäste dürfen nicht aufnehmen und werden **nie automatisch Moderator**. Durchgesetzt von zwei kleinen Prosody-Modulen (`prosody/`).
- **Freie Räume:** Jede:r kann ohne Konto unter beliebigem Namen einen Raum eröffnen (abschaltbar) – dort gibt es keine Aufnahme.
- **Aufnahme** über Jibri. Das Portal erzeugt eine MP3 und erkennt stumme Aufnahmen.
- **Chatprotokoll und Umfragen:** Gruppenchat und Jitsi-Umfragen (Frage, Ergebnis, Abstimmende) während einer Aufnahme werden mit der Aufnahme gespeichert; ohne Aufnahme nach 48 Stunden gelöscht.
- **Transkription auf Knopfdruck** (nie automatisch) über SpeechMind: Protokoll mit Beschlüssen und Aufgaben, Wortlaut mit Zeitmarken, Download als TXT. Verarbeitungsstand sichtbar.
- **Aufnahmen löschen** einzeln oder gesammelt: nur Medien, alles außer dem Verweis auf SpeechMind, oder alles.

### Besprechungen planen

- Termin, Dauer, Tagesordnung, Teilnehmende (Kolleg:innen werden vorgeschlagen, Gäste per Adresse).
- Jede Person bekommt eine eigene **Outlook-Besprechungsanfrage** mit ICS und persönlichem Einwahllink. Änderungen, Ausladungen und Absagen aktualisieren die Kalender; beim Löschen eines Meetings werden Absagen vorgeschlagen.
- **Zu- und Absagen** per Kalender (IMAP-Auswertung inkl. Outlook/Exchange-Sonderformaten, mit Postfach-Diagnose) oder per Link in jedem Mailprogramm.

### Verwaltung und Sicherheit

- **Gemeinsame Organisationsverwaltung** für Hierarchie, Körperschaften und Einrichtungen, Wappen und Stammdaten, Haupt-/Zusatzzuordnungen sowie Bereichsrollen. Planung, Genehmigung, Urlaubsregeln und Abwesenheitsverwaltung sind getrennte Rechte. [Details](docs/organisationsverwaltung.md).
- **Benutzerverwaltung** mit Einladung per E-Mail, **Rechten je Bereich** (Videokonferenzen, Kurzlinks, Formulare, Formularbausteine, Online-Anträge einrichten, Prozesse, Aktenplan verwalten, Terminumfragen, Abstimmungen, Terminbuchung, Ressourcen, Zahlungen, Karten, Kartenlayer & Geocoding, Rechtstexte, Krankmeldungen, Krankmelder verwalten, Benutzerverwaltung) und **Gruppen**. **CSV-Import** mit Vorlage und Vorschau: Konten mit oder ohne Startpasswort, Gruppen werden angelegt bzw. ergänzt, Konten ohne Passwort auf Wunsch per Mail eingeladen.
- **Gehärtet:** Content-Security-Policy und weitere Sicherheits-Header, CSRF-Schutz für alle Formulare, Bremse gegen Passwort-Raten je IP und je Konto, keine Kontenermittlung über Antwortzeiten, Uploads nur als Download, lokal bereitgestellte Bibliotheken; regelmäßige Sicherheitsupdates und Betriebsprüfung erforderlich.
- **Nextcloud / OIDC-Anmeldung:** Einrichtung im Administrationsbereich, ausdrückliche Kontoverknüpfung, Gruppenzuordnung und optionale zentrale Abmeldung. Lokale Anmeldung bleibt verfügbar. [Einrichtung und Grenzen](docs/NEXTCLOUD-OIDC.md).
- **Zwei-Faktor-Anmeldung** per **Authenticator-App (TOTP)** oder **Code per E-Mail**, mit Notfallcodes; freiwillig oder Pflicht für Admins/alle. „Passwort vergessen“ per Mail-Link.
- **Module** Kalender & Urlaub, Kurzlinks, Formulare, Online-Anträge, Ablage (DMS), Umfragen & Abstimmungen, Terminbuchung, Ressourcenbuchung, Kartenbrowser, Rechtstexte und Krankmelder komplett abschaltbar; auf Wunsch je Modul mit **eigener Domain**.
- **Sitzungen & Cookies:** technische Übersicht, wer angemeldet ist (Gerät, IP, letzte Aktivität), Inhalt und Eigenschaften der Session-Cookies; Sitzungen einzeln, je Person oder alle anderen beenden. Jede:r sieht unter Profil › Sicherheit die eigenen angemeldeten Geräte; ein neues Passwort meldet alle anderen Geräte ab.
- **E-Mail** über SMTP mit Warteschlange, Wiederholungen und Protokoll; optional Ablage in „Gesendet“ per IMAP. **Alle Mails als Vorlagen bearbeitbar**, mit Platzhaltern und Live-Vorschau.
- **HTTPS** mit Caddy: Start mit selbst signiertem Zertifikat, **Let's Encrypt** per Klick in der Oberfläche.
- **Design & Branding:** Name, Farben, Logo (auch große Dateien – der Server verkleinert), Favicon (sonst automatisch aus dem Logo), Fußzeile, Impressum/Datenschutz; auf Wunsch auch in der Konferenzoberfläche und damit in den Aufnahmen.
- **Moderne Oberfläche** mit Bootstrap 5 und Font Awesome 7, hell/dunkel, durchsuchbare Tabellen, Diagramme – alle Bibliotheken liegen lokal, **keine Verbindung zu Drittanbietern** aus dem Browser (die Adresssuche fragt Nominatim über den Server, mit Zwischenspeicher).
- Seite **„Über dieses Portal“** mit allen verwendeten Komponenten und ihren Lizenzen, der installierten **Version** und einem **Update-Hinweis** für Admins (täglicher Abgleich der Versionsnummer mit dem Repository, abschaltbar; aktualisiert wird weiter bewusst von Hand).

## Dokumentation

Oberflächen und Entwicklung: [Gemeinsames Designsystem](docs/DESIGN-SYSTEM.md), [Komponentenreferenz](docs/design-system-reference.html), [Branding und Kontrastprüfung](docs/BRANDING-ACCESSIBILITY.md), [UX-Grundsätze](docs/UX-GRUNDSAETZE.md), [UX-Review-Vorlage](docs/UX-REVIEW-VORLAGE.md).

Zusätzliche Modul-Anleitungen: [Kalender und Urlaubsplanung](docs/kalender-urlaub-umsetzungsstand.md), [Organisationsverwaltung](docs/organisationsverwaltung.md), [Benutzerprofile](docs/BENUTZERPROFILE.md), [Dienstreisen und Satzpflege](docs/DIENSTREISEN.md), [Aushänge und Sammelmappen](docs/UMLAEUFE-UND-SAMMELMAPPEN.md), [interne Rechtstexte](portal/docs/internal-laws.md), [DMS-Dateibrowser und PDF-Vorschau](portal/docs/dms-browser.md).

| Für wen | Datei |
|---|---|
| Wer den Server **installiert und betreibt** | diese Seite, danach das [Admin-Handbuch](docs/ADMIN-HANDBUCH.md) |
| Wer das Portal **benutzt** | die [Handbuchübersicht mit allen Modulen](docs/BENUTZERHANDBUCH.md) |
| Wer **Anmeldung, Navigation, Profil und Sicherheit** kennenlernen möchte | die [Grundlagenanleitung](docs/handbuch/grundlagen.md) |
| Wer eine **bestimmte Modul-Anleitung** sucht | die [Modulanleitungen](docs/BENUTZERHANDBUCH.md#modulanleitungen), z. B. [Formulare](docs/handbuch/module/formulare.md), [Digital Signage](docs/handbuch/module/digital-signage.md) oder [TAKT Agent](docs/handbuch/module/takt-agent.md) |

## Installation in 11 Schritten

Sie brauchen: einen Linux-Server (Ubuntu/Debian), Zugriff per SSH mit `sudo`, und jemanden, der DNS-Einträge anlegen kann. **Rechnen Sie mit 30–60 Minuten.**

### Vorher klären (Checkliste)

- [ ] **Server (Richtwert für den vollständigen Stack einschließlich Konferenzen/Aufnahmen):** mindestens 4 Kerne und 12 GB RAM, 100 GB Platz. Der tatsächliche Bedarf hängt von Datenvolumen, gleichzeitiger Nutzung, OCR und KI-Diensten ab. Jitsi allein käme mit 2 Kernen / 4 GB aus, **Jibri** (die Aufnahme) braucht zusätzlich etwa 4 Kerne / 8 GB und nimmt **eine** Konferenz gleichzeitig auf.
- [ ] **Öffentliche IP-Adresse** des Servers (`curl https://api.ipify.org` auf dem Server zeigt sie).
- [ ] **TAKT-Domain** (A/AAAA-Eintrag). Nur bei Jitsi eine zusätzliche, davon verschiedene Konferenzdomain.
- [ ] **Firewall:** TCP 80/443 für Caddy; UDP 10000 nur bei aktivierter Videobridge. Keine zusätzlichen Jitsi-Ports für den reinen Portalbetrieb.
- [ ] **E-Mail-Zugang für den Versand** (SMTP-Server, Benutzername, Passwort, Absenderadresse) – bekommen Sie von Ihrer IT. Ohne das geht alles außer E-Mails.
- [ ] **SpeechMind-API-Key** (kommt vom Anbieter) – nur für die Transkription nötig, kann nachgereicht werden.

### Schritt für Schritt

> Für den allerersten Start brauchen Sie **keine** öffentliche Domain: Mit selbst signiertem Zertifikat läuft alles. Let's Encrypt kommt erst in Schritt 11 dazu.

**1. Docker installieren** (einmalig, falls noch nicht vorhanden):

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER      # danach einmal ab- und wieder anmelden
docker compose version             # muss eine Versionsnummer zeigen
```

**2. Projekt herunterladen:**

```bash
git clone https://github.com/derdigitalaffine/takt-platform.git
cd takt-platform
```

**3. Einrichtungsassistent starten** – er stellt Fragen und schreibt die Datei `.env` mit allen Passwörtern:

```bash
./scripts/setup.sh
```

Beantworten Sie die Fragen zu TAKT-Domain, Organisationsname, Produktbezeichnung, Zertifikatskontakt und Admin-E-Mail. Jitsi und Jibri werden nur auf Wunsch eingerichtet; erst dann werden die zusätzliche Domain und öffentliche Videobridge-IP abgefragt. **Am Ende zeigt er das Startpasswort des Admins. Notieren Sie es jetzt**, es wird nicht wieder angezeigt.

**Optionale KI-Websuche:** Im Setup lässt sich die kostenfreie, selbst gehostete SearXNG-Suche zuschalten (standardmäßig aus). Bei vorhandener Installation jederzeit ohne Überschreiben der .env wieder aufrufbar: `./scripts/setup.sh --enable-searxng` oder `./scripts/setup.sh --disable-searxng`; anschließend `docker compose up -d --build` ausführen. Der Administrator muss die Websuche außerdem unter **Admin → KI** für berechtigte Benutzer freigeben. Details: [SearXNG einrichten](docs/SEARXNG.md).

**4. Starten:**

```bash
docker compose up -d --build
```

Das erste Mal dauert einige Minuten (Bilder werden geladen und gebaut).

**5. Prüfen, ob alles läuft:**

```bash
docker compose ps
```

Alle Zeilen sollten „running“ oder „Up“ zeigen. Der Proxy startet mit **selbst signierten Zertifikaten**: Das Portal läuft sofort, der Browser zeigt aber eine Zertifikatswarnung (einmal „Trotzdem fortfahren“ wählen). Das richten Sie in Schritt 11 sauber ein.

**6. Portal öffnen:** `https://<Ihre Portal-Domain>` im Browser. Anmelden mit der Admin-E-Mail und dem Startpasswort aus Schritt 3.

**7. Eigenes Passwort vergeben.** Das Portal verlangt das sofort (alte Passwort = Startpasswort, neues mindestens 10 Zeichen). Erst danach sind die anderen Seiten erreichbar.

**8. E-Mail einrichten:** Links im Menü auf **Benachrichtigungen** klicken, SMTP-Daten eintragen, **Speichern**, dann **Testmail senden**. Kommt die Mail an, ist alles in Ordnung. Wie die Felder auszufüllen sind, steht im [Admin-Handbuch](docs/ADMIN-HANDBUCH.md#e-mail-einrichten).

**9. Optional: SpeechMind verbinden (nur für Transkription):** Links auf **SpeechMind**, API-Key eintragen, **Speichern**, **Verbindung testen**, ein Projekt auswählen, **Speichern**.

**10. Kolleginnen und Kollegen einladen:** Links auf **Benutzer & Gruppen**, E-Mail-Adressen eintragen, **Rechte** passend zu Aufgaben und Fachmodulen wählen, **Einladen**. Die Person bekommt eine Mail mit einem Link und legt ihr Passwort selbst fest. Empfehlung: im selben Menü unter „Anmeldung & Zwei-Faktor“ die Zwei-Faktor-Anmeldung mindestens für Admins zur Pflicht machen.

**11. Öffentliches Zertifikat (Let's Encrypt) einschalten:** Sind DNS-Einträge und Ports 80/443 bereit, im Portal links auf **HTTPS & Zertifikat**, **Let's Encrypt** wählen, E-Mail prüfen, **Speichern und anwenden**. Nach etwa einer Minute steht oben „vertrauenswürdig“ und die Browser-Warnung ist weg. Zum gefahrlosen Üben vorher „Testumgebung“ einschalten. Details im [Admin-Handbuch](docs/ADMIN-HANDBUCH.md#https-und-zertifikat).

**Probelauf (empfohlen):** Prüfen Sie Anmeldung, Organisationseinheiten, Rollen und Modulfreischaltungen. Legen Sie mit einem Testkonto eine Aufgabe, ein Testformular oder eine Terminbuchung an und kontrollieren Sie die zugehörigen Rechte, E-Mails und öffentlichen Ansichten. Falls Videokonferenzen genutzt werden, testen Sie zusätzlich Einwahl, Ton, Bild und gegebenenfalls Aufnahme.

Aktivieren Sie unter **Administration → Module** nur die benötigten Fachmodule und richten Sie diese anhand des Admin-Handbuchs ein. Alles Weitere (Updates, Sicherung, Probleme) steht unten und im [Admin-Handbuch](docs/ADMIN-HANDBUCH.md).

### Optionale Konferenzdienste und Aufzeichnung

```bash
./scripts/setup.sh --enable-conferences --apply  # Jitsi ohne neue Aufzeichnung
./scripts/setup.sh --enable-recording --apply    # Jitsi + Jibri
./scripts/setup.sh --disable-recording --apply   # Jibri stoppen, Konferenzen behalten
./scripts/setup.sh --disable-conferences --apply # alle Konferenzdienste stoppen
```

Ohne `--apply` wird nur die Konfiguration geändert. Bestehende Dateien, Konferenzdaten und Konten werden nicht gelöscht; Meeting-/Aufnahmerouten sind bei deaktivierter Konferenzintegration nicht zugänglich. Vor dem Abschalten bestehende Online-Termine und Seminarzugänge fachlich klären. Externe manuelle Seminarlinks bleiben möglich. Beim späteren Aktivieren die Konferenzdomain, DNS, Videobridge-IP und Firewall prüfen.

### Update einer bestehenden Installation

```bash
git pull --ff-only
bash scripts/setup.sh </dev/null     # Legacy-Profile migrieren, vorhandene Secrets erhalten
docker compose up -d --build        # Portal neu bauen; die Datenbank wird automatisch angepasst
 # Nur bei aktivem Konferenzprofil und geänderten Prosody-Modulen:
# docker compose restart prosody    # trennt laufende Konferenzen kurz
```

Vorher sichern (siehe [Daten & Sicherung](#daten--sicherung)). Ob eine neue Version vorliegt, zeigt das Portal Admins auf der Startseite und unter „Über dieses Portal“ (Datei `portal/app/VERSION`). Updates laufen bewusst **nicht** automatisch; Zertifikate dagegen erneuert Caddy selbstständig.

> **Wichtig:** Die Datei `.env` enthält alle Geheimnisse. Niemals weitergeben, nicht in Git einchecken (ist ausgeschlossen) und **`PORTAL_SECRET_KEY` nie nachträglich ändern**, sonst sind gespeicherte Passwörter und Keys unlesbar.

### Produktion: Jitsi-Version pinnen

`JITSI_IMAGE_VERSION=stable` folgt immer dem neuesten Release. Für einen ruhigen Betrieb in `.env` auf eine feste Version setzen, z. B. `stable-10314`, und Updates bewusst einspielen. Die aktuellen Versionen stehen unter <https://github.com/jitsi/docker-jitsi-meet/releases>.

## Wie die Transkription funktioniert

1. Jibri nimmt die Konferenz als MP4 in `data/recordings/<sitzung>/` auf und schreibt eine `metadata.json` mit der Meeting-URL.
2. Am Ende ruft Jibri `jibri/finalize.sh` auf. Das Skript legt nur die Markierung `.finalized` ab.
3. Das Portal findet die Aufnahme, ordnet sie über den Raumnamen dem Meeting zu und erzeugt per ffmpeg die MP3 (mono, 16 kHz, 64 kbit/s, unter `data/portal/audio/`). Dann wartet es. Erst ein Klick auf „In SpeechMind bearbeiten“ startet die Übergabe:
   - `getUploadUrl` liefert eine vorsignierte Upload-Adresse, die Datei wird hochgeladen,
   - `initProtocol` legt das Protokoll im gewählten Projekt an,
   - `getResults` wird abgefragt, bis SpeechMind fertig ist,
   - `getTextsegmentsByProtocolAndPage` liefert den Wortlaut.
4. Ergebnis und Wortlaut werden im Portal gespeichert. Das Protokoll bleibt zusätzlich in SpeechMind.

Grundlage ist die [SpeechMind API v2](https://www.speechmind.com/docs/introduction/) (GraphQL, Authentifizierung per `x-api-key`).

### Wer sieht was?

| | Eigene Meetings, Aufnahmen, Kurzlinks, Formulare | Fremde Inhalte | Benutzer & Gruppen | Systemeinstellungen |
|---|---|---|---|---|
| Benutzer:in (je nach Recht) | ✓ | nur für sie freigegebene Formulare | – | – |
| Recht „Benutzerverwaltung“ | ✓ | wie oben | ✓ (außer Admin-Konten) | – |
| Admin | ✓ | ✓ | ✓ | ✓ |

Räume, die direkt über die Konferenzadresse eröffnet werden (freie Räume), gehören nicht zum Portal: keine Aufnahme, kein Chatprotokoll.

## Konfiguration

Alle Werte stehen in `.env` (Vorlage: `.env.example`). Die wichtigsten:

| Variable | Bedeutung |
|---|---|
| `MEET_DOMAIN`, `PORTAL_DOMAIN` | Domains für Konferenz und Portal |
| `ACME_EMAIL` | Kontakt für Let's Encrypt |
| `JVB_ADVERTISE_IPS` | Öffentliche IP des Servers (wichtig hinter NAT) |
| `JITSI_IMAGE_VERSION` | Jitsi-Release, für Produktion pinnen |
| `JWT_APP_SECRET` | Gemeinsames Secret von Portal und Prosody |
| `JWT_TOKEN_TTL_MINUTES` | Gültigkeit eines Konferenz-Tokens |
| `PORTAL_SECRET_KEY` | Sitzungen und Verschlüsselung der API-Keys. **Nicht nachträglich ändern**, sonst sind gespeicherte Keys unlesbar. |
| `PORTAL_ADMIN_EMAIL`, `PORTAL_ADMIN_PASSWORD` | Standard-Admin (nur beim allerersten Start; Passwortwechsel beim ersten Login erzwungen) |
| `BRAND_NAME`, `BRAND_PRODUCT` | Name und Produktbezeichnung in Portal, Mails und Jitsi-Oberfläche |
| `TZ` | Zeitzone für Anzeigen und Protokolldatum |

Zusätzliche Portal-Variablen (optional, in `docker-compose.yml` beim Dienst `portal` ergänzen):

| Variable | Standard | Bedeutung |
|---|---|---|
| `WATCH_INTERVAL_SECONDS` | 15 | Wie oft nach neuen Aufnahmen gesucht wird |
| `SPEECHMIND_POLL_SECONDS` | 45 | Abstand der Statusabfragen bei SpeechMind |
| `SPEECHMIND_POLL_TIMEOUT_HOURS` | 12 | Danach gilt ein Auftrag als fehlgeschlagen |
| `INVITE_TTL_HOURS` | 72 | Gültigkeit eines Einladungslinks |
| `RESET_TTL_HOURS` | 2 | Gültigkeit eines Passwort-Links |

SpeechMind- und Mail-Einstellungen (SMTP/IMAP) werden in der Web-GUI gepflegt, nicht in `.env`; Passwörter und Keys liegen verschlüsselt in der Datenbank.

## Daten & Sicherung

Alles Persistente liegt unter `data/` (konfigurierbar über `CONFIG`):

- `data/portal/portal.db` – Benutzer, Gruppen, Meetings, Einstellungen, Transkripte, Kurzlinks mit Statistik, Formulare und Antworten (SQLite)
- `data/portal/audio/` – erzeugte MP3-Dateien
- `data/portal/branding/` – Logo und Favicon
- `data/portal/forms/` – Dateien, die über Formulare hochgeladen wurden
- `data/recordings/` – Jibri-Aufnahmen
- `data/portal-rooms/` – Liste der Portal-Räume für Prosody (wird automatisch erzeugt)
- `data/portal-chat/` – Chat- und Umfrage-Rohdaten aus Portal-Räumen (nach 48 Stunden gelöscht)
- `data/caddy/` – Zertifikate und die vom Portal verwaltete Proxy-Konfiguration (`conf/Caddyfile`)
- übrige Ordner – Jitsi-Konfiguration (wird beim Start neu erzeugt)

Sicherung: `data/portal/` und `.env` regelmäßig geschützt sichern. Für eine vollständige Wiederherstellung müssen zusätzlich alle tatsächlich verwendeten persistenten Speicher (insbesondere Originale, Anlagen, Aufnahmen, DMS, Proxy-Konfiguration und selbst eingebundene persistente RAG-Speicher) sowie der konkrete Compose-/Profilstand berücksichtigt werden. Der mitgelieferte Qdrant-Cache liegt im flüchtigen tmpfs und wird nicht gesichert. Sicherungen verschlüsselt aufbewahren und die Wiederherstellung testen. Für eine konsistente Kopie der Datenbank:

```bash
docker compose exec portal python -c "import sqlite3; s=sqlite3.connect('/data/portal.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d)"
```

## Datenschutz

- Rollen- und Objektberechtigungen, Zweckbindung, Datenminimierung, Aufbewahrung und Löschung müssen für die jeweils eingesetzten Fachmodule geprüft werden.
- KI-Funktionen setzen freigegebene Anbieter und passende Nutzungsrechte voraus. Der Ortsrecht-Assistent sendet Dokumenttext nur nach ausdrücklicher Übermittlungsfreigabe; die fachliche Veröffentlichung erfolgt separat.
- Aufzeichnungen enthalten personenbezogene Daten. Holen Sie die Einwilligung der Teilnehmenden ein; Jitsi kündigt laufende Aufnahmen an, das ersetzt aber keine rechtliche Grundlage.
- Mit SpeechMind ist ein Vertrag zur Auftragsverarbeitung (AVV) nötig.
- Die Option „Video nach fertigem Transkript löschen“ reduziert die auf dem Server gespeicherten Daten.
- „Teilnehmernamen als Sprecherliste übergeben“ ist standardmäßig aus.
- Die Portaloberfläche verwendet lokal bereitgestellte Bibliotheken. Konfigurierte externe Integrationen, Kartenquellen, KI-Anbieter und Zahlungsdienste können dennoch Netzwerkverbindungen und Datenübermittlungen auslösen.
- Kurzlinks zählen Aufrufe **ohne IP-Adressen** und ohne Cookies.
- Formulare: nur abfragen, was nötig ist; Antworten und Uploads liegen auf dem eigenen Server und werden mit dem Formular gelöscht. CSV/JSON-Anhänge in Benachrichtigungen enthalten personenbezogene Daten – nur an berechtigte Postfächer.
- Zwei-Faktor-Anmeldung schützt Konten mit Zugriff auf Aufnahmen und Formulardaten; für Admins als Pflicht empfohlen.

## Fehlersuche

**Logs ansehen**
```bash
docker compose logs -f portal
docker compose logs -f jibri
```

**Konferenz verbindet, aber kein Bild/Ton** – UDP 10000 ist nicht offen oder `JVB_ADVERTISE_IPS` stimmt nicht mit der öffentlichen IP überein.

**„Authentifizierung erforderlich“ endet in einer Schleife** – `JWT_APP_SECRET`, `JWT_APP_ID`/`JWT_ACCEPTED_ISSUERS` und `JWT_ACCEPTED_AUDIENCES` müssen zueinander passen. Nach Änderungen an `.env`: `docker compose up -d --force-recreate`. Bei hartnäckigen Problemen `data/prosody` löschen; die Konfiguration wird neu erzeugt.

**Aufnahme-Button fehlt oder Aufnahme startet nicht** – `docker compose logs jibri` prüfen. Häufige Ursachen: zu wenig Arbeitsspeicher, Jibri ist noch mit einer anderen Aufnahme beschäftigt, oder Jibri erreicht `https://MEET_DOMAIN` nicht. Aktuelle Jibri-Versionen nehmen den Ton über PulseAudio im Container auf; ältere benötigen zusätzlich das Kernelmodul `snd-aloop` auf dem Host.

**Aufnahme ist stumm / MP3 ohne Ton** – Das Portal markiert solche Aufnahmen mit „kein Ton“. Auf dem Server `./scripts/diagnose-recording.sh` ausführen: Es prüft die neueste Aufnahme und das Tonsystem in Jibri und sagt, ob beim Test nur niemand zu hören war oder Jibri den Ton wirklich nicht erfasst (Details im [Admin-Handbuch](docs/ADMIN-HANDBUCH.md#aufnahme-ohne-ton)).

**Aufnahme erscheint nicht im Portal** – Prüfen, ob in `data/recordings/<sitzung>/` eine `.finalized`-Datei liegt. Fehlt sie, wurde `finalize.sh` nicht ausgeführt: Ausführungsrecht prüfen (`chmod +x jibri/finalize.sh`) und `docker compose logs jibri` ansehen.

**E-Mails kommen nicht an** – Unter „Benachrichtigungen“ ganz unten steht zu jeder Nachricht der Fehler. Häufig: falscher Port/Verschlüsselung (587 = STARTTLS, 465 = SSL/TLS), falsches Passwort, oder der Mailserver erlaubt die Absenderadresse nicht. Mehr im [Admin-Handbuch](docs/ADMIN-HANDBUCH.md#e-mail-einrichten).

**Admin-Passwort vergessen** – siehe [Admin-Handbuch](docs/ADMIN-HANDBUCH.md#admin-passwort-vergessen).

**Status „Fehlgeschlagen“** – Die Fehlermeldung steht direkt an der Aufnahme. Bei Problemen mit Key oder Projekt in der GUI unter „SpeechMind“ „Verbindung testen“. Danach an der Aufnahme „Erneut versuchen“. Ist der Upload bereits gelungen, fragt „Erneut versuchen“ nur das Ergebnis neu ab, ohne doppelt hochzuladen.

## Entwicklung

Das Portal lässt sich ohne Jitsi lokal starten:

```bash
cd portal
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
export PORTAL_SECRET_KEY=dev JWT_APP_SECRET=dev \
       PORTAL_ADMIN_EMAIL=admin@example.com PORTAL_ADMIN_PASSWORD=adminadmin1 \
       DATA_DIR=./dev-data RECORDINGS_DIR=./dev-recordings
uvicorn app.main:app --reload
```

Tests (ohne Jitsi, eigene Testdatenbank):

```bash
cd portal && pip install pytest && python -m pytest -q tests
```

Die GitHub-Pipeline führt außerdem Chromium-Tests für die Kalender-/Urlaubsansicht (einschließlich mehrfachen Speicherns mit beibehaltenem Zeitraum und Zoom), Seminare/Organisation, Aufgaben, Umfragen und Boards aus. Die erfolgreiche Abnahme für [PR #184](https://github.com/derdigitalaffine/takt-platform/pull/184) mit **660 Python-Tests** und sämtlichen sechs grünen Portal-CI-Jobs ist [dokumentiert](docs/kalender-urlaub-umsetzungsstand.md).

Eine Jibri-Aufnahme lässt sich simulieren, indem man in `dev-recordings/<name>/` eine MP4-Datei, eine `metadata.json` mit `{"meeting_url": "https://meet.example.com/<raum>"}` und eine leere Datei `.finalized` ablegt.

Projektstruktur:

```
portal/app/
├── main.py              Routen: Login, Zwei-Faktor, Meetings, Aufnahmen, Verwaltung
├── routes_shortlinks.py Kurzlinks, Weiterleitung, QR-Generator
├── routes_forms.py      Formulare: Baukasten, Teilen, Auswertung, Ausfüllen
├── shortlinks.py        Kurzlink-Logik, Statistik, QR-Codes (SVG/PNG/JPG)
├── forms.py             Formular-Logik: Prüfung, Export CSV/JSON, Auswertung, Mails, Freigaben
├── twofa.py             Zwei-Faktor: TOTP (RFC 6238), Mail-Code, Notfallcodes
├── worker.py            Aufnahmen finden, MP3 erzeugen, Upload, Statusabfrage
├── notify.py            Benachrichtigungs-Engine (SMTP/IMAP, Warteschlange, Anhänge)
├── mailtpl.py           Bearbeitbare E-Mail-Vorlagen
├── planning.py          Besprechungen planen, Einladungen versenden
├── ics.py               Kalendereinladungen (iCalendar, RFC 5545)
├── rsvp.py              Zu-/Absagen aus dem IMAP-Postfach auswerten, Postfach-Diagnose
├── access.py            Liste der Portal-Räume für Prosody
├── chat.py              Chatprotokolle und Umfragen aus Portal-Räumen
├── branding.py          Design & Branding (Farben, Logo verkleinern, Favicon, Theme-CSS)
├── proxy.py             Reverse Proxy: Caddyfile erzeugen (inkl. Kurz-Domain und Modul-Domains), Zertifikate prüfen
├── modhosts.py          Eigene Domains je Modul: öffentliche Pfade, Prüfung
├── links.py             Öffentliche Links je Modul (Portal- oder Modul-Domain)
├── krank.py             Krankmelder: Meldewege, Prüfregeln, Verschlüsselung, Mails, PDF, Löschfrist, Import
├── routes_krank.py      Krankmelder: /krank (öffentlich, einbettbar), Statusseite, /krankmelder (Verwaltung)
├── updates.py           Update-Hinweis (Versionsabgleich)
├── about.py             Angaben für „Über dieses Portal“ (Komponenten und Lizenzen)
├── user_import.py       Benutzer per CSV importieren (Vorlage, Prüfung, Übernahme)
├── polls.py             Terminumfragen: Vorschläge, Auswertung, Einladungen, Termin festlegen
├── routes_polls.py      Terminumfragen: Verwaltung und öffentliche Abstimmung
├── bookings.py          Terminbuchung: Zeitfenster, Buchen/Verschieben/Absagen, Erinnerungen, Export
├── routes_bookings.py   Terminbuchung: Kalender, Terminliste, öffentliche Buchung, Kalender-Abo
├── votes.py             Abstimmungen: Fragearten, Geheimhaltung, Wählerverzeichnis, Codes, Auszählung, Protokoll
├── routes_votes.py      Abstimmungen: Verwaltung, Live-Modus, öffentliches Abstimmen
├── resources.py         Ressourcenbuchung: Zeitraum, Belegung, Preise, Status, PDF, Kalender, Ablage
├── holidays.py          Feiertage je Bundesland (für Wochenend-/Feiertagspreise)
├── routes_resources.py  Ressourcen: Verwaltung, Buchungen, Übergabe, Serien, Kalender teilen, Feiertage
├── routes_resources_public.py  Ressourcen: Katalog, Buchen, Buchung verwalten, iCal/Web-Kalender
├── payments.py          Zahlungen: PayPal Checkout (Orders v2, Webhook), Überweisung, bar, Erstattung, Fristen
├── routes_payments.py   Zahlungen: Zahlseite, PayPal-Rückkehr/Webhook, Übersicht, Einstellungen
├── fees.py              Gebühren in Formularen und Online-Anträgen
├── cli.py               Notfall-Werkzeug (Passwort setzen, Admin machen, Zwei-Faktor zurücksetzen)
├── speechmind.py        Client für die SpeechMind GraphQL API v2
├── security.py          Passwörter, Verschlüsselung, CSRF, Jitsi-JWT
├── db.py                Datenmodell (SQLAlchemy, SQLite) mit automatischer Migration
├── templates/           Jinja2-Vorlagen
└── static/              app.css, app.js, form-builder.js, form-fill.js, charts.js und vendor/
prosody/                 Prosody-Module: Zugang zu Portal-Räumen, Moderation, Chat und Umfragen
```

**Mitmachen:** Fehler melden, Verbesserungen vorschlagen oder als Pull Request einreichen – gerade Erfahrungen aus anderen Verwaltungen sind willkommen.

## Lizenz

Freie Software unter der **MIT-Lizenz**, siehe [LICENSE](LICENSE): verwenden, kopieren, verändern und weitergeben – auch in Ihrer Verwaltung –, solange der Urheberrechts- und Lizenzhinweis erhalten bleibt. Ohne Gewährleistung.

Verwendete Komponenten stehen unter eigenen freien Lizenzen (u. a. Jitsi Meet Apache-2.0, Prosody MIT, Caddy Apache-2.0, Bootstrap MIT, Font Awesome Free CC BY 4.0/OFL/MIT, Chart.js MIT, FullCalendar MIT); die vollständige Liste zeigt das Portal unter **Über dieses Portal**. SpeechMind ist ein kommerzieller Dienst der SpeechMind GmbH; dieses Projekt ist kein offizielles SpeechMind-Produkt.


### Aktuelle Erweiterungen: Navigation, Umlaufauswertung und GIS

- Sechs einklappbare Aufgabenbereiche, Kontextnavigation und persönliche Expansion im Benutzerkonto.
- Eigene Umlaufauswertungen mit Dokumentfortschritt, Empfängerstatus, Fassungen und CSV/JSON; klarer Handlungsbedarf in Dashboard, Leseansicht und E-Mail. Erweiterte Einstellungen für Dokumentreihenfolge und ausdrückliche Freigaben durch aktive Vertretung.
- Öffentliche ALKIS-Flurstückssuche und Kartenklick-Auskunft ohne Eigentümerdaten, Mehrfachauswahl und Formularübernahme. Amtlicher RLP-Katalog für DTK5, LiKa, Verwaltungsgrenzen und kommunale Bebauungspläne. WMS-Operationsadressen, echte WMTS-Matrixkennungen, Zeitdimensionen und GML/GeoJSON-Verarbeitung berücksichtigen die Dienstmetadaten.

Einrichtung und Grenzen: [GIS/Karten](docs/GIS-KARTEN.md), [Umläufe und Sammelmappen](docs/UMLAEUFE-UND-SAMMELMAPPEN.md), [Benutzerhandbuch](docs/BENUTZERHANDBUCH.md).


## Seminare und Lehrgänge

Das abschaltbare Modul integriert eine kompakte Reihenplanung mit optionalem Assistenten, wechselnden Orten, internen und externen Dozenten sowie hybrider Teilnahme. Abonnements informieren über neue Termine; Einzelbuchung, Reihenbuchung, feste Teilnehmergruppen, Wartelisten, Formulare, zeitgesteuerte Unterlagen, Anwesenheit und Bescheinigungen pro Termin oder Reihe ergänzen den Ablauf. Bestehende Portalrechte und Benachrichtigungen bleiben maßgeblich. [Einrichtung und Bedienung](docs/SEMINARE-UND-LEHRGAENGE.md).
