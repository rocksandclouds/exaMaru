"""Runs deploy/pve/examaru-lxc.sh against stubbed Proxmox commands (pct, pveam, ...)."""

import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "pve" / "examaru-lxc.sh"

STUBS = {
    "pvesh": 'echo 123',
    "pvesm": """cat <<EOF
Name   Type  Status  Total Used Available %
local  dir   active  1 1 1 1%
EOF""",
    "pveam": """echo "pveam $*" >>"$STUB_LOG"
case "$1" in
  list) echo "NAME SIZE";;
  available) printf 'system          debian-12-standard_12.2-1_amd64.tar.zst\\nsystem          debian-12-standard_12.7-1_amd64.tar.zst\\nsystem          debian-13-standard_13.1-2_amd64.tar.zst\\n';;
esac""",
    "pct": """echo "pct $*" >>"$STUB_LOG"
case "$1" in
  status) [ -f "$STUB_DIR/created" ] && echo "status: running" || exit 2;;
  create) touch "$STUB_DIR/created";;
  push) cp "$3" "$STUB_DIR/pushed-$(basename "$4")";;
  exec)
    shift 3
    case "$*" in
      *"hostname -I"*) echo "10.0.0.5";;
      *"test -f /root/examaru.creds"*) exit 1;;
      *"test -f /opt/examaru/deploy/update.sh"*) exit 0;;
    esac;;
esac
exit 0""",
}


@pytest.fixture
def stubs(tmp_path):
    if shutil.which("bash") is None or os.geteuid() != 0:
        pytest.skip("needs bash and root (script checks EUID)")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in STUBS.items():
        f = bindir / name
        f.write_text("#!/usr/bin/env bash\n" + body + "\n")
        f.chmod(0o755)
    env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", STUB_LOG=str(tmp_path / "log"),
               STUB_DIR=str(tmp_path), EXAMARU_DEFAULTS="1", EXAMARU_ADMIN_PASSWORD="supersecret1")
    return tmp_path, env


def run(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def test_install_creates_container_and_pushes_code(stubs):
    tmp, env = stubs
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp / "log").read_text()
    assert "pveam download local debian-12-standard_12.7-1_amd64.tar.zst" in log
    create = next(line for line in log.splitlines() if line.startswith("pct create"))
    assert "pct create 123 local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst" in create
    for part in ("--unprivileged 1", "--features nesting=1", "--memory 1024", "--rootfs local:4",
                 "name=eth0,bridge=vmbr0,ip=dhcp", "--tags examaru"):
        assert part in create
    assert "EXAMARU_SKIP_FETCH=1 bash /opt/examaru/deploy/install.sh" in log
    # admin password goes via a file, not the command line
    assert "supersecret1" not in log
    assert (tmp / "pushed-.examaru-admin-pw").read_text().strip() == "supersecret1"
    with tarfile.open(tmp / "pushed-examaru-src.tar.gz") as tar:
        names = tar.getnames()
    assert "./deploy/install.sh" in names and "./pyproject.toml" in names
    assert "./.env" not in names
    assert not any(n.startswith(("./.venv", "./.git/", "./data/")) for n in names)
    assert "http://10.0.0.5:8000" in r.stdout


def test_install_static_ip_vlan_debian13(stubs):
    tmp, env = stubs
    env.update(CTID="140", CT_OS_VERSION="13", CT_IP="192.168.1.50/24", CT_GW="192.168.1.1",
               CT_VLAN="20", EXAMARU_SOURCE="git")
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp / "log").read_text()
    assert "debian-13-standard_13.1-2_amd64.tar.zst" in log
    assert "ip=192.168.1.50/24,gw=192.168.1.1,tag=20" in log
    assert "git clone" in log and "EXAMARU_SKIP_FETCH" not in log


def test_existing_ctid_is_rejected(stubs):
    tmp, env = stubs
    (tmp / "created").touch()
    r = run(env)
    assert r.returncode != 0
    assert "existiert bereits" in r.stderr


def test_update_pushes_code_and_runs_update(stubs):
    tmp, env = stubs
    (tmp / "created").touch()
    r = run(env, "update", "123")
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp / "log").read_text()
    assert "backup.sh" in log
    assert "EXAMARU_SKIP_FETCH=1 bash /opt/examaru/deploy/update.sh" in log
