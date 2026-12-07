#!/usr/bin/env bash
# Erzeugt .env mit Domains und zufälligen Secrets und legt die Datenordner an.
set -euo pipefail
ORIGINAL_UMASK=$(umask)
umask 077

cd "$(dirname "$0")/.."

# Mit denselben Optionen sowohl bei Neuinstallation als auch später aufrufbar.
SEARXNG_MODE=ask
CONFERENCE_MODE=keep
RECORDING_MODE=keep
APPLY=0
FORCE=0
for arg in "$@"; do
  case "$arg" in
    --enable-conferences) CONFERENCE_MODE=enable ;;
    --disable-conferences) CONFERENCE_MODE=disable ;;
    --enable-recording) CONFERENCE_MODE=enable; RECORDING_MODE=enable ;;
    --disable-recording) RECORDING_MODE=disable ;;
    --enable-searxng) SEARXNG_MODE=enable ;;
    --disable-searxng) SEARXNG_MODE=disable ;;
    --apply) APPLY=1 ;;
    --force) FORCE=1 ;;
    -h|--help)
      echo "Verwendung: ./scripts/setup.sh [--enable-conferences|--disable-conferences] [--enable-recording|--disable-recording] [--enable-searxng|--disable-searxng] [--apply] [--force]"
      echo "Vorhandene .env: Profile verwalten und Altinstallationen migrieren, ohne Secrets zu ändern."
      echo "--apply: deaktivierte Dienste gezielt stoppen und konfigurierte Dienste starten (ohne Daten zu löschen)."
      exit 0 ;;
    *) echo "Unbekannte Option: $arg" >&2; exit 2 ;;
  esac
done

gen() { openssl rand -hex 24; }

# .env niemals als Shellcode ausführen (untrusted Werte, mögliche Leerzeichen).
env_get() {
  [ -f .env ] || return 0
  sed -n "s/^$1=//p" .env | tail -n 1
}

env_set() {
  local key="$1" value="$2" temp
  temp="$(mktemp)"
  awk -v key="$key" -v value="$value" '
    index($0, key "=") == 1 {
      if (!found) { print key "=" value; found=1 }
      next
    }
    { print }
    END { if (!found) print key "=" value }
  ' .env > "$temp"
  cat "$temp" > .env
  rm -f "$temp"
  chmod 600 .env
}

configure_searxng() {
  local current choice answer profiles item joined
  local -a parts retained
  current="$(env_get SEARXNG_ENABLED)"
  choice="$SEARXNG_MODE"
  if [ "$choice" = ask ]; then
    if [ ! -t 0 ]; then
      echo "SearXNG unverändert (nicht interaktiver Aufruf; --enable-searxng / --disable-searxng verwenden)."
      return
    fi
    if [ "$current" = 1 ]; then
      read -r -p "Optionale, lokale SearXNG-Websuche aktiv lassen? [J/n]: " answer
      case "${answer,,}" in n|nein|no) choice=disable ;; *) choice=enable ;; esac
    else
      read -r -p "Kostenlose lokale SearXNG-Websuche installieren? [j/N]: " answer
      case "${answer,,}" in j|ja|y|yes) choice=enable ;; *) choice=disable ;; esac
    fi
  fi

  profiles="$(env_get COMPOSE_PROFILES)"
  IFS=',' read -r -a parts <<< "$profiles"
  retained=()
  for item in "${parts[@]}"; do
    item="${item//[[:space:]]/}"
    [ -z "$item" ] || [ "$item" = searxng ] || retained+=("$item")
  done

  if [ "$choice" = enable ]; then
    retained+=(searxng)
    # Secret bei Re-Konfiguration nie rotieren: sonst ändern sich die Einstellungen.
    if [ -z "$(env_get SEARXNG_SECRET)" ]; then
      env_set SEARXNG_SECRET "$(gen)"
    fi
    env_set SEARXNG_ENABLED 1
    echo "SearXNG aktiviert. Weiterhin gilt: KI-Websuche im Portal administrativ freigeben."
  else
    env_set SEARXNG_ENABLED 0
    echo "SearXNG deaktiviert. Bestehende Daten und andere Compose-Profile bleiben erhalten."
  fi
  joined="$(IFS=,; echo "${retained[*]}")"
  env_set COMPOSE_PROFILES "$joined"
}

ask() {
  local prompt="$1" default="${2:-}" answer
  if [ -n "$default" ]; then
    read -r -p "$prompt [$default]: " answer
    echo "${answer:-$default}"
  else
    read -r -p "$prompt: " answer
    echo "$answer"
  fi
}

