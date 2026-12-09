#!/usr/bin/env bash
# Wrapper installed as /usr/local/bin/examaru: runs the CLI as service user.
# Files to import must be readable by the user 'examaru' (e.g. /tmp or /opt/examaru/import).
set -euo pipefail
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"
cd "$APP_DIR"
args=()
for a in "$@"; do
  # Make relative file arguments absolute, because we change the directory.
  if [[ "$a" != -* && -e "$OLDPWD/$a" && "$a" != /* ]]; then
    args+=("$OLDPWD/$a")
  else
    args+=("$a")
  fi
done
# Same browser location as the service (examaru scrape)
export XDG_CACHE_HOME="$APP_DIR/data/.cache" HOME="$APP_DIR/data"
if [[ $EUID -eq 0 ]]; then
  exec runuser -u examaru -- env XDG_CACHE_HOME="$XDG_CACHE_HOME" HOME="$HOME" "$APP_DIR/.venv/bin/examaru" "${args[@]}"
fi
exec "$APP_DIR/.venv/bin/examaru" "${args[@]}"
