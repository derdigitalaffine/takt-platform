#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [ "$(id -u)" -eq 0 ]; then
  echo "Bitte als normaler grafischer Kiosk-Benutzer ausführen." >&2; exit 2
fi
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python player.py --pair
if [ "${1:-}" != "--no-autostart" ]; then
  autostart="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
  mkdir -p "$autostart"
  # Desktop Exec requires double quoting and escaping, not shell quoting.
  .venv/bin/python - "$PWD/run-linux.sh" "$autostart/takt-signage.desktop" <<'PY'
import sys
from pathlib import Path
target = sys.argv[1]
if any(c in target for c in ('\n', '\r', '%', '"', '\\', '$', '`')):
    raise SystemExit("Installationspfad enthält für Autostart nicht unterstützte Zeichen.")
Path(sys.argv[2]).write_text('[Desktop Entry]\nType=Application\nName=TAKT Signage\nExec=/bin/bash "' + target + '"\nTerminal=false\n', encoding='utf-8')
PY
fi
echo "Start: bash run-linux.sh (optional --windowed oder --screen 1)."
