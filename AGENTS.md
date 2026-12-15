# TAKT – Arbeitsregeln für Maintainer, Beiträge und KI-Coding-Agenten

Vor jeder Änderung [ROADMAP.md](ROADMAP.md) und das Steuerungsissue #734 lesen. Diese Regeln gelten für neue Änderungen, nicht als Behauptung über bereits erreichte Produktreife.

- Während der Konsolidierung keine neuen Module, keine zusätzliche Agenten-Autonomie und keine Ausweitung öffentlicher Zugriffswege ohne dokumentierte Ausnahme des Lead-Maintainers. Nicht priorisierte Tickets sind zurückgestellt; P0/P1-Label erfordern eine konkrete Triage und sind keine Freigabe beliebiger Erweiterungen.
- Höchstens zwei aktive Implementierungstickets; davon höchstens ein Architekturvorhaben. Keine Nebenbaustellen in einem PR. Bestehende Fachroadmaps sind Spezifikationen, nicht parallele Sprintaufträge.
- Vor Implementierung vorhandene Modelle, Services, Rechte, Tests und Fachverträge suchen; bestehende führende Datenquelle verwenden. Keine parallelen Datenmodelle, kein zweiter Berechtigungsmechanismus, keine unnötigen neuen Frameworks. Keine Komplett-Rewrites.
- Jede Änderung benötigt reproduzierbares Problem, erwartetes Verhalten, betroffene Rechte/Daten, einen kleinen Scope und Tests. Rechte werden serverseitig pro Objekt und Aktion geprüft; negative Tests für Fremdorganisationen, unberechtigte IDs, Rechteentzug und öffentliche Pfade ergänzen. Keine echten personenbezogenen Daten oder Secrets in GitHub.
- KI-generierter Code wird wie Fremdcode überprüft. Keine Behauptung einer ausgeführten Prüfung ohne tatsächlichen Nachweis; fehlende Hardware, Provider, Testzugänge und rechtliche/fachliche Freigaben offen ausweisen. Keine eigenständige Produktivfreigabe durch Agenten.
- Bei Datenbankänderungen vorhandene Installationen, Backup/Restore, wiederholbare Migration und Rückfall prüfen; keine destruktiven Migrationen ohne bewusste Freigabe. Bestehende URLs, Rechte, Daten und APIs erhalten.
- Vor Merge aktuelle CI und fachliche Regression prüfen. Bei Auth, sensiblen Daten, KI-Werkzeugen, Migrationen oder öffentlichen Schnittstellen unabhängigen menschlichen Review einholen. Kein automatischer Merge bei fehlenden Gates.
- PR-Beschreibung: Issue/Scope, fachliches Soll, Implementierung, Sicherheits-/Datenschutzwirkung, Migration/Abwärtskompatibilität, Tests (ausgeführt/nicht ausgeführt), Risiken und Rückfall. Dokumentation und Reifeinventar bei relevanten Änderungen aktualisieren.
- Bei widersprüchlichen Fachanforderungen, unklarer Rechtslage oder fehlender Sicherheitsfreigabe keine Annahme als produktiven Standard implementieren. Einen belegbaren sicheren Teil liefern und den offenen Punkt dokumentieren.

Produktziel: wenige verlässlich beherrschte, gut integrierte Module statt möglichst vieler Features.
