#!/usr/bin/env bash
# exaMaru – create a Proxmox VE LXC container and install exaMaru in it
# (same idea as the Proxmox VE Community Scripts). Run as root on the PVE HOST.
#
#   Install (interactive):      bash examaru-lxc.sh
#   Install (unattended):       EXAMARU_DEFAULTS=1 CTID=120 bash examaru-lxc.sh
#   Update an existing CT:      bash examaru-lxc.sh update <CTID>
#
# Source of the code:
#   * run from a checkout (git clone on the host)  -> the checked-out code is copied into the
#     container ("git archive HEAD"); works for private repositories without credentials in CT.
#   * run stand-alone (curl … | bash)             -> the container clones EXAMARU_REPO/EXAMARU_REF.
#
# Settings (environment variables; asked interactively in "advanced" mode):
#   CTID (next free)  CT_HOSTNAME (examaru)  CT_CORES (1)  CT_RAM (1024)  CT_SWAP (512)
#   CT_DISK (4, GB)  CT_STORAGE (auto)  CT_TEMPLATE_STORAGE (auto)  CT_OS_VERSION (12|13, 12)
#   CT_BRIDGE (vmbr0)  CT_IP (dhcp | 192.168.1.50/24)  CT_GW  CT_VLAN  CT_DNS
#   CT_ROOT_PASSWORD (empty = console only)  CT_SSH_KEY_FILE  CT_ONBOOT (1)
#   EXAMARU_PORT (8000)  EXAMARU_ADMIN_USER (admin)  EXAMARU_ADMIN_PASSWORD (empty = random)
#   EXAMARU_REPO  EXAMARU_REF (main)  EXAMARU_SOURCE (auto|local|git)  EXAMARU_DEFAULTS=1
set -Eeuo pipefail

APP="exaMaru"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo /tmp)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." 2>/dev/null && pwd || echo /nonexistent)"
EXAMARU_REPO="${EXAMARU_REPO:-https://github.com/rocksandclouds/exaMaru.git}"
EXAMARU_REF_EXPLICIT="${EXAMARU_REF:-}"
EXAMARU_REF="${EXAMARU_REF:-main}"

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

interactive() { [[ -t 0 && "${EXAMARU_DEFAULTS:-0}" != "1" ]]; }

ask() { # ask VAR "Frage" default
  local var="$1" prompt="$2" def="$3" answer
  if interactive; then
    read -rp "   ${prompt} [${def}]: " answer
    printf -v "$var" '%s' "${answer:-$def}"
  else
    printf -v "$var" '%s' "$def"
  fi
}

check_host() {
  [[ $EUID -eq 0 ]] || die "Bitte als root auf dem Proxmox-Host ausführen."
  local cmd
  for cmd in pct pveam pvesm pvesh; do
    command -v "$cmd" >/dev/null 2>&1 || die "'$cmd' nicht gefunden – das ist kein Proxmox-VE-Host."
  done
}

first_storage() { # first active storage supporting the given content type
  pvesm status -content "$1" 2>/dev/null | awk 'NR>1 && $3=="active" {print $1; exit}'
}

# ----------------------------------------------------------------------- settings

collect_settings() {
  CTID="${CTID:-$(pvesh get /cluster/nextid)}"
  CT_HOSTNAME="${CT_HOSTNAME:-examaru}"
  CT_CORES="${CT_CORES:-1}"
  CT_RAM="${CT_RAM:-1024}"
  CT_SWAP="${CT_SWAP:-512}"
  CT_DISK="${CT_DISK:-4}"
  CT_OS_VERSION="${CT_OS_VERSION:-12}"
  CT_STORAGE="${CT_STORAGE:-$(first_storage rootdir)}"
  CT_TEMPLATE_STORAGE="${CT_TEMPLATE_STORAGE:-$(first_storage vztmpl)}"
  CT_BRIDGE="${CT_BRIDGE:-vmbr0}"
  CT_IP="${CT_IP:-dhcp}"
  CT_GW="${CT_GW:-}"
  CT_VLAN="${CT_VLAN:-}"
  CT_DNS="${CT_DNS:-}"
  CT_ONBOOT="${CT_ONBOOT:-1}"
  CT_ROOT_PASSWORD="${CT_ROOT_PASSWORD:-}"
  CT_SSH_KEY_FILE="${CT_SSH_KEY_FILE:-}"
  EXAMARU_PORT="${EXAMARU_PORT:-8000}"
  EXAMARU_ADMIN_USER="${EXAMARU_ADMIN_USER:-admin}"
  EXAMARU_ADMIN_PASSWORD="${EXAMARU_ADMIN_PASSWORD:-}"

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
  pct status "$CTID" >/dev/null 2>&1 && die "Container $CTID existiert bereits."
  [[ "$CT_OS_VERSION" =~ ^(12|13)$ ]] || die "Debian-Version muss 12 oder 13 sein."
  [[ -n "$CT_STORAGE" ]] || die "Kein Storage für Container gefunden (CT_STORAGE setzen)."
  [[ -n "$CT_TEMPLATE_STORAGE" ]] || die "Kein Storage für Templates gefunden (CT_TEMPLATE_STORAGE setzen)."
  [[ -z "$CT_SSH_KEY_FILE" || -f "$CT_SSH_KEY_FILE" ]] || die "SSH-Key-Datei nicht gefunden: $CT_SSH_KEY_FILE"
}

