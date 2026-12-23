# Umfragen & Abstimmungen

Im Hauptmenü: **Kommunikation → Umfragen & Abstimmungen**. Hier finden Sie Live-Umfragen, Abstimmungen und Terminumfragen. **Formulare bleiben eigenständig** unter Formulare & Vorgänge.

## Passenden Ablauf wählen

**Neu erstellen** öffnet drei sichtbare Auswahlkarten:

| Auswahl | Geeignet für | Teilnahme |
|---|---|---|
| Live-Umfrage | Veranstaltung, Feedback, Quiz, Wortwolke, Pinnwand und Q&A | QR-Code oder Link, ohne Anmeldung; je Gerät und Frage eine änderbare Antwort; bei offenen Beiträgen mehrere Beiträge nach Einstellung |
| Abstimmung | Einfache Entscheidungen bis zur förmlichen Wahl | Persönliche Einladungen, öffentlicher Link mit E-Mail-Bestätigung oder Einmalcodes |
| Terminumfrage | Gemeinsamen Termin finden | Öffentlicher Link oder persönliche Einladung; Ja / Wenn nötig / Nein |

Live öffnet direkt die erste Frage. Ein Titel muss nicht vorab eingegeben werden. Der Entwurf heißt zunächst „Live-Umfrage“; Titel und Begrüßung können unter Einstellungen geändert werden. **Anlegen startet keine Teilnahme.**

Eine neue unkomplizierte Abstimmung verwendet anonym gespeicherte Stimmen und sofort sichtbare Ergebnisse. Der öffentliche Zugang verlangt eine bestätigte E-Mail-Adresse; für spontane Teilnahme ohne E-Mail ist die Live-Umfrage geeignet. **Teilnahme & Wahlregeln** enthält weiterhin alle Einstellungen für Einladungen, Geheimhaltung, Codes, Ergebnisfreigabe und Änderbarkeit. Bestehende Abstimmungen behalten ihre Regeln.

## Gemeinsame Orientierung

| Bereich | Aufgabe |
|---|---|
| Fragen | Fragen und Antwortmöglichkeiten vorbereiten; bei Terminumfragen die Vorschläge |
| Teilnahme | Link und QR-Code weitergeben; bei Abstimmungen und Terminumfragen einladen und Freigaben verwalten |
| Durchführung | Teilnahme ausdrücklich starten, anhalten oder beenden; live moderieren |
| Ergebnisse | Antworten auswerten und exportieren; bei Terminumfragen den Termin festlegen |
| Einstellungen | Regeln, Titel und Ablauf; Aufbewahrung und Archivierung |

Die Funktionen unterscheiden sich je nach Anlass, die Orientierung bleibt gleich. Nur berechtigte Aktionen erscheinen. Geteilte Lesezugänge führen direkt zu den Ergebnissen. Bestehende `/votes`, `/polls`, öffentliche Links und Favoriten bleiben nutzbar; die bisherigen Übersichten verwenden den gemeinsamen Arbeitsbereich.

## Live vorbereiten und durchführen

1. **Neu erstellen → Live-Umfrage vorbereiten**.
2. Frageart wählen, Frage und gegebenenfalls Antwortmöglichkeiten eintragen. **Frage hinzufügen** speichert den Entwurf. Bei Fehlern bleiben die Angaben erhalten.
3. Unter **Einstellungen** bei Bedarf Titel, Begrüßung und Ablauf anpassen. Standard: **Moderiert**, Frage für Frage. **Frei** stellt alle Fragen gleichzeitig bereit.
4. Unter **Teilnahme** Link kopieren oder QR-Code herunterladen. Der Link kann vorab verteilt werden; Antworten sind erst nach dem Start möglich.
5. **Durchführung → Teilnahme starten**. Die aktuelle Frage, Antworten und **Nächste Frage** stehen im Mittelpunkt. Fragenübersicht ermöglicht gezielte Sprünge und zeigt Beiträge, die auf Freigabe warten.
6. **Präsentieren** öffnet die Beamer-Ansicht in einem separaten Tab. Änderungen der aktuellen Frage werden auch in der Moderation berücksichtigt. Der letzte Schritt hat keine weitere Folgefrage.
7. Wortwolken und offene Beiträge lassen sich moderieren. Bei neu eingegangenen Beiträgen aktualisiert **Beiträge aktualisieren** die bearbeitbare Liste. Quiz bietet weiterhin Lösungen, Freigabe, freiwillige Rangliste und Timer; beim Wechsel zur nächsten Frage gelten die bisherigen Quiz-Sperrregeln.
8. **Teilnahme beenden** erhält alle Antworten und führt zu den Ergebnissen. Erneutes Öffnen einer Live-Umfrage bleibt ausdrücklich möglich.

Die Live-Vorschau lädt den aktuellen Stand automatisch. Bei Verbindungsfehlern erscheint ein Hinweis; ein neuer Versuch erfolgt automatisch. CSV-Exporte und Wortwolken-PNG sind unter Ergebnisse verfügbar. Neue Fragen, Reihenfolge, Löschen und bewusstes Zurücksetzen liegen in der Vorbereitung, damit Routine-Steuerung und Datenpflege getrennt bleiben.

## Wiederfinden und aufbewahren

Suche, Art und **Anzeigen** (meine/geteilte, von mir erstellt, mit mir geteilt; für Admins zusätzlich alle im Portal) lassen sich kombinieren. Der Wechsel zwischen **Aktuell**, **Archiv** und **Papierkorb** erhält die Filter. Antwortzähler und Suchergebnisse stammen ausschließlich aus zugänglichen Objekten.

