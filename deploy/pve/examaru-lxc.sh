#!/usr/bin/env bash
# exaMaru – create a Proxmox VE LXC container and install exaMaru in it,
# in the style of the Proxmox VE Community Scripts. Run as root on the PVE HOST:
#
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/pve/examaru-lxc.sh)"
#   var_version=13 var_ram=2048 bash -c "$(curl -fsSL …/deploy/pve/examaru-lxc.sh)"
#
# Update: run the same command again INSIDE the container (console), or on the host:
#   bash -c "$(curl -fsSL …/deploy/pve/examaru-lxc.sh)" -- update <CTID>
#
# Variables (community-scripts style; CT_* names work as well):
#   var_ctid  var_hostname (examaru)  var_cpu (2)  var_ram (2048)  var_swap (512)  var_disk (8)
#   var_os (debian)  var_version (12|13, default 12)  var_container_storage  var_template_storage
#   var_brg (vmbr0)  var_net (dhcp | 192.168.1.50/24)  var_gateway  var_vlan  var_ns
#   var_pw (root password)  var_ssh_key_file  var_onboot (1)  var_tags (examaru)
#   var_port (8000)  var_admin_user (admin)  var_admin_password (empty = random)
#   var_defaults=1 / EXAMARU_DEFAULTS=1   no questions, use defaults/variables
# Source of the code:
#   EXAMARU_REF (main)          branch, tag or commit to install
#   EXAMARU_GITHUB_TOKEN        token for a PRIVATE repository (also GITHUB_TOKEN)
#   EXAMARU_SOURCE=local        use the checkout this script lives in (git archive HEAD)
set -Eeuo pipefail

APP="exaMaru"
GH_REPO="${EXAMARU_GH_REPO:-rocksandclouds/exaMaru}"
EXAMARU_REF="${EXAMARU_REF:-main}"
GH_TOKEN="${EXAMARU_GITHUB_TOKEN:-${GITHUB_TOKEN:-}}"
APP_DIR="${EXAMARU_DIR:-/opt/examaru}"

# Directory of this script – empty when started via bash -c "$(curl …)".
SCRIPT_FILE="${BASH_SOURCE[0]:-}"
REPO_ROOT=""
if [[ -n "$SCRIPT_FILE" && -f "$SCRIPT_FILE" ]]; then
  REPO_ROOT="$(cd "$(dirname "$SCRIPT_FILE")/../.." && pwd)"
fi

RD=$'\e[1;31m'; GN=$'\e[1;32m'; YW=$'\e[1;33m'; BL=$'\e[1;34m'; CL=$'\e[0m'
msg_info() { echo -e " ${BL}➜${CL} $*"; }
msg_ok() { echo -e " ${GN}✔${CL} $*"; }
msg_warn() { echo -e " ${YW}!${CL} $*"; }
msg_error() { echo -e " ${RD}✘ $*${CL}" >&2; }
die() {
  msg_error "$*"
  exit 1
}
trap 'msg_error "Abbruch in Zeile $LINENO: $BASH_COMMAND"' ERR

header() {
  cat <<'EOF'
                     __  ___
  ___  _  ______ _  /  |/  /___ __________  __
 / _ \| |/_/ __ `/ / /|_/ / __ `/ ___/ / / /
/  __/>  </ /_/ / / /  / / /_/ / /  / /_/ /
\___/_/|_|\__,_/ /_/  /_/\__,_/_/   \__,_/   LXC-Installer
EOF
  echo
}

interactive() { [[ -t 0 && "${EXAMARU_DEFAULTS:-${var_defaults:-0}}" != "1" ]]; }

ask() { # ask VAR "question" default
  local var="$1" prompt="$2" def="$3" answer
  if interactive; then
    read -rp "   ${prompt} [${def}]: " answer
    printf -v "$var" '%s' "${answer:-$def}"
  else
    printf -v "$var" '%s' "$def"
  fi
}

is_pve_host() { command -v pct >/dev/null 2>&1 && command -v pveam >/dev/null 2>&1; }

first_storage() { # first active storage supporting the given content type
  pvesm status -content "$1" 2>/dev/null | awk 'NR>1 && $3=="active" {print $1; exit}'
}

