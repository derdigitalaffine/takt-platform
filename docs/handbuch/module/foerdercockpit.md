# Fördercockpit

Das Fördercockpit ist ein interner Arbeitsbereich, noch nicht für die Nutzung
mit realen Förderakten freigegeben. Ein Vorhaben kann mehrere Förderverfahren
haben. Die Erfassung in TAKT reicht keinen Antrag beim Fördergeber ein.

## Schnellstart

1. Melden Sie sich im Portal an und öffnen Sie **Formulare & Vorgänge →
   Fördercockpit**. Die Liste zeigt nur Vorhaben der Körperschaften, für die Sie
   ein Fördermandat haben. Titelsuche und Körperschaftsfilter bleiben beim
   Blättern erhalten.
2. Wählen Sie mit Erfassungsmandat **Fördervorhaben anlegen**. Geben Sie Titel,
   antragstellende Körperschaft und eine ihrer zuständigen Einheiten an.
3. Öffnen Sie das gespeicherte Vorhaben. Über **Förderverfahren hinzufügen**
   erfassen Sie das Förderprogramm, den Fördergeber und bei Bedarf das
   Aktenzeichen. Vergleichen Sie vorher die vorhandenen Einträge; ähnliche
   Verfahren werden nicht automatisch zusammengeführt.
4. Mit **Zuständige Einheit ändern** übergeben Sie das Vorhaben bei Bedarf
   an eine andere aktive Einheit derselben Körperschaft. Der Wechsel erscheint
   unter **Änderungsverlauf**. Wenn sich das Vorhaben zwischenzeitlich geändert
   hat, prüfen Sie den aktuellen Stand, bevor Sie erneut speichern.

## Wer sieht was?

Das Modul ist zunächst ausgeschaltet und hat keine öffentliche Modul-Domain.
Die Portaladministration kann es aktivieren und Lese-, Erfassungs- oder
Prüfmandate für einzelne Beschäftigte an einer Körperschaft vergeben. Ein Mandat der VG
gilt nicht automatisch für deren Ortsgemeinden. Die technische Administration
allein berechtigt nicht zur Einsicht in die Vorhaben.

[Grundlagen: anmelden und im Portal navigieren](../grundlagen.md) ·
[Technische Grundstrecke und offene Ausbaustufen](../../FOERDERCOCKPIT.md)

### Programmquelle nachhalten

Im Förderverfahren können Personen mit Erfassungsmandat über **Programmquelle bearbeiten** die offizielle HTTPS-Adresse und optional das Datum ihrer letzten Prüfung hinterlegen. Leseberechtigte derselben Körperschaft sehen den Link und den Prüfstand. Das Datum dokumentiert die manuelle Prüfung; TAKT ruft die Adresse weder beim Speichern noch beim Anzeigen auf und bewertet die Förderfähigkeit nicht.

Bei gleichem Programm und Fördergeber innerhalb eines Vorhabens warnt TAKT vor einem möglichen Doppeleintrag, sofern ein Aktenzeichen fehlt oder übereinstimmt. Sie können das Verfahren bewusst separat speichern. TAKT führt keine Einträge automatisch zusammen und vergleicht keine anderen Vorhaben.

### Internen Verfahrensstatus dokumentieren

Mit **Status ändern** dokumentieren Erfassungsberechtigte den Stand eines Verfahrens. Neue und bestehende Verfahren starten ohne abgeleiteten Status. Änderungen erscheinen im Verlauf. Das Speichern sendet weder eine Nachricht noch einen Antrag und ändert keine Frist. Bei einer gleichzeitigen Änderung zeigt TAKT den gespeicherten Stand zur erneuten Prüfung.


### Federführung und Vertretung

Mit Erfassungsmandat können Sie im Vorhaben eine Federführung und optional eine andere Person als Vertretung hinterlegen. Zur Auswahl stehen aktive Konten der zuständigen Einheit mit Erfassungsmandat für die antragstellende Körperschaft. Die Eintragung vergibt keine Rechte, erzeugt keine Aufgabe und verschickt keine Nachricht. Wird die zuständige Einheit geändert, hebt TAKT die alten Personenzuordnungen auf. Ist eine hinterlegte Person nicht mehr berechtigt, zeigt TAKT auf der Detailseite „Zuordnung prüfen“. Änderungen erscheinen im Verlauf.

### Vorhabenstand prüfen

Das persönliche Prüfmandat gilt nur in der zugewiesenen Körperschaft. Mit **Prüfung intern vermerken** wird der gelesene Vorhabenstand im Verlauf dokumentiert. Wer in derselben Körperschaft auch ein Erfassungsmandat hat, kann dort keinen Prüfvermerk setzen. Änderungen am Vorhaben lassen den alten Vermerk im Verlauf, der neue Stand ist erneut zu prüfen. Das ist weder eine Bewilligung noch eine Einreichung oder Bestätigung einer rechtlichen Frist.

Wenn Ihr Mandat geändert wird, gelten die neuen Rechte auch ohne erneute Anmeldung. Ein verbleibendes Lesemandat erlaubt keine Erfassung oder Prüfung.


### DMS-Datei als Belegentwurf verknüpfen

