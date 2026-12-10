#!/usr/bin/env bash
# exaMaru – system libraries and the Camoufox browser for the ExamTopics scraper.
# The scraper uses plain HTTP first; Camoufox (Firefox) is the fallback for the listing
# scan. Idempotent: the browser is only downloaded if it is missing.
set -Eeuo pipefail
export LANG=C.UTF-8 LC_ALL=C.UTF-8
cd /
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"
APP_USER="examaru"
BROWSER_CACHE="$APP_DIR/data/.cache"

[[ $EUID -eq 0 ]] || { echo "Bitte als root ausführen." >&2; exit 1; }
"$APP_DIR/.venv/bin/python" -c "import camoufox" 2>/dev/null || { echo "camoufox nicht installiert" >&2; exit 1; }

# Debian 13 renamed some libraries (…t64).
pkg() { if apt-cache show "${1}t64" >/dev/null 2>&1; then echo "${1}t64"; else echo "$1"; fi; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
echo "[exaMaru] Systembibliotheken für Camoufox …"
# shellcheck disable=SC2046
apt-get install -y -qq $(pkg libgtk-3-0) libx11-xcb1 libdbus-glib-1-2 $(pkg libxt6) \
  $(pkg libasound2) libxtst6 libpci3 fonts-liberation >/dev/null

# Newer camoufox versions keep fpgen's fingerprint model inside the venv (owned by root):
# install it as root once; the service user then only reads it.
umask 022
"$APP_DIR/.venv/bin/python" - <<'EOF'
try:
    from camoufox.fpgen_model import ensure_fpgen_model
except ImportError:  # older camoufox without a pinned model
    pass
else:
    ensure_fpgen_model()
EOF

install -d -o "$APP_USER" -g "$APP_USER" "$BROWSER_CACHE"
echo "[exaMaru] Camoufox-Browser (Download nur beim ersten Mal, ca. 150 MB) …"
runuser -u "$APP_USER" -- env XDG_CACHE_HOME="$BROWSER_CACHE" HOME="$APP_DIR/data" \
  "$APP_DIR/.venv/bin/python" -m camoufox fetch >/dev/null
echo "[ OK ] Camoufox bereit"
