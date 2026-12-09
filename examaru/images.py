"""Fetch question/answer images from the original ExamTopics pages.

The scraper only stores text. Exhibits, hotspot and drag & drop solutions are
images on the original page, so we load the page again, collect the image URLs
and store the files under ``EXAMARU_DATA_DIR/media``.
"""

from __future__ import annotations

import hashlib
import mimetypes
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.orm import Session

from examaru.config import Settings, get_settings
from examaru.models import Exam, Question, QuestionImage, utcnow
from examaru.parsing import count_email_placeholders, decode_cfemail

MAX_IMAGE_BYTES = 10 * 1024 * 1024
ANSWER_SELECTORS = ".question-answer, .correct-answer-box, .correct-answer, .answer-description"
_BLOCK_MARKERS = (
    "checking your browser", "verify you are human", "please complete the security check",
    "g-recaptcha-response", "hcaptcha", "cf-chl", "access denied",
)
_EXT_BY_TYPE = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp",
                "image/bmp": "bmp", "image/svg+xml": "svg"}


class FetchError(Exception):
    pass


def is_blocked(html: str) -> bool:
    text = (html or "").lower()
    return any(marker in text for marker in _BLOCK_MARKERS)


def _usable(src: str | None) -> bool:
    if not src:
        return False
    src = src.strip()
    if src.startswith("data:"):
        return False
    path = urlsplit(src).path.lower()
    # Old ExamTopics exhibits live under /assets/media/exam-media/…; other /assets/ are site chrome.
    if "/assets/" in path and "/assets/media/" not in path:
        return False
    return not path.endswith((".svg", ".ico"))


def extract_image_urls(html: str, page_url: str) -> list[tuple[str, str]]:
    """Returns [(role, absolute_url), ...] with role 'question' or 'answer'."""
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one(".question-body") or soup.select_one(".discussion-header-container")
    if body is None:
        return []
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    answer_imgs = {id(img) for box in body.select(ANSWER_SELECTORS) for img in box.find_all("img")}
    for img in body.find_all("img"):
        src = img.get("data-src") or img.get("src")
        if not _usable(src):
            continue
        url = urljoin(page_url, src.strip())
        if url in seen:
            continue
        seen.add(url)
        result.append(("answer" if id(img) in answer_imgs else "question", url))
    return result


class ScraperCache:
    """Read pages from the examtopics-scraper HTML cache (``.examtopics_cache``).

    The scraper stores every fetched page as ``<sha1(url)>.html``. Using it avoids
    loading the (bot-protected) discussion pages again; only the images are downloaded.
    """

    def __init__(self, directory: Path | str):
        self.directory = Path(directory)
        if not self.directory.is_dir():
            raise FetchError(f"Scraper-Cache nicht gefunden: {self.directory}")

    @staticmethod
    def _variants(url: str) -> list[str]:
        url = url.strip()
        base = url.rstrip("/")
        out = [url, base, base + "/"]
        if base.startswith("https://"):
            out.append("http://" + base[len("https://"):])
            out.append("http://" + base[len("https://"):] + "/")
        return list(dict.fromkeys(out))

    def read(self, url: str) -> str | None:
        for variant in self._variants(url):
            path = self.directory / f"{hashlib.sha1(variant.encode('utf-8')).hexdigest()}.html"
            if path.is_file():
                return path.read_text(encoding="utf-8", errors="replace")
        return None


def extract_emails(html: str) -> list[str]:
    """Cloudflare-protected addresses in the question body (without the answer box), in
    page order. ``<a href="/cdn-cgi/l/email-protection#…">`` and ``data-cfemail`` elements."""
    soup = BeautifulSoup(html or "", "html.parser")
    body = soup.select_one(".question-body") or soup.select_one(".discussion-header-container")
    if body is None:
        return []
    skip = {id(el) for box in body.select(ANSWER_SELECTORS) for el in box.find_all(True)}
    result: list[str] = []
    for el in body.find_all(True):
        if id(el) in skip:
            continue
        encoded = el.get("data-cfemail")
        if not encoded:
            href = el.get("href") or ""
            if "/cdn-cgi/l/email-protection#" not in href or el.find(attrs={"data-cfemail": True}):
                continue
            encoded = href.split("#", 1)[1]
        email = decode_cfemail(encoded)
        if email:
            result.append(email)
    return result


