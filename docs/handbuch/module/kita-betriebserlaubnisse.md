# Kita-Betriebserlaubnisse

**TAKT-Benutzeranleitung · Stand: Dezember 2026**

[Alle Anleitungen](../../BENUTZERHANDBUCH.md) · [Grundlagen und Anmeldung](../grundlagen.md) · [Aufgaben](aufgaben.md) · [Ablage (DMS)](ablage-dms.md) · [Vertretungen](abwesenheiten.md)

Interner Facharbeitsplatz für Betriebserlaubnisse, Testate, Auflagen, Schulungen, Ansprechpartner und die jährliche Anpassung zum 31.05.

**Im Portal:** **Kindertagesstätten → Kita-Betriebserlaubnisse** (`/kita-betriebserlaubnisse`).

## Schnellstart

1. **Kita-Betriebserlaubnisse** im Modulmenü öffnen. Das Dashboard zeigt den Handlungsbedarf und die Einrichtungen mit ausgeschriebenen Ampelzuständen.
2. Unter **Einrichtungen** im Einrichtungsvergleich filtern oder in der Matrix direkt ein Testat öffnen. Über den Namen der Kita gelangst du zur **Einrichtungsakte**. Fachangaben änderst du mit dem passenden Bearbeitungsrecht über **Bearbeiten**.
3. Über **Aufgabe** die zuständige Person, Frist, Priorität und Arbeitsauftrag auswählen. Die echte TAKT-Aufgabe erscheint sowohl im Fachmodul als auch im gemeinsamen Aufgabenbereich.
4. Über **E-Mail** einen Entwurf für eine Anfrage oder Auflage öffnen. Empfänger, Betreff und Text prüfen. Erst ein ausdrücklicher Klick verschickt die Nachricht bei eingerichteter SMTP-Verbindung; alternativ den Entwurf kopieren oder im eigenen E-Mail-Programm öffnen.
5. Dokumente im jeweiligen Fachdatensatz hochladen; sie liegen in der geschützten TAKT-Dokumentenablage. Frühere Fassungen bleiben erhalten.

Auf der TAKT-Startseite steht zusätzlich eine ein- und ausblendbare Kita-Kachel mit überfälligen Nachweisen, Handlungsbedarf und Direktlinks bereit.

![Kita-Betriebserlaubnisse, Register Einrichtungen mit Filterung und Testatmatrix](../bilder/personal-fachverfahren/kita-einrichtungsvergleich.webp)

*Die Vergleichsansicht trennt Fachstatus, Fristen und Erfassungsstand. Fehlende Testate werden ausdrücklich angezeigt. Ausschließlich fiktive Beispieldaten.*

## Aufgaben und Vertretungen

Die Registerkarte Aufgaben zeigt Status und Zuständigkeit; Filter für Einrichtung, eigene Aufgaben und Vertretung. Es existiert nur ein nativer Aufgabendatensatz. Personen mit aktiver Kita-Lese- oder Bearbeitungsberechtigung sind zuweisbar. Der Fachvorgang bleibt die Quelle; eine erledigte Aufgabe ersetzt nicht das fachliche Prüfen und Aktualisieren des Nachweises. Bearbeiter können Aufgaben zuweisen und planen; zugewiesene Leser können den Arbeitsstatus bearbeiten. Bestätigte, zeitlich aktive Vertretungen mit eigener Kita-Berechtigung dürfen vertretene Aufgaben bearbeiten und erhalten entsprechende Benachrichtigungen. Das Modul vergibt keine zusätzlichen Fachrechte an Vertretungen ohne eigene Modulberechtigung.

Der administrative Vorlauf (Standard sechs Monate für Testate, drei für Schulungen; Nachreichung/Auflage 30 Tage) wird für zugewiesene Aufgaben mit Fälligkeit als native TAKT-Aufgabenerinnerung mit kalendermonatsgenauer Berechnung geführt. Änderung von Zuständigkeit, Aufgabenfrist und Vorlauf wird übernommen. Fälligkeit und Fachfrist bleiben bewusst unterscheidbar. Nicht zugewiesene Fachfristen erscheinen im Dashboard, lösen aber keine personenbezogenen E-Mails aus. SMTP muss eingerichtet sein.

## E-Mail-Signatur

