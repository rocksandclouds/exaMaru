# exaMaru – Installation & Betrieb

exaMaru läuft mit PostgreSQL und der App zusammen in **einem** LXC-Container
(Debian 12 oder 13), ohne Docker. Den Container legt ein Skript auf dem Proxmox-Host an.

## 1. Installation per Einzeiler auf dem Proxmox-Host (empfohlen)

Wie bei den [PVE Community Scripts](https://community-scripts.github.io/ProxmoxVE/) führst
du in der **Shell des Proxmox-Hosts** (als root) aus:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/pve/examaru-lxc.sh)"
```

Mit Einstellungen im Stil der Community Scripts:

```bash
var_version=13 var_ram=4096 var_disk=16 bash -c "$(curl -fsSL https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/pve/examaru-lxc.sh)"
```

Ablauf:

1. Das Skript zeigt die **Standard-Einstellungen** an: nächste freie CT-ID, 2 CPUs, 2048 MB
   RAM, 512 MB Swap, 8 GB Disk (genug für den Scraper mit Camoufox-Browser) auf dem ersten passenden Storage, Debian 12, `vmbr0`, DHCP,
   Port 8000. Mit `e` (erweitert) lässt sich jeder Wert einzeln ändern.
2. Es fragt das Root-Passwort des Containers ab (leer = nur Konsole bzw. `pct enter`) und
   das Passwort für den exaMaru-Admin (leer = zufällig).
3. Es lädt bei Bedarf das Debian-Template (`pveam`), erzeugt einen **unprivilegierten**
   Container mit `nesting=1`, Autostart und Tag `examaru` und startet ihn.
4. Es lädt den Code als Tarball von GitHub (`EXAMARU_REF`, Standard `main`), kopiert ihn in
   den Container und führt dort `deploy/install.sh` aus (siehe Abschnitt 2).
5. Am Ende zeigt es URL und Zugangsdaten an.

**Variablen** (vor `bash -c` setzen):

| Variable | Standard | Bedeutung |
|---|---|---|
| `var_ctid` | nächste freie ID | Container-ID |
| `var_hostname` | `examaru` | Hostname |
| `var_os` / `var_version` | `debian` / `12` | nur Debian, Version 12 oder 13 |
| `var_cpu` / `var_ram` / `var_swap` / `var_disk` | `2` / `2048` / `512` / `8` | Ressourcen (MB bzw. GB) |
| `var_container_storage` / `var_template_storage` | erster passender | Storages |
| `var_brg` / `var_net` / `var_gateway` / `var_vlan` / `var_ns` | `vmbr0` / `dhcp` / – / – / – | Netzwerk (`var_net=192.168.1.50/24`) |
| `var_pw` / `var_ssh_key_file` | – | Root-Passwort bzw. SSH-Public-Key-Datei |
| `var_onboot` / `var_tags` | `1` / `examaru` | Autostart, Tags |
| `var_port` / `var_admin_user` / `var_admin_password` | `8000` / `admin` / zufällig | exaMaru |
| `var_defaults=1` | – | keine Rückfragen |
| `EXAMARU_REF` | `main` | Branch, Tag oder Commit |
| `EXAMARU_GITHUB_TOKEN` | – | Token, falls das Repository **privat** ist |

Das Admin-Passwort wird als Datei in den Container übertragen und taucht nicht in
Prozesslisten auf.

**Privates Repository:** Bei einem privaten Repository verlangt GitHub auch für den
Einzeiler ein Token, zum Beispiel ein Fine-grained Token mit Leserecht auf „Contents“:

```bash
export EXAMARU_GITHUB_TOKEN=github_pat_…
bash -c "$(curl -fsSL -H "Authorization: Bearer $EXAMARU_GITHUB_TOKEN" https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/pve/examaru-lxc.sh)"
```

Das Token wird nur auf dem Host zum Herunterladen verwendet und nicht im Container
gespeichert. Einfacher ist ein öffentliches Repository, das für eine spätere Aufnahme in
die Community Scripts ohnehin nötig wäre.

**Update** (wie bei den Community Scripts): denselben Befehl **in der Konsole des
exaMaru-Containers** erneut ausführen. Das Skript erkennt die Installation, sichert die
Datenbank, ersetzt den Code (`.env`, `.venv` und `data/` bleiben erhalten) und führt
`deploy/update.sh` aus (Abhängigkeiten, Migrationen, Neustart). Alternativ vom Host aus:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/pve/examaru-lxc.sh)" -- update 120
```