def _request(client: httpx.Client, url: str, settings: Settings, attempts: int = 3) -> httpx.Response:
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            resp = client.get(url)
            if resp.status_code in (429, 503) and attempt < attempts - 1:
                wait = resp.headers.get("retry-after")
                time.sleep(min(float(wait), 120.0) if wait and wait.isdigit()
                           else settings.image_fetch_delay_seconds * (attempt + 2))
                continue
            resp.raise_for_status()
            return resp
        except httpx.HTTPError as exc:
            last = exc
            if attempt < attempts - 1:
                time.sleep(settings.image_fetch_delay_seconds * (attempt + 1))
    raise FetchError(f"{url}: {last}")


def _store_image(resp: httpx.Response, settings: Settings) -> tuple[str, str]:
    content = resp.content
    if len(content) > MAX_IMAGE_BYTES:
        raise FetchError("Bild zu groß")
    ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
    if not ctype.startswith("image/"):
        guessed = mimetypes.guess_type(str(resp.url))[0] or ""
        if not guessed.startswith("image/"):
            raise FetchError(f"kein Bild ({ctype or 'unbekannter Typ'})")
        ctype = guessed
    ext = _EXT_BY_TYPE.get(ctype) or (mimetypes.guess_extension(ctype) or ".img").lstrip(".")
    name = f"{hashlib.sha256(content).hexdigest()[:40]}.{ext}"
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    path = settings.media_dir / name
    if not path.exists():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(content)
        tmp.replace(path)
    return name, ctype


# '[sampleXML/xmlfile-15_4.png]' in the question text: ExamTopics lost the <img> for
# old exhibits, but the file still exists as /assets/media/exam-media/<id>/0001500004.png.
PLACEHOLDER_RE = re.compile(r"\[(?:[^\[\]\s]*/)?xmlfile-(\d+)_(\d+)\.(png|jpe?g|gif|bmp)\]", re.I)
MEDIA_ID_RE = re.compile(r"/assets/media/exam-media/(\d+)/")
EXAM_MEDIA_BASE = "https://www.examtopics.com/assets/media/exam-media"


def placeholder_urls(text: str, media_id: str) -> list[str]:
    """URLs for the image placeholders in a question text, in text order."""
    return [f"{EXAM_MEDIA_BASE}/{media_id}/{int(page):05d}{int(idx):05d}.{ext.lower()}"
            for page, idx, ext in PLACEHOLDER_RE.findall(text or "")]


def detect_media_id(*texts: str) -> str | None:
    for text in texts:
        m = MEDIA_ID_RE.search(text or "")
        if m:
            return m.group(1)
    return None


def restore_emails(question: Question, html: str) -> None:
    """Store the decoded addresses if they match the '[email protected]' placeholders."""
    wanted = count_email_placeholders(question.text, question.options)
    if not wanted:
        return
    emails = extract_emails(html)
    question.emails = emails if len(emails) == wanted else []


def reopen_placeholder_questions(session: Session, exam_id: int) -> int:
    """Mark questions with image placeholders as not yet checked (after a media id change)."""
    questions = session.scalars(select(Question).where(
        Question.exam_id == exam_id, Question.text.like("%xmlfile-%"))).all()
    count = 0
    for q in questions:
        if PLACEHOLDER_RE.search(q.text or ""):
            q.images_status = None
            q.images_error = None
            count += 1
    return count


def _load_page(question: Question, client: httpx.Client, settings: Settings,
               cache: ScraperCache | None) -> tuple[str, str]:
    if cache is not None:
        html = cache.read(question.url)
        if html is None:
            raise FetchError("Seite nicht im Scraper-Cache")
        page_url = question.url
    else:
        page = _request(client, question.url, settings)
        html, page_url = page.text, str(page.url)
    if is_blocked(html):
        raise FetchError("von Anti-Bot-Schutz blockiert")
    return html, page_url


