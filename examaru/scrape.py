"""Run the examtopics-scraper (fork, package ``examtopics``) as a separate process,
then import its result and load images/e-mail addresses from its HTML cache.

The scraper runs in its own process (``python -m examtopics.cli``) so that a crash or
a long listing phase never blocks the web app. Its progress comes from the JSON
status file it writes. Pages are cached in ``<data_dir>/scraper/cache``: a repeated
run (after an abort or for a further exam of the same provider) reuses them.
"""

from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, TextIO

from sqlalchemy.orm import Session

from examaru.config import Settings, get_settings
from examaru.models import utcnow

EXIT_OK, EXIT_ERROR, EXIT_PARTIAL, EXIT_NOTHING = 0, 1, 2, 3
EXIT_TEXT = {
    EXIT_OK: "vollständig",
    EXIT_ERROR: "Fehler",
    EXIT_PARTIAL: "unvollständig",
    EXIT_NOTHING: "nichts gefunden",
}
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_QUEUE = 20
LISTING_URL = "https://www.examtopics.com/discussions/{provider}/"


class ScrapeError(Exception):
    pass


def scraper_available() -> bool:
    return importlib.util.find_spec("examtopics") is not None


def scraper_dirs(settings: Settings | None = None) -> dict[str, Path]:
    base = (settings or get_settings()).data_dir / "scraper"
    return {"base": base, "cache": base / "cache", "out": base / "out",
            "status": base / "status.json", "log": base / "scrape.log"}


def check_name(value: str, what: str) -> str:
    value = (value or "").strip()
    if not _NAME_RE.match(value):
        raise ScrapeError(f"Ungültige Angabe für {what}: „{value}“ (nur Buchstaben, Ziffern, . _ -)")
    return value


def parse_exams(value: str) -> list[str]:
    """Exam codes separated by commas, semicolons or whitespace (duplicates removed)."""
    seen: dict[str, str] = {}
    for part in re.split(r"[\s,;]+", value or ""):
        if part:
            seen.setdefault(part.lower(), check_name(part, "Prüfung"))
    if not seen:
        raise ScrapeError("Bitte mindestens einen Prüfungscode angeben.")
    if len(seen) > MAX_QUEUE:
        raise ScrapeError(f"Höchstens {MAX_QUEUE} Prüfungen auf einmal.")
    return list(seen.values())


def build_command(provider: str, exam: str, dirs: dict[str, Path],
                  continue_incomplete: bool = True, list_cache_hours: float | None = None,
                  refresh_listing: bool = False) -> list[str]:
    cmd = [sys.executable, "-m", "examtopics.cli", "--provider", provider, "--exam", exam,
           "--output-dir", str(dirs["out"]), "--cache-dir", str(dirs["cache"]),
           "--status-file", str(dirs["status"])]
    if refresh_listing:
        cmd += ["--list-cache-hours", "0"]  # 0 = reload (and store) all listing pages
    elif list_cache_hours is not None:
        cmd += ["--list-cache-hours", f"{list_cache_hours:g}"]
    if continue_incomplete:
        cmd.append("--continue-incomplete")
    return cmd


def output_files(settings: Settings | None = None) -> list[dict]:
    """Question files the scraper wrote into the container, newest first."""
    out = scraper_dirs(settings)["out"]
    files = []
    if out.is_dir():
        for path in out.glob("*.json"):
            try:
                st = path.stat()
            except OSError:
                continue
            files.append({"name": path.name, "size_kb": (st.st_size + 1023) // 1024,
                          "modified": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)})
    return sorted(files, key=lambda f: f["modified"], reverse=True)


def output_path(name: str, settings: Settings | None = None) -> Path:
    """Resolve a file name from the output directory (no paths, only existing .json)."""
    out = scraper_dirs(settings)["out"]
    if not name or name != Path(name).name or not name.endswith(".json"):
        raise ScrapeError("Ungültiger Dateiname")
    path = out / name
    if not path.is_file():
        raise ScrapeError(f"Datei nicht gefunden: {name}")
    return path