Ungenutzte Entwürfe kommen für 30 Tage in den Papierkorb. Verwendete Umfragen werden geschlossen und archiviert. Ergebnisse, Rechte und öffentliche Datenmodelle bleiben erhalten. Wiederherstellen startet keine Teilnahme. Festgeschriebene förmliche Abstimmungen werden nicht erneut geöffnet.

## Technische Prüfung

`python -m pytest -q tests` im Verzeichnis `portal` prüft die bestehenden Funktionen und den neuen Arbeitsbereich einschließlich Rechten, Modulschaltern, Filterkombinationen, Formularabgrenzung, direkten Live-Entwürfen, Fehlererhalt, Rücksprungzielen und Archiven.

Der Chromium-Job `surveys-browser` prüft Anlage ohne vorgeschalteten Titel, Fragefehler und Korrektur, Teilnahme mit einem zweiten Browserkontext, Moderation per Tastatur, separate Präsentation, Exporte, unkomplizierte Abstimmungen und mobile Ansichten in Hell/Dunkel. Screenshots und Serverlog stehen sieben Tage im CI-Artefakt `surveys-browser`. Der bestehende Aufgaben-Browserjob prüft weiterhin den gemeinsamen Seitenkopf. Eine manuelle Screenreader-Abnahme ist zusätzlich erforderlich.


## Eigene Terminvorschläge durch Teilnehmende

Im Assistenten einer Terminumfrage unter **Einstellungen → Termine durch Teilnehmende**
kann die planende Person zusätzliche Vorschläge erlauben (standardmäßig ausgeschaltet).
Die Freigabepflicht ist voreingestellt. Öffentliche und persönliche Teilnahmelinks
unterstützen Datum, Beginn, optionales Ende und einen kurzen Hinweis. Gäste können
auch ohne vorherige Stimmabgabe einen Termin vorschlagen; sie erhalten dafür einen
persönlichen Teilnahmelink. Bereits gespeicherte Antworten bleiben unverändert.

- **Mit Freigabe:** Nur die vorschlagende Person und die planende Person bzw.
  Administration sehen den offenen Vorschlag. Unter **Durchführung** kann die
  planende Person ihn freigeben oder ablehnen. Erst die Freigabe erzeugt eine
  öffentliche Terminoption und löst die dafür konfigurierten E-Mails aus.
- **Ohne Freigabe:** Der Termin steht direkt nach dem Speichern zur Auswahl.
  Für öffentliche Links wird die Freigabepflicht empfohlen.
- **Benachrichtigungen:** E-Mail an die planende Person; optional an bereits
  Abstimmende oder alle bekannten Teilnehmenden mit E-Mail-Adresse; optional
  eine Bestätigung an die vorschlagende Person bei moderierter Freigabe.
  Standardmäßig sind diese E-Mails ausgeschaltet. Es gibt keine E-Mail bei
  ausstehenden oder abgelehnten Vorschlägen. Versandlimits verhindern Missbrauch;
  Adressen und private Teilnahmelinks anderer Personen werden nicht weitergegeben.
- **Schutz:** Doppelte und vergangene Termine, geschlossene und archivierte
  Umfragen sowie nicht autorisierte Freigaben werden zurückgewiesen.
  Neu hinzugekommene Termine bleiben bei parallelen Bearbeitungen erhalten;
  alte Stimmen werden nicht um fiktive Ja- oder Nein-Antworten ergänzt.

## Terminumfragen an Einzelpersonen und Verteiler versenden

Unter **Teilnahme → Teilnehmende oder Verteiler hinzufügen** gibt es zwei
Einladungsarten, auch bei einer bereits bestehenden Umfrage:

- **Persönliche Einzel-Einladungen:** Jede ausgewählte Person erhält ihren
  eigenen Bearbeitungslink. Damit kann sie bis zum Ende ihre Antwort ändern.
  Den persönlichen Link nicht an eine Verteileradresse senden oder weitergeben.
- **Verteiler / öffentlicher Teilnahmelink:** Jede ausgewählte Adresse erhält
  denselben öffentlichen Link; die Adresse zählt nicht als Person und nicht als
  offene Antwort. Jedes Mitglied des Verteilers gibt eine eigene Antwort ab und
  erhält danach seinen eigenen Bearbeitungslink. Auf Wunsch lässt sich ein
  Verteiler gezielt erneut einladen. Die automatische Erinnerung an offene
  Einzelpersonen wird nicht an ganze Verteiler gesendet.

Eine persönliche Einladung, die versehentlich an einen Verteiler ging, kann in
der Teilnehmendenliste über **Als Verteiler umstellen** korrigiert werden. Prüfen
Sie die ursprüngliche Verteileradresse; bei vorhandener Antwort muss sie
ausdrücklich eingetragen werden. Der bisherige persönliche Bearbeitungslink
wird zurückgezogen. Vorhandene Antworten und Terminvorschläge bleiben erhalten.
Die Umstellung stellt keine bereits überschriebenen Antworten wieder her. In
einer geöffneten Umfrage wird der öffentliche Link zum Versand vorgemerkt;
bei einem Entwurf erfolgt der Versand nach Freischaltung. Ein bewusst
abgeschalteter öffentlicher Link muss vorher ausdrücklich aktiviert werden.

Der öffentliche Link bleibt auch bei einem bereits angemeldeten Portal-Konto
oder einem Browser mit einer früheren Teilnahme öffentlich. Die eigene
Teilnahme wird ausschließlich über die ausdrücklich gewählte Bearbeitung
geöffnet. Auf einem gemeinsam verwendeten Gerät kann eine andere Person eine
neue Gastteilnahme starten. Eine bereits vorhandene Antwort eines Portal-Kontos
wird durch erneutes Absenden der öffentlichen Seite nicht stillschweigend
überschrieben.
