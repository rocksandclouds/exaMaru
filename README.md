# exaMaru

Selbst gehostete Web-App zum Lernen von Prüfungsfragen für IT-Zertifizierungen nach dem
Karteikasten-Prinzip (Leitner). Sie importiert die JSON-Dateien des
[examtopics-scraper](https://github.com/arvind88765/examtopics-scraper) und läuft in einem
LXC-Container (Debian 12/13) mit PostgreSQL, ohne Docker.

## Funktionen

* **Import** per Web-Upload oder CLI. Upsert über die URL, Inhalts-Hash, Archivierung
  fehlender Fragen (nicht bei partiellen Dateien), Bericht über neu, geändert,
  unverändert, archiviert und fehlerhaft.
* **Antwort-Ermittlung** aus der Community-Diskussion, auch bei Mehrfachauswahl, mit
  Konsens in %. Hotspot- und Zuordnungsfragen werden zu Lernkarten mit Selbstbewertung; vor
  „Antwort zeigen“ lässt sich die eigene Antwort eintippen, sie steht dann neben der Lösung.
* **Drag & Drop (Reihenfolge):** „Which three actions should you perform in sequence?“ wird
  erkannt und unter **Klären → Drag & Drop** einmal eingerichtet (Aktionen per Texterkennung aus
  der Abbildung, Reihenfolge aus der Diskussion vorbelegt). Danach wird beim Lernen echt
  gezogen bzw. angetippt und automatisch bewertet.
* **Korrekturen** (Overrides) mit Notiz. Ein Re-Import überschreibt sie nie. Ändert sich
  die Frage, wird sie als „zu prüfen“ markiert.
* **Klären:** Fragen ohne eindeutige Community-Antwort (geringer Konsens oder keine Antwort)
  der Reihe nach durchgehen: Stimmen je Option, Diskussion, Original-Link. Danach die richtige
  Antwort festlegen. Die Frage gilt dann als „korrigiert“ statt „umstritten“.
* **Karteikasten** mit 5 Fächern und rundenbasierten Intervallen. Häufig falsch
  beantwortete Fragen kommen zuerst, Fehler kommen in derselben Runde noch einmal,
  „Weiß ich“ blendet eine Frage aus. Modi: Karteikasten, Fehlerfragen, neue Fragen, der
  Reihe nach. Auf Wunsch werden Fragen und Antworten gemischt. Bei gemischten Antworten
  zeigt die Auflösung den Original-Buchstaben, damit sich die Diskussion zuordnen lässt.
* **Bedienung** per Tastatur (A–F, Enter, K, J/N) und gut auf dem Handy.
* **Mehrere Benutzer** mit Login, eigenem Lernstand und Admin-Rolle.
* **Statistik** pro Prüfung und **Nachladen der Bilder** aus den Original-Seiten.
* **Betrieb:** Alembic-Migrationen, Host-Skript, das den Proxmox-LXC anlegt, dazu Install-, Update-, Backup- und Restore-Skripte.

## Installation

Siehe **[docs/INSTALL.md](docs/INSTALL.md)**. In der Shell des **Proxmox-Hosts** als root,
wie bei den PVE Community Scripts:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/rocksandclouds/exaMaru/main/deploy/pve/examaru-lxc.sh)"
```

Das Skript legt einen Debian-LXC an und installiert exaMaru darin. Einstellungen gehen
per `var_*` (z. B. `var_version=13 var_ram=2048 bash -c "$(curl …)"`). Für ein Update
führst du denselben Befehl in der Konsole des Containers erneut aus.

## Entwicklung

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp .env.example .env            # DB-URL und Secret anpassen
.venv/bin/alembic upgrade head
.venv/bin/examaru user create admin --admin
.venv/bin/uvicorn examaru.web.app:app --reload
.venv/bin/pytest                # braucht PostgreSQL, siehe CLAUDE.md
```

Architektur, Datenmodell und Konventionen stehen in [CLAUDE.md](CLAUDE.md).