# ------------------------------------------------------------------- page cache


def listing_cache_time(provider: str, settings: Settings | None = None) -> datetime | None:
    """When page 1 of the provider's discussion listing was stored (≈ last full scan)."""
    url = LISTING_URL.format(provider=provider.strip().lower())
    path = scraper_dirs(settings)["cache"] / f"{hashlib.sha1(url.encode()).hexdigest()}.html"
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return None


def cache_stats(settings: Settings | None = None) -> dict[str, int]:
    files = size = 0
    cache = scraper_dirs(settings)["cache"]
    if cache.is_dir():
        for path in cache.glob("*.html"):
            try:
                size += path.stat().st_size
                files += 1
            except OSError:
                pass
    return {"cache_files": files, "cache_mb": (size + 1024 * 1024 - 1) // (1024 * 1024)}


def clear_cache(settings: Settings | None = None) -> dict[str, int]:
    stats = cache_stats(settings)
    cache = scraper_dirs(settings)["cache"]
    if cache.is_dir():
        for path in cache.glob("*.html"):
            path.unlink(missing_ok=True)
    return stats


def read_status(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def find_output(status: dict, dirs: dict[str, Path], exam: str) -> Path | None:
    """The questions JSON of this run (complete or partial)."""
    out = status.get("output")
    if out and str(out).endswith(".json") and Path(out).is_file():
        return Path(out)
    for name in (f"{exam.upper()} questions.json", f"{exam.upper()} partial questions.json"):
        path = dirs["out"] / name
        if path.is_file():
            return path
    return None


@dataclass
class ScrapeProgress:
    provider: str = ""
    exam: str = ""
    running: bool = False
    stopped: bool = False
    step: str = ""  # scrape | import | data | done
    status: dict = field(default_factory=dict)
    exit_code: int | None = None
    result: str = ""
    import_id: int | None = None
    import_summary: str = ""
    data_summary: str = ""
    error: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    log: deque = field(default_factory=lambda: deque(maxlen=40))
    data_progress: object | None = None  # images.FetchProgress while loading data

    @property
    def phase_text(self) -> str:
        phase = self.status.get("phase", "")
        return {
            "starting": "Start",
            "links": "Suche Fragen in den Diskussionsseiten",
            "links-browser": "Suche Fragen (Browser-Fallback)",
            "questions": "Lade Fragen",
            "done": "Scraper fertig",
            "failed": "Scraper fehlgeschlagen",
        }.get(phase, phase)


def run_scrape(
    session_factory: Callable[[], Session],
    provider: str,
    exam: str,
    *,
    continue_incomplete: bool = True,
    refresh_listing: bool = False,
    do_import: bool = True,
    fetch_data: bool = True,
    user_id: int | None = None,
    settings: Settings | None = None,
    progress: ScrapeProgress | None = None,
    stop: threading.Event | None = None,
    echo: TextIO | None = None,
    command: list[str] | None = None,
    poll_seconds: float = 2.0,
) -> ScrapeProgress:
    """Scrape → import → load data. ``command`` replaces the scraper call (tests)."""
    settings = settings or get_settings()
    provider = check_name(provider, "Anbieter").lower()
    exam = check_name(exam, "Prüfung")
    progress = progress or ScrapeProgress()
    progress.provider, progress.exam = provider, exam
    progress.running, progress.started_at, progress.step = True, utcnow(), "scrape"
    dirs = scraper_dirs(settings)
    for key in ("cache", "out"):
        dirs[key].mkdir(parents=True, exist_ok=True)
    lock = open(dirs["base"] / "lock", "w")
    try:
        # One scrape at a time, also between web app and CLI.
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        progress.running, progress.step = False, "done"
        raise ScrapeError("Es läuft bereits ein Scraper-Lauf (Web oder CLI).")
    dirs["status"].unlink(missing_ok=True)
    try:
        if command is None and not scraper_available():
            raise ScrapeError("Scraper nicht installiert (Paket examtopics-scraper fehlt)")
        cmd = command or build_command(provider, exam, dirs, continue_incomplete,
                                       settings.scraper_list_cache_hours, refresh_listing)
        env = dict(os.environ, PYTHONUNBUFFERED="1", TQDM_DISABLE="1", PYTHONIOENCODING="utf-8")
        with open(dirs["log"], "w", encoding="utf-8") as log:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, env=env, text=True,
                                    encoding="utf-8", errors="replace", bufsize=1)
            reader = threading.Thread(target=_pump, args=(proc, log, progress, echo), daemon=True)
            reader.start()
            while proc.poll() is None:
                if stop is not None and stop.is_set() and not progress.stopped:
                    progress.stopped = True
                    proc.terminate()
                time.sleep(poll_seconds)
                progress.status = read_status(dirs["status"]) or progress.status
            reader.join(timeout=5)
        progress.status = read_status(dirs["status"]) or progress.status
        progress.exit_code = proc.returncode
        progress.result = ("gestoppt" if progress.stopped
                           else EXIT_TEXT.get(proc.returncode, f"Exit-Code {proc.returncode}"))
        if progress.stopped or proc.returncode not in (EXIT_OK, EXIT_PARTIAL):
            if not progress.stopped and proc.returncode not in (EXIT_NOTHING,):
                progress.error = f"Scraper beendet mit Exit-Code {proc.returncode} (siehe Protokoll)"
            return progress
        output = find_output(progress.status, dirs, exam)
        if output is None:
            progress.error = "Scraper meldet Erfolg, aber keine Fragen-Datei gefunden"
            return progress
        if not do_import:
            return progress

        progress.step = "import"
        exam_id = _import(session_factory, output, proc.returncode == EXIT_PARTIAL, user_id,
                          progress)
        if fetch_data and exam_id is not None and not (stop and stop.is_set()):
            progress.step = "data"
            _fetch_data(session_factory, exam_id, dirs, settings, progress, stop)
    except Exception as exc:
        progress.error = str(exc)
    finally:
        lock.close()
        progress.step = "done"
        progress.running = False
        progress.finished_at = utcnow()
    return progress


def _pump(proc: subprocess.Popen, log: TextIO, progress: ScrapeProgress,
          echo: TextIO | None) -> None:
    assert proc.stdout is not None
    for line in proc.stdout:
        log.write(line)
        log.flush()
        if echo is not None:
            echo.write(line)
            echo.flush()
        for part in line.rstrip("\n").split("\r"):
            if part.strip():
                progress.log.append(part)


def _import(session_factory, output: Path, partial: bool, user_id, progress) -> int | None:
    from examaru.importer import import_questions
    from examaru.models import Exam

    with session_factory() as session:
        imp = import_questions(session, output.read_bytes(), filename=output.name,
                               is_partial=partial, user_id=user_id, source="scrape")
        session.commit()
        exam = session.get(Exam, imp.exam_id)
        progress.import_id = imp.id
        progress.import_summary = (
            f"{exam.code if exam else '?'}{' (Teil-Import)' if partial else ''}: "
            f"{imp.count_new} neu, {imp.count_changed} geändert, {imp.count_unchanged} unverändert, "
            f"{imp.count_archived} archiviert, {imp.count_errors} Fehler")
        return imp.exam_id


def _fetch_data(session_factory, exam_id: int, dirs, settings, progress, stop) -> None:
    from examaru.images import FetchProgress, ScraperCache, run_fetch

    fp = FetchProgress()
    progress.data_progress = fp
    run_fetch(session_factory, exam_id=exam_id, retry_errors=True, progress=fp, stop=stop,
              settings=settings, cache=ScraperCache(dirs["cache"]))
    progress.data_summary = (f"{fp.done} Fragen geprüft · mit Bildern {fp.ok} · ohne {fp.none} · "
                             f"Fehler {fp.error} · E-Mail-Adressen {fp.emails}")


# ------------------------------------------------------------ background job (web)


class ScrapeJob:
    """Scrape a queue of exams one after another inside the web process.

    A thread waits for each scraper subprocess. Only the first exam reloads the listing
    when ``refresh_listing`` is set: the following ones find the fresh pages in the cache.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.progress = ScrapeProgress()
        self.queue: list[str] = []
        self.results: list[ScrapeProgress] = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def pending(self) -> list[str]:
        """Exams of the queue not started yet."""
        return self.queue[len(self.results) + (1 if self.running else 0):]

    def start(self, session_factory: Callable[[], Session], provider: str,
              exams: str | list[str], *, continue_incomplete: bool = True,
              fetch_data: bool = True, refresh_listing: bool = False,
              user_id: int | None = None, **kwargs) -> bool:
        provider = check_name(provider, "Anbieter")
        exams = parse_exams(exams) if isinstance(exams, str) else [check_name(e, "Prüfung") for e in exams]
        with self._lock:
            if self.running:
                return False
            self._stop.clear()
            self.queue, self.results = exams, []
            self.progress = ScrapeProgress(provider=provider, exam=exams[0], running=True,
                                           started_at=utcnow(), step="scrape")
            self._thread = threading.Thread(
                target=self._run, name="examaru-scrape", daemon=True,
                args=(session_factory, provider, exams),
                kwargs=dict(continue_incomplete=continue_incomplete, fetch_data=fetch_data,
                            refresh_listing=refresh_listing, user_id=user_id, **kwargs),
            )
            self._thread.start()
            return True

    def _run(self, session_factory, provider, exams, refresh_listing=False, **kwargs) -> None:
        for index, exam in enumerate(exams):
            if self._stop.is_set():
                break
            if index:
                self.progress = ScrapeProgress(provider=provider, exam=exam, running=True,
                                               started_at=utcnow(), step="scrape")
            try:
                run_scrape(session_factory, provider, exam, progress=self.progress,
                           stop=self._stop, refresh_listing=refresh_listing and index == 0,
                           **kwargs)
            except Exception as exc:  # shown in the UI
                self.progress.error = f"Abbruch: {exc}"
                self.progress.running = False
                self.progress.finished_at = utcnow()
            self.results.append(self.progress)

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


job = ScrapeJob()


def scrape_cli(provider: str, exams: list[str], continue_incomplete: bool, do_import: bool,
               fetch_data: bool, refresh_listing: bool = False) -> int:
    from examaru.db import get_sessionmaker

    try:
        exams = parse_exams(" ".join(exams))
    except ScrapeError as exc:
        print(exc, file=sys.stderr)
        return 1
    status = 0
    for index, exam in enumerate(exams):
        if len(exams) > 1:
            print(f"\n=== {exam} ({index + 1}/{len(exams)}) ===")
        try:
            p = run_scrape(get_sessionmaker(), provider, exam,
                           continue_incomplete=continue_incomplete,
                           refresh_listing=refresh_listing and index == 0,
                           do_import=do_import, fetch_data=fetch_data, echo=sys.stdout)
        except ScrapeError as exc:
            print(exc, file=sys.stderr)
            return 1
        print()
        print(f"{exam} – Scraper: {p.result}")
        if p.import_summary:
            print(f"Import: {p.import_summary}")
        if p.data_summary:
            print(f"Daten nachladen: {p.data_summary}")
        if p.error:
            print(f"Fehler: {p.error}", file=sys.stderr)
            status = 1
        elif p.exit_code == EXIT_PARTIAL and status == 0:
            status = EXIT_PARTIAL
        elif p.exit_code not in (EXIT_OK, EXIT_PARTIAL):
            status = 1
    return status
