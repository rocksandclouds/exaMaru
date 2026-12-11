#!/usr/bin/env bash
# exaMaru – update: backup, fetch code, install dependencies, migrate, restart.
#   bash /opt/examaru/deploy/update.sh            # newest commit of the current branch
#   EXAMARU_REF=v0.2.0 bash /opt/examaru/deploy/update.sh
#   EXAMARU_SKIP_FETCH=1 …   code was already replaced (deploy/pve/examaru-lxc.sh update)
#   EXAMARU_SKIP_BACKUP=1 …  backup was already taken (deploy/pve/examaru-lxc.sh update)
set -Eeuo pipefail
# pct exec passes the host locale (often not installed in the container) and cwd /root,
# which sudo -u postgres cannot enter: use C.UTF-8 and / to avoid warnings.
export LANG=C.UTF-8 LC_ALL=C.UTF-8 LANGUAGE=
cd /
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"
SKIP_FETCH="${EXAMARU_SKIP_FETCH:-0}"

info() { echo -e "\e[1;34m[exaMaru]\e[0m $*"; }
trap 'echo -e "\e[1;31m[FEHLER]\e[0m Abbruch in Zeile $LINENO: $BASH_COMMAND" >&2' ERR
[[ $EUID -eq 0 ]] || { echo "Bitte als root ausführen." >&2; exit 1; }

if [[ "${EXAMARU_SKIP_BACKUP:-0}" == "1" ]]; then
  info "Backup wurde bereits erstellt"
else
  info "Backup vor dem Update …"
  bash "$APP_DIR/deploy/backup.sh"
fi

if [[ "$SKIP_FETCH" == "1" ]]; then
  info "Verwende bereits eingespielten Code ($(cat "$APP_DIR/.examaru-version" 2>/dev/null || echo unbekannt))"
else
  REF="${EXAMARU_REF:-$(git -C "$APP_DIR" rev-parse --abbrev-ref HEAD)}"
  OLD="$(git -C "$APP_DIR" rev-parse --short HEAD)"
  info "Hole Code ($REF) …"
  git -C "$APP_DIR" fetch -q --tags origin "$REF"
  git -C "$APP_DIR" checkout -q -B "$REF" FETCH_HEAD 2>/dev/null || git -C "$APP_DIR" checkout -q "$REF"
  NEW="$(git -C "$APP_DIR" rev-parse --short HEAD)"
  info "Version $OLD → $NEW"
fi

info "Abhängigkeiten …"
# Text recognition for drag & drop exhibits (added in a later version).
if ! command -v tesseract >/dev/null 2>&1; then
  info "Installiere tesseract-ocr (Texterkennung für Drag & Drop) …"
  { DEBIAN_FRONTEND=noninteractive apt-get update -qq &&
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq tesseract-ocr >/dev/null; } ||
    info "Achtung: tesseract-ocr nicht installiert – Drag & Drop ohne Texterkennung"
fi
if [[ "${EXAMARU_SCRAPER:-1}" == "1" ]]; then
  "$APP_DIR/.venv/bin/pip" install -q "${APP_DIR}[scraper]"
  bash "$APP_DIR/deploy/scraper-browser.sh" || info "Achtung: Camoufox-Browser nicht eingerichtet"
else
  "$APP_DIR/.venv/bin/pip" install -q "$APP_DIR"
fi

info "Migrationen …"
(cd "$APP_DIR" && runuser -u examaru -- "$APP_DIR/.venv/bin/alembic" upgrade head)

info "Aktualisiere systemd-Units und CLI …"
install -m 644 "$APP_DIR"/deploy/systemd/examaru*.service "$APP_DIR"/deploy/systemd/examaru*.timer /etc/systemd/system/
install -m 755 "$APP_DIR/deploy/examaru-cli.sh" /usr/local/bin/examaru
systemctl daemon-reload
systemctl restart examaru.service
sleep 2
if systemctl is-active --quiet examaru.service; then
  info "Fertig – Dienst läuft."
else
  echo "Dienst startet nicht: journalctl -u examaru -n 50" >&2
  exit 1
fi
