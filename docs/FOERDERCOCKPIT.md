# Fördercockpit: interne Grundstrecke

Entscheidung zu [#641](https://github.com/derdigitalaffine/takt-platform/issues/641):
Ein Fördervorhaben ist die dauerhafte Identität des kommunalen Vorhabens. Ein
oder mehrere Förderverfahren verweisen darauf. Ein Verfahren ist weder eine
Akte noch ein Bürgerantrag. TAKT-Organisationen und Benutzerkonten bleiben
führend für Körperschaften, Einheiten und Personen. Akten, Belege und Aufgaben
sollen später über ihre bestehenden TAKT-Identitäten verknüpft, nicht in diesem
Modul doppelt gespeichert werden. Es gibt keinen Programmkatalog und keinen
Versand an Fördergeber.

## Mit fiktiven Daten erproben

1. Im bestehenden Modulmenü „Fördercockpit“ einschalten. Neuinstallationen und
   Updates lassen es aus. Die Daten bleiben beim Abschalten erhalten.
2. Unter „Organisation“ als Portaladministrator einer **aktiven Person** an der
   **antragstellenden Körperschaft** das passende Mandat geben: „Fördercockpit:
   lesen“, „Fördercockpit: erfassen“ oder „Fördercockpit: prüfen“. Die Mandate
   werden nicht vererbt: Ein Mandat der Verbandsgemeinde umfasst keine
   Ortsgemeinde. Die Moduladministration allein darf keine Vorhaben lesen.
3. Über „Formulare & Vorgänge“ das Fördercockpit öffnen. Mandatsträger filtern
   nach Titel/Körperschaft; beim Blättern bleiben die Filter erhalten. Mit
   Erfassungsmandat ein Vorhaben und seine Förderverfahren anlegen. Ähnliche
   Einträge werden nicht automatisch zusammengeführt. Pro Verfahren können
   der interne Status und eine manuell geprüfte HTTPS-Programmquelle gepflegt
   werden. TAKT ruft die Quelle nicht ab und leitet keine Frist daraus ab.
4. Über „Federführung und Vertretung bearbeiten“ eine aktive Person der
   zuständigen Einheit mit Erfassungsmandat für die Körperschaft hinterlegen.
   Die optionale Vertretung muss eine andere berechtigte Person sein. Die
   Eintragung ändert keine Berechtigung und löst keine Nachricht aus.
5. Mit Prüfmandat den aktuellen Vorhabenstand im Detail über „Prüfung intern
   vermerken“ dokumentieren. Wer in derselben Körperschaft auch erfassen
   darf, kann dort keinen Prüfvermerk setzen. Spätere Änderungen lassen
   frühere Vermerke im Verlauf; der neue Stand ist erneut zu prüfen.

Die Entwicklung ist additiv und hat noch keine Freigabe für reale Bestände.
Die zuständige Einheit kann mit Erfassungsmandat innerhalb derselben
Körperschaft geändert werden. Der Verlauf protokolliert Zeitpunkt, Person und
beide Organisationsreferenzen. Namen werden nur aufgelöst, solange beide
Einheiten weiterhin derselben Körperschaft zugeordnet und aktiv sind.

Beim Wechsel der zuständigen Einheit werden die personellen Zuordnungen
aufgehoben. Verlieren hinterlegte Personen ihre aktiven Voraussetzungen,
erscheint „Zuordnung prüfen“. Bei einem Mandatsentzug greifen die verbliebenen
Rechte auch in einer bereits angemeldeten Sitzung: Leserecht erlaubt weiterhin
das Lesen, aber keine Erfassung oder Prüfung.

Interne Prüfvermerke sind keine Bestätigung eines Bescheids und keine
rechtliche Fristfeststellung. Ein Belegentwurf verbindet ein konkretes
Verfahren mit einer vorhandenen DMS-Datei, ohne sie zu kopieren. Der Bezug
speichert Eintrags- und Datei-ID, gespeicherte Prüfsumme und Dateischlüssel:
Eine gelöschte oder ersetzte Datei liefert keine Metadaten oder Downloads.
Bei Wiederherstellung derselben Datei gelten erneut die aktuellen DMS-Rechte.
Die Darstellung und der Download erfordern zusätzlich das Fördermandat.
Belegentwürfe ändern weder die Vorhabenversion noch den Prüfvermerk und
erscheinen nicht im allgemeinen Änderungsverlauf.

Eine Person mit eigenem Prüfmandat und aktuellem Zugriff auf dieselbe
DMS-Datei kann die Abschrift am Bescheid prüfen. Die erfassende Person kann
ihren Entwurf auch nach einem Rollenwechsel nicht selbst bestätigen.
Die Prüfung ist kein aktiver Fristtermin und löst keine Aufgabe aus.
Im selben Verfahren lassen sich zwei einzeln geprüfte Abschriften aus
verschiedenen, aktuell lesbaren DMS-Dateien gegenüberstellen. Die zweite
Auswahl ist ein Änderungsbescheid. TAKT stellt beide Fundstellen und
Kalenderdaten gegenüber, ohne eine Reihenfolge aus DMS- oder Belegdaten
abzuleiten, einen Stand zu ersetzen oder eine Frist festzusetzen.
Wirksame Fristen, bestätigte Bescheidrevisionen, Aufgabenverknüpfungen,
Nachweise und Pilotabnahme folgen separat. Der Verlauf ersetzt kein förmliches Aktenjournal.