Im eigenen Benutzerprofil unter **Persönliche E-Mail-Signatur** mehrzeiligen Klartext hinterlegen. Die Vorlagen verwenden die eigene Signatur; es wird keine feste Unterschrift einer anderen Person mitgeliefert. Direkt aus dem Fachmodul über Signatur erreichbar. Die Signatur ist getrennt von freiwilligen Formular-Vorbelegungen verschlüsselt gespeichert.

## DMS und Datenübernahme

Die Administration aktiviert Kita-Modul, Aufgaben und Ablage. Das originale ZIP kann einmalig auf einer leeren Fachakte importiert werden. Die PDFs werden direkt in den geschützten DMS-Bereich übernommen; das ZIP wird nicht entpackt und enthält keine übernommenen Nutzerkonten oder Passwörter. Bereits vorliegende lokale Bestandsnachweise können administrativ unter Dokumente in das DMS übertragen werden. Bei Fehlern bleiben die ursprünglichen Bytes erhalten. Im DMS sind die Fachnachweise über die Fachrechte lesbar und einsortierbar, Upload und Versionierung erfolgen im Kita-Modul. Keine allgemeine DMS-Schreibfreigabe, keine KI-Indexierung, keine Löschung verknüpfter DMS-Nachweise über die normale Ablage.

## Freigabe und Grenzen

Standardmäßig deaktiviert. Alle Kita-Fachrechte gelten organisationsweit für die Einrichtungen dieses Moduls; Administratoren verfügen gemäß allgemeinem TAKT-Rechtemodell über beide Rechte. Fachliche Rhythmen und Rechtsgrundlagen sind intern zu bestätigen. Eine Erneuerungsaufgabe ändert den fachlichen Testatstatus nicht automatisch. Die konkrete Datenübernahme vor Produktivfreigabe mit dem Originalbestand vergleichen. Sichere Aufbewahrung und Löschkonzept organisatorisch festlegen.


## Organisation und Einrichtungsvergleich

Kita-Fachakten sind eindeutig mit Organisationseinheiten des Typs Kita verbunden. Bereits bestehende Fachakten werden einmalig unter „Importiert von – Kita-Betriebserlaubnisse“ als neue Knoten aufgenommen. Die Zuordnung wird beim Verschieben, Umbenennen oder Neustart nicht verändert. Neue Kitas im Organisationsbaum anlegen und dort „Kita-Fachakte anlegen“ wählen, oder im Fachmodul eine vorhandene aktive Kita auswählen. Stammdaten werden zentral gepflegt. Verknüpfte Knoten können nicht gelöscht oder in andere Typen umgewandelt werden; Inaktivierung bleibt möglich.

Die Vergleichsansicht trennt Genehmigungsstand, Fachfristen, Erfassungsstand und Aufgaben. „9/9 erfasst“ bedeutet nicht, dass die Betriebserlaubnis erteilt ist. Die Ansichten Kompakt, Mit Details und Testate vergleichen, die Such-/Statusfilter sowie die mobile Kartenansicht verwenden dieselben Fachdaten.

## Fachgruppe und Aktenplan

Unter Einstellungen eine vorhandene Benutzergruppe koppeln. Aktive Mitglieder erhalten dynamisch Kita-Lese- und Bearbeitungsrechte, ohne die individuellen Rechte zu verändern. Die Gruppe unterliegt den vorhandenen Schutzregeln für berechtigungsrelevante Gruppen. Beim Austritt aus der Gruppe endet der zusätzliche Zugriff; individuelle Rechte bleiben unberührt.

Neue Nachweise landen standardmäßig unter „Nicht einsortiert“. Optional Standard-Aktenplanbereich und ein Ersatz-Aktenzeichen einstellen. Ein eigenes Einrichtungsaktenzeichen hat Vorrang; ohne eigenes und ohne Standardaktenzeichen wird die Aktenplannummer verwendet. Alte Einträge im bisherigen Kita-Sonderordner werden beim Update in die Standardablage überführt; manuell in gewöhnliche Ordner einsortierte Einträge bleiben unverändert. In der DMS-Detailansicht kann ein Kita-Bearbeiter nach „Nicht einsortiert“, zum konfigurierten Standardbereich oder in einen Ordner mit eigenen DMS-Schreibrechten verschieben und das Aktenzeichen ändern. Fachrechte bleiben an den einzelnen Nachweis gebunden; Gruppenmitglieder erhalten keine pauschalen Rechte für andere Einträge im Ordner. Löschung und inhaltliche Änderung im allgemeinen DMS bleiben gesperrt.


