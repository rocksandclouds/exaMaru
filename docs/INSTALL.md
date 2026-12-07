# exaMaru – Installation & Betrieb

exaMaru läuft mit PostgreSQL und der App zusammen in **einem** LXC-Container
(Debian 12 oder 13), ohne Docker. Den Container legt ein Skript auf dem Proxmox-Host an.

## 1. Installation per Host-Skript (empfohlen)

Das Skript `deploy/pve/examaru-lxc.sh` läuft **auf dem Proxmox-Host** und funktioniert wie
die [PVE Community Scripts](https://community-scripts.github.io/ProxmoxVE/). Es legt den
LXC an und installiert exaMaru darin.

```bash
# auf dem Proxmox-Host als root
git clone https://github.com/rocksandclouds/exaMaru.git /root/exaMaru
bash /root/exaMaru/deploy/pve/examaru-lxc.sh
```

Ablauf:

1. Das Skript zeigt die **Standard-Einstellungen** an: nächste freie CT-ID, 1 CPU, 1024 MB
   RAM, 512 MB Swap, 4 GB Disk auf dem ersten passenden Storage, Debian 12, `vmbr0`, DHCP,
   Port 8000. Mit `e` (erweitert) lässt sich jeder Wert einzeln ändern: ID, Hostname,
   Debian 12/13, Ressourcen, Storage, Bridge, statische IP und Gateway, VLAN, DNS,
   Autostart, SSH-Key, Port, Admin-Name.
2. Es fragt das Root-Passwort des Containers ab (leer = nur Konsole bzw. `pct enter`) und
   das Passwort für den exaMaru-Admin (leer = zufällig).
3. Es lädt bei Bedarf das Debian-Template (`pveam`), erzeugt einen **unprivilegierten**
   Container mit `nesting=1`, `onboot=1` und dem Tag `examaru` und startet ihn.
4. Es spielt den Code ein und führt im Container `deploy/install.sh` aus (siehe Abschnitt 2).
5. Am Ende zeigt es URL und Zugangsdaten an.

**Woher kommt der Code?**

* Startest du das Skript aus einem **Checkout auf dem Host** (wie oben), wird dessen
  committeter Stand (`git archive HEAD`) in den Container kopiert. Das funktioniert auch
  mit einem privaten Repository: Der Container braucht keine GitHub-Zugangsdaten.
* Ohne Checkout (z. B. per `curl … | bash`, nur bei öffentlichem Repository) klont der
  Container `EXAMARU_REPO` bzw. `EXAMARU_REF`. Erzwingen lässt sich die Quelle mit
  `EXAMARU_SOURCE=local|git`.

**Unbeaufsichtigt** (ohne Rückfragen, Werte per Umgebungsvariable):

```bash
EXAMARU_DEFAULTS=1 CTID=120 CT_OS_VERSION=13 CT_IP=192.168.1.50/24 CT_GW=192.168.1.1 \
  CT_VLAN=20 CT_STORAGE=local-lvm EXAMARU_ADMIN_PASSWORD='geheim123' \
  bash /root/exaMaru/deploy/pve/examaru-lxc.sh
```

Alle Variablen stehen im Kopf des Skripts. Das Admin-Passwort wird als Datei in den
Container übertragen und taucht nicht in Prozesslisten auf.

**Update vom Host aus:**

```bash
cd /root/exaMaru && git pull
bash deploy/pve/examaru-lxc.sh update 120
```

Das Update sichert zuerst die Datenbank, ersetzt dann den Code im Container (`.env`,
`.venv` und `data/` bleiben erhalten) und führt `deploy/update.sh` aus (Abhängigkeiten,
Migrationen, Neustart).

> Ein Entwurf für die Aufnahme in die PVE Community Scripts selbst liegt unter
> `deploy/community-scripts/`.

## 2. Installation in einem vorhandenen Container

Hast du den Debian-12/13-LXC selbst angelegt, führst du `deploy/install.sh` direkt im
Container als root aus. Das Host-Skript macht intern genau das.

```bash
apt-get update && apt-get install -y git
git clone https://github.com/rocksandclouds/exaMaru.git /opt/examaru
bash /opt/examaru/deploy/install.sh
```

Das Skript erledigt Folgendes:

* installiert PostgreSQL, Python 3 (venv) und git
* legt den Systembenutzer `examaru`, die Datenbank `examaru` und einen DB-Benutzer mit
  Zufallspasswort an
* schreibt `/opt/examaru/.env` (Rechte 640, enthält DB-Passwort und Session-Secret)
* installiert die App in `/opt/examaru/.venv` und führt die Migrationen aus
  (`alembic upgrade head`)
* richtet die systemd-Dienste `examaru.service` (Port 8000) und `examaru-backup.timer`
  (täglich ca. 03:15 Uhr) ein
* fragt nach dem Passwort für den ersten Admin `admin`. Ohne Terminal wird ein zufälliges
  Passwort erzeugt und in `/root/examaru.creds` gespeichert.

Variablen: `EXAMARU_REF`, `EXAMARU_PORT`, `EXAMARU_ADMIN_USER`, `EXAMARU_ADMIN_PASSWORD`,
`EXAMARU_ADMIN_PASSWORD_FILE`, `EXAMARU_REPO`, `EXAMARU_SKIP_FETCH=1` (vorhandenen Code in
`/opt/examaru` verwenden).

Danach ist die App unter `http://<container-ip>:8000` erreichbar.

## 3. Fragen importieren

**Web:** Admin → Import → Datei hochladen. Die Prüfung wird aus den Daten erkannt
(`Exam SC-300 topic …`) oder aus dem Dateinamen abgeleitet. Bei Bedarf trägst du sie von
Hand ein.

**CLI** (z. B. für die spätere Automatisierung mit dem Scraper):

```bash
examaru import "/srv/scraper/SC-300 questions.json"
examaru import --partial "/srv/scraper/SC-300 teil.json"   # nichts archivieren
examaru import --exam SC-300 datei.json                     # Prüfung erzwingen
```

* Die Datei muss für den Benutzer `examaru` lesbar sein (der Wrapper
  `/usr/local/bin/examaru` startet die CLI als dieser Benutzer).
* Rückgabewerte: `0` = ok, `1` = Import fehlgeschlagen, `2` = Import mit fehlerhaften
  Einträgen. Damit lässt sich das gut in Cron-Jobs oder Timern verwenden.
* **Partielle Dateien:** Es gibt kein festes Namensformat. Enthält der Dateiname
  „partial“, wird die Datei als partiell behandelt. Sonst gibst du `--partial` an (im Web
  die Auswahl „partiell“). Partielle Imports archivieren nie.

Ein Beispiel für einen automatischen Import aus dem Scraper-Container: Das Scraper-
Verzeichnis per Bind-Mount oder NFS nach `/srv/scraper` einhängen und einen Timer anlegen,
der `examaru import /srv/scraper/*questions.json` ausführt.

## 4. Bilder nachladen

Der Scraper speichert nur Text. Unter Admin → Bilder (oder per
`examaru images fetch [--exam SC-300] [--retry-errors] [--force] [--limit N]`) lädt
exaMaru die Original-Seiten und speichert die Abbildungen unter `/opt/examaru/data/media`.

* Der Vorgang ist fortsetzbar. Bereits geprüfte Fragen werden übersprungen.
* Zwischen den Seiten wird gewartet (`EXAMARU_IMAGE_FETCH_DELAY_SECONDS`, Standard 3 s).
* ExamTopics blockiert unter Umständen automatisierte Zugriffe. Betroffene Fragen
  bekommen den Status „Fehler“ und lassen sich später mit „fehlgeschlagene erneut
  versuchen“ nachholen.

## 5. Reverse Proxy (optional)

exaMaru hat keinen eigenen TLS-Endpunkt. Für HTTPS oder den Zugriff von außen schaltest
du einen Reverse Proxy davor:

1. In `/opt/examaru/.env` setzen:
   * `EXAMARU_FORWARDED_ALLOW_IPS=<IP des Proxys>`
   * `EXAMARU_COOKIE_SECURE=true`, wenn der Proxy HTTPS spricht
2. `systemctl restart examaru`

Der Proxy muss den `Host`-Header durchreichen (oder `X-Forwarded-Host` setzen). Sonst
lehnt der CSRF-Schutz Formulare mit 403 ab.

**NGINX**

```nginx
location / {
    proxy_pass http://<container-ip>:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 50m;
}
```

**Traefik** (File-Provider)

```yaml
http:
  routers:
    examaru:
      rule: "Host(`examaru.example.lan`)"
      service: examaru
      tls: {}
  services:
    examaru:
      loadBalancer:
        servers:
          - url: "http://<container-ip>:8000"
```

## 6. Update

Vom Proxmox-Host aus (empfohlen, siehe Abschnitt 1): `bash deploy/pve/examaru-lxc.sh update <CTID>`.

Im Container (nur bei Installation per `git clone` im Container):

```bash
bash /opt/examaru/deploy/update.sh                 # neuester Stand des aktuellen Branches
EXAMARU_REF=v0.2.0 bash /opt/examaru/deploy/update.sh
```

Ablauf: Backup → `git fetch` und Checkout → `pip install` → `alembic upgrade head` →
systemd-Units aktualisieren → Neustart.

## 7. Backup & Wiederherstellung

* Der Timer `examaru-backup.timer` sichert täglich:
  * die Datenbank per `pg_dump -Fc` nach `/var/backups/examaru/examaru-db-<zeit>.dump`
  * die Bilder als `examaru-media-<zeit>.tar.gz`
* Aufbewahrung: `EXAMARU_BACKUP_KEEP_DAYS` (Standard **5** Tage, `0` = alles behalten).
  Zielordner: `EXAMARU_BACKUP_DIR`.
* Sofort sichern: `systemctl start examaru-backup.service` oder
  `bash /opt/examaru/deploy/backup.sh`
* Zurückspielen:

  ```bash
  bash /opt/examaru/deploy/restore.sh /var/backups/examaru/examaru-db-….dump [/var/backups/examaru/examaru-media-….tar.gz]
  ```

Sicherst du den Container zusätzlich mit vzdump oder PBS, reicht die kurze Aufbewahrung.
Die Dumps sind trotzdem praktisch, um einzelne Stände wiederherzustellen.

## 8. Benutzer

```bash
examaru user create anna            # Passwort wird abgefragt
examaru user create bob --admin
examaru user passwd anna
examaru user set anna --admin | --no-admin | --active | --inactive
examaru user list
```

Benutzer lassen sich auch im Web unter Admin → Benutzer verwalten.

## 9. Konfiguration (`/opt/examaru/.env`)

| Variable | Standard | Bedeutung |
|---|---|---|
| `EXAMARU_DATABASE_URL` | – | SQLAlchemy-URL (`postgresql+psycopg://…`) |
| `EXAMARU_SECRET_KEY` | – | Signatur der Session-Cookies (geheim halten) |
| `EXAMARU_DATA_DIR` | `/opt/examaru/data` | Bilder (`media/`) |
| `EXAMARU_HOST` / `EXAMARU_PORT` | `0.0.0.0` / `8000` | Adresse von uvicorn |
| `EXAMARU_FORWARDED_ALLOW_IPS` | `127.0.0.1` | vertrauenswürdige Reverse Proxys |
| `EXAMARU_COOKIE_SECURE` | `false` | `true` hinter HTTPS |
| `EXAMARU_SESSION_MAX_AGE_DAYS` | `30` | Dauer des Logins |
| `EXAMARU_TIMEZONE` | `Europe/Berlin` | Anzeige von Zeitstempeln |
| `EXAMARU_LEITNER_INTERVALS` | `1,2,4,8,16` | Intervall je Fach 1–5 in Runden |
| `EXAMARU_DEFAULT_ROUND_SIZE` | `20` | vorgeschlagene Rundengröße |
| `EXAMARU_NEW_CARD_RATIO` | `0.3` | max. Anteil neuer Fragen pro Karteikasten-Runde |
| `EXAMARU_REPEAT_WRONG_AFTER` | `3` | falsche Frage kommt so viele Fragen später erneut |
| `EXAMARU_MAX_REPEATS_PER_ROUND` | `2` | max. Wiederholungen derselben Frage pro Runde |
| `EXAMARU_DISPUTED_THRESHOLD` | `0.6` | unter diesem Konsens gilt eine Frage als umstritten |
| `EXAMARU_MAX_UPLOAD_MB` | `50` | max. Größe beim Upload |
| `EXAMARU_IMAGE_FETCH_DELAY_SECONDS` | `3` | Pause zwischen Seitenabrufen |
| `EXAMARU_BACKUP_DIR` | `/var/backups/examaru` | Ziel der Backups |
| `EXAMARU_BACKUP_KEEP_DAYS` | `5` | Aufbewahrung in Tagen |

Nach Änderungen: `systemctl restart examaru`.

## 10. Fehlersuche

* Logs: `journalctl -u examaru -f`
* Status: `systemctl status examaru`. Health-Check: `curl http://localhost:8000/healthz`
* 403 „Ungültige Herkunft der Anfrage“: Der Reverse Proxy reicht den `Host`-Header nicht
  durch.