configure_conferences() {
  local current recording profiles item joined previous meet ip
  local -a parts retained
  current="$(env_get TAKT_CONFERENCES_ENABLED)"
  recording="$(env_get ENABLE_RECORDING)"
  previous="$current"
  # A real pre-profile installation has a configured meeting domain. Keep its
  # previously running services unless an operator explicitly opts out.
  if [ -z "$current" ]; then
    if [ -z "$(env_get MEET_DOMAIN)" ] && [ "$CONFERENCE_MODE" = keep ] && [ "$RECORDING_MODE" = keep ]; then
      return
    fi
    current=1
    recording="${recording:-1}"
    echo "Bestehende Konferenzinstallation: bisherige Dienste werden in Compose-Profile übernommen."
  fi
  case "$CONFERENCE_MODE" in enable) current=1 ;; disable) current=0 ;; esac
  case "$RECORDING_MODE" in enable) recording=1 ;; disable) recording=0 ;; esac
  if [ "$current" != 1 ]; then current=0; recording=0; fi
  if [ "$recording" != 1 ]; then recording=0; fi
  if [ "$current" = 1 ]; then
    if [ "$previous" = 0 ] && [ -t 0 ] && [ "${RECONFIGURE:-0}" = 1 ]; then
      meet=$(ask "Separate Domain für Videokonferenzen" "$(env_get MEET_DOMAIN)")
      ip=$(ask "Öffentliche IP für die Videobridge" "$(env_get JVB_ADVERTISE_IPS)")
      if [ -z "$meet" ] || [ "$meet" = "$(env_get PORTAL_DOMAIN)" ]; then
        echo "Portal- und Konferenzdomain müssen verschieden sein." >&2; return 1
      fi
      env_set MEET_DOMAIN "$meet"
      env_set PUBLIC_URL "https://$meet"
      env_set JVB_ADVERTISE_IPS "$ip"
    fi
    if [ -z "$(env_get MEET_DOMAIN)" ] || [ "$(env_get MEET_DOMAIN)" = "$(env_get PORTAL_DOMAIN)" ]; then
      echo "Konferenz benötigt eine separate MEET_DOMAIN in .env." >&2
      return 1
    fi
  fi
  profiles="$(env_get COMPOSE_PROFILES)"
  IFS=',' read -r -a parts <<< "$profiles"
  retained=()
  for item in "${parts[@]}"; do
    item="${item//[[:space:]]/}"
    [ -z "$item" ] || [ "$item" = conference ] || [ "$item" = recording ] || retained+=("$item")
  done
  if [ "$current" = 1 ]; then retained+=(conference); fi
  if [ "$recording" = 1 ]; then retained+=(recording); fi
  joined="$(IFS=,; echo "${retained[*]}")"
  env_set TAKT_CONFERENCES_ENABLED "$current"
  env_set ENABLE_RECORDING "$recording"
  env_set COMPOSE_PROFILES "$joined"
  echo "Konferenzen: $current · Aufzeichnung: $recording"
}

apply_stack() {
  [ "$APPLY" = 1 ] || return 0
  docker compose config --quiet
  # Only stop services explicitly disabled by configuration; never down -v.
  if [ "$(env_get ENABLE_RECORDING)" = 0 ]; then
    docker compose --profile recording stop jibri
  fi
  if [ "$(env_get TAKT_CONFERENCES_ENABLED)" = 0 ]; then
    docker compose --profile conference stop web jicofo jvb prosody
  fi
  if [ "$(env_get SEARXNG_ENABLED)" = 0 ]; then
    docker compose --profile searxng stop searxng
  fi
  docker compose up -d --build
}

if [ -f .env ] && [ "$FORCE" -eq 0 ]; then
  echo "== TAKT-Setup: vorhandene Installation =="
  echo "Domains, Admin-Zugang und alle bestehenden Secrets bleiben unverändert."
  RECONFIGURE=1
  configure_conferences
  configure_searxng
  echo
  echo "Beim Abschalten zuerst gezielt stoppen: docker compose --profile recording stop jibri; ggf. docker compose --profile conference stop web prosody jicofo jvb"
  echo "Änderungen übernehmen: docker compose up -d --build"
  echo "Beim Deaktivieren ggf. zuvor: docker compose --profile searxng stop searxng"
  apply_stack
  exit 0
fi


echo "== TAKT – modulare Verwaltungsplattform – Setup =="
PORTAL_DOMAIN=$(ask "Domain für TAKT" "portal.example.com")
ORG_NAME=$(ask "Name der Verwaltung" "Verbandsgemeinde Otterbach-Otterberg")
PRODUCT=$(ask "Produktbezeichnung" "TAKT")
if [ "$CONFERENCE_MODE" = keep ]; then
  CONFERENCE_MODE=disable
  if [ -t 0 ]; then
    answer=$(ask "Videokonferenzen (Jitsi) zusätzlich installieren? j/N" "n")
    case "${answer,,}" in j|ja|y|yes) CONFERENCE_MODE=enable ;; esac
  fi
