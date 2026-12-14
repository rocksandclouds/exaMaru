# CLAUDE.md – exaMaru

Leitfaden für Claude-Code-Sitzungen. **Bei Änderungen an Architektur, Datenmodell oder
Konventionen diese Datei mit aktualisieren.**

## Was ist exaMaru?

Selbst gehostete Web-App zum Lernen von Prüfungsfragen (IT-Zertifizierungen) nach dem
Karteikasten-Prinzip (Leitner). Fragen stammen aus dem Scraper
[arvind88765/examtopics-scraper](https://github.com/arvind88765/examtopics-scraper)
(`<EXAM> questions.json`). Betrieb im Heimnetz auf Proxmox, **ein** LXC-Container
(Debian 12/13) mit PostgreSQL + App, kein Docker.

## Architektur-Entscheidungen

| Thema | Entscheidung | Grund |
|---|---|---|
| Container | App + PostgreSQL in **einem** LXC (Wunsch Nutzer, analog PVE Community Scripts) | einfache Installation; DB-URL bleibt konfigurierbar, Trennung später möglich |
| Deployment | **Einzeiler** `bash -c "$(curl …/deploy/pve/examaru-lxc.sh)"` auf dem PVE-Host (Stil Community Scripts, `var_*`-Variablen) legt den LXC an (pveam/pct, unprivilegiert, nesting=1), lädt den Code als GitHub-Tarball auf dem Host (`EXAMARU_REF`, optional `EXAMARU_GITHUB_TOKEN`; aus lokalem Checkout: `git archive HEAD`), `pct push` in den CT und ruft dort `deploy/install.sh` auf; im CT erneut ausgeführt = Update (venv, `.env`, systemd; `EXAMARU_SKIP_FETCH=1` = vorhandenen Code nutzen); `update <CTID>` analog, `update.sh`, `backup.sh`/`restore.sh`, Wrapper `/usr/local/bin/examaru` (läuft als User `examaru`); Entwurf für PVE Community Scripts unter `deploy/community-scripts/` (braucht GitHub-Releases) | siehe `docs/INSTALL.md` |
| Backend | Python ≥ 3.11, FastAPI, SQLAlchemy 2 (sync), Alembic, psycopg 3 | Debian 12 hat 3.11 |
| Oberfläche | Serverseitig: Jinja2 + eigenes CSS + **eine** JS-Datei (`static/app.js`) für Tastenkürzel. Kein Build, kein CDN | wenig bewegliche Teile |
| Benutzer | Mehrbenutzerfähig, Login Pflicht (argon2-Hash, signiertes Session-Cookie), Rolle `is_admin` | Lernstand pro Person |
| CSRF | Session-Cookie `SameSite=Lax` + Prüfung von `Origin`/`Referer` bei POST | genügt fürs Heimnetz, kein Token-Handling in Formularen |
| Reverse Proxy | nicht Teil der App; uvicorn mit `--proxy-headers`, `EXAMARU_COOKIE_SECURE` | Nutzer baut NGINX/Traefik selbst |
| Konfiguration | `.env` / Umgebungsvariablen mit Präfix `EXAMARU_` (`examaru/config.py`) | keine Geheimnisse im Repo |
| Karteikasten | **rundenbasiert**, 5 Fächer, Intervalle in Runden `1,2,4,8,16` (ENV), Rundengröße 20 | Wunsch Nutzer |
| Bilder | Nachladen per CLI/Admin aus der Original-URL, Ablage in `EXAMARU_DATA_DIR/media` | Scraper liefert nur Text |
| Scraper | Fork [rocksandclouds/examtopics-scraper](https://github.com/rocksandclouds/examtopics-scraper) als Extra `.[scraper]` (Tarball, auf Commit gepinnt, kein Auto-Update), läuft als Subprozess `python -m examtopics.cli`; Camoufox via `deploy/scraper-browser.sh` (`XDG_CACHE_HOME=data/.cache`) | Nutzerwunsch: Scrapen direkt im Container |
| Drag & Drop | Reihenfolge-Fragen einmal unter Klären einrichten (Items im Override), OCR per `tesseract-ocr` (apt) | ExamTopics liefert die Aktionen nur als Bild |
| Backup | `pg_dump -Fc` per systemd-Timer, Aufbewahrung `EXAMARU_BACKUP_KEEP_DAYS` (Default 5); Bilder inkrementell gespiegelt (`backup/media`, gelöschte in `media-removed`), Update sichert nur einmal (`EXAMARU_SKIP_BACKUP=1`) | Nutzer sichert zusätzlich per PVE |

## Datenaufbereitung (`examaru/parsing.py`)

* Fragetext: `Show Suggested Answer` am Ende entfernen, danach die angehängte
  Optionsliste (`A. … B. …`) abschneiden.
* Neuere Scraper-Versionen liefern `options: {}` und hängen die Optionen an den Fragetext
  an → `split_inline_options` (letztes `A.`, dem fortlaufend `B.`, `C.` … bis zum Textende
  folgen; mind. 2 Optionen; kyrillische Doppelgänger wie `В` werden erkannt).
* HTML-Entities (`&quot;`) werden in `clean_ws` dekodiert, `Submit Cancel` am Kommentarende
  entfernt.
* Anzeige: Filter `qtext` (`web/common.py`) setzt Absätze vor typischen Satzanfängen
  (`You need`, `Which`, `NOTE:` …), Aufzählungen (`•`, `✑`, Dingbats U+2700–27BF → `•`, eine pro
  Zeile, Absatz nach dem letzten Punkt vor `The …`/`You …`) und zeigt Bild-Platzhalter
  `[sampleXML/….png]` als „[Abbildung]“. Nur Darstellung, ändert keinen Hash.
* Diskussion: jeder Kommentar wird beim **ersten** `upvoted N times` abgeschnitten
  (dahinter folgen eingebettete Antworten, die der Scraper zusätzlich als eigene
  Einträge liefert). `Selected Answer: XY` wird als Auswahl erkannt (Buchstaben sortiert,
  nur gültige Optionen, ohne Duplikate).
* Anzahl zu wählender Antworten: aus `(Choose two.)`, `Select three` usw.
* Antwort-Ermittlung:
  * **Mehrfachauswahl** (Choose ≥2 oder häufigste Diskussionsauswahl hat >1 Buchstaben):
    häufigste `Selected Answer`-Menge (bei bekannter Anzahl nur Mengen dieser Größe);
    Konsens = Stimmen dieser Menge / alle Auswahl-Stimmen. Fallback: Top-N aus
    `vote_counts` (Scraper zählt Buchstaben einzeln!), dann `most_voted`.
  * **Einfachauswahl**: `vote_counts` (Konsens = Max/Summe), Fallback Diskussionsauswahl,
    dann `most_voted`, dann Buchstabe aus `community_answer`.
  * Gleichstand: alphabetisch erste Menge, Konsens entsprechend niedrig.
* Fragetyp `kind`: `single`, `multi`, `flashcard` (keine Optionen **oder** keine Antwort
  ermittelbar → Selbstbewertung). `effective_kind` zusätzlich `ordering`, sobald ein Override
  `items` + `answer` hat (Drag & Drop, siehe unten).
* Prüfungscode: aus `question_no` (`Exam SC-300 topic 1 question 7 discussion`), sonst
  URL (`…-exam-sc-300-topic-…`), sonst Dateiname. Partielle Dateien: kein festes
  Namensformat → Häkchen/`--partial`; Vorbelegung, wenn der Dateiname „partial“ enthält.

## Datenmodell (`examaru/models.py`)

* `users` – id, username (unique), password_hash, is_admin, created_at, last_login_at
* `exams` – id, code (unique, z. B. `SC-300`), vendor (aus URL, z. B. `microsoft`), name,
  media_id (Ordner `…/assets/media/exam-media/<media_id>/`, für Bild-Platzhalter)
* `questions` – id, exam_id, **url (unique, fachlicher Schlüssel)**, topic, number,
  question_no, text, options (JSONB `{"A": "…"}`), kind, choose_count,
  community_answer (Buchstaben, z. B. `BD`, oder NULL), community_consensus (0..1 / NULL),
  answer_basis (`discussion`/`vote_counts`/`most_voted`/`community_answer`),
  community_answer_raw, most_voted, vote_counts (JSONB), discussion (JSONB-Liste
  `{text, upvotes, selected}`), selection_counts (JSONB), **content_hash**,
  is_archived, archived_at, needs_review, review_reason, created_at, updated_at,
  last_import_id, images_status, images_error, images_checked_at, **emails** (JSONB-Liste,
  entschlüsselte Cloudflare-Adressen für `[email protected]`; NULL = noch nicht versucht,
  `[]` = nichts passendes; Import setzt bei Text-/Optionsänderung auf NULL)
* `answer_overrides` – question_id (PK), answer (Buchstaben) **oder** answer_text
  (Lernkarten), **items** (JSONB `{"A": "Aktion"}`, nur Drag & Drop; dann ist `answer` die
  Reihenfolge, z. B. `CAD`, übrige Items = Ablenker), note, user_id, created_at, updated_at.
  **Wird vom Import nie geschrieben.** Eine normale Korrektur (`save_override`) löscht `items`.
* `question_images` – id, question_id, role (`question`/`answer`), position, source_url,
  file_name, content_type
* `imports` – id, exam_id, filename, is_partial, user_id, started_at, counts
  (new/changed/unchanged/archived/reactivated/errors), details (JSONB)
* `card_states` – (user_id, question_id) PK, box 1–5, last_round, times_seen,
  times_correct, times_wrong, last_result, last_answered_at, hidden, hidden_at.
  Keine Zeile = „neu“.
* `user_exam_progress` – (user_id, exam_id) PK, round_counter, seq_topic, seq_number
* `study_rounds` – id, user_id, exam_id, mode, size, round_no, queue (JSONB: Liste von
  `{qid, repeat}`), position, **shuffle_questions**, **shuffle_options**, created_at, finished_at
* `round_answers` – id, round_id, question_id, user_id, selected (bei Drag & Drop die
  Reihenfolge), correct, is_repeat, **typed** (eingetippte Antwort bei Lernkarten), answered_at
  (Statistik)

**Content-Hash** = SHA-256 über normalisierten Fragetext + Optionen + ermittelte
Community-Antwort. Diskussion/Votes ändern ihn nicht, ein geändertes Abstimmergebnis
(andere Antwort) schon. Ändert sich der Hash bei einer Frage mit Override →
`needs_review = true`.

## Karteikasten-Logik (`examaru/leitner.py`, rein funktional, gut testbar)

* Neue Frage → Fach 1. Richtig → Fach + 1 (max. 5). Falsch → Fach 1.
* Pro (Benutzer, Prüfung) ein Rundenzähler, der bei **jeder** gestarteten Runde (alle Modi)
  hochzählt. Fällig, wenn
  `round_no - last_round >= interval[box]`.
* Rundenaufbau (Modus Karteikasten): fällige Karten, niedrigstes Fach zuerst, innerhalb
  des Fachs `times_wrong` absteigend, dann am längsten nicht gesehen; neue Karten max.
  `new_card_ratio` der Runde (auffüllen, falls nicht genug fällig); Rest mit bald
  fälligen Karten auffüllen.
* Falsche Antwort → Frage wird `repeat_wrong_after` Positionen später erneut eingereiht
  (max. `max_repeats_per_round`). Wiederholungen ändern das Fach nicht.
* „Weiß ich“ → `hidden = true` (dauerhaft, pro Benutzer), einzeln/alle wieder einblendbar.
* Rückblick: `/study/<rid>/review/<pos>` zeigt eine bereits beantwortete Frage der Runde
  (nur lesend, `can_review`: Antwort vorhanden und Position < aktuelle bzw. Runde beendet;
  Taste `Z` = vorherige, auch von der Auswertung aus). Dort „Weiß ich“ (`hide_answered`:
  ausblenden, noch ausstehende Wiederholungen – auch die aktuelle, falls unbeantwortet –
  aus der Warteschlange entfernen; das Karteikasten-Ergebnis bleibt) bzw. „Wieder einblenden“
  (stellt entfernte Wiederholungen nicht wieder her). Mischreihenfolge über die Position der
  Frage (`option_view(…, position)`).
* Modi: `leitner`, `wrong` (times_wrong > 0; zuletzt falsche zuerst, dann Fehlerquote), `new`,
  `sequential` (nach Topic/Nummer ab `seq_topic/seq_number`, mit Umlauf). Alle Modi
  aktualisieren den Kartenstand. Pro Benutzer und Prüfung nur eine offene Runde.
* Ablauf einer Frage: Antwort speichern (`round_answers`) → Feedback anzeigen → „Weiter“
  erhöht `position`. Die Karteikasten-Änderung passiert nur bei der ersten Antwort einer
  Frage in der Runde. Eine `card_states`-Zeile mit `times_seen = 0` (nur ausgeblendet) gilt
  als neu.
* Archivierte und ausgeblendete Fragen kommen nie dran.
* Mischen (Schalter beim Rundenstart, vorbelegt aus der letzten Runde des Benutzers):
  `shuffle_questions` mischt nur die Reihenfolge der ausgewählten Fragen (Auswahl bleibt).
  `shuffle_options`: `study.option_view` liefert `{letter, label, text}`; `letter` = Original
  (Formularwert, Bewertung, Diskussion), `label` = angezeigtes A, B, C … Reihenfolge
  reproduzierbar über Seed `"<round>:<position>:<qid>"` (Neuladen stabil, Wiederholung neu).
  Optionen mit Verweisen („All of the above“, „Both A and C“, „Option B“) bleiben in
  Originalreihenfolge. Auflösung zeigt „Original X“ je Option und die Original-Buchstaben.

## Projektstruktur

```
examaru/
  config.py      Settings (ENV)
  db.py          Engine/Session
  models.py      SQLAlchemy-Modelle
  parsing.py     Aufbereitung der Scraper-JSON + Antwort-Ermittlung (rein)
  importer.py    Import/Upsert/Archivierung/Bericht
  leitner.py     Karteikasten-Logik (rein)
  study.py       Runden-Service (DB)
  images.py      Bilder nachladen
  auth.py        Passwort-Hashing, Benutzer
  stats.py       Statistiken
  scrape.py      Scraper-Lauf (Subprozess) → Import → Daten nachladen aus dem Scraper-Cache
  clarify.py     Klären: Fragen ohne eindeutige Antwort (Listen, Zähler, nächste, save_override,
                 Drag & Drop: save_ordering, ordering_prefill)
  ordering.py    Drag & Drop (rein): Erkennung, Einrichtungsformat, Diskussions-Reihenfolgen, OCR
  service.py     Service: Prüfung / Bild-Daten / Lernfortschritt löschen (je *_counts + Aktion)
  cli.py         CLI `examaru …`
  web/
    app.py       App-Factory (Middleware, Router) – `examaru.web.app:app`
    common.py    Templates, render(), Abhängigkeiten (get_db, current_user, admin_user),
                 Origin-Check. Routen importieren NUR hieraus (sonst Zirkelimport!)
    routes_*.py  auth / study (Lernen, Ausgeblendet, Statistik, Medien) / clarify (/clarify) / admin
                 (Admin-Reiter: Fragen, Scrapen, Import, Daten nachladen, Benutzer, Service)
    templates/   Jinja2 (admin/ für Verwaltung), static/ (app.css, app.js)
alembic/         Migrationen
deploy/          install.sh, update.sh, backup.sh, systemd-Units, Community-Script-Entwurf
tests/           pytest
```

## Bilder nachladen (`examaru/images.py`)

* Lädt die Original-URL, sucht `<img>` in `.question-body`; Bilder in `.question-answer`,
  `.correct-answer(-box)` → Rolle `answer`, sonst `question`. Ablage als
  `<sha256[:40]>.<ext>` in `EXAMARU_DATA_DIR/media`, Auslieferung nur mit Login über `/media/…`.
* Status pro Frage `images_status` (NULL = offen, `ok`, `none`, `error`) → fortsetzbar.
* Web: ein Hintergrund-Thread pro Prozess (`images.job`) → uvicorn mit **einem** Worker
  betreiben. CLI: `examaru images fetch`.
* Anti-Bot-Seiten werden erkannt (wie im Scraper) und als Fehler markiert.
* Alternativ Seiten aus dem HTML-Cache des Scrapers (`.examtopics_cache/<sha1(url)>.html`):
  `ScraperCache`, CLI `--cache DIR` bzw. `EXAMARU_SCRAPER_CACHE_DIR`. Dann wird nur das Bild
  geladen, die Seite nie (fehlt sie → Fehler „nicht im Scraper-Cache“).
* `/assets/media/…` (alte Exhibit-URLs) gilt als Bild, andere `/assets/` nicht.
* Platzhalter `[sampleXML/xmlfile-P_N.png]` im Fragetext (ExamTopics hat dort kein `<img>`
  mehr): URL `https://www.examtopics.com/assets/media/exam-media/<exam.media_id>/<P:05><N:05>.png`,
  Bild mit Rolle `question` und `position` = Index des Platzhalters; Seitenbilder folgen danach.
  `media_id` wird aus Seiten erkannt oder vom Admin gesetzt (setzt betroffene Fragen auf offen).
  Teilweise geladene Fragen behalten Status `error` (erneut versuchbar).
* E-Mail-Adressen: ExamTopics versteckt sie per Cloudflare (`data-cfemail`, XOR mit erstem
  Byte), der Scraper liefert `[email protected]`. Beim Nachladen liest `extract_emails` sie aus
  `.question-body` (ohne Lösungsbox) und speichert sie in `questions.emails`, wenn die Anzahl
  zu den Platzhaltern in Text + Optionen passt. Anzeige über `Question.display_text` /
  `display_options` (`parsing.apply_emails`), gespeicherter Text bleibt unverändert (Hash!).
  `select_pending` nimmt Fragen mit Platzhalter und `emails IS NULL` auch ohne `--force` mit.
* Anzeige: Filter `qtext(images)` ersetzt den n-ten Platzhalter `[….png]` durch das
  Fragebild mit `position` n; übrige Bilder folgen unter dem Text.

## Scrapen (`examaru/scrape.py`, Verwaltung → Scrapen, CLI `examaru scrape`)

* Fork-CLI: `python -m examtopics.cli --provider P --exam E --output-dir … --cache-dir …
  --status-file … [--continue-incomplete]`; Exit-Codes 0 vollständig, 1 Fehler,
  2 unvollständig, 3 nichts gefunden. Status-JSON (`phase`, `pages_done/total`,
  `questions_done/total`, `output`) wird gepollt, Ausgabe nach `data/scraper/scrape.log`.
* Verzeichnisse unter `EXAMARU_DATA_DIR/scraper/` (`out`, `cache`, `status.json`, `lock`).
  `flock` auf `lock` → nur ein Lauf gleichzeitig (Web + CLI).
* Danach Import (Exit 2 → `is_partial`, `source="scrape"`), dann `run_fetch` mit
  `ScraperCache(data/scraper/cache)` (`retry_errors=True`).
* Web: Thread pro Prozess (`scrape.job`), wartet auf den Subprozess; gegenseitig gesperrt mit
  dem Daten-Nachladen und den Service-Löschaktionen. Dienst-Neustart bricht den Lauf ab.
* Warteschlange: mehrere Prüfungscodes (`parse_exams`, max. 20) werden in `ScrapeJob._run`
  nacheinander abgearbeitet (`queue`, `results`, `pending`); CLI `examaru scrape P E1 E2 …`.
* Cache der Diskussionsseiten `EXAMARU_SCRAPER_LIST_CACHE_HOURS` (Default 672 = 4 Wochen) →
  `--list-cache-hours`; „Diskussionsseiten neu laden“ (`refresh_listing`) → `--list-cache-hours 0`
  (Fork: TTL 0 = neu laden und speichern), nur für die erste Prüfung der Warteschlange.
  Alter = mtime der gecachten Seite 1 (`listing_cache_time`); leeren unter Service (`clear_cache`).
* Import → „Dateien im Container“ (`output_files`, POST `/admin/imports/local`, nur Dateinamen
  aus `data/scraper/out`).
* Fork-Version ändern: Commit-Hash in `pyproject.toml` (Extra `scraper`) anpassen.

## Klären (`examaru/clarify.py`, `/clarify`, nur Admins)

* Unklar = aktiv und (`community_consensus < EXAMARU_DISPUTED_THRESHOLD` oder keine
  Community-Antwort bei vorhandenen Optionen). Lernkarten ohne Optionen (Hotspot) nicht.
* Status: `open` (unklar, ohne Override), `done` (unklar, mit Override, nicht `needs_review`),
  `review` (Override + `needs_review`). Reihenfolge Prüfung/Topic/Nummer, `next_id` mit Umlauf.
* Festlegen = normaler `AnswerOverride` (`clarify.save_override`, auch von Admin → Fragen
  genutzt), Anzeige dann „korrigiert“ statt „umstritten“ (Lernansicht, Listen).
* Query-Parameter `exam=` darf leer sein → `common.opt_int` (gilt für alle Prüfungsfilter).

## Drag & Drop / Lernkarten-Eingabe (`examaru/ordering.py`)

* Lernkarten: Textfeld `mine` im „Antwort zeigen“-Formular (GET), wird neben der Lösung gezeigt
  und über versteckte Felder bei Gewusst/Nicht gewusst in `round_answers.typed` gespeichert.
  `Strg+Enter` im Feld = Antwort zeigen.
* Erkennung `is_candidate`: `DRAG DROP` + `in sequence`/`correct order`/`arrange them in`/
  `in which order` (SQL-Gegenstück `clarify.ordering_candidate_condition`). Zuordnungsfragen
  („to the correct targets“) werden nicht unterstützt.
* Klären-Reiter `dd_open` (erkannt, nicht eingerichtet) / `dd_done` (eingerichtet),
  Seite `/clarify/{qid}/ordering`. Format: `N | Text` = Schritt N, `- | Text`/nur Text = Ablenker
  (`parse_spec`/`format_spec`, Buchstaben in Zeilenreihenfolge, max. 16 Schritte).
* Vorbelegung (`clarify.ordering_prefill`): OCR der Fragebilder (linke Spalte), Reihenfolge aus
  der Diskussion (`discussion_sequences`: `1. 2. 3.`, `1)`, `1-`, `Step 1:`, Pfeile; ähnliche
  zusammengefasst, Punkte = Kommentare + Upvotes), sonst OCR des Lösungsbilds (rechte Spalte).
  Zuordnung Schritt → Aktion per `difflib` (`best_match`). `?use=d<N>`/`?use=img` übernimmt
  einen anderen Vorschlag, `?use=t<N>` zusätzlich die Schritt-Texte des Kommentars (gegen
  OCR-Fehler), `?ocr=1` erzwingt OCR auch bei gespeicherter Einrichtung. Vorschläge mit gleichem
  Ergebnis werden zusammengefasst, der aktive ist als „aktuell im Feld“ markiert.
* OCR: Bilder < 1600 px Breite werden per Pillow 2× vergrößert (Graustufen), dann
  `tesseract <bild> stdout --psm 6 tsv` (Subprozess, fehlt es → leer). Pfeil-Symbole zwischen
  den Spalten fallen weg (Symbol-Tokens wie `©`/`Q)`, kurze Wörter mit > 2,2× typischer Höhe);
  Zeilen werden über die kleinere Worthöhe gruppiert (Tesseract liefert teils zu hohe Boxen). `parse_tsv`:
  Spaltengrenze = Überschrift „Answer Area“, sonst Bildmitte; eigene Zeilengruppierung, neue
  Aktion bei vertikaler Lücke ≥ 0,8 Zeilenhöhe (Kleinbuchstabe am Zeilenanfang = Fortsetzung).
* Lernen (`kind == "ordering"`): `study.ordering_view` mischt die Aktionen immer (Seed wie bei
  den Optionen), `app.js` (`setupOrdering`): Antippen/Klicken, HTML5-Drag-&-Drop, ↑/↓, Tasten
  1–9, Rücktaste; schreibt versteckte `opt`-Felder in Reihenfolge. Bewertung: exakte Reihenfolge.

## Service (Verwaltung → Service, `examaru/service.py`)

* Prüfung löschen (inkl. Fragen, Korrekturen, Bilder, Importberichte, Lernstände aller
  Benutzer), Bild-Daten löschen (pro Prüfung/alle; Status zurück auf offen, E-Mails bleiben),
  Lernfortschritt eines Benutzers löschen (pro Prüfung/alle; inkl. ausgeblendet, Runden,
  Statistik).
* Ablauf: Auswahl → Bestätigungsseite mit Zählern (`*_counts`) → Eingabe des Prüfungscodes
  bzw. Benutzernamens (`ALLE` für alle Bilder) → POST `/admin/service/run`. Löschen per
  Core-`DELETE` über die `ON DELETE CASCADE`-Fremdschlüssel; nicht mehr referenzierte
  Mediendateien werden entfernt (`cleanup_media`). Gesperrt, solange das Nachladen läuft.
* Zusätzlich „Scraper-Cache leeren“ (Bestätigungswort `CACHE`, gesperrt während eines Scrapes).

## Konventionen

* Code, Bezeichner, Kommentare: **Englisch**. Oberfläche, `CLAUDE.md`, Doku: **Deutsch**.
* Fachlogik (Parsing, Leitner) als reine Funktionen ohne DB, damit gut testbar.
* Jede Schemaänderung = neue Alembic-Migration (`alembic revision --autogenerate -m …`),
  nie bestehende Migrationen ändern, sobald sie veröffentlicht sind.
* Tests: `pytest`; DB-Tests brauchen PostgreSQL, URL über `EXAMARU_TEST_DATABASE_URL`
  (Default `postgresql+psycopg://examaru:examaru@localhost:5432/examaru_test`). Ohne
  erreichbare DB werden DB-Tests übersprungen.
* Kein Docker, keine Frontend-Build-Kette, keine CDNs.
* Python-Code muss mit 3.11 laufen (Debian 12).
* Commit nach jedem abgeschlossenen Schritt.

## Offene Punkte / Ideen

* Camoufox-Fallback des Scrapers nicht im Container getestet (Download in der Cloud-Sitzung
  gesperrt); der HTTP-Scan ist der Normalweg.
* Community-Scripts-Entwurf und `examaru-lxc.sh` sind nicht auf echtem PVE getestet
  (keine PVE-Umgebung in der Cloud-Sitzung); `examaru-lxc.sh` wird in
  `tests/test_deploy_pve.py` gegen Stub-Befehle (`pct`, `pveam`, …) getestet,
  `install.sh` nur per shellcheck (Backup-Skript lokal getestet).
* OCR nur gegen ein nachgebautes Abbild (`tests/fixtures/dd_exhibit.png`) getestet; echte
  ExamTopics-Abbildungen sind teils klein/unscharf. „Mehrere richtige Reihenfolgen“ wird nicht
  unterstützt (eine Reihenfolge pro Frage).
* Bild-Nachlader gegen echte ExamTopics-Seiten nicht getestet (Host in der Sitzung gesperrt);
  Selektoren stammen aus dem Scraper-Quellcode, Tests nutzen nachgebautes HTML.
* GitHub-Releases/Versionierung einführen, sobald Community-Scripts angestrebt werden.

## Entwicklung

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp .env.example .env   # anpassen
.venv/bin/alembic upgrade head
.venv/bin/examaru user create admin --admin
.venv/bin/uvicorn examaru.web.app:app --reload
.venv/bin/pytest
.venv/bin/pyflakes examaru tests && .venv/bin/shellcheck deploy/*.sh   # shellcheck: pip install shellcheck-py
```

## Umsetzungsplan / Stand

1. [x] Projektgerüst, Konfiguration, CLAUDE.md
2. [x] Parsing + Antwort-Ermittlung + Tests
3. [x] Datenmodell + Alembic-Migration
4. [x] Import (Upsert, Hash, Archivierung, Partial, Bericht, Override-Schutz) + CLI + Tests
5. [x] Auth/Benutzer + Grundlayout
6. [x] Karteikasten-Logik + Runden-Service + Tests
7. [x] Lern-Oberfläche (Tastatur, Handy)
8. [x] Admin: Import-Upload, Berichte, Fragenliste/Filter, Korrektur, ausgeblendete Fragen
9. [x] Statistik
10. [x] Bilder nachladen
11. [x] Deployment: install/update/backup, systemd, Community-Script-Entwurf, Doku
12. [x] Scraper-Fork integriert (Reiter Scrapen, `examaru scrape`, Camoufox im Installer)
13. [x] Fragen/Antworten mischen, Bereich „Klären“
14. [x] Lernkarten-Eingabefeld, Drag & Drop (Reihenfolge) mit Einrichtung + OCR
