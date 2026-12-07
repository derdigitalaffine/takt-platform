# TAKT Signage Player (Desktop)

Eigenständiger Vollbild-Player für einen dedizierten grafischen Gerätebenutzer. Ein separater, widerrufbarer Bearer-Schlüssel verknüpft das Gerät mit genau einer Anzeige. Es ist kein allgemeiner Portal-Login und keine öffentliche Freigabe der Anzeige erforderlich.

## Inbetriebnahme

1. Im TAKT Signage Studio eine Anzeige erstellen und aktivieren. Unter **Geräte & Monitoring** einen Geräteschlüssel erzeugen. Geräte-ID und einmalig sichtbaren Bearer-Schlüssel bereithalten.
2. Auf dem Zielgerät Python 3.11–3.13 (64 Bit) und eine grafische Sitzung bereitstellen. Die TAKT-Adresse muss über HTTPS mit einem vom Gerät vertrauenswürdigen Zertifikat erreichbar sein. Keine TLS-Prüfung abschalten. Bei eigener Zertifizierungsstelle muss sie sowohl für das System als auch für Qt WebEngine vertrauenswürdig eingerichtet werden.
3. Im Verzeichnis `signage-player` den passenden Assistenten ausführen und die Kopplungsdaten eingeben.

### Linux

```bash
bash setup-linux.sh
bash run-linux.sh
```

Der Assistent richtet eine eigene virtuelle Python-Umgebung ein und legt einen XDG-Autostarteintrag für den angemeldeten Benutzer an. Bei Bedarf `bash setup-linux.sh --no-autostart`. Nicht als root starten. Für Debian/Ubuntu sind je nach Desktop u. a. python3-venv, libxcb-cursor0, libnss3, libegl1, libxkbcommon-x11-0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0 und libxcb-xinerama0 erforderlich. Bei Qt-Startproblemen kann QT_DEBUG_PLUGINS=1 die fehlende Bibliothek anzeigen. Ein Raspberry Pi mit 64-Bit-OS ist ein mögliches Ziel, **sofern passende PySide6/Qt-WebEngine-Pakete und Grafiktreiber verfügbar sind**; ARM-Hardware ist noch nicht abgenommen.

### Windows

```powershell
.\setup-windows.ps1
.\.venv\Scripts\python.exe player.py
```

Der Assistent erstellt eine virtuelle Umgebung und eine Verknüpfung im Autostart des aktuellen Benutzers, die den Player mit Wiederanlauf startet. Optional `-NoAutostart`. Die lokale PowerShell-Ausführungsrichtlinie bleibt unverändert; die IT muss das Skript gegebenenfalls freigeben. Kein Administratorrecht erforderlich.

### Optionen und Betrieb

- `player.py --pair` ersetzt lokal die Kopplung; serverseitig bei Schlüsselverlust den alten Schlüssel in der Geräteübersicht widerrufen oder rotieren.
- `--windowed` öffnet ein Testfenster; `--screen 1` wählt den zweiten Monitor (nullbasiert). Autostartargumente können in der Desktopdatei/Verknüpfung ergänzt werden.
- Ein dediziertes Betriebssystemkonto mit grafischem Autologin sowie deaktivierter Energiesparabschaltung ist für unbeaufsichtigte Monitore separat einzurichten. Das Setup ändert keine systemweiten Login- oder Energiespareinstellungen. Reguläres Schließen beendet auch den Supervisor; Abstürze werden mit 10 Sekunden Abstand neu gestartet.

## Sicherheit und Aktualisierung

Der Player nutzt eine flüchtige Qt-WebEngine-Sitzung ohne persistente Browsercookies und ohne HTTP-Cache. Der Schlüssel wird ausschließlich als Authorization-Header für den eigenen Display-Endpunkt und Heartbeat gesendet; externe Navigation und nicht erlaubte Ressourcen werden blockiert. Die Zugangsdaten stehen nicht in der URL oder Prozessargumenten. Die lokale Kopplungsdatei liegt unter `~/.config/takt-signage/player.json` (bzw. XDG_CONFIG_HOME) oder im Windows-Benutzerprofil unter LOCALAPPDATA. Unter POSIX ist sie mit 0600 geschützt, unter Windows sind die Zugriffsrechte des Benutzerprofils maßgeblich; die Datei ist nicht zusätzlich verschlüsselt. Zugriff auf das Kiosk-Konto entsprechend einschränken.

Heartbeat alle 60 Sekunden, tatsächliche gerenderte Versionsnummer und begrenzte technische Diagnosen. Der Server rendert die gleichen Vorlagen wie öffentliche Kioske und überprüft Freigaben bei jedem Request. Bei Fehlern, gesperrtem Schlüssel, deaktivierter Anzeige oder überalterter Verbindung wird der Inhalt maskiert. Keine dauerhafte Offline-Kopie geschützter Daten. Die Anzeige selbst prüft ihre Daten weiterhin automatisch.

Die erste Ausbaustufe ist eine Python/Qt-Desktopanwendung, kein fertig signiertes MSI/DEB und **keine native Android-APK**. Android sowie reale Windows-, Linux- und ARM-Kiosk-Hardware benötigen separate Abnahme. Für sicherheitskritische Notfallanzeigen sind zusätzliche unabhängige Verfahren erforderlich.
