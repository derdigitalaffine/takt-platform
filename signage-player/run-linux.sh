#!/usr/bin/env bash
# Run as the dedicated graphical kiosk user, never root.
set -u
cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit 2
while true; do
  .venv/bin/python player.py "$@"
  status=$?
  # Normal exit or invalid installation must not cause a restart loop.
  if [ "$status" -eq 0 ] || [ "$status" -eq 2 ] || [ "$status" -eq 3 ]; then exit "$status"; fi
  sleep 10
done
