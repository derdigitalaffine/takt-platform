# TAKT – Produktfahrplan 2027 Q1

Stand: 13.12.2026 · Steuerungs-Epic [#734](https://github.com/derdigitalaffine/takt-platform/issues/734)

## Ziel und Geltung
Für die nächsten rund 90 Tage gilt Produktreife vor Funktionswachstum. Diese übergreifende Roadmap hat Vorrang vor den Reihenfolgen älterer Fachroadmaps; deren fachliche Anforderungen bleiben erhalten. Keine neue Fachsuite, keine Erweiterung der KI-Autonomie, keine neuen öffentlichen Zugriffswege ohne dokumentierte Ausnahme. Sicherheitskorrekturen, fachliche Fehlerkorrekturen, Barrierefreiheit, Stabilität und notwendige Fertigstellung eines bereits benutzten Kernablaufs sind erlaubt. Keine stille Deaktivierung vorhandener Installationen. Keine automatische Produktivfreigabe nach Zeitablauf.

## Kapazität und Phasen
Ein Lead-Maintainer, optional ein zweiter Entwickler; Fachstellen, Datenschutz und Betrieb liefern Abnahmen, nicht zusätzliche angenommene Entwicklungskapazität. Maximal zwei aktive Implementierungstickets, höchstens ein Architekturvorhaben. Richtbudget: 30 % Architektur, 25 % Sicherheit, 20 % fachliche Tests, 15 % UX/Barrierefreiheit, 10 % Betrieb/Dokumentation; neue Module 0 %. P0-Vorfälle dürfen die Reihenfolge verdrängen.

| Korridor (Plan, keine Lieferzusage) | Ergebnis | Tracking |
|---|---|---|
| 14.12.2026–10.01.2027 | Reifeinventar, Triage, Sicherheits- und Restore-Baseline, fachliche P0-Korrekturen | #735 #736 #737 |
| 11.01.–07.02.2027 | eine Referenzextraktion, versionierte Migrationen, Kernregressionen, DB-ADR | #738 #739 |
| 08.02.–14.03.2027 | Fachpilot, Sicherheits-/Betriebsnachweise, Barrierefreiheit, Go/No-Go je Modul | #736 #737 #739 #740 |

## Prioritäten und Backlog
- **P0:** Freigabeblocker: unzulässiger Zugriff, Datenverlust, falsche verbindliche Ergebnisse, Installations-/Updateblocker oder fehlende zwingende Sicherheits-/Betriebsnachweise. Sofortige Risikoprüfung, ggf. betroffenen Pfad sperren bzw. nicht freigeben.
- **P1:** Konsolidierung und Kernqualität. Nur nach Triage und bei Freeze-konformem Umfang umsetzen; ein P1-Label ist keine pauschale Entwicklungsfreigabe.
- **P2:** Zurückgestellt bis dokumentiertem Go/No-Go. Nicht löschen oder als erledigt schließen. Alle übrigen nicht explizit priorisierten Tickets gelten vorläufig als zurückgestellt, bis der Lead sie im Rahmen #735 klassifiziert. Ein nachgewiesener P0-Fund geht vor jedem Freeze.
- Vorhandene Label und Issue-Verläufe bleiben bestehen. Die übergeordneten zurückgestellten Epics vererben den Freeze an ihre Untertickets, außer explizite P0/P1-Teilaufgaben zur Absicherung bestehender Funktionen.
- P0-Kandidaten im Bestand: #140–#145, #92, #713, #635, #636, #671, #673, #205, #219, #226, #230, #233, #235, #294, #387, #390, #392, #421, #431. Ob bereits genutzte Funktionen betroffen sind, muss die Triage feststellen.
- P1-Kandidaten: #94 #107 #119 #120 #153 #179 #183 #204 #211 #212 #218 #234 #297 #302 #328 #410 #412 #413 #637 #711. Rechteerweiterungen wie #692 nur bei begründetem Kernbedarf, andernfalls zurückstellen.
- Zurückgestellte Programme insbesondere: #96–#99 (neue Module), #112–#118 (Ticketing/Anbindungen, soweit neu), #193/#198 (KI-Ausbau), #296/#301 (Wissens-/Prozesssuite), #321 (Signage-Ausbau), #384–#386 (Wahl/Verbandbuch-Ausbau), #640 (Fördercockpit-Ausbau), #651 (GIS/Ortsrecht-Ausbau), #483–#486 (Gerätepool), #433/#434 (3D/GIS). Sicherheits- und Fachkorrekturen an Bestand sind nicht ausgesetzt.
- Offene PRs nicht blind mergen: Umfang, aktuelle CI, Rechte, Migration, Bestandseffekt prüfen. Neue Features parken; bereits erreichte Arbeit erhalten. Keine pauschale Schließung.

## Produktumfang und Reife
Pilotkandidaten: Formulare, Terminbuchung, Terminumfragen, Aufgaben, Umläufe. Keine implizite Freigabe. Für jedes registrierte Modul in #735 erfassen: Datenklasse, Verantwortlicher, Abhängigkeiten, Schalter, Version, Testnachweis, Betriebs-/Fachgrenzen, aktueller Reifegrad. Reifegrade: experimentell (synthetische Daten), Beta (kontrollierte Erprobung), Pilot (befristet mit schriftlich abgegrenztem Umfang), produktionsfreigegeben (versioniert, fachlich und betrieblich abgenommen). Gesundheitsdaten, Wahlen, KI mit Schreibrechten, verbindliche Rechts-/Verwaltungsakte und Zahlungen separat prüfen; keine neuen Aktivierungen ohne Freigabe. DMS nicht als zertifizierte E-Akte darstellen.

## Architektur
Modularer Monolith statt Microservice-Rewrite. Gemeinsame Identität, Rechte, Aufgaben und Benachrichtigung als klar definierte Verträge; Fachmodule besitzen Daten und Regeln. Erst Abhängigkeitsgraph, dann eine risikoarme vertikale Referenzextraktion; keine großen Umbenennungs-PRs oder parallele Plattformmigration. Versionierte Schemaentwicklung, sichere Altbestands-Baseline und geprüfter Rückfall. PostgreSQL-Entscheidung anhand gemessener Last, Locks, Betriebsanforderungen und Aufwand; SQLite bleibt bis zu einer belegten Alternative unterstützt. Bestehende URLs, Daten, Rechte und Integrationen erhalten.

## Definition of Done / Freigabegates
1. Kleiner nachvollziehbarer PR, zugehöriges Issue, fachliches Soll/Ist, Risiko, betroffene Rechte/Daten/Migration, Rollback; menschlicher Review bei sensiblen Änderungen, nicht nur KI-Selbstprüfung.
2. Aktueller SHA mit grüner CI, fachlichen positiven/negativen Tests und relevanten Browser-/Parallelitätstests. Keine ungetestete Migration, keine stillen Datenverluste.
3. Sicherheitsbaseline und unabhängige Prüfung für sensiblen Umfang; keine offenen hohen/kritischen Befunde im freizugebenden Umfang. Datenschutz und Rechtsgrundlage getrennt fachlich prüfen. Keine echten personenbezogenen Daten, Schlüssel oder Exploitdetails in öffentlichen Tickets.
4. Fresh install und Upgrade repräsentativer Bestände, Restore auf separatem Host, dokumentierte Integrität; RPO/RTO gemessen. Pilotannahmen 24h/4h, keine SLA-Zusage.
5. Fachanwender bestätigen Ende-zu-Ende-Fälle; reale Geräte, Tastatur/Fokus/Screenreader, WCAG 2.2 AA als Prüfzieltiefe. Kein Konformitätsversprechen ohne Prüfung.
6. Versionierter Release, Changelog, Upgrade/Rollback, bekannte Grenzen, Support und Verantwortliche. Kein allgemeines Go ohne belegte Modulfreigabe.

## Steuerung und Erfolg
Wöchentlich P0/P1 prüfen, genau nächste zwei Tickets bestimmen, blockierte Arbeiten ausweisen. Monatlich Anzahl offener Freigabeblocker, Regressionen, Restore-Alter, Pilot-Abschlussquote, Supportaufwand, p95/Fehlerrate und WIP verfolgen; Werte erheben, nicht erfinden. Zwei bis vier Wochen kontrollierter Pilot, fachliche Rückmeldung, dokumentierte Freigabeentscheidung durch verantwortliche Menschen. Erst danach höchstens ein neues Modul gleichzeitig, mit Nutzenhypothese und Wartungskosten. Keine Metrik für Anzahl neuer Features, PRs oder Codezeilen als Erfolg.