Kopieren Sie in der Dokumentenablage den Link des Dateinamens und öffnen Sie
am betreffenden Förderverfahren **DMS-Datei als Belegentwurf verknüpfen**.
Wählen Sie die Belegart und geben Sie bei Bedarf eine Fundstelle sowie das
Ausstellungs- und Eingangsdatum getrennt an. Es wird keine Kopie gespeichert.
Der Entwurf ist nur mit Fördermandat und Leserecht für genau diese DMS-Datei
sichtbar. Er bestätigt keinen Bescheid und setzt keine Frist. Steht der erfasste Eingang
vor der Ausstellung desselben Belegs, weist TAKT im Vorhaben und im Fristvergleich
auf die Datumsangaben hin. Es ändert keines der Daten und entscheidet nicht,
wann ein Bescheid bekanntgegeben wurde.


### Datum aus einem Bescheid vormerken

Öffnen Sie beim verknüpften Bescheid oder Änderungsbescheid **Datum aus diesem Bescheid vormerken**.
Tragen Sie ein dort ausdrücklich genanntes Kalenderdatum und seine eigene Fundstelle ein. Das Datum
bleibt ein **unbestätigter Fristentwurf** und ist nur mit aktuellen Leserechten auf die verknüpfte
DMS-Datei sichtbar. Ausstellungs- und Eingangsdatum sind keine Vorbelegungen. Ein weiterer Bescheid
ersetzt keinen vorhandenen Eintrag. Relative Fristen werden hier nicht berechnet; die Vormerkung
ändert weder Prüfvermerk noch Verfahrensstatus und legt keine Aufgabe oder Erinnerung an.

### Belegtes Kalenderdatum intern festhalten

Nach der unabhängigen Prüfung der Abschrift kann eine andere Person als die
erfassende Person mit Prüfmandat **Datum vom … intern festhalten** öffnen.
Prüfen Sie Datum und Fundstelle am weiterhin lesbaren Original und bestätigen
Sie die Übernahme ausdrücklich. Derselbe Klick erzeugt keinen zweiten Eintrag.
Eine spätere Berichtigung lässt den alten Vermerk sichtbar, solange die Quelle
lesbar ist. Die korrigierte Abschrift muss getrennt geprüft und ggf. erneut
ausdrücklich festgehalten werden.

Der Vermerk gehört nur zu dieser geprüften Abschrift. Er entscheidet nicht,
welche von mehreren Fristen dieselbe Auflage betrifft, ersetzt keine frühere Frist
und löst weder Aufgaben noch Erinnerungen oder einen Versand aus.

### Festhalten eines Datums zurücknehmen

Bei einem irrtümlich festgehaltenen Datum kann eine prüfberechtigte Person, die
die Abschrift nicht selbst erfasst hat, das **Festhalten zurücknehmen** und einen
Grund wählen. Der ursprüngliche Vermerk und der erste Rücknahmegrund bleiben
nachvollziehbar. Die Rücknahme erscheint nur bei weiterhin lesbarer,
unveränderter Originaldatei. Dasselbe Festhalten kann nicht erneut bestätigt
werden. Die geprüfte Abschrift, vorhandene Vergleiche, andere festgehaltene Daten
und die Aufgaben bleiben unverändert. Stimmt die Abschrift nicht, erfassen Sie
stattdessen ihre Korrektur aus derselben Datei.

### Geprüfte Abschriften vergleichen

Wählen Sie unter **Geprüfte Fristabschriften vergleichen** die bisherige Abschrift und
eine Abschrift aus einer anderen Belegdatei, einem Änderungsbescheid. Beide Angaben
müssen einzeln geprüft sein. TAKT zeigt die gewählte Reihenfolge sowie Datum, Fundstelle
und Belegdatei nebeneinander; es sortiert oder ersetzt keine Fristen automatisch.

Mit **Diesen Vergleich bestätigen** hält eine prüfberechtigte Person, die keine der
beiden Abschriften selbst erfasst hat, genau dieses Paar fest. Die Bestätigung ist
beim erneuten Öffnen desselben Vergleichs sichtbar, solange beide Dateien unverändert
und zugänglich sind. Ein weiterer Nachtrag kann separat verglichen werden; das ältere
Paar bleibt gespeichert. Die Bestätigung ändert keine wirksame Frist, ersetzt keine
Abschrift und löst keine Aufgabe aus.

Unter **Bestätigte Vergleiche und Rücknahmen** lassen sich im Verfahren bis zu zehn
der zuletzt bestätigten Paare erneut öffnen. Die Liste zeigt nur Paare, deren beide
Originaldateien noch unverändert und für Sie lesbar sind.

Eine unabhängige prüfberechtigte Person kann über **Rücknahme vorbereiten** einen
Grund auswählen und die Bestätigung zurücknehmen. Das erscheint am Vergleich und im
Verlauf. Der ursprüngliche Vermerk und der erste Rücknahmegrund bleiben gespeichert.
Dasselbe Paar lässt sich nicht erneut bestätigen. Andere Paare, Abschriften,
wirksame Fristen und Aufgaben bleiben unverändert.

### Geprüfte Abschrift aus derselben Datei korrigieren

Ist Datum oder Fundstelle falsch übertragen, öffnen Sie an der geprüften Abschrift
**Abschrift vom … korrigieren**. Speichern Sie Datum und Fundstelle aus derselben
Belegdatei als neuen Entwurf. Die vorherige Abschrift, ihre Prüfung und bereits
festgehaltene Vergleiche bleiben erhalten. Es kann nur eine direkte Korrektur
je Abschrift geben. Eine andere berechtigte Person prüft die Korrektur am
Original; bis dahin bleibt sie unbestätigt. Bei einer anderen Datei verwenden
Sie stattdessen den Beleg- und Vergleichsweg. Dadurch wird keine wirksame Frist
festgesetzt.
