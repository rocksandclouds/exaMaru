#!/usr/bin/env bash

# Copyright (c) 2021-2026 community-scripts ORG
# Author: rocksandclouds
# License: MIT | https://github.com/community-scripts/ProxmoxVE/raw/main/LICENSE
# Source: https://github.com/rocksandclouds/exaMaru

source /dev/stdin <<<"$FUNCTIONS_FILE_PATH"
color
verb_ip6
catch_errors
setting_up_container
network_check
update_os

msg_info "Installing Dependencies"
$STD apt install -y tesseract-ocr
msg_ok "Installed Dependencies"

PG_VERSION="17" setup_postgresql
PG_DB_NAME="examaru" PG_DB_USER="examaru" setup_postgresql_db
PYTHON_VERSION="3.12" setup_uv
fetch_and_deploy_gh_release "examaru" "rocksandclouds/exaMaru" "tarball" "latest" "/opt/examaru"

msg_info "Setting up exaMaru"
useradd --system --home-dir /opt/examaru --shell /usr/sbin/nologin examaru
cd /opt/examaru || exit
$STD uv venv --clear .venv --python=python3
$STD uv pip install ".[scraper]" --python .venv/bin/python
mkdir -p /opt/examaru/data/media
chown -R examaru:examaru /opt/examaru/data
$STD bash /opt/examaru/deploy/scraper-browser.sh
SECRET_KEY="$(openssl rand -hex 32)"
cat <<ENVFILE >/opt/examaru/.env
EXAMARU_DATABASE_URL=postgresql+psycopg://${PG_DB_USER}:${PG_DB_PASS}@localhost:5432/${PG_DB_NAME}
EXAMARU_SECRET_KEY=${SECRET_KEY}
EXAMARU_DATA_DIR=/opt/examaru/data
EXAMARU_COOKIE_SECURE=false
EXAMARU_HOST=0.0.0.0
EXAMARU_PORT=8000
EXAMARU_FORWARDED_ALLOW_IPS=127.0.0.1
EXAMARU_BACKUP_DIR=/var/backups/examaru
EXAMARU_BACKUP_KEEP_DAYS=5
ENVFILE
chown root:examaru /opt/examaru/.env
chmod 640 /opt/examaru/.env
chown -R examaru:examaru /opt/examaru/data
$STD runuser -u examaru -- /opt/examaru/.venv/bin/alembic upgrade head
install -m 755 /opt/examaru/deploy/examaru-cli.sh /usr/local/bin/examaru
ADMIN_PASS="$(openssl rand -base64 18 | tr -dc 'A-Za-z0-9' | head -c 16)"
printf '%s\n' "$ADMIN_PASS" | $STD /usr/local/bin/examaru user create admin --admin --password-stdin
{
  echo "exaMaru Credentials"
  echo "Admin user: admin"
  echo "Admin password: ${ADMIN_PASS}"
} >>~/examaru.creds
msg_ok "Set up exaMaru"

msg_info "Creating Services"
cp /opt/examaru/deploy/systemd/examaru.service /opt/examaru/deploy/systemd/examaru-backup.service \
  /opt/examaru/deploy/systemd/examaru-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q --now examaru examaru-backup.timer
msg_ok "Created Services"

motd_ssh
customize
cleanup_lxc
