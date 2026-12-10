import json
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from examaru import scrape
from examaru.config import Settings
from examaru.models import Import, Question

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"


def fake_scraper(code: int, name: str = "SC-300 questions.json", sleep: float = 0) -> list[str]:
    """A stand-in for `python -m examtopics.cli` writing status file and output."""
    script = f"""
import json, shutil, sys, time
out, status = sys.argv[1], sys.argv[2]
print("Fetching Questions", flush=True)
time.sleep({sleep})
target = out + "/" + {name!r}
if {code} in (0, 2):
    shutil.copy({str(FIXTURE)!r}, target)
json.dump({{"phase": "done", "output": target if {code} in (0, 2) else None}}, open(status, "w"))
sys.exit({code})
"""
    return [sys.executable, "-c", script]


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, image_fetch_delay_seconds=0)


def run(settings, engine, code, **kw):
    dirs = scrape.scraper_dirs(settings)
    name = kw.pop("name", "SC-300 questions.json")
    cmd = fake_scraper(code, name, kw.pop("sleep", 0)) + [str(dirs["out"]), str(dirs["status"])]
    factory = lambda: Session(engine, expire_on_commit=False)  # noqa: E731
    return scrape.run_scrape(factory, "microsoft", "SC-300", settings=settings, command=cmd,
                             poll_seconds=0.05, **kw)


def test_build_command_and_names(settings):
    dirs = scrape.scraper_dirs(settings)
    cmd = scrape.build_command("microsoft", "SC-300", dirs)
    assert cmd[1:3] == ["-m", "examtopics.cli"]
    assert "--continue-incomplete" in cmd and str(dirs["cache"]) in cmd
    with pytest.raises(scrape.ScrapeError):
        scrape.check_name("../etc", "Prüfung")
    with pytest.raises(scrape.ScrapeError):
        scrape.check_name("", "Anbieter")


def test_complete_run_imports(db, engine, settings):
    p = run(settings, engine, 0, fetch_data=False)
    assert p.exit_code == 0 and p.result == "vollständig" and not p.error
    assert "Fetching Questions" in "\n".join(p.log)
    imp = db.scalar(select(Import))
    assert imp.source == "scrape" and not imp.is_partial and p.import_id == imp.id
    assert db.scalar(select(func.count()).select_from(Question)) > 0
    assert scrape.scraper_dirs(settings)["log"].read_text().startswith("Fetching")


def test_partial_run_is_partial_import(db, engine, settings):
    p = run(settings, engine, 2, name="SC-300 partial questions.json", fetch_data=False)
    assert p.result == "unvollständig"
    assert db.scalar(select(Import)).is_partial is True
    assert "Teil-Import" in p.import_summary


def test_failed_and_empty_runs_do_not_import(db, engine, settings):
    p = run(settings, engine, 1)
    assert p.exit_code == 1 and "Exit-Code 1" in p.error
    p = run(settings, engine, 3)
    assert p.result == "nichts gefunden" and not p.error
    assert db.scalar(select(func.count()).select_from(Import)) == 0


def test_data_is_loaded_from_cache_only(db, engine, settings):
    p = run(settings, engine, 0, fetch_data=True)
    # The cache is empty: every page is missing, but nothing is requested from the web.
    assert p.data_progress.total > 0 and p.data_progress.error == p.data_progress.total
    assert "Fehler" in p.data_summary


def test_stop_terminates_scraper(db, engine, settings):
    stop = threading.Event()
    stop.set()
    p = run(settings, engine, 0, sleep=30, stop=stop)
    assert p.stopped and p.result == "gestoppt"
    assert db.scalar(select(func.count()).select_from(Import)) == 0


def test_second_run_is_locked(settings, engine, tmp_path):
    import fcntl

    dirs = scrape.scraper_dirs(settings)
    dirs["base"].mkdir(parents=True)
    with open(dirs["base"] / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(scrape.ScrapeError):
            run(settings, engine, 0)


def test_find_output_fallback(settings):
    dirs = scrape.scraper_dirs(settings)
    dirs["out"].mkdir(parents=True)
    (dirs["out"] / "SC-300 partial questions.json").write_text("[]")
    assert scrape.find_output({}, dirs, "sc-300").name == "SC-300 partial questions.json"
    assert json.loads(scrape.find_output({}, dirs, "sc-300").read_text()) == []


def test_parse_exams_and_refresh_flag(settings):
    assert scrape.parse_exams("SC-300, sc-300 SC-401;AZ-104") == ["SC-300", "SC-401", "AZ-104"]
    with pytest.raises(scrape.ScrapeError):
        scrape.parse_exams(" , ")
    with pytest.raises(scrape.ScrapeError):
        scrape.parse_exams("SC-300 ../x")
    dirs = scrape.scraper_dirs(settings)
    cmd = scrape.build_command("microsoft", "SC-300", dirs, list_cache_hours=672)
    assert cmd[cmd.index("--list-cache-hours") + 1] == "672"
    cmd = scrape.build_command("microsoft", "SC-300", dirs, list_cache_hours=672, refresh_listing=True)
    assert cmd[cmd.index("--list-cache-hours") + 1] == "0"


def test_cache_age_stats_and_clear(settings):
    import hashlib

    cache = scrape.scraper_dirs(settings)["cache"]
    cache.mkdir(parents=True)
    assert scrape.listing_cache_time("microsoft", settings) is None
    url = "https://www.examtopics.com/discussions/microsoft/"
    (cache / f"{hashlib.sha1(url.encode()).hexdigest()}.html").write_text("x" * 2000)
    (cache / "other.html").write_text("y")
    assert scrape.listing_cache_time("Microsoft", settings) is not None
    assert scrape.cache_stats(settings) == {"cache_files": 2, "cache_mb": 1}
    assert scrape.clear_cache(settings)["cache_files"] == 2
    assert scrape.cache_stats(settings)["cache_files"] == 0


def test_queue_runs_exams_one_after_another(db, engine, settings, monkeypatch):
    calls = []

    def fake_run(factory, provider, exam, progress, stop, refresh_listing, **kw):
        calls.append((exam, refresh_listing))
        progress.result, progress.running = "vollständig", False
        return progress

    monkeypatch.setattr(scrape, "run_scrape", fake_run)
    job = scrape.ScrapeJob()
    factory = lambda: Session(engine)  # noqa: E731
    assert job.start(factory, "microsoft", "SC-300 SC-401", refresh_listing=True)
    job.join(5)
    assert calls == [("SC-300", True), ("SC-401", False)]
    assert [r.exam for r in job.results] == ["SC-300", "SC-401"] and job.pending == []


def test_output_files_and_path(settings):
    out = scrape.scraper_dirs(settings)["out"]
    out.mkdir(parents=True)
    (out / "SC-300 questions.json").write_text("[]")
    assert [f["name"] for f in scrape.output_files(settings)] == ["SC-300 questions.json"]
    assert scrape.output_path("SC-300 questions.json", settings).is_file()
    for bad in ("../x.json", "SC-300 questions.txt", "missing.json", ""):
        with pytest.raises(scrape.ScrapeError):
            scrape.output_path(bad, settings)
