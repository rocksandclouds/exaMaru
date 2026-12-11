#!/usr/bin/env bash
# exaMaru – installation in a fresh Debian 12/13 LXC container (PostgreSQL + app).
#
# Run as root inside the container:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/install.sh)"
# or from a checkout:
#   bash deploy/install.sh
#
# Optional environment variables:
#   EXAMARU_REPO            git URL            (default: https://github.com/rocksandclouds/exaMaru.git)
#   EXAMARU_REF             branch/tag         (default: main)
#   EXAMARU_DIR             install directory  (default: /opt/examaru)
#   EXAMARU_PORT            HTTP port          (default: 8000)
#   EXAMARU_ADMIN_USER      first admin user   (default: admin)
#   EXAMARU_ADMIN_PASSWORD  its password       (default: prompt, or random if no terminal)
#   EXAMARU_ADMIN_PASSWORD_FILE  read the password from this file (deleted afterwards)
#   EXAMARU_SKIP_FETCH=1    use the code already in EXAMARU_DIR (no git clone/fetch),
#                           e.g. when it was copied in by deploy/pve/examaru-lxc.sh
#   EXAMARU_SCRAPER=0       do not install the ExamTopics scraper (Camoufox browser)
set -Eeuo pipefail

REPO="${EXAMARU_REPO:-https://github.com/rocksandclouds/exaMaru.git}"
REF="${EXAMARU_REF:-main}"
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"
PORT="${EXAMARU_PORT:-8000}"
ADMIN_USER="${EXAMARU_ADMIN_USER:-admin}"
APP_USER="examaru"
DB_NAME="examaru"
DB_USER="examaru"
CREDS_FILE="/root/examaru.creds"

info() { echo -e "\e[1;34m[exaMaru]\e[0m $*"; }
ok() { echo -e "\e[1;32m[ OK ]\e[0m $*"; }
die() {
  echo -e "\e[1;31m[FEHLER]\e[0m $*" >&2
  exit 1
}
trap 'die "Abbruch in Zeile $LINENO: $BASH_COMMAND"' ERR

[[ $EUID -eq 0 ]] || die "Bitte als root ausführen."
# shellcheck source=/dev/null
. /etc/os-release
[[ "${ID:-}" == "debian" ]] || info "Achtung: getestet für Debian 12/13, gefunden: ${PRETTY_NAME:-unbekannt}"

random_secret() {
  local s
  s="$(head -c 96 /dev/urandom | base64 -w0 | tr -dc 'A-Za-z0-9')"
  echo "${s:0:${1:-32}}"
}

# LXC templates often ship without a configured locale; PostgreSQL would then create
# its cluster as SQL_ASCII. C.UTF-8 is always available on Debian.
export LANG=C.UTF-8 LC_ALL=C.UTF-8
# sudo -u postgres keeps the working directory; avoid "could not change directory".
cd /

info "Installiere Systempakete …"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# tesseract-ocr: reads drag & drop exhibits (Klären → Drag & Drop), optional for the app.
apt-get install -y -qq postgresql python3 python3-venv python3-dev git curl ca-certificates sudo \
  tesseract-ocr >/dev/null
systemctl enable -q --now postgresql
ok "Systempakete installiert"

if ! id "$APP_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi

if [[ "${EXAMARU_SKIP_FETCH:-0}" == "1" ]]; then
  [[ -f "$APP_DIR/pyproject.toml" ]] || die "EXAMARU_SKIP_FETCH=1, aber kein Code in $APP_DIR"
  info "Verwende vorhandenen Code in $APP_DIR"
elif [[ -d "$APP_DIR/.git" ]]; then
  info "Lade exaMaru ($REF) …"
  git -C "$APP_DIR" fetch -q origin "$REF"
  git -C "$APP_DIR" checkout -q -B "$REF" FETCH_HEAD
else
  info "Lade exaMaru ($REF) …"
  mkdir -p "$APP_DIR"
  git clone -q --branch "$REF" "$REPO" "$APP_DIR"
fi
[[ -d "$APP_DIR/.git" ]] && git config --system --add safe.directory "$APP_DIR" 2>/dev/null || true
# The service user needs to read the code (e.g. copied in with restrictive modes).
chmod 755 "$APP_DIR"
ok "Quellcode in $APP_DIR"

info "Richte PostgreSQL ein …"
DB_PASS=""
if [[ -f "$APP_DIR/.env" ]]; then
  info ".env existiert bereits – Datenbank-Zugang wird beibehalten"
else
  DB_PASS="$(random_secret 32)"
  if sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1; then
    sudo -u postgres psql -qc "ALTER ROLE $DB_USER WITH LOGIN PASSWORD '$DB_PASS';"
  else
    sudo -u postgres psql -qc "CREATE ROLE $DB_USER WITH LOGIN PASSWORD '$DB_PASS';"
  fi
fi
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
  # template0 + explicit locale: works even if the cluster was created as SQL_ASCII
  sudo -u postgres createdb -O "$DB_USER" -E UTF8 -T template0 \
    --lc-collate=C.UTF-8 --lc-ctype=C.UTF-8 "$DB_NAME"
