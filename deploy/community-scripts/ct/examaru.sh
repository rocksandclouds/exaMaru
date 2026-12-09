#!/usr/bin/env bash
_cs_boot="${COMMUNITY_SCRIPTS_CORE_DIR:-$(dirname "${BASH_SOURCE[0]}")/../../core}/core/build.func"
source "$_cs_boot" 2>/dev/null || source <(curl -fsSL "${COMMUNITY_SCRIPTS_CORE_URL:-https://raw.githubusercontent.com/community-scripts/core/main}/core/build.func")
# Copyright (c) 2021-2026 community-scripts ORG
# Author: rocksandclouds
# License: MIT | https://github.com/community-scripts/ProxmoxVE/raw/main/LICENSE
# Source: https://github.com/rocksandclouds/exaMaru

APP="exaMaru"
var_tags="${var_tags:-education;learning}"
var_cpu="${var_cpu:-2}"
var_ram="${var_ram:-2048}"
var_disk="${var_disk:-8}"
var_os="${var_os:-debian}"
var_version="${var_version:-13}"
var_arm64="${var_arm64:-yes}"
var_unprivileged="${var_unprivileged:-1}"

header_info "$APP"
variables
color
catch_errors

function update_script() {
  header_info
  check_container_storage
  check_container_resources
  if [[ ! -d /opt/examaru ]]; then
    msg_error "No ${APP} Installation Found!"
    exit
  fi
  if check_for_gh_release "examaru" "rocksandclouds/exaMaru"; then
    msg_info "Stopping Service"
    systemctl stop examaru
    msg_ok "Stopped Service"

    msg_info "Backing up Database"
    bash /opt/examaru/deploy/backup.sh >/dev/null
    msg_ok "Backed up Database"

    create_backup /opt/examaru/.env /opt/examaru/data
    CLEAN_INSTALL=1 CLEAN_INSTALL_KEEP="data,.env" fetch_and_deploy_gh_release "examaru" "rocksandclouds/exaMaru" "tarball"
    restore_backup

    msg_info "Updating ${APP}"
    cd /opt/examaru || exit
    $STD uv venv --clear .venv --python=python3
    $STD uv pip install . --python .venv/bin/python
    $STD runuser -u examaru -- /opt/examaru/.venv/bin/alembic upgrade head
    cp /opt/examaru/deploy/systemd/examaru*.service /opt/examaru/deploy/systemd/examaru*.timer /etc/systemd/system/
    install -m 755 /opt/examaru/deploy/examaru-cli.sh /usr/local/bin/examaru
    systemctl daemon-reload
    msg_ok "Updated ${APP}"

    msg_info "Starting Service"
    systemctl start examaru
    msg_ok "Started Service"
    msg_ok "Updated successfully!"
  fi
  exit
}

start
build_container
description

msg_ok "Completed successfully!\n"
echo -e "${CREATING}${GN}${APP} setup has been successfully initialized!${CL}"
echo -e "${INFO}${YW}Access it using the following URL:${CL}"
echo -e "${GATEWAY}${BGN}http://${IP}:8000${CL}"
echo -e "${INFO}${YW}Admin credentials are stored in ~/examaru.creds inside the container.${CL}"