source_mode() {
  local mode="${EXAMARU_SOURCE:-auto}"
  if [[ "$mode" == "auto" ]]; then
    if [[ -f "$REPO_ROOT/pyproject.toml" && -f "$REPO_ROOT/deploy/install.sh" ]]; then
      mode="local"
    else
      mode="git"
    fi
  fi
  echo "$mode"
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
    --tags examaru
    --description "exaMaru – Leitner-Lerntrainer (http://<IP>:${EXAMARU_PORT})"
  )
  [[ -n "$CT_DNS" ]] && args+=(--nameserver "$CT_DNS")
  [[ -n "$CT_SSH_KEY_FILE" ]] && args+=(--ssh-public-keys "$CT_SSH_KEY_FILE")
  if [[ -n "$CT_ROOT_PASSWORD" ]]; then
    args+=(--password "$CT_ROOT_PASSWORD")
  fi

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

# Copy the committed state of the local checkout into the container (no .git, no secrets).
push_local_code() {
  local work archive
  work="$(mktemp -d /tmp/examaru-src.XXXXXX)"
  archive="${work}.tar.gz"
  if [[ -d "$REPO_ROOT/.git" ]] && command -v git >/dev/null 2>&1; then
    local version
    version="$(git -C "$REPO_ROOT" describe --always --tags --dirty 2>/dev/null || echo unknown)"
    [[ "$version" == *-dirty ]] &&
      msg_warn "Nicht committete Änderungen werden NICHT übernommen (git archive HEAD)."
    git -C "$REPO_ROOT" archive --format=tar HEAD | tar -x -C "$work"
    echo "$version" >"$work/.examaru-version"
  else
    tar -c -C "$REPO_ROOT" --exclude=./.venv --exclude=./data --exclude=./.env --exclude=./build \
      --exclude='*.egg-info' --exclude=__pycache__ --exclude=.pytest_cache . | tar -x -C "$work"
  fi
  tar -czf "$archive" -C "$work" .
  rm -rf "$work"
  pct push "$CTID" "$archive" /root/examaru-src.tar.gz
  rm -f "$archive"
  # Replace the code but keep configuration, virtualenv and data.
  pct exec "$CTID" -- bash -c '
    set -e
    mkdir -p /opt/examaru
    find /opt/examaru -mindepth 1 -maxdepth 1 ! -name .env ! -name .venv ! -name data -exec rm -rf {} +
    tar -xzf /root/examaru-src.tar.gz -C /opt/examaru
    rm -f /root/examaru-src.tar.gz'
}

