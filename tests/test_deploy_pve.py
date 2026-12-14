"""Runs deploy/pve/examaru-lxc.sh against stubbed Proxmox commands (pct, pveam, curl …)."""

import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "pve" / "examaru-lxc.sh"

PVE_STUBS = {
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
    esac;;
esac
exit 0""",
}
# curl stub: serves $STUB_TARBALL like the GitHub tarball API (needs token if $STUB_PRIVATE)
CURL_STUB = """echo "curl $*" >>"$STUB_LOG"
out=""; auth=0
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift;;
    -H) case "$2" in Authorization*) auth=1;; esac; shift;;
  esac
  shift
done
if [ -n "${STUB_PRIVATE:-}" ] && [ "$auth" = 0 ]; then exit 22; fi
cp "$STUB_TARBALL" "$out" """


def make_github_tarball(path: Path, files: dict[str, str]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f"rocksandclouds-exaMaru-abc1234/{name}")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))


@pytest.fixture
def env(tmp_path):
    if shutil.which("bash") is None or os.geteuid() != 0:
        pytest.skip("needs bash and root (script checks EUID)")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in {**PVE_STUBS, "curl": CURL_STUB}.items():
        f = bindir / name
        f.write_text("#!/usr/bin/env bash\n" + body + "\n")
        f.chmod(0o755)
    tarball = tmp_path / "gh.tar.gz"
    make_github_tarball(tarball, {
        "pyproject.toml": "[project]\nname='examaru'\n",
        "deploy/install.sh": "#!/bin/bash\n",
        "deploy/backup.sh": "#!/bin/bash\necho backup >>\"$STUB_LOG\"\n",
        "deploy/update.sh": "#!/bin/bash\necho \"update.sh SKIP=$EXAMARU_SKIP_FETCH\" >>\"$STUB_LOG\"\n",
    })
    e = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}", STUB_LOG=str(tmp_path / "log"),
             STUB_DIR=str(tmp_path), STUB_TARBALL=str(tarball), var_defaults="1",
             var_admin_password="supersecret1")
    e.pop("GITHUB_TOKEN", None)
    e.pop("EXAMARU_GITHUB_TOKEN", None)
    return tmp_path, e


def run_file(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def run_oneliner(env, *args):
    """Like: bash -c "$(curl -fsSL …/examaru-lxc.sh)" -- args"""
    return subprocess.run(["bash", "-c", SCRIPT.read_text(), "--", *args], env=env,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                          cwd=env["STUB_DIR"])


def pct_create_line(tmp):
    return next(line for line in (tmp / "log").read_text().splitlines() if line.startswith("pct create"))


def test_oneliner_downloads_code_and_creates_container(env):
    tmp, e = env
    r = run_oneliner(e)
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp / "log").read_text()
    assert "api.github.com/repos/rocksandclouds/exaMaru/tarball/main" in log
    assert "pveam download local debian-12-standard_12.7-1_amd64.tar.zst" in log
    create = pct_create_line(tmp)
    assert "pct create 123 local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst" in create
    for part in ("--unprivileged 1", "--features nesting=1", "--memory 2048", "--rootfs local:8",
                 "name=eth0,bridge=vmbr0,ip=dhcp", "--tags examaru"):
        assert part in create
    assert "EXAMARU_SKIP_FETCH=1 bash /opt/examaru/deploy/install.sh" in log
    assert "supersecret1" not in log  # password is pushed as a file
    assert (tmp / "pushed-.examaru-admin-pw").read_text().strip() == "supersecret1"
    with tarfile.open(tmp / "pushed-examaru-src.tar.gz") as tar:
        assert tar.extractfile("./.examaru-version").read().decode().strip() == "main@abc1234"
        assert "./deploy/install.sh" in tar.getnames()
        assert tar.getmember(".").mode & 0o755 == 0o755  # service user must traverse it
    assert "http://10.0.0.5:8000" in r.stdout


def test_community_style_variables(env):
    tmp, e = env
    e.update(var_os="debian", var_version="13", var_cpu="2", var_ram="2048", var_disk="8",
             var_ctid="140", var_hostname="lernen", var_net="192.168.1.50/24",
             var_gateway="192.168.1.1", var_vlan="20", var_brg="vmbr1", EXAMARU_REF="v1.0")
    r = run_oneliner(e)
    assert r.returncode == 0, r.stdout + r.stderr
    create = pct_create_line(tmp)
    assert "pct create 140 local:vztmpl/debian-13-standard_13.1-2_amd64.tar.zst" in create
    for part in ("--cores 2", "--memory 2048", "--rootfs local:8", "--hostname lernen",
                 "bridge=vmbr1,ip=192.168.1.50/24,gw=192.168.1.1,tag=20"):
        assert part in create
    assert "tarball/v1.0" in (tmp / "log").read_text()


def test_unsupported_os_rejected(env):
    tmp, e = env
    e["var_os"] = "ubuntu"
    r = run_oneliner(e)
    assert r.returncode != 0 and "debian" in r.stderr


def test_private_repo_needs_token(env):
    tmp, e = env
    e["STUB_PRIVATE"] = "1"
    r = run_oneliner(e)
    assert r.returncode != 0
    assert "EXAMARU_GITHUB_TOKEN" in r.stderr
    (tmp / "created").unlink()
    e["EXAMARU_GITHUB_TOKEN"] = "ghp_test"
    r = run_oneliner(e)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ghp_test" not in r.stdout + r.stderr


def test_local_checkout_uses_git_archive(env):
    tmp, e = env
    r = run_file(e)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "curl" not in (tmp / "log").read_text()
    with tarfile.open(tmp / "pushed-examaru-src.tar.gz") as tar:
        names = tar.getnames()
    assert "./deploy/pve/examaru-lxc.sh" in names and "./pyproject.toml" in names
    assert "./.env" not in names
    assert not any(n.startswith(("./.venv", "./.git/", "./data/")) for n in names)


def test_existing_ctid_is_rejected(env):
    tmp, e = env
    (tmp / "created").touch()
    r = run_oneliner(e)
    assert r.returncode != 0 and "existiert bereits" in r.stderr


def test_update_from_host(env):
    tmp, e = env
    (tmp / "created").touch()
    r = run_oneliner(e, "update", "123")
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp / "log").read_text()
    assert "backup.sh" in log
    assert "EXAMARU_SKIP_FETCH=1 EXAMARU_SKIP_BACKUP=1 bash /opt/examaru/deploy/update.sh" in log


def test_update_inside_container_keeps_env_and_data(env):
    tmp, e = env
    app = tmp / "app"
    (app / "deploy").mkdir(parents=True)
    (app / "deploy" / "update.sh").write_text("old")
    (app / "deploy" / "backup.sh").write_text("#!/bin/bash\necho backup >>\"$STUB_LOG\"\n")
    (app / "old_file.py").write_text("x")
    (app / ".env").write_text("SECRET=1")
    (app / "data").mkdir()
    (app / "data" / "img.png").write_text("png")
    for stub in ("pct", "pveam"):  # not a PVE host
        (tmp / "bin" / stub).unlink()
    e["EXAMARU_DIR"] = str(app)
    r = run_oneliner(e)
    assert r.returncode == 0, r.stdout + r.stderr
    log = (tmp / "log").read_text()
    assert "backup" in log and "update.sh SKIP=1" in log
    assert (app / ".env").read_text() == "SECRET=1"
    assert (app / "data" / "img.png").exists()
    assert not (app / "old_file.py").exists()
    assert (app / ".examaru-version").read_text().strip() == "main@abc1234"