def fetch_for_question(session: Session, question: Question, client: httpx.Client,
                       settings: Settings | None = None, cache: ScraperCache | None = None) -> str:
    """Fetch images of one question. Returns the new images_status.

    Images come from the discussion page (with ``cache`` read from the scraper cache
    only) and from '[…xmlfile-P_N.png]' placeholders in the question text, which are
    resolved with the exam's media id. The n-th placeholder gets position n.
    """
    settings = settings or get_settings()
    errors: list[str] = []
    found: list[tuple[str, str]] = []
    html = ""
    try:
        html, page_url = _load_page(question, client, settings, cache)
        found = extract_image_urls(html, page_url)
        restore_emails(question, html)
    except FetchError as exc:
        errors.append(str(exc))

    exam = question.exam
    if exam is not None and not exam.media_id:
        exam.media_id = detect_media_id(html, *(url for _, url in found))
    placeholders = PLACEHOLDER_RE.findall(question.text or "")
    planned: list[tuple[str, int, str]] = []  # (role, position, url)
    if placeholders:
        if exam is not None and exam.media_id:
            planned += [("question", i, url)
                        for i, url in enumerate(placeholder_urls(question.text, exam.media_id))]
        else:
            errors.append("Bild-Platzhalter im Text, aber keine Medien-ID für die Prüfung "
                          "(Admin → Import → Prüfungen)")
    seen = {url for _, _, url in planned}
    positions = {"question": len(placeholders), "answer": 0}
    for role, url in found:
        if url in seen:
            continue
        seen.add(url)
        planned.append((role, positions[role], url))
        positions[role] += 1

    stored: list[QuestionImage] = []
    for role, position, url in planned:
        time.sleep(settings.image_fetch_delay_seconds / 4)
        try:
            name, ctype = _store_image(_request(client, url, settings), settings)
        except FetchError as exc:
            errors.append(str(exc))
            continue
        stored.append(QuestionImage(role=role, position=position, source_url=url,
                                    file_name=name, content_type=ctype))

    question.images_checked_at = utcnow()
    if errors and not stored:
        question.images_status = "error"
        question.images_error = "; ".join(errors)[:1000]
        return "error"
    question.images.clear()
    session.flush()
    question.images.extend(stored)
    # Partly loaded (e.g. one exhibit missing) still counts as error so it can be retried.
    question.images_status = "error" if errors else ("ok" if stored else "none")
    question.images_error = "; ".join(errors)[:1000] if errors else None
    return question.images_status


def select_pending(session: Session, exam_id: int | None, retry_errors: bool, force: bool,
                   limit: int | None) -> list[int]:
    stmt = select(Question.id).where(Question.is_archived.is_(False))
    if exam_id:
        stmt = stmt.where(Question.exam_id == exam_id)
    if not force:
        cond = [Question.images_status.is_(None),
                # hidden e-mail addresses not restored yet
                and_(Question.emails.is_(None), or_(Question.text.ilike("%email%protected%"),
                                                     cast(Question.options, String).ilike("%email%protected%")))]
        if retry_errors:
            cond.append(Question.images_status == "error")
        stmt = stmt.where(or_(*cond))
    stmt = stmt.order_by(Question.exam_id, Question.topic, Question.number, Question.id)
    if limit:
        stmt = stmt.limit(limit)
    return list(session.scalars(stmt))


