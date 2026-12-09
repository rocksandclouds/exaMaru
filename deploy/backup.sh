#!/usr/bin/env bash
# exaMaru – backup of the database (pg_dump -Fc) and the image directory.
# Settings from /opt/examaru/.env: EXAMARU_BACKUP_DIR (default /var/backups/examaru),
# EXAMARU_BACKUP_KEEP_DAYS (default 5), EXAMARU_DATA_DIR.
set -Eeuo pipefail
# pct exec passes the host locale (often not installed in the container) and cwd /root,
# which sudo -u postgres cannot enter: use C.UTF-8 and / to avoid warnings.
export LANG=C.UTF-8 LC_ALL=C.UTF-8 LANGUAGE=
cd /
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"
ENV_FILE="$APP_DIR/.env"

env_value() { [[ -f "$ENV_FILE" ]] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -n1 || true; }
BACKUP_DIR="${EXAMARU_BACKUP_DIR:-$(env_value EXAMARU_BACKUP_DIR)}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/examaru}"
KEEP_DAYS="${EXAMARU_BACKUP_KEEP_DAYS:-$(env_value EXAMARU_BACKUP_KEEP_DAYS)}"
KEEP_DAYS="${KEEP_DAYS:-5}"
DATA_DIR="$(env_value EXAMARU_DATA_DIR)"
DATA_DIR="${DATA_DIR:-$APP_DIR/data}"
DB_URL="$(env_value EXAMARU_DATABASE_URL)"
DB_NAME="${DB_URL##*/}"
DB_NAME="${DB_NAME%%\?*}"
DB_NAME="${DB_NAME:-examaru}"

[[ "$KEEP_DAYS" =~ ^[0-9]+$ ]] || { echo "EXAMARU_BACKUP_KEEP_DAYS muss eine Zahl sein" >&2; exit 1; }
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)"

DUMP="$BACKUP_DIR/examaru-db-$STAMP.dump"
runuser -u postgres -- pg_dump -Fc "$DB_NAME" >"$DUMP.tmp"
mv "$DUMP.tmp" "$DUMP"
echo "Datenbank gesichert: $DUMP ($(du -h "$DUMP" | cut -f1))"

if [[ -d "$DATA_DIR/media" ]] && [[ -n "$(ls -A "$DATA_DIR/media" 2>/dev/null)" ]]; then
  MEDIA="$BACKUP_DIR/examaru-media-$STAMP.tar.gz"
  tar -czf "$MEDIA" -C "$DATA_DIR" media
  echo "Bilder gesichert:    $MEDIA ($(du -h "$MEDIA" | cut -f1))"
fi

# Retention: delete backups older than KEEP_DAYS days (KEEP_DAYS=0 keeps everything).
if [[ "$KEEP_DAYS" -gt 0 ]]; then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'examaru-*' -mtime "+$((KEEP_DAYS - 1))" -print -delete |
    sed 's/^/Gelöscht (älter als '"$KEEP_DAYS"' Tage): /'
fi