**Aus einem lokalen Checkout:** Liegt das Repository auf dem Host
(`git clone … /root/exaMaru`), kannst du das Skript auch direkt starten:
`bash /root/exaMaru/deploy/pve/examaru-lxc.sh [update <CTID>]`. Dann wird der committete
Stand des Checkouts verwendet (`git archive HEAD`) und nichts heruntergeladen.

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

## 3. Fragen scrapen und importieren

### Direkt in exaMaru scrapen (empfohlen)

exaMaru bringt den ExamTopics-Scraper mit (Fork
[rocksandclouds/examtopics-scraper](https://github.com/rocksandclouds/examtopics-scraper),
fest auf einen Commit gepinnt – keine automatische Aktualisierung; neue Scraper-Versionen
kommen mit einem exaMaru-Update). Die Installation richtet ihn samt Camoufox-Browser ein
(`deploy/scraper-browser.sh`; abschalten mit `EXAMARU_SCRAPER=0`).

**Web:** Admin → **Scrapen** → Anbieter (z. B. `microsoft`) und Prüfungscode (`SC-300`)
eintragen → Starten. Ablauf:

1. Der Scraper läuft als eigener Prozess und durchsucht **alle** Diskussionsseiten des
   Anbieters (Microsoft: > 1 500 Seiten, ca. 2 Stunden – absichtlich langsam, damit
   ExamTopics nicht blockiert). Fortschritt und Protokoll stehen auf der Seite.
2. Danach lädt er die Fragen-Seiten und schreibt `SC-300 questions.json` (bzw.
   `SC-300 partial questions.json`, wenn Seiten fehlschlugen) nach
   `/opt/examaru/data/scraper/out`.
3. exaMaru importiert die Datei – eine unvollständige als **Teil-Import** (es wird nichts
   archiviert).
4. Optional werden Bilder und E-Mail-Adressen aus den bereits geladenen Seiten nachgeladen
   (Cache `/opt/examaru/data/scraper/cache`, die Seiten werden nicht erneut abgerufen).

**Mehrere Prüfungen:** Im Feld Prüfungscode(s) mehrere Codes eintragen (`SC-300, SC-401, AZ-104`).
Sie werden nacheinander gescrapt, importiert und nachgeladen. „Stoppen“ beendet die ganze
Warteschlange.

**Cache:** Die Diskussionsseiten werden standardmäßig **4 Wochen** gespeichert
(`EXAMARU_SCRAPER_LIST_CACHE_HOURS=672`), die Fragen-Seiten 6 Stunden. Weitere Prüfungen
desselben Anbieters und ein erneuter Lauf nach einem Abbruch überspringen damit die lange Suche.
Der Reiter zeigt, wann die Diskussionsseiten eines Anbieters geladen wurden.

* **Neue Fragen finden:** Ein alter Cache kennt keine Fragen, die ExamTopics seitdem
  veröffentlicht hat. Dafür das Häkchen **„Diskussionsseiten neu laden“** setzen (CLI
  `--refresh-listing`). Bei mehreren Prüfungen lädt nur die erste neu, die übrigen nutzen die
  frischen Seiten.
* **Cache leeren:** Verwaltung → Service → „Scraper-Cache leeren“ (mit Anzeige der Größe;
  Fragen, Bilder und Lernstände bleiben erhalten).

Ein Neustart des Dienstes (z. B. Update) bricht einen laufenden Scrape ab.

**CLI:**

```bash
examaru scrape microsoft SC-300                 # scrapen, importieren, Daten nachladen
examaru scrape microsoft SC-300 --no-data       # ohne Bilder/E-Mail-Adressen
examaru scrape microsoft SC-300 --no-import     # nur die JSON-Datei erzeugen
examaru scrape microsoft SC-300 SC-401 AZ-104   # mehrere nacheinander
examaru scrape microsoft SC-300 --refresh-listing   # Diskussionsseiten neu laden (neue Fragen)
```

Rückgabewerte: `0` vollständig, `2` unvollständig (Teil-Import), `1` Fehler. Es läuft immer
nur ein Scrape gleichzeitig (Web und CLI zusammen).

**Bestehenden Container vergrößern** (Installation mit den alten Standardwerten 1 CPU /
1 GB / 4 GB), auf dem PVE-Host:

```bash
pct set <CTID> --cores 2 --memory 2048
pct resize <CTID> rootfs 8G
```

Danach wie gewohnt updaten (Abschnitt 6); das Update installiert Scraper und Browser mit.

### JSON-Datei importieren

**Dateien im Container:** Admin → Import zeigt unter „Dateien im Container“ alle vom Scraper
erzeugten Dateien (`/opt/examaru/data/scraper/out`) mit einem Knopf „Importieren“, z. B. nach
`examaru scrape … --no-import` oder um eine Datei erneut einzuspielen.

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

## 4. Daten nachladen (Bilder, E-Mail-Adressen)

Der Scraper speichert nur Text. Unter **Verwaltung → Daten nachladen** (oder per
`examaru images fetch [--exam SC-300] [--retry-errors] [--force] [--limit N]`) lädt
exaMaru die Original-Seiten und speichert die Abbildungen unter `/opt/examaru/data/media`.

* Der Vorgang ist fortsetzbar. Bereits geprüfte Fragen werden übersprungen.
* Zwischen den Seiten wird gewartet (`EXAMARU_IMAGE_FETCH_DELAY_SECONDS`, Standard 3 s).
* ExamTopics blockiert unter Umständen automatisierte Zugriffe. Betroffene Fragen
  bekommen den Status „Fehler“ und lassen sich später mit „fehlgeschlagene erneut
  versuchen“ nachholen.
* Die Bilder erscheinen an der Stelle der Platzhalter im Fragetext. Lösungsbilder, z. B. bei
  Hotspot-Fragen, erscheinen erst nach „Antwort zeigen“.

### Drag & Drop einrichten (Texterkennung)

Reihenfolge-Fragen („DRAG DROP … Which three actions should you perform in sequence?“) zeigen
die Aktionen nur in der Abbildung. Unter **Klären → Drag & Drop** werden sie einmal
eingerichtet: Eine Zeile pro Aktion, `1 | Text` für Schritt 1 usw., `- | Text` für Ablenker.
Vorbelegt wird aus

* der Abbildung per Texterkennung (`tesseract-ocr`, installiert der Installer bzw. das
  Update; die Abbildung muss vorher unter **Daten nachladen** geladen sein),
* nummerierten Reihenfolgen in der Diskussion (`1. … 2. … 3. …`, `a → b → c`), die beste nach
  Kommentaren und Upvotes, weitere als Vorschläge zum Übernehmen,
* dem Lösungsbild von ExamTopics (rechte Spalte), falls keine Diskussion passt.

Die Texterkennung ist nicht perfekt – Aktionen kurz gegen die Abbildung prüfen. Danach
erscheinen die Fragen beim Lernen mit Ziehen/Antippen (Tasten 1–9, Rücktaste) und werden
automatisch bewertet. Zuordnungsfragen („drag … to the correct targets“) bleiben Lernkarten.

### Platzhalter `[sampleXML/xmlfile-15_4.png]`

Bei älteren Fragen bindet ExamTopics die Abbildung nicht mehr ein, sondern zeigt nur diesen
Text. Die Datei liegt aber noch unter
`https://www.examtopics.com/assets/media/exam-media/<Medien-ID>/0001500004.png`
(`15` und `4` auf je fünf Stellen). Die Medien-ID ist pro Prüfung fest, z. B. `04262` für
SC-300. So findest du sie: eine solche Frage auf ExamTopics im Browser öffnen, ein dort
angezeigtes Bild in neuem Tab öffnen und die Nummer aus der Adresse ablesen. exaMaru
erkennt sie auch selbst, sobald eine abgerufene Seite ein solches Bild enthält.

Medien-ID unter **Verwaltung → Import → Prüfungen** eintragen. Die Fragen mit Platzhaltern
sind danach wieder „offen“, und unter **Verwaltung → Daten nachladen** reicht „nur noch nicht
geprüfte“. Per CLI geht es mit
`examaru images fetch --exam SC-300 --media-id 04262`.

### Versteckte E-Mail-Adressen

ExamTopics versteckt E-Mail-Adressen vor Spam-Robotern, der Scraper speichert deshalb nur
„[email protected]“. Beim Bilder-Nachladen entschlüsselt exaMaru die Adressen aus der Seite
und zeigt sie im Fragetext an. Fragen mit solchen Platzhaltern werden dafür auch von
„nur noch nicht geprüfte“ erfasst, wenn ihre Bilder schon geladen sind. Adressen in der
Diskussion bleiben versteckt.

### Bilder aus dem Scraper-Cache

Der Scraper legt jede abgerufene Seite in `.examtopics_cache` ab. exaMaru kann die Seiten
von dort lesen und muss dann nur noch die Bilddateien herunterladen. Das umgeht den
Anti-Bot-Schutz der Diskussionsseiten. Auf dem PVE-Host (`SRC` = Scraper-Container,
`DST` = exaMaru-Container):

```bash
SRC=<SCRAPER-ID>; DST=<EXAMARU-ID>
pct exec $SRC -- tar -czf /tmp/examtopics-cache.tgz -C /opt/examtopics-scraper .examtopics_cache
pct pull $SRC /tmp/examtopics-cache.tgz /tmp/examtopics-cache.tgz
pct push $DST /tmp/examtopics-cache.tgz /tmp/examtopics-cache.tgz
pct exec $DST -- tar -xzf /tmp/examtopics-cache.tgz -C /tmp
pct exec $DST -- /usr/local/bin/examaru images fetch --exam SC-300 --cache /tmp/.examtopics_cache --limit 5
```

`pct exec` kennt `/usr/local/bin` nicht im Suchpfad, deshalb der volle Pfad.
Wenn die Testfragen `ok` melden, den letzten Befehl ohne `--limit 5` wiederholen. Fragen, die
vorher mit Fehler abgebrochen sind, zusätzlich mit `--retry-errors`. Fehlt eine Seite im
Cache, bekommt die Frage den Status „Fehler: Seite nicht im Scraper-Cache“.

Damit auch der Knopf unter Verwaltung → Daten nachladen den Cache nutzt, `EXAMARU_SCRAPER_CACHE_DIR`
in der `.env` auf das Verzeichnis setzen. Es muss dauerhaft liegen (nicht unter `/tmp`) und
für den Benutzer `examaru` lesbar sein.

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

Empfohlen: den Einzeiler aus Abschnitt 1 in der Container-Konsole erneut ausführen (oder `… -- update <CTID>` auf dem Host).

Im Container (nur bei Installation per `git clone` im Container):

```bash
bash /opt/examaru/deploy/update.sh                 # neuester Stand des aktuellen Branches
EXAMARU_REF=v0.2.0 bash /opt/examaru/deploy/update.sh
```

Ablauf: Backup → `git fetch` und Checkout → `pip install` (inkl. Scraper und
Camoufox-Browser, falls noch nicht vorhanden) → `alembic upgrade head` →
systemd-Units aktualisieren → Neustart.

## 7. Backup & Wiederherstellung

* Der Timer `examaru-backup.timer` sichert täglich:
  * die Datenbank per `pg_dump -Fc` nach `/var/backups/examaru/examaru-db-<zeit>.dump`
  * die Bilder inkrementell nach `/var/backups/examaru/media` (nur neue Dateien; in der App
    gelöschte Bilder liegen noch `EXAMARU_BACKUP_KEEP_DAYS` Tage in `media-removed`)
* Aufbewahrung: `EXAMARU_BACKUP_KEEP_DAYS` (Standard **5** Tage, `0` = alles behalten).
  Zielordner: `EXAMARU_BACKUP_DIR`.
* Sofort sichern: `systemctl start examaru-backup.service` oder
  `bash /opt/examaru/deploy/backup.sh`
* Zurückspielen:

  ```bash
  bash /opt/examaru/deploy/restore.sh /var/backups/examaru/examaru-db-….dump [/var/backups/examaru/media]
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

### Service: Daten löschen

Unter **Verwaltung → Service**:

* **Prüfung löschen**: mit allen Fragen, Antwort-Korrekturen, Bildern, Importberichten und
  den Lernständen aller Benutzer. Ein erneuter Import legt sie wieder an.
* **Bild-Daten löschen**: für eine oder alle Prüfungen. Die Fragen sind danach unter
  „Daten nachladen“ wieder offen.
* **Lernfortschritt eines Benutzers löschen**: für eine oder alle Prüfungen, inklusive
  ausgeblendeter Fragen, Lernrunden und Statistik.

Vor jedem Löschen zeigt eine Bestätigungsseite, was genau gelöscht wird. Zur Bestätigung
musst du den Prüfungscode bzw. Benutzernamen eintippen. Rückgängig machen geht nur über
ein Backup (Abschnitt 7).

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
| `EXAMARU_SCRAPER_CACHE_DIR` | – | HTML-Cache des Scrapers für das Bild-Nachladen |
| `EXAMARU_SCRAPER_LIST_CACHE_HOURS` | `672` (4 Wochen) | so lange werden die Diskussionsseiten beim Scrapen wiederverwendet |
| `EXAMARU_BACKUP_DIR` | `/var/backups/examaru` | Ziel der Backups |
| `EXAMARU_BACKUP_KEEP_DAYS` | `5` | Aufbewahrung in Tagen |

Nach Änderungen: `systemctl restart examaru`.

## 10. Fehlersuche

* Logs: `journalctl -u examaru -f`
* Status: `systemctl status examaru`. Health-Check: `curl http://localhost:8000/healthz`
* 403 „Ungültige Herkunft der Anfrage“: Der Reverse Proxy reicht den `Host`-Header nicht
  durch.
* Installation im Container abgebrochen (z. B. bei der Datenbank): Container entfernen
  und den Einzeiler erneut ausführen:

  ```bash
  pct stop <CTID>; pct destroy <CTID>
  ```