# ------------------------------------------------------------------- code source

source_mode() {
  local mode="${EXAMARU_SOURCE:-auto}"
  if [[ "$mode" == "auto" ]]; then
    if [[ -n "$REPO_ROOT" && -f "$REPO_ROOT/pyproject.toml" && -f "$REPO_ROOT/deploy/install.sh" ]]; then
      mode="local"
    else
      mode="remote"
    fi
  fi
  [[ "$mode" == "git" ]] && mode="remote"
  [[ "$mode" =~ ^(local|remote)$ ]] || die "EXAMARU_SOURCE muss local oder remote sein."
  echo "$mode"
}

# Fill directory $1 with the application code and set CODE_VERSION.
prepare_code() {
  local work="$1" mode
  mode="$(source_mode)"
  if [[ "$mode" == "local" ]]; then
    [[ -n "$REPO_ROOT" ]] || die "Lokale Quelle nur möglich, wenn das Skript aus einem Checkout gestartet wird."
    if [[ -d "$REPO_ROOT/.git" ]] && command -v git >/dev/null 2>&1; then
      CODE_VERSION="$(git -C "$REPO_ROOT" describe --always --tags --dirty 2>/dev/null || echo unknown)"
      if [[ "$CODE_VERSION" == *-dirty ]]; then
        msg_warn "Nicht committete Änderungen werden NICHT übernommen (git archive HEAD)."
      fi
      git -C "$REPO_ROOT" archive --format=tar HEAD | tar -x -C "$work"
    else
      CODE_VERSION="local"
      tar -c -C "$REPO_ROOT" --exclude=./.venv --exclude=./data --exclude=./.env --exclude=./build \
        --exclude='*.egg-info' --exclude=__pycache__ --exclude=.pytest_cache . | tar -x -C "$work"
    fi
    msg_ok "Code aus lokalem Checkout ($CODE_VERSION)"
  else
    msg_info "Lade ${GH_REPO}@${EXAMARU_REF} von GitHub …"
    local url="https://api.github.com/repos/${GH_REPO}/tarball/${EXAMARU_REF}"
    local headers=(-H "Accept: application/vnd.github+json")
    [[ -n "$GH_TOKEN" ]] && headers+=(-H "Authorization: Bearer ${GH_TOKEN}")
    local tarball="${work}.download.tar.gz"
    if ! curl -fsSL "${headers[@]}" -o "$tarball" "$url"; then
      rm -f "$tarball"
      if [[ -z "$GH_TOKEN" ]]; then
        die "Download fehlgeschlagen. Ist das Repository privat? Dann EXAMARU_GITHUB_TOKEN=<token> setzen."
      fi
      die "Download fehlgeschlagen (Ref '${EXAMARU_REF}' und Token prüfen)."
    fi
    # Read the whole listing (no early-closing reader: with pipefail a SIGPIPE in
    # tar would trip the ERR trap).
    local top
    top="$(tar -tzf "$tarball" | sed -n '1{s|/.*||;p}')"
    tar -xzf "$tarball" -C "$work" --strip-components=1
    rm -f "$tarball"
    CODE_VERSION="${EXAMARU_REF}@${top##*-}"
    msg_ok "Code geladen ($CODE_VERSION)"
  fi
  [[ -f "$work/pyproject.toml" && -f "$work/deploy/install.sh" ]] || die "Code ist unvollständig."
  echo "$CODE_VERSION" >"$work/.examaru-version"
}

# Replace the code in a directory ($1) with an archive ($2), keeping .env, .venv and data.
# shellcheck disable=SC2016  # expanded by the inner bash
REPLACE_CODE_SNIPPET='
set -e
mkdir -p "$1"
find "$1" -mindepth 1 -maxdepth 1 ! -name .env ! -name .venv ! -name data -exec rm -rf {} +
tar -xzf "$2" -C "$1" --no-same-owner
rm -f "$2"
# The service user must be able to read the code, whatever modes the archive had.
chown root:root "$1"
chmod 755 "$1"
find "$1" -mindepth 1 -maxdepth 1 ! -name .env ! -name .venv ! -name data \
  -exec chown -R root:root {} + -exec chmod -R u+rwX,go+rX,go-w {} +'

