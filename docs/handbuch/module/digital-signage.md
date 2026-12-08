# Digital Signage

**TAKT-Benutzeranleitung · aktualisiert: November 2026**

[← Alle Anleitungen](../../BENUTZERHANDBUCH.md) · [Grundlagen & Anmeldung](../grundlagen.md) · [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Wozu?** Digitale Anzeigen, Gebäude- und Geschossübersichten, Räume und Büros verwalten.
>
> **Für wen?** Berechtigte Signage-Verwaltung; eigene Bürofreigaben im Profil können unabhängig davon verfügbar sein.

**Im Portal öffnen:** `/signage` (sofern für dich freigeschaltet). Wenn du den Eintrag nicht siehst, nutze **Module entdecken** oder frage nach deinen Rechten.

## Schnellstart: So gehst du vor

1. Öffne **Digital Signage** und nutze die getrennten Seiten **Übersicht**, **Anzeigen**, **Gebäude & Räume**, **Wege & Büros**, **Sonderbetrieb** und **Geräte**.
2. Lege im **Gebäudebrowser** Gebäude, Gebäudeteile, Geschosse und Räume an; prüfe die konkrete Zuordnung und öffentlichen Raumfreigaben.
3. Erstelle unter **Anzeigen** ein Türschild, eine Geschossübersicht oder einen Wegweiser und kontrolliere die Vorschau.
4. Über **Alle Räume** ordnest du Personen zügig ihren Büros zu; Personen können eigene Zuordnungen im **Profil** verwalten.
5. Öffentliche Namen erscheinen nur bei **öffentlicher Raumfreigabe**, **aktiven Benutzerkonten** und **persönlichem Opt-in** der jeweiligen Bürozuordnung.
6. Für Veranstaltungen oder Briefwahlstellen nutze den **Sonderbetrieb** mit ausdrücklich freigegebenen öffentlichen Texten.
7. Unter **Geräte** prüfst du Verbindung und Version; bei Gerätewechsel erneuerst du den Schlüssel. Zum endgültigen Entfernen einer Anzeige verwende den eigenen Löschdialog.

**Wichtig:** Richtungspfeile und raumbezogene Informationen immer vor Ort kontrollieren. Digitale Wegweiser ersetzen keine erforderliche Notfall- oder Evakuierungsbeschilderung.

## Häufige Fragen

**Ich finde das Modul nicht.** Prüfe die Suche im Menü oder **Module entdecken**. Je nach Berechtigung und Modulschalter ist der Bereich möglicherweise nicht sichtbar.

**Eine Aktion lässt sich nicht ausführen.** Prüfe den Hinweis auf der Seite und deinen Freigabeumfang; die sichtbare Liste ist kein Ersatz für objektbezogene Bearbeitungsrechte.

**Wo sehe ich die Bearbeitung?** Nutze die jeweilige Detailansicht und die dort angegebenen Statusmeldungen.

## Hilfe, Rechte und weiterführende Informationen

- [Allgemeine Bedienung, Sicherheit und Problemlösung](../grundlagen.md)
- [Übersicht aller Module](../../BENUTZERHANDBUCH.md)
- [Technische und fachliche Digital-Signage-Dokumentation](../../DIGITAL-SIGNAGE.md).
- Für administrative Einstellungen: [Admin-Handbuch](../../ADMIN-HANDBUCH.md)

> **Hinweis:** Alle Funktionen hängen von den aktivierten Modulen, deiner Rolle und den einzelnen Freigaben ab. Für externe Gäste gelten nur die ausdrücklich angebotenen Zugangswege.

## Für Blöde erklärt:

Du möchtest auf einem Bildschirm zeigen, wer wo sitzt oder wohin Besucher gehen sollen?

Unter **Räume & Betrieb → Anzeigen & Wegweiser** öffnet sich die Anzeigenliste. **Standorte** bündelt Gebäude und Räume, Raumzuordnung und Wegenetz. Über **Sonderanzeigen** planst du zeitlich begrenzte Hinweise; unter **Geräte** koppelst du Player und prüfst deren Zustand. Die bisherige Übersicht ist von der Anzeigenliste aus weiterhin erreichbar. Öffentliche Wegweiser zeigen keine Verwaltungsnavigation.

Passive Gebäude- und Geschosswegweiser kommen ohne Touch und Maus aus. Sie teilen längere Listen automatisch in Bildschirmseiten auf, statt Ziele abzuschneiden oder die Schrift zu verkleinern. Die Geschossüberschrift bleibt auf jeder Seite sichtbar. Passt alles auf eine Seite, bleibt die Ansicht stehen; sonst wechselt sie alle 15 Sekunden ohne Animation.

1. **Digital Signage** öffnen.
2. Passende Anzeige beziehungsweise Standort auswählen.
3. Räume, Personen oder Wegweiserangaben nach den vorhandenen Funktionen zuordnen.
4. Vorschau kontrollieren: Stimmen Namen, Räume und Richtung?
5. Anzeige für den vorgesehenen Bildschirm bereitstellen und dort prüfen.

**Merksatz:** Eine Zuordnung im Editor ist erst gut, wenn sie auch auf dem echten Bildschirm richtig aussieht.


### Designvorlagen

Im Anzeigeneditor unter **Designsystem → Designvorlage** zwischen **TAKT – modern** (bisherige Kacheln und individuelle Farben) und **VG-Wegweiser – klassisch** (weißer Hintergrund, blau-grüne Wellen, Serifentitel, blaue Tabellenzeilen und rote Richtungspfeile) wählen. Die Vorschau zeigt die ungespeicherte Wahl; **Speichern** übernimmt sie für den Bildschirm. Die klassischen Farben sind fest, individuelle Farben der modernen Vorlage bleiben erhalten. Raum- und Personenfreigaben, Wege, Sonderbetrieb und Anzeigetypen werden dadurch nicht verändert. Logo und Organisationsname kommen weiterhin aus dem bestehenden Branding. Alte Anzeigen und Designrevisionen ohne Vorlagenkennung bleiben modern. Weitere Vorlagen werden über die registrierten Designs in `signage_designs.py` ergänzt.
