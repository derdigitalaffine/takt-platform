# Belegte Regelpreise für Ressourcen

Der vorhandene Tarif × Raumoption × Nutzungsart × Geltungszeitraum bleibt die führende Mietpreisquelle. Die Buchung speichert die tatsächlichen Positionen in `ResourceBooking` und die konkrete Regel/Fundstelle pro Nutzungstag in `ResourceBookingRentReview`. Die Regelpreise sind keine Kopie des prozentualen Grundpreises.

## Sicherer Pilot

- Standard bleibt die bisherige Preisberechnung. Berechtigte können explizit „Belegte Regelpreise · Tagesanfragen mit Freigabe“ wählen. Bis zur fachlichen Vollabnahme keine bestehende öffentliche Ressource umstellen.
- Der Regelmodus setzt `online_price_review=true`, damit ein älterer Stand keine neuen öffentlichen Anfragen mit Altpreisen annimmt. Abbrechen bedeutet zunächst pausieren, nicht stillschweigend die Legacy-Preise reaktivieren. Ein Rollback erfordert zusätzlich die Sperrung der operativen Bearbeitung aller offenen Regelanfragen, da eine alte Version den Preisnachweis bei der Entscheidung noch nicht versteht.
- Nur einzelne zusammenhängende Tagesanfragen (ganze Ressource, einzelner Teilraum oder explizit hinterlegtes Bündel) mit Verwaltungsfreigabe. Jede Tagesmiete inklusive Folgetag stammt aus exakt einer gültigen Regel mit unveränderter veröffentlichter Rechtsquelle. Ein fehlender oder manueller Preis führt nicht zu 0 €.
- Vorschau, Antrag und spätere Zustimmung verwenden dieselbe serverseitige Berechnung. Änderungen zwischen Anzeige und Absenden sowie während der Prüfung werden unter SQLite-Schreibsperre erkannt. Die Freigabe bindet Preispositionen, Kaution, Stornoanteile, Rechtsquelle und Formkonfiguration an die gespeicherten Nachweise; ein nicht mehr aktueller oder beschädigter Nachweis verhindert die Festsetzung.
- Die E-Mail-Bestätigung macht die Anfrage nicht automatisch zu einer Buchung, selbst wenn der Ressourcentyp zwischenzeitlich auf Sofortbuchung umgestellt wurde. Keine Forderung vor Verwaltungsfreigabe. Regeln können nicht per Standardeditor umgangen werden.
- Vereine mit gesonderter Abrechnung, Nachweistarife, Warteliste, Serien/Sammelbuchungen, stunden- oder blockweise Regeltarife und weitergehende Entgeltkomponenten sind in diesem Revisionsstand nicht freigeschaltet. Diese Fälle bleiben bis zur passenden Unterstützung ausdrücklich offen.

## Lokale Abnahme

Die synthetischen Testfälle prüfen insbesondere die exakte Bündelmiete über den Jahreswechsel, tatsächliche Pflichtzusätze und Kaution, die Preisrevision vor und innerhalb der Schreibtransaktion, unveränderte Legacy-Preise, E-Mail-Bestätigung, ungültige oder geänderte Rechtsquellen, geänderte Bedingungen, manipulierte Snapshots, Rollback-Pause und wiederholbare additive SQLite-Migration. Sie ersetzen weder den unabhängigen Review noch die Abnahme an einem getrennten Host.

## Wiederkehrende Saisonpreise

Auf einer bestehenden belegten Preisregel können bis zu sechs jährliche Saisons mit eigener Fundstelle und festem, ausdrücklich unentgeltlichem oder offenem Betrag erfasst werden. Das Ende ist exklusiv; überjährige Intervalle und der Schalttag innerhalb einer Saison sind abgedeckt. Der Schalttag als Grenze sowie überlappende oder ungültige Intervalle werden abgewiesen. Nicht erfasste Tage bleiben offen. Die komplexe Regel wird im bisherigen Schema als manuell ohne Betrag gespeichert und erhält im erweiterten Feld eine validierte, versionierte Preisdefinition. Alle Tagespositionen verwenden die ausgewählte Saison auch in der bindenden Buchungsanfrage. Ein alter Bearbeitungsstand darf die Definition nicht unbemerkt entfernen.

Neue verwaltungsinterne eintägige Anfragen erhalten ebenfalls eine ausdrückliche Markierung und werden vor einer Festsetzung unter Writer-Lock gegen den gespeicherten Preis- und Quellenstand geprüft. Mehrtagesentwürfe bleiben weiterhin nicht festsetzbar.

## Veranstaltungspreise

Eine Regel kann einen einmaligen Festbetrag pro Veranstaltung, einen Preis pro Person oder einen Preis je angefangene Gruppe festlegen. Bei mehrtägiger Nutzung muss dieselbe belegte Regel jeden Nutzungstag abdecken; der Betrag wird nur einmal auf dem ersten Tag angesetzt, Folgetage werden ausdrücklich als enthalten ausgewiesen. Mengen und Bezugsgröße werden im Preisnachweis gebunden. Unbelegte Folgetage, abweichende Regeln, fehlende Personenzahlen und überhöhte Beträge werden nicht durch Altpreise ersetzt.

