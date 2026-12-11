#!/usr/bin/env bash
# exaMaru – backup of the database (pg_dump -Fc) and the image directory (incremental mirror).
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
# Real file sizes: du shows allocated blocks, which on ZFS (compressed, not yet synced)
# can be a few hundred bytes right after writing.
size() { numfmt --to=iec --suffix=B "$1"; }
echo "Datenbank gesichert: $DUMP ($(size "$(stat -c %s "$DUMP")"))"

# Images never change (file name = content hash): mirror them incrementally into
# $BACKUP_DIR/media instead of packing everything again on every run.
if [[ -d "$DATA_DIR/media" ]]; then
  MIRROR="$BACKUP_DIR/media"
  mkdir -p "$MIRROR"
  before="$(find "$MIRROR" -maxdepth 1 -type f | wc -l)"
  cp -a -u "$DATA_DIR/media/." "$MIRROR/"
  after="$(find "$MIRROR" -maxdepth 1 -type f | wc -l)"
  echo "Bilder gesichert:    $MIRROR ($((after - before)) neu, $after insgesamt, $(size "$(du -sb "$MIRROR" | cut -f1)"))"
fi

# Retention: delete backups older than KEEP_DAYS days (KEEP_DAYS=0 keeps everything).
# Includes the old full image archives (examaru-media-*.tar.gz) of earlier versions.
if [[ "$KEEP_DAYS" -gt 0 ]]; then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'examaru-*' -mtime "+$((KEEP_DAYS - 1))" -print -delete |
    sed 's/^/Gelöscht (älter als '"$KEEP_DAYS"' Tage): /'
  # Images deleted in the app (e.g. Service → Bild-Daten löschen) move to media-removed
  # and stay there for KEEP_DAYS, so older database dumps can still be restored completely.
  if [[ -d "$BACKUP_DIR/media" && -d "$DATA_DIR/media" ]]; then
    mkdir -p "$BACKUP_DIR/media-removed"
    find "$BACKUP_DIR/media" -maxdepth 1 -type f -print0 |
      while IFS= read -r -d '' f; do
        if [[ ! -e "$DATA_DIR/media/${f##*/}" ]]; then
          mv -f -- "$f" "$BACKUP_DIR/media-removed/" && touch -- "$BACKUP_DIR/media-removed/${f##*/}"
        fi
      done
    find "$BACKUP_DIR/media-removed" -maxdepth 1 -type f -mtime "+$((KEEP_DAYS - 1))" -delete
  fi
fi