# Prepare the code and pack it; prints the archive path.
build_archive() {
  local work
  work="$(mktemp -d /tmp/examaru-src.XXXXXX)"
  prepare_code "$work" >&2
  chmod 755 "$work"  # mktemp -d creates 0700; tar stores that mode for "./"
  tar -czf "${work}.tar.gz" -C "$work" .
  rm -rf "$work"
  echo "${work}.tar.gz"
}

push_code_to_ct() {
  local ctid="$1" archive
  archive="$(build_archive)"
  CODE_VERSION="$(tar -xzOf "$archive" ./.examaru-version 2>/dev/null || echo unknown)"
  pct push "$ctid" "$archive" /root/examaru-src.tar.gz
  rm -f "$archive"
  pct exec "$ctid" -- bash -c "$REPLACE_CODE_SNIPPET" _ "$APP_DIR" /root/examaru-src.tar.gz
}

# ----------------------------------------------------------------------- settings

collect_settings() {
  [[ "${var_os:-debian}" == "debian" ]] || die "Nur var_os=debian wird unterstützt."
  CTID="${CTID:-${var_ctid:-$(pvesh get /cluster/nextid)}}"
  CT_HOSTNAME="${CT_HOSTNAME:-${var_hostname:-examaru}}"
  CT_CORES="${CT_CORES:-${var_cpu:-2}}"
  CT_RAM="${CT_RAM:-${var_ram:-2048}}"
  CT_SWAP="${CT_SWAP:-${var_swap:-512}}"
  CT_DISK="${CT_DISK:-${var_disk:-8}}"
  CT_OS_VERSION="${CT_OS_VERSION:-${var_version:-12}}"
  CT_STORAGE="${CT_STORAGE:-${var_container_storage:-$(first_storage rootdir)}}"
  CT_TEMPLATE_STORAGE="${CT_TEMPLATE_STORAGE:-${var_template_storage:-$(first_storage vztmpl)}}"
  CT_BRIDGE="${CT_BRIDGE:-${var_brg:-vmbr0}}"
  CT_IP="${CT_IP:-${var_net:-dhcp}}"
  CT_GW="${CT_GW:-${var_gateway:-}}"
  CT_VLAN="${CT_VLAN:-${var_vlan:-}}"
  CT_DNS="${CT_DNS:-${var_ns:-}}"
  CT_ONBOOT="${CT_ONBOOT:-${var_onboot:-1}}"
  CT_TAGS="${CT_TAGS:-${var_tags:-examaru}}"
  CT_ROOT_PASSWORD="${CT_ROOT_PASSWORD:-${var_pw:-}}"
  CT_SSH_KEY_FILE="${CT_SSH_KEY_FILE:-${var_ssh_key_file:-}}"
  EXAMARU_PORT="${EXAMARU_PORT:-${var_port:-8000}}"
  EXAMARU_ADMIN_USER="${EXAMARU_ADMIN_USER:-${var_admin_user:-admin}}"
  EXAMARU_ADMIN_PASSWORD="${EXAMARU_ADMIN_PASSWORD:-${var_admin_password:-}}"

  if interactive; then
    local mode
    echo "   Standard: CT ${CTID}, ${CT_CORES} CPU, ${CT_RAM} MB RAM, ${CT_DISK} GB auf '${CT_STORAGE}',"
    echo "             Debian ${CT_OS_VERSION}, ${CT_BRIDGE}, IP ${CT_IP}, Port ${EXAMARU_PORT}"
    read -rp "   Standard-Einstellungen verwenden? [J/n/e=erweitert]: " mode
    if [[ "${mode,,}" =~ ^(n|e|erweitert)$ ]]; then
      ask CTID "Container-ID" "$CTID"
      ask CT_HOSTNAME "Hostname" "$CT_HOSTNAME"
      ask CT_OS_VERSION "Debian-Version (12/13)" "$CT_OS_VERSION"
      ask CT_CORES "CPU-Kerne" "$CT_CORES"
      ask CT_RAM "RAM in MB" "$CT_RAM"
      ask CT_SWAP "Swap in MB" "$CT_SWAP"
      ask CT_DISK "Disk in GB" "$CT_DISK"
      echo "   Verfügbare Storages (rootdir): $(pvesm status -content rootdir | awk 'NR>1{printf "%s ", $1}')"
      ask CT_STORAGE "Storage für den Container" "$CT_STORAGE"
      ask CT_TEMPLATE_STORAGE "Storage für Templates" "$CT_TEMPLATE_STORAGE"
      ask CT_BRIDGE "Netzwerk-Bridge" "$CT_BRIDGE"
      ask CT_IP "IP (dhcp oder CIDR, z. B. 192.168.1.50/24)" "$CT_IP"
      [[ "$CT_IP" != "dhcp" ]] && ask CT_GW "Gateway" "$CT_GW"
      ask CT_VLAN "VLAN-Tag (leer = keiner)" "$CT_VLAN"
      ask CT_DNS "DNS-Server (leer = vom Host)" "$CT_DNS"
      ask CT_ONBOOT "Beim Booten starten (1/0)" "$CT_ONBOOT"
      ask CT_SSH_KEY_FILE "SSH-Public-Key-Datei für root (leer = keiner)" "$CT_SSH_KEY_FILE"
      ask EXAMARU_PORT "HTTP-Port von exaMaru" "$EXAMARU_PORT"
      ask EXAMARU_ADMIN_USER "Admin-Benutzer" "$EXAMARU_ADMIN_USER"
    fi
    if [[ -z "$CT_ROOT_PASSWORD" ]]; then
      read -rsp "   Root-Passwort für den Container (leer = nur Konsole/pct enter): " CT_ROOT_PASSWORD
      echo
    fi
    if [[ -z "$EXAMARU_ADMIN_PASSWORD" ]]; then
      while true; do
        read -rsp "   Passwort für exaMaru-Admin '${EXAMARU_ADMIN_USER}' (mind. 8 Zeichen, leer = zufällig): " EXAMARU_ADMIN_PASSWORD
        echo
        [[ -z "$EXAMARU_ADMIN_PASSWORD" || ${#EXAMARU_ADMIN_PASSWORD} -ge 8 ]] && break
        msg_warn "Zu kurz."
      done
    fi
  fi

  [[ "$CTID" =~ ^[0-9]+$ ]] || die "Ungültige Container-ID: $CTID"
  if pct status "$CTID" >/dev/null 2>&1; then die "Container $CTID existiert bereits."; fi
  [[ "$CT_OS_VERSION" =~ ^(12|13)$ ]] || die "Debian-Version (var_version) muss 12 oder 13 sein."
  [[ -n "$CT_STORAGE" ]] || die "Kein Storage für Container gefunden (var_container_storage setzen)."
  [[ -n "$CT_TEMPLATE_STORAGE" ]] || die "Kein Storage für Templates gefunden (var_template_storage setzen)."
  [[ -z "$CT_SSH_KEY_FILE" || -f "$CT_SSH_KEY_FILE" ]] || die "SSH-Key-Datei nicht gefunden: $CT_SSH_KEY_FILE"
  if [[ -n "$EXAMARU_ADMIN_PASSWORD" && ${#EXAMARU_ADMIN_PASSWORD} -lt 8 ]]; then
    die "Admin-Passwort muss mindestens 8 Zeichen haben."
  fi
}

# ---------------------------------------------------------------------- template

ensure_template() {
  msg_info "Suche Debian-${CT_OS_VERSION}-Template …"
  pveam update >/dev/null 2>&1 || msg_warn "pveam update fehlgeschlagen – verwende bekannte Liste"
  TEMPLATE="$(pveam list "$CT_TEMPLATE_STORAGE" 2>/dev/null |
    awk -v v="debian-${CT_OS_VERSION}-standard" 'index($1, v) {sub(/.*\//, "", $1); print $1}' | sort -V | tail -n1)"
  if [[ -z "$TEMPLATE" ]]; then
    TEMPLATE="$(pveam available --section system 2>/dev/null |
      awk -v v="debian-${CT_OS_VERSION}-standard" 'index($2, v) {print $2}' | sort -V | tail -n1)"
    [[ -n "$TEMPLATE" ]] || die "Kein Debian-${CT_OS_VERSION}-Template verfügbar."
    msg_info "Lade Template $TEMPLATE herunter …"
    pveam download "$CT_TEMPLATE_STORAGE" "$TEMPLATE" >/dev/null
  fi
  msg_ok "Template: $TEMPLATE"
}

# --------------------------------------------------------------------- container

create_container() {
  local net="name=eth0,bridge=${CT_BRIDGE},ip=${CT_IP}"
  [[ "$CT_IP" != "dhcp" && -n "$CT_GW" ]] && net+=",gw=${CT_GW}"
  [[ -n "$CT_VLAN" ]] && net+=",tag=${CT_VLAN}"
  local args=(
    --hostname "$CT_HOSTNAME"
    --cores "$CT_CORES"
    --memory "$CT_RAM"
    --swap "$CT_SWAP"
    --rootfs "${CT_STORAGE}:${CT_DISK}"
    --net0 "$net"
    --ostype debian
    --unprivileged 1
    --features nesting=1
    --onboot "$CT_ONBOOT"
    --tags "$CT_TAGS"
    --description "exaMaru – Leitner-Lerntrainer (Port ${EXAMARU_PORT})"
  )
  [[ -n "$CT_DNS" ]] && args+=(--nameserver "$CT_DNS")
  [[ -n "$CT_SSH_KEY_FILE" ]] && args+=(--ssh-public-keys "$CT_SSH_KEY_FILE")
  [[ -n "$CT_ROOT_PASSWORD" ]] && args+=(--password "$CT_ROOT_PASSWORD")

  msg_info "Erzeuge LXC-Container $CTID ($CT_HOSTNAME) …"
  pct create "$CTID" "${CT_TEMPLATE_STORAGE}:vztmpl/${TEMPLATE}" "${args[@]}" >/dev/null
  msg_ok "Container $CTID erstellt"

  msg_info "Starte Container …"
  pct start "$CTID"
  for _ in $(seq 1 60); do
    if pct exec "$CTID" -- getent hosts deb.debian.org >/dev/null 2>&1; then
      msg_ok "Container läuft, Netzwerk bereit"
      return
    fi
    sleep 2
  done
  die "Container hat nach 120 s kein Netzwerk/DNS (Bridge/VLAN/DHCP prüfen)."
}

run_install() {
  local pwfile=""
  if [[ -n "$EXAMARU_ADMIN_PASSWORD" ]]; then
    local tmp
    tmp="$(mktemp)"
    chmod 600 "$tmp"
    printf '%s\n' "$EXAMARU_ADMIN_PASSWORD" >"$tmp"
    pct push "$CTID" "$tmp" /root/.examaru-admin-pw --perms 600
    rm -f "$tmp"
    pwfile="/root/.examaru-admin-pw"
  fi
  push_code_to_ct "$CTID"
  msg_info "Installiere exaMaru im Container (dauert einige Minuten) …"
  pct exec "$CTID" -- env \
    "EXAMARU_PORT=$EXAMARU_PORT" \
    "EXAMARU_ADMIN_USER=$EXAMARU_ADMIN_USER" \
    "EXAMARU_ADMIN_PASSWORD_FILE=$pwfile" \
    EXAMARU_SKIP_FETCH=1 \
    bash "$APP_DIR/deploy/install.sh" </dev/null
  msg_ok "exaMaru installiert ($CODE_VERSION)"
}

show_result() {
  local ip
  ip="$(pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}')"
  echo
  msg_ok "${APP} ist bereit:  ${GN}http://${ip:-<container-ip>}:${EXAMARU_PORT}${CL}"
  echo "   Container:          $CTID ($CT_HOSTNAME)   –   Konsole: pct enter $CTID"
  if pct exec "$CTID" -- test -f /root/examaru.creds 2>/dev/null; then
    echo "   Admin-Zugang:       $(pct exec "$CTID" -- cat /root/examaru.creds | tr '\n' ' ')"
    echo "                       (gespeichert im Container unter /root/examaru.creds)"
  else
    echo "   Admin-Benutzer:     $EXAMARU_ADMIN_USER (Passwort wie eingegeben)"
  fi
  echo "   Fragen importieren: pct exec $CTID -- /usr/local/bin/examaru import '/pfad/SC-300 questions.json'"
  echo "   Update:             denselben Befehl in der Container-Konsole erneut ausführen"
}

# ------------------------------------------------------------------------ update

update_from_host() {
  local ctid="${1:-}"
  [[ "$ctid" =~ ^[0-9]+$ ]] || die "Aufruf: … update <CTID>"
  pct status "$ctid" >/dev/null 2>&1 || die "Container $ctid existiert nicht."
  [[ "$(pct status "$ctid")" == *running* ]] || pct start "$ctid"
  pct exec "$ctid" -- test -f "$APP_DIR/deploy/update.sh" || die "Keine ${APP}-Installation in Container $ctid."
  msg_info "Sichere Datenbank und Bilder …"
  pct exec "$ctid" -- bash "$APP_DIR/deploy/backup.sh"
  push_code_to_ct "$ctid"
  pct exec "$ctid" -- env EXAMARU_SKIP_FETCH=1 EXAMARU_SKIP_BACKUP=1 bash "$APP_DIR/deploy/update.sh" </dev/null
  msg_ok "Update von Container $ctid abgeschlossen ($CODE_VERSION)"
}

# Started inside the exaMaru container (like the community scripts' update_script).
update_in_container() {
  [[ $EUID -eq 0 ]] || die "Bitte als root ausführen."
  msg_info "${APP}-Installation in $APP_DIR gefunden – führe Update aus"
  if interactive; then
    local answer
    read -rp "   Auf ${EXAMARU_REF} aktualisieren (vorher Backup)? [J/n]: " answer
    [[ "${answer,,}" =~ ^(n|nein)$ ]] && exit 0
  fi
  command -v curl >/dev/null 2>&1 || die "curl fehlt (apt-get install -y curl)."
  msg_info "Sichere Datenbank und Bilder …"
  bash "$APP_DIR/deploy/backup.sh"
  local archive
  archive="$(build_archive)"
  CODE_VERSION="$(tar -xzOf "$archive" ./.examaru-version 2>/dev/null || echo unknown)"
  bash -c "$REPLACE_CODE_SNIPPET" _ "$APP_DIR" "$archive"
  EXAMARU_SKIP_FETCH=1 EXAMARU_SKIP_BACKUP=1 bash "$APP_DIR/deploy/update.sh" </dev/null
  msg_ok "Update abgeschlossen ($CODE_VERSION)"
}

# -------------------------------------------------------------------------- main

main() {
  local cmd="${1:-install}"
  CODE_VERSION="unknown"
  header
  case "$cmd" in
    -h | --help | help)
      if [[ -n "$SCRIPT_FILE" && -f "$SCRIPT_FILE" ]]; then
        sed -n '2,25p' "$SCRIPT_FILE"
      else
        echo "Siehe https://github.com/${GH_REPO}/blob/main/docs/INSTALL.md"
      fi
      return
      ;;
  esac
  if ! is_pve_host; then
    if [[ -f "$APP_DIR/deploy/update.sh" ]]; then
      update_in_container
      return
    fi
    die "Kein Proxmox-VE-Host (pct/pveam fehlen) und keine ${APP}-Installation gefunden."
  fi
  [[ $EUID -eq 0 ]] || die "Bitte als root auf dem Proxmox-Host ausführen."
  command -v pvesm >/dev/null 2>&1 || die "pvesm fehlt."
  command -v pvesh >/dev/null 2>&1 || die "pvesh fehlt."
  case "$cmd" in
    update)
      update_from_host "${2:-}"
      ;;
    install)
      collect_settings
      ensure_template
      create_container
      run_install
      show_result
      ;;
    *)
      die "Unbekannter Befehl: $cmd (install | update <CTID>)"
      ;;
  esac
}

main "$@"