def make_client(settings: Settings | None = None, transport: httpx.BaseTransport | None = None) -> httpx.Client:
    settings = settings or get_settings()
    return httpx.Client(
        headers={
            "User-Agent": settings.image_fetch_user_agent,
            "Accept": "text/html,application/xhtml+xml,image/avif,image/webp,image/*,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
        timeout=settings.image_fetch_timeout_seconds,
        follow_redirects=True,
        transport=transport,
    )


@dataclass
class FetchProgress:
    total: int = 0
    done: int = 0
    ok: int = 0
    none: int = 0
    error: int = 0
    emails: int = 0  # e-mail addresses restored in this run
    current: str = ""
    last_error: str = ""
    running: bool = False
    stopped: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    exam_label: str = "alle Prüfungen"
    errors: list[str] = field(default_factory=list)


def run_fetch(
    session_factory: Callable[[], Session],
    exam_id: int | None = None,
    retry_errors: bool = False,
    force: bool = False,
    limit: int | None = None,
    progress: FetchProgress | None = None,
    stop: threading.Event | None = None,
    client: httpx.Client | None = None,
    settings: Settings | None = None,
    on_step: Callable[[FetchProgress], None] | None = None,
    cache: ScraperCache | None = None,
) -> FetchProgress:
    settings = settings or get_settings()
    if cache is None and settings.scraper_cache_dir:
        cache = ScraperCache(settings.scraper_cache_dir)
    progress = progress or FetchProgress()
    progress.running, progress.started_at = True, utcnow()
    own_client = client is None
    client = client or make_client(settings)
    try:
        with session_factory() as session:
            ids = select_pending(session, exam_id, retry_errors, force, limit)
        progress.total = len(ids)
        for i, qid in enumerate(ids):
            if stop is not None and stop.is_set():
                progress.stopped = True
                break
            if i and cache is None:
                time.sleep(settings.image_fetch_delay_seconds)
            with session_factory() as session:
                question = session.get(Question, qid)
                if question is None:
                    continue
                progress.current = f"{question.sort_label} ({question.url})"
                emails_before = question.emails
                status = fetch_for_question(session, question, client, settings, cache)
                if not emails_before and question.emails:
                    progress.emails += len(question.emails)
                if status == "error":
                    progress.last_error = f"{question.sort_label}: {question.images_error}"
                    progress.errors = (progress.errors + [progress.last_error])[-20:]
                session.commit()
            setattr(progress, status, getattr(progress, status) + 1)
            progress.done += 1
            if on_step:
                on_step(progress)
    finally:
        if own_client:
            client.close()
        progress.running = False
        progress.current = ""
        progress.finished_at = utcnow()
    return progress


# ------------------------------------------------------------ background job (web)


class ImageFetchJob:
    """One background fetch at a time inside the web process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.progress = FetchProgress()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, session_factory: Callable[[], Session], exam: Exam | None,
              retry_errors: bool, force: bool) -> bool:
        with self._lock:
            if self.running:
                return False
            self._stop.clear()
            self.progress = FetchProgress(exam_label=exam.label if exam else "alle Prüfungen")
            self._thread = threading.Thread(
                target=self._run,
                args=(session_factory, exam.id if exam else None, retry_errors, force),
                name="examaru-image-fetch",
                daemon=True,
            )
            self._thread.start()
            return True

    def _run(self, session_factory, exam_id, retry_errors, force) -> None:
        try:
            run_fetch(session_factory, exam_id=exam_id, retry_errors=retry_errors, force=force,
                      progress=self.progress, stop=self._stop)
        except Exception as exc:  # pragma: no cover - logged into progress for the UI
            self.progress.last_error = f"Abbruch: {exc}"
            self.progress.running = False

    def stop(self) -> None:
        self._stop.set()


job = ImageFetchJob()


def fetch_images_cli(exam: str | None, retry_errors: bool, force: bool, limit: int | None,
                     cache_dir: str | None = None, media_id: str | None = None) -> int:
    from examaru.db import get_sessionmaker

    try:
        cache = ScraperCache(cache_dir) if cache_dir else None
    except FetchError as exc:
        print(exc)
        return 1

    factory = get_sessionmaker()
    exam_id = None
    if exam:
        with factory() as session:
            found = session.scalar(select(Exam).where(Exam.code.ilike(exam)))
            if found is None:
                print(f"Prüfung '{exam}' nicht gefunden")
                return 1
            exam_id = found.id
            if media_id:
                if not media_id.isdigit():
                    print("Medien-ID besteht nur aus Ziffern (z. B. 04262)")
                    return 1
                if found.media_id != media_id:
                    found.media_id = media_id
                    reopened = reopen_placeholder_questions(session, found.id)
                    session.commit()
                    print(f"Medien-ID für {found.code}: {media_id} – {reopened} Fragen mit "
                          "Bild-Platzhaltern werden erneut geprüft")
    elif media_id:
        print("--media-id braucht --exam")
        return 1

    def report(p: FetchProgress) -> None:
        print(f"[{p.done}/{p.total}] ok={p.ok} ohne Bilder={p.none} Fehler={p.error} "
              f"E-Mails={p.emails}"
              + (f"  – {p.last_error}" if p.last_error and p.error else ""), flush=True)
        p.last_error = ""

    stop = threading.Event()
    try:
        progress = run_fetch(factory, exam_id=exam_id, retry_errors=retry_errors, force=force,
                             limit=limit, stop=stop, on_step=report, cache=cache)
    except KeyboardInterrupt:
        print("abgebrochen")
        return 130
    print(f"Fertig: {progress.done} geprüft, {progress.ok} mit Bildern, {progress.none} ohne, "
          f"{progress.error} Fehler, {progress.emails} E-Mail-Adressen wiederhergestellt")
    return 0 if not progress.error else 2
