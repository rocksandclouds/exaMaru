#!/usr/bin/env bash
# exaMaru – restore a backup created by backup.sh.
#   bash /opt/examaru/deploy/restore.sh /var/backups/examaru/examaru-db-20260101-031500.dump [media.tar.gz]
# WARNING: replaces the current database content.
set -Eeuo pipefail
# pct exec passes the host locale (often not installed in the container) and cwd /root,
# which sudo -u postgres cannot enter: use C.UTF-8 and / to avoid warnings.
export LANG=C.UTF-8 LC_ALL=C.UTF-8 LANGUAGE=
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"
DUMP="${1:?Pfad zur .dump-Datei angeben}"
MEDIA="${2:-}"
DUMP="$(realpath "$DUMP")"
[[ -z "$MEDIA" ]] || MEDIA="$(realpath "$MEDIA")"
cd /
[[ -f "$DUMP" ]] || { echo "Datei nicht gefunden: $DUMP" >&2; exit 1; }
ENV_FILE="$APP_DIR/.env"
DB_URL="$(sed -n 's/^EXAMARU_DATABASE_URL=//p' "$ENV_FILE" | tail -n1)"
DB_NAME="${DB_URL##*/}"
DB_NAME="${DB_NAME%%\?*}"
DB_NAME="${DB_NAME:-examaru}"
DATA_DIR="$(sed -n 's/^EXAMARU_DATA_DIR=//p' "$ENV_FILE" | tail -n1)"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"

read -rp "Datenbank '$DB_NAME' wird überschrieben. Fortfahren? (ja/nein) " answer
[[ "$answer" == "ja" ]] || exit 0

systemctl stop examaru.service
runuser -u postgres -- pg_restore --clean --if-exists --no-owner --role=examaru -d "$DB_NAME" <"$DUMP"
if [[ -n "$MEDIA" ]]; then
  mkdir -p "$DATA_DIR"
  tar -xzf "$MEDIA" -C "$DATA_DIR"
  chown -R examaru:examaru "$DATA_DIR"
fi
(cd "$APP_DIR" && runuser -u examaru -- "$APP_DIR/.venv/bin/alembic" upgrade head)
systemctl start examaru.service
echo "Wiederhergestellt."