fi
MEET_DOMAIN="meet.${PORTAL_DOMAIN#*.}"
PUBLIC_IP=""
if [ "$CONFERENCE_MODE" = enable ]; then
  MEET_DOMAIN=$(ask "Separate Domain für Videokonferenzen" "$MEET_DOMAIN")
  if [ "$MEET_DOMAIN" = "$PORTAL_DOMAIN" ] || [ -z "$MEET_DOMAIN" ]; then
    echo "Portal- und Konferenzdomain müssen verschieden sein." >&2; exit 2
  fi
  DETECTED_IP=$(curl -fs4 --max-time 5 https://api.ipify.org 2>/dev/null || true)
  PUBLIC_IP=$(ask "Öffentliche IP für die Videobridge" "$DETECTED_IP")
  if [ "$RECORDING_MODE" = keep ] && [ -t 0 ]; then
    answer=$(ask "Serverseitige Aufzeichnung (Jibri) installieren? j/N" "n")
    case "${answer,,}" in j|ja|y|yes) RECORDING_MODE=enable ;; *) RECORDING_MODE=disable ;; esac
  fi
fi
ACME_EMAIL=$(ask "E-Mail für Zertifikats-Warnungen (Let's Encrypt, später im Portal einschaltbar)")
ADMIN_EMAIL=$(ask "E-Mail des ersten Portal-Admins" "${ACME_EMAIL}")
ADMIN_PASSWORD=$(gen | cut -c1-20)

cp .env.example .env

set_var() {
  env_set "$1" "$2"
}

set_var MEET_DOMAIN "$MEET_DOMAIN"
set_var PORTAL_DOMAIN "$PORTAL_DOMAIN"
set_var BRAND_NAME "$ORG_NAME"
set_var BRAND_PRODUCT "$PRODUCT"
set_var ACME_EMAIL "$ACME_EMAIL"
set_var PUBLIC_URL "https://${MEET_DOMAIN}"
set_var JVB_ADVERTISE_IPS "$PUBLIC_IP"
set_var PORTAL_ADMIN_EMAIL "$ADMIN_EMAIL"
set_var PORTAL_ADMIN_PASSWORD "$ADMIN_PASSWORD"

for key in JWT_APP_SECRET JICOFO_AUTH_PASSWORD JVB_AUTH_PASSWORD JIGASI_XMPP_PASSWORD \
           JIGASI_TRANSCRIBER_PASSWORD JIBRI_RECORDER_PASSWORD JIBRI_XMPP_PASSWORD \
           PORTAL_SECRET_KEY; do
  set_var "$key" "$(gen)"
done
chmod 600 .env

# Optionale Komponenten erst nach dem Speichern aller Installations-Secrets.
configure_conferences
configure_searxng

umask "$ORIGINAL_UMASK"
mkdir -p data/{web/crontabs,transcripts,prosody/config,prosody/prosody-plugins-custom,jicofo,jvb,jibri,recordings,portal,caddy/data,caddy/config,caddy/conf,portal-rooms,portal-chat}
chmod +x jibri/finalize.sh
# Jibri schreibt als eigener Benutzer in das Aufnahmeverzeichnis
chmod 777 data/recordings
# Prosody schreibt die Chatprotokolle als eigener Benutzer
chmod 1777 data/portal-chat
# Andere Benutzer des Hosts sehen nichts davon (Container greifen über ihre Bind-Mounts direkt zu)
chmod 750 data
chmod 700 data/portal data/caddy/data

echo
echo "Fertig. .env wurde erzeugt."
echo
if [ "$(env_get TAKT_CONFERENCES_ENABLED)" = 1 ]; then echo "  Konferenz:  https://${MEET_DOMAIN}"; fi
echo "  Portal:     https://${PORTAL_DOMAIN}"
echo "  Admin:      ${ADMIN_EMAIL}"
echo "  Passwort:   ${ADMIN_PASSWORD}   (muss beim ersten Login geändert werden)"
echo
echo "Zertifikat: zunächst selbst signiert (Browser warnt). Let's Encrypt schalten Sie danach im"
echo "             Portal ein: Admin > HTTPS & Zertifikat (DNS muss auf diesen Server zeigen)."
echo
echo "Firewall: TCP 80 und 443 freigeben."
if [ "$(env_get TAKT_CONFERENCES_ENABLED)" = 1 ]; then echo "Zusätzlich UDP ${JVB_PORT:-10000} für Jitsi freigeben."; fi
echo "Start:     docker compose up -d --build (oder ./scripts/setup.sh --apply)"
apply_stack
