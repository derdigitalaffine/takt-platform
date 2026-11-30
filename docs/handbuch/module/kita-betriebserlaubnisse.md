# Kita-Betriebserlaubnisse (Erstintegration)

Internes, standardmäßig deaktiviertes Fachmodul für Einrichtungen, Betriebserlaubnisse, Testate, Auflagen, Schulungen, Ansprechpartner und Nachweise. Zugriff ausschließlich über Portal-Sitzung und Rechte `kita_be_read` oder `kita_be_edit`; Administratoren haben beide Rechte. Fachrechte gelten für alle Einrichtungen. Keine öffentliche Modul-Domain, keine KI-Indexierung, kein E-Mail-Versand.

## Inbetriebnahme
1. Datenbank sichern, Version aktualisieren und Modul unter Administration → Module einschalten.
2. Fachrechte an die zuständigen Personen vergeben. Datenschutz- und Betriebskonzept prüfen; Dokumente liegen in der Portal-Datenbank und sind Teil ihrer Sicherung.
3. Auf der Modulstartseite als Administrator das originale ZIP importieren. Nur leere Fachakte; Import vollständig oder gar nicht. Das ZIP wird nicht entpackt oder öffentlich gespeichert. Keine lokalen Benutzer, Hashes oder Logdateien werden importiert. Anschließend Anzahl, Fristen und alle Dokumente mit dem Original abgleichen.
4. Signatur und Vorlauf unter Einstellungen konfigurieren; keine personenbezogenen Echtdaten sind im Repository enthalten.

Die Fristlogik basiert auf der Referenz vom 19.11.2026, keine Bestätigung der Rechtsgrundlagen oder Schulungsintervalle. Die Bauaufsichtsfrist wird manuell gepflegt. E-Mail-Vorlagen werden manuell übernommen; der Anfragevermerk ist ein separater Schritt.

## Noch vor Produktionsfreigabe
Integrationstests für die reale ZIP-Migration, Rechte, Upload- und Downloadpfade, konkurrierende Änderungen und UI durchführen. Die native Erstintegration übernimmt nicht das ursprüngliche Layout pixelgenau. Insbesondere fehlen eine direkte Einrichtungsfilterung innerhalb der Handlungsbedarfsliste, vollständige Übernahme der spezifischen E-Mail-Formulierungen, ein Export und die automatische Übernahme des Schulungsintervalls beim Wechsel des Typs. Löschung von Einrichtungen und Testaten ist bewusst gesperrt. Kein automatischer Versand.