### E-Mail-Versand

Der E-Mail-Dialog bietet nach Prüfung des bearbeitbaren Entwurfs Direktversand über die zentrale SMTP-Konfiguration, Öffnen eines Entwurfs im lokalen Standard-Mailprogramm und Kopieren. Optional kann für den Direktversand die Konto-E-Mail oder zusätzliche Kontakt-E-Mail aus dem eigenen Profil als Reply-To gewählt werden. Der zentrale Absender bleibt unverändert. Bei bestätigter SMTP-Annahme wird auf Wunsch der Fachvermerk gesetzt; Teilannahme oder unklarer Versandstatus führen nicht automatisch zur Markierung oder Wiederholung. Beim lokalen Mailprogramm oder Kopieren ist nach tatsächlich erfolgtem Versand eine ausdrückliche Bestätigung erforderlich. Der lokale Client unterstützt Reply-To nicht zuverlässig per mailto; bei Bedarf dort einstellen.


### Einrichtungsakte

Die Einzelansicht zeigt die Stammdaten aus der Organisation, den Genehmigungsstand, die Erfassungsquote, offene Fachfristen und aktive TAKT-Aufgaben. Die Abschnittsnavigation führt zur Betriebserlaubnis, zum Handlungsbedarf, zur Jahresanpassung, zu den neun Testatkarten, den Auflagen und Schulungen. Symbole unterscheiden Facharten und Status; Text bleibt auch bei eingeschränkter Farbwahrnehmung sichtbar. Kontextinformationen erscheinen per Maus, Tastaturfokus oder Antippen des Fragezeichens. Dokumente, frühere Fassungen, Aufgaben und E-Mail-Entwürfe sind direkt erreichbar. Die fachliche Fristenlogik bleibt unverändert.


### Arbeitsablauf, Journal und externer Prüfeingang

Das Fachjournal ist mit Kita-Leserechten einsehbar, die Einrichtungsakte zeigt die letzten Ereignisse und gesondert die aus den Bestandsdaten bekannten Datumsangaben. Versandversuche, SMTP-Annahme, bestätigter externer Versand, Fachvermerke, Dateieingänge und Prüfentscheidungen werden unterschieden. Das Journal ist in der Oberfläche nicht editierbar. Der frühere technische Auditbestand bleibt für Administratoren sichtbar.

Im E-Mail-Entwurf kann optional eine befristete Uploadfreigabe erstellt werden (1–30 Tage, Standard 14). Die URL wird in den bearbeitbaren Entwurf eingefügt und kann über TAKT oder den lokalen Mailclient versendet werden. Externe Empfänger erhalten keine Einsicht in Fachakten oder andere Dateien. PDF und makrofreie DOCX werden separat gespeichert, maximal 20 MB je Datei, 5 Dateien und insgesamt 40 MB je Freigabe. Die Fachgruppe prüft eingereichte Unterlagen im Prüfeingang; Annahme speichert die Datei im bestehenden geschützten DMS, bewahrt die vorherige Fassung und erfasst bei Testaten die neuen Datumsangaben. Ablehnung erfordert einen Grund und entfernt die eingereichten Dateibytes. Freigaben sind widerrufbar. Die Dateitypprüfung ersetzt keinen Malware-Scanner; vor Öffnen externe Dateien nach dem lokalen Sicherheitsverfahren prüfen. Eine produktive externe Freigabe setzt eine erreichbare HTTPS-Portaladresse voraus. Die Betriebsverantwortlichen müssen Aufbewahrungs-/Löschfristen für offene Eingänge und Journaldaten festlegen.

Die Dokumentenübersicht unterscheidet vorhandene DMS-Dateien, noch nicht migrierte Bestandsnachweise, fehlende Dateien und nicht einsortierte Nachweise. Aufgabenfilter und fachliche Rücksprünge erhalten den Bearbeitungskontext; Jahresanpassungen werden je Jahr getrennt zugeordnet.