Wahlpreise unterstützen die ausdrückliche Auswahl einer Veranstaltungspauschale oder eines Personen-/Gruppenpreises. Für jede Variante lassen sich eigene Mindest- und Höchstpersonenzahlen festlegen, ohne die andere Variante zu beschränken. Die ausgewählte Variante und Personenzahl bleiben bis zur Freigabe verbindlich; betragsgleiche alternative Varianten sind nicht austauschbar.

## Kaution zum Stichtag

Die vorhandene Preisregel kann eine versionierte Kautionsstaffel mit Geltungszeiträumen enthalten: belegter Eurobetrag, Prozentsatz der gesamten Grundmiete, ausdrücklich keine Kaution oder manuelle Prüfung. Maßgeblich ist der erste Nutzungstag; der Betrag wird nur einmal angesetzt. Die Rechtsfundstelle und ggf. prozentuale Bemessungsgrundlage werden im Buchungsnachweis getrennt von der Miete gespeichert. Fehlende oder manuelle Kautionszeiträume machen keine automatisch bepreiste Anfrage möglich. Der Zahlungsbetrag ist bei gleicher Grundmiete erneut nachweisabhängig, nicht allein durch den Eurobetrag bestimmt.

## Stundenrundung und Zusatzstaffeln

Der bisherige Stundenpreis bleibt standardmäßig minutengenau. Über die Ressourceneinstellung „Je angefangene Stunde“ kann ausdrücklich auf volle begonnene Stunden aufgerundet werden (auch bei Teilräumen). Zusatzleistungen bieten eine getrennte Abrechnungseinheit „je angefangene Stunde“. Im Regelpreisweg werden fehlende, doppelte, unvollständige oder überlaufende Personenstaffeln, ungültige Gruppen- oder Mengenangaben und widersprüchliche Mindest-/Höchstbeträge nicht stillschweigend korrigiert oder auf null gesetzt. Der Regelpreis-Modus bleibt in diesem Stand auf ganze Tagesanfragen beschränkt; stundenbezogene Grundpreisregeln folgen gesondert.

## Zusatzleistungen nach Tarif, Raum und Nutzungsart

Die Preisregel kann vorhandene, aktive Zusatzleistungen als Pflicht-, Wahl- oder ausgeschlossene Leistung bestimmen und für eine konkrete Regel einen eigenen belegten Einzelpreis angeben; keine neuen Leistungsobjekte. Pflichtkosten können trotz unentgeltlicher Grundmiete anfallen. Der Einzelpreis nutzt die bestehende Einheit, Mengenbegrenzung und gegebenenfalls Begrenzungen der Zusatzleistung; eigene, abweichende Personenstaffeln bleiben bis zu ihrer ausdrücklichen Modellierung offen. Unterschiedliche Zusatzleistungsregeln innerhalb eines Buchungszeitraums blockieren eine automatische Preisannahme. Die Verwaltung kann referenzierte Zusatzleistungen nicht entfernen oder deaktivieren, solange der Verweis besteht. Interne Anfragen mit regelabhängigen Wahlleistungen benötigen noch einen eigenen Auswahlablauf und bleiben vorläufig blockiert.

Veranstaltungspauschalen können außerdem nach ausdrücklich erfassten Personenstaffeln ausgewählt werden. Die Obergrenze ist einschließlich; eine Staffel für alle größeren Gruppen muss ausdrücklich angegeben werden. Fehlende Bereiche bleiben offen, ein Nullbetrag muss als eigener belegter Betrag angegeben werden. Das ausgewählte Band einschließlich Mengenstand und konkreter Fundstelle bleibt im Preisnachweis verbindlich. Zusatzleistungsbelege speichern die tatsächliche Bezeichnung und Berechnungsparameter zusätzlich zum bestehenden Objektverweis; eine umbenannte oder veränderte Leistung kann nicht durch einen betragsgleichen Ersatz im alten Nachweis untergeschoben werden.

Additive Tarif- und Nachweisfelder besitzen auch in einer frisch installierten Datenbank serverseitige Defaults. Damit ist das Einfügen alter Datensätze ohne die neuen Spalten technisch möglich, ohne die fachlichen Rollback-Sperren für offene Regelanfragen zu lockern.

## Interne Wahlleistungen und Einzelfallentscheidungen

Interne Tagesanfragen verwenden jetzt dieselbe verbindliche Zusatzleistungsauswahl: jede zulässige Wahlleistung und variable Menge muss ausdrücklich ausgewählt sein, auch wenn sie null ist. Belegter Preis, ausgewählte optionale Leistung und Menge sind gemeinsam an die Preisrevision gebunden.

Eine Einzelfallfestsetzung ist nur mit dafür ausdrücklich konfigurierter Preisregel möglich. Sie benötigt die zuständige Stelle, die rechtlichen Entscheidungsvoraussetzungen, den tatsächlich festgesetzten Betrag oder eine ausdrücklich zulässige Unentgeltlichkeit, einen Entscheidungsbeleg und eine Begründung. Die Verwaltung prüft und speichert dies über geschützte POST-Formulare (kein Aktenzeichen oder Begründung in der URL). Eine andere Entscheidungsstelle, eine bloß manuelle oder fehlende Regel, ein geänderter Nachweis oder eine manipulierte Buchung führen nicht zur Festsetzung. Öffentliche direkte Einzelfallbuchung bleibt bis zum separaten Anfrage-/Angebotsablauf gesperrt.