run_install() {
  local mode="$1" pwfile=""
  if [[ -n "$EXAMARU_ADMIN_PASSWORD" ]]; then
    local tmp
    tmp="$(mktemp)"
    chmod 600 "$tmp"
    printf '%s\n' "$EXAMARU_ADMIN_PASSWORD" >"$tmp"
    pct push "$CTID" "$tmp" /root/.examaru-admin-pw --perms 600
    rm -f "$tmp"
    pwfile="/root/.examaru-admin-pw"
  fi

  msg_info "Installiere exaMaru im Container (dauert einige Minuten) …"
  local envs=(
    "EXAMARU_PORT=$EXAMARU_PORT"
    "EXAMARU_ADMIN_USER=$EXAMARU_ADMIN_USER"
    "EXAMARU_ADMIN_PASSWORD_FILE=$pwfile"
    "EXAMARU_REPO=$EXAMARU_REPO"
    "EXAMARU_REF=$EXAMARU_REF"
  )
  if [[ "$mode" == "local" ]]; then
    push_local_code
    pct exec "$CTID" -- env "${envs[@]}" EXAMARU_SKIP_FETCH=1 bash /opt/examaru/deploy/install.sh </dev/null
  else
    pct exec "$CTID" -- bash -c 'export DEBIAN_FRONTEND=noninteractive; apt-get update -qq && apt-get install -y -qq git ca-certificates >/dev/null'
    # shellcheck disable=SC2016  # expanded inside the container
    pct exec "$CTID" -- env "${envs[@]}" bash -c \
      'set -e; [ -d /opt/examaru/.git ] || git clone -q --branch "$EXAMARU_REF" "$EXAMARU_REPO" /opt/examaru; bash /opt/examaru/deploy/install.sh' </dev/null
  fi
  msg_ok "exaMaru installiert"
}

show_result() {
  local ip
  ip="$(pct exec "$CTID" -- hostname -I 2>/dev/null | awk '{print $1}')"
  echo
  msg_ok "${APP} ist bereit:  ${GN}http://${ip:-<container-ip>}:${EXAMARU_PORT}${CL}"
  echo "   Container:         $CTID ($CT_HOSTNAME)   –   Konsole: pct enter $CTID"
  if pct exec "$CTID" -- test -f /root/examaru.creds 2>/dev/null; then
    echo "   Admin-Zugang:      $(pct exec "$CTID" -- cat /root/examaru.creds | tr '\n' ' ')"
    echo "                      (gespeichert im Container unter /root/examaru.creds)"
  else
    echo "   Admin-Benutzer:    $EXAMARU_ADMIN_USER (Passwort wie eingegeben)"
  fi
  echo "   Fragen importieren: pct exec $CTID -- examaru import '/pfad/SC-300 questions.json'"
  echo "   Update:            bash $0 update $CTID"
}

# ------------------------------------------------------------------------ update

update_container() {
  local ctid="${1:-}"
  [[ "$ctid" =~ ^[0-9]+$ ]] || die "Aufruf: $0 update <CTID>"
  pct status "$ctid" >/dev/null 2>&1 || die "Container $ctid existiert nicht."
  pct status "$ctid" | grep -q running || pct start "$ctid"
  pct exec "$ctid" -- test -f /opt/examaru/deploy/update.sh || die "Keine ${APP}-Installation in Container $ctid."
  CTID="$ctid"
  local mode
  mode="$(source_mode)"
  if [[ "$mode" == "local" ]]; then
    msg_info "Spiele lokalen Code in Container $ctid ein …"
    pct exec "$ctid" -- bash /opt/examaru/deploy/backup.sh >/dev/null
    push_local_code
    pct exec "$ctid" -- env EXAMARU_SKIP_FETCH=1 bash /opt/examaru/deploy/update.sh </dev/null
  else
    if pct exec "$ctid" -- test -d /opt/examaru/.git; then
      # shellcheck disable=SC2016  # expanded inside the container
      pct exec "$ctid" -- env "EXAMARU_REF=${EXAMARU_REF_EXPLICIT}" bash -c \
        '[ -n "$EXAMARU_REF" ] || unset EXAMARU_REF; bash /opt/examaru/deploy/update.sh' </dev/null
    else
      die "Container $ctid wurde aus einem lokalen Checkout installiert – Update bitte ebenfalls aus einem Checkout starten."
    fi
  fi
  msg_ok "Update abgeschlossen"
}

# -------------------------------------------------------------------------- main

main() {
  header
  check_host
  case "${1:-install}" in
    update)
      update_container "${2:-}"
      ;;
    install)
      local mode
      mode="$(source_mode)"
      if [[ "$mode" == "local" ]]; then
        msg_info "Quelle: lokaler Checkout $REPO_ROOT"
      else
        msg_info "Quelle: $EXAMARU_REPO ($EXAMARU_REF)"
      fi
      collect_settings
      ensure_template
      create_container
      run_install "$mode"
      show_result
      ;;
    -h | --help | help)
      sed -n '2,22p' "$0"
      ;;
    *)
      die "Unbekannter Befehl: $1 (install | update <CTID>)"
      ;;
  esac
}

main "$@"