fi
ok "Datenbank $DB_NAME bereit"

if [[ ! -f "$APP_DIR/.env" ]]; then
  info "Schreibe $APP_DIR/.env …"
  cat >"$APP_DIR/.env" <<EOF
EXAMARU_DATABASE_URL=postgresql+psycopg://${DB_USER}:${DB_PASS}@localhost:5432/${DB_NAME}
EXAMARU_SECRET_KEY=$(random_secret 64)
EXAMARU_DATA_DIR=${APP_DIR}/data
EXAMARU_COOKIE_SECURE=false
EXAMARU_HOST=0.0.0.0
EXAMARU_PORT=${PORT}
EXAMARU_FORWARDED_ALLOW_IPS=127.0.0.1
EXAMARU_BACKUP_DIR=/var/backups/examaru
EXAMARU_BACKUP_KEEP_DAYS=5
EOF
fi
chown root:"$APP_USER" "$APP_DIR/.env"
chmod 640 "$APP_DIR/.env"
mkdir -p "$APP_DIR/data/media"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data"

info "Installiere Python-Abhängigkeiten (venv) …"
[[ -x "$APP_DIR/.venv/bin/python" ]] || python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
if [[ "${EXAMARU_SCRAPER:-1}" == "1" ]]; then
  "$APP_DIR/.venv/bin/pip" install -q "${APP_DIR}[scraper]"
else
  "$APP_DIR/.venv/bin/pip" install -q "$APP_DIR"
fi
ok "Python-Umgebung bereit"

if [[ "${EXAMARU_SCRAPER:-1}" == "1" ]]; then
  bash "$APP_DIR/deploy/scraper-browser.sh" || info "Achtung: Camoufox-Browser nicht eingerichtet – der Scraper nutzt dann nur HTTP (später erneut: bash $APP_DIR/deploy/scraper-browser.sh)"
fi

info "Datenbank-Migrationen …"
(cd "$APP_DIR" && runuser -u "$APP_USER" -- "$APP_DIR/.venv/bin/alembic" upgrade head)
ok "Schema aktuell"

info "Richte Dienste ein …"
install -m 644 "$APP_DIR/deploy/systemd/examaru.service" /etc/systemd/system/examaru.service
install -m 644 "$APP_DIR/deploy/systemd/examaru-backup.service" /etc/systemd/system/examaru-backup.service
install -m 644 "$APP_DIR/deploy/systemd/examaru-backup.timer" /etc/systemd/system/examaru-backup.timer
install -m 755 "$APP_DIR/deploy/examaru-cli.sh" /usr/local/bin/examaru
systemctl daemon-reload
systemctl enable -q --now examaru.service
systemctl enable -q --now examaru-backup.timer
ok "Dienst examaru und tägliches Backup aktiv"

# First admin (only if no user exists yet)
USER_COUNT="$(sudo -u postgres psql -d "$DB_NAME" -tAc 'SELECT count(*) FROM users')"
if [[ "${USER_COUNT// /}" == "0" ]]; then
  ADMIN_PASS="${EXAMARU_ADMIN_PASSWORD:-}"
  if [[ -n "${EXAMARU_ADMIN_PASSWORD_FILE:-}" && -f "$EXAMARU_ADMIN_PASSWORD_FILE" ]]; then
    ADMIN_PASS="$(head -n1 "$EXAMARU_ADMIN_PASSWORD_FILE")"
    rm -f "$EXAMARU_ADMIN_PASSWORD_FILE"
  fi
  if [[ -z "$ADMIN_PASS" && -t 0 ]]; then
    while true; do
      read -rsp "Passwort für Admin '$ADMIN_USER' (mind. 8 Zeichen, leer = zufällig): " ADMIN_PASS
      echo
      [[ -z "$ADMIN_PASS" || ${#ADMIN_PASS} -ge 8 ]] && break
      echo "Zu kurz."
    done
  fi
  GENERATED=0
  if [[ -z "$ADMIN_PASS" ]]; then
    ADMIN_PASS="$(random_secret 16)"
    GENERATED=1
  fi
  printf '%s\n' "$ADMIN_PASS" | /usr/local/bin/examaru user create "$ADMIN_USER" --admin --password-stdin
  if [[ $GENERATED -eq 1 ]]; then
    umask 077
    printf 'exaMaru admin user: %s\nexaMaru admin password: %s\n' "$ADMIN_USER" "$ADMIN_PASS" >>"$CREDS_FILE"
    info "Zufälliges Admin-Passwort gespeichert in $CREDS_FILE"
  fi
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
ok "Fertig! exaMaru läuft auf http://${IP:-<container-ip>}:${PORT}"
echo "   Fragen importieren:  examaru import '/pfad/SC-300 questions.json'"
echo "   Update:              bash $APP_DIR/deploy/update.sh"
echo "   Backup sofort:       systemctl start examaru-backup.service"
