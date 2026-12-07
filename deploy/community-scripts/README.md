# Entwurf für die Proxmox VE Community Scripts

Diese beiden Dateien folgen dem Aufbau von
[community-scripts/ProxmoxVE](https://github.com/community-scripts/ProxmoxVE):

* `ct/examaru.sh` – läuft auf dem **Proxmox-Host**, legt den LXC an und enthält `update_script`
* `install/examaru-install.sh` – läuft **im Container** (über `build.func`)

**Wichtig:** Die Skripte funktionieren erst, wenn sie im Community-Scripts-Repository liegen,
weil `build.func` das Install-Skript von dort lädt. Außerdem setzen sie **GitHub-Releases**
dieses Repositories voraus (`fetch_and_deploy_gh_release`), und das Repository muss
öffentlich sein. Vor einer Einreichung die aktuellen Contribution-Regeln dort prüfen
(z. B. Mindestanforderungen an Verbreitung/Reife eines Projekts, JSON-Metadaten für die
Website) und die Helfer-Aufrufe (`setup_postgresql`, `setup_uv` …) gegen die aktuelle
`tools.func` abgleichen – dieser Entwurf ist nicht in einer echten PVE-Umgebung getestet.

Bis dahin: `deploy/install.sh` (eine Ebene höher) in einem selbst angelegten
Debian-12/13-LXC ausführen – siehe `docs/INSTALL.md`.
