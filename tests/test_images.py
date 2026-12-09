from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import Session

from examaru.config import Settings
from examaru.images import extract_image_urls, fetch_for_question, make_client, run_fetch, select_pending
from examaru.importer import import_questions
from examaru.models import Question

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100

PAGE = """
<html><body>
<img src="/assets/logo.png">
<div class="question-body mt-3">
  <p class="card-text">Exhibit: <img src="https://img.examtopics.com/sc-300/image1.png"> text</p>
  <p class="card-text question-answer bg-light white-text">
    <span class="correct-answer-box"><strong>Suggested Answer:</strong>
      <span class="correct-answer"><img src="https://img.examtopics.com/sc-300/image2.png"></span>
    </span>
  </p>
  <img src="data:image/png;base64,AAAA">
</div>
</body></html>
"""


def test_extract_image_urls():
    urls = extract_image_urls(PAGE, "https://www.examtopics.com/discussions/x/")
    assert urls == [
        ("question", "https://img.examtopics.com/sc-300/image1.png"),
        ("answer", "https://img.examtopics.com/sc-300/image2.png"),
    ]
    assert extract_image_urls("<html></html>", "https://x") == []


def handler_factory(page=PAGE, fail=False):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "img.examtopics.com":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if fail:
            return httpx.Response(200, text="<html>Checking your browser</html>")
        return httpx.Response(200, text=page)
    return handler


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, image_fetch_delay_seconds=0)


@pytest.fixture
def imported(db):
    import_questions(db, FIXTURE.read_text(), filename="SC-300 questions.json")
    db.commit()
    return db


def test_fetch_for_question_stores_images(imported, settings):
    db = imported
    q = db.query(Question).filter_by(number=5).one()
    client = make_client(settings, httpx.MockTransport(handler_factory()))
    assert fetch_for_question(db, q, client, settings) == "ok"
    db.commit()
    assert sorted((i.role, i.position) for i in q.images) == [("answer", 0), ("question", 0)]
    assert all((settings.media_dir / i.file_name).exists() for i in q.images)
    # re-fetch replaces instead of duplicating
    assert fetch_for_question(db, q, client, settings) == "ok"
    db.commit()
    assert len(q.images) == 2


def test_blocked_page_is_error(imported, settings):
    q = imported.query(Question).first()
    client = make_client(settings, httpx.MockTransport(handler_factory(fail=True)))
    assert fetch_for_question(imported, q, client, settings) == "error"
    assert "Anti-Bot" in q.images_error


def test_run_fetch_whole_db_and_resume(imported, engine, settings):
    factory = lambda: Session(engine, expire_on_commit=False)  # noqa: E731
    client = make_client(settings, httpx.MockTransport(handler_factory(page="<div class='question-body'>no images</div>")))
    progress = run_fetch(factory, client=client, settings=settings, limit=2)
    assert (progress.total, progress.done, progress.none) == (2, 2, 2)
    with factory() as s:
        assert len(select_pending(s, None, False, False, None)) == 1
        assert len(select_pending(s, None, False, True, None)) == 3
    progress = run_fetch(factory, client=client, settings=settings)
    assert progress.total == 1


def test_media_route_requires_login_and_serves_file(imported, settings, monkeypatch):
    from fastapi.testclient import TestClient

    from examaru.auth import create_user
    from examaru.web import routes_study
    from examaru.web.app import app

    q = imported.query(Question).first()
    client_http = make_client(settings, httpx.MockTransport(handler_factory()))
    fetch_for_question(imported, q, client_http, settings)
    create_user(imported, "admin", "adminpass1", is_admin=True)
    imported.commit()
    monkeypatch.setattr(routes_study, "get_settings", lambda: settings)
    name = q.images[0].file_name
    tc = TestClient(app)
    assert tc.get(f"/media/{name}", follow_redirects=False).status_code == 303
    tc.post("/login", data={"username": "admin", "password": "adminpass1"})
    r = tc.get(f"/media/{name}")
    assert r.status_code == 200 and r.content == PNG
    assert tc.get("/media/../../etc/passwd").status_code == 404


def test_old_style_exam_media_urls_are_kept():
    html = ('<div class="question-body"><img src="/assets/media/exam-media/04273/0000200001.png">'
            '<img src="/assets/images/logo.png"></div>')
    assert extract_image_urls(html, "https://www.examtopics.com/discussions/x/") == [
        ("question", "https://www.examtopics.com/assets/media/exam-media/04273/0000200001.png")]


def test_fetch_from_scraper_cache_does_not_request_page(imported, settings, tmp_path):
    import hashlib

    from examaru.images import ScraperCache

    db = imported
    q = db.query(Question).filter_by(number=5).one()
    cache_dir = tmp_path / ".examtopics_cache"
    cache_dir.mkdir()
    # the scraper may have stored the URL without trailing slash
    key = hashlib.sha1(q.url.rstrip("/").encode()).hexdigest()
    (cache_dir / f"{key}.html").write_text(PAGE, encoding="utf-8")
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.host == "img.examtopics.com":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        return httpx.Response(403, text="blocked")

    client = make_client(settings, httpx.MockTransport(handler))
    cache = ScraperCache(cache_dir)
    assert fetch_for_question(db, q, client, settings, cache) == "ok"
    assert all("img.examtopics.com" in u for u in requested)
    other = db.query(Question).filter(Question.id != q.id).first()
    assert fetch_for_question(db, other, client, settings, cache) == "error"
    assert "Scraper-Cache" in other.images_error


def test_question_text_with_inline_images():
    from types import SimpleNamespace

    from examaru.web.common import format_question_text

    imgs = [SimpleNamespace(file_name=f"{n}.png") for n in "abc"]
    out = format_question_text("Exhibit: [sampleXML/x-1.png] Table: [sampleXML/x-2.png] Which?", imgs)
    assert out.index("/media/a.png") < out.index("Table:") < out.index("/media/b.png")
    assert "[Abbildung]" not in out
    assert 'class="q-images"' in out and "/media/c.png" in out  # leftover image follows
    out = format_question_text("A [sampleXML/x-1.png] B [sampleXML/x-2.png]", imgs[:1])
    assert "/media/a.png" in out and out.count("[Abbildung]") == 1


def test_placeholder_urls():
    from examaru.images import placeholder_urls
    text = "Exhibit: [sampleXML/xmlfile-15_4.png] and [sampleXML/xmlfile-16_1.jpg] done"
    assert placeholder_urls(text, "04262") == [
        "https://www.examtopics.com/assets/media/exam-media/04262/0001500004.png",
        "https://www.examtopics.com/assets/media/exam-media/04262/0001600001.jpg",
    ]


def _media_handler(missing=(), page="<html><div class='question-body'>[sampleXML/xmlfile-15_4.png]</div></html>"):
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested.append(url)
        if "/exam-media/" in url or request.url.host == "img.examtopics.com":
            if any(m in url for m in missing):
                return httpx.Response(404)
            return httpx.Response(200, content=PNG + url.encode(), headers={"content-type": "image/png"})
        return httpx.Response(200, text=page)
    return handler, requested


def test_placeholders_become_positioned_images(imported, settings):
    db = imported
    q = db.query(Question).filter_by(number=5).one()
    q.text = "Exhibit [sampleXML/xmlfile-15_4.png] Table [sampleXML/xmlfile-16_1.png] Which?"
    q.exam.media_id = "04262"
    handler, requested = _media_handler(missing=("0001600001",))
    client = make_client(settings, httpx.MockTransport(handler))
    # second placeholder image is missing -> kept as error (retryable), first one stored at position 0
    assert fetch_for_question(db, q, client, settings) == "error"
    db.commit()
    assert [(i.role, i.position) for i in q.images] == [("question", 0)]
    assert q.images[0].source_url.endswith("/04262/0001500004.png")
    handler, _ = _media_handler()
    client = make_client(settings, httpx.MockTransport(handler))
    assert fetch_for_question(db, q, client, settings) == "ok"
    db.commit()
    assert sorted(i.position for i in q.images) == [0, 1]


def test_media_id_detected_from_page_and_missing_media_id(imported, settings):
    db = imported
    q = db.query(Question).filter_by(number=5).one()
    q.text = "Exhibit [sampleXML/xmlfile-15_4.png] Which?"
    assert q.exam.media_id is None
    handler, _ = _media_handler(page="<div class='question-body'>no images</div>")
    client = make_client(settings, httpx.MockTransport(handler))
    assert fetch_for_question(db, q, client, settings) == "error"
    assert "Medien-ID" in q.images_error
    page = ("<div class='question-body'><img src='/assets/media/exam-media/04262/0000100001.png'>"
            "</div>")
    handler, _ = _media_handler(page=page)
    client = make_client(settings, httpx.MockTransport(handler))
    assert fetch_for_question(db, q, client, settings) == "ok"
    assert q.exam.media_id == "04262"
    # placeholder image at position 0, the page image follows
    assert sorted((i.position, i.source_url[-14:]) for i in q.images) == [
        (0, "0001500004.png"), (1, "0000100001.png")]


def test_reopen_placeholder_questions(imported):
    from examaru.images import reopen_placeholder_questions
    db = imported
    qs = db.query(Question).all()
    for q in qs:
        q.images_status = "none"
    qs[0].text += " [sampleXML/xmlfile-2_1.png]"
    db.flush()
    assert reopen_placeholder_questions(db, qs[0].exam_id) == 1
    assert qs[0].images_status is None and qs[1].images_status == "none"


def _cf(email: str, key: int = 0x33) -> str:
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)


def test_extract_emails_cloudflare():
    from examaru.images import extract_emails
    html = (
        "<div class='question-body'><p>A user named "
        f"<a href='/cdn-cgi/l/email-protection' class='__cf_email__' data-cfemail='{_cf('bsmith@fabrikam.com')}'>"
        "[email&#160;protected]</a> and "
        f"<a href='/cdn-cgi/l/email-protection#{_cf('admin@contoso.com')}'>mail</a>"
        f"<span class='correct-answer'><span data-cfemail='{_cf('answer@x.com')}'></span></span>"
        "</p></div>"
        f"<div class='discussion'><span data-cfemail='{_cf('other@x.com')}'></span></div>")
    assert extract_emails(html) == ["bsmith@fabrikam.com", "admin@contoso.com"]


def test_fetch_restores_emails_and_selects_pending(imported, settings):
    db = imported
    q = db.query(Question).filter_by(number=5).one()
    q.text = "A user named [email protected] shares a library."
    q.images_status = "none"
    db.commit()
    assert q.id in select_pending(db, None, False, False, None)
    page = (f"<div class='question-body'>A user named <a class='__cf_email__' "
            f"data-cfemail='{_cf('bsmith@fabrikam.com')}'>[email protected]</a></div>")
    handler, _ = _media_handler(page=page)
    client = make_client(settings, httpx.MockTransport(handler))
    fetch_for_question(db, q, client, settings)
    db.commit()
    assert q.emails == ["bsmith@fabrikam.com"]
    assert q.display_text == "A user named bsmith@fabrikam.com shares a library."
    assert q.text.startswith("A user named [email protected]")  # stored text untouched
    q.images_status = "none"
    db.commit()
    assert q.id not in select_pending(db, None, False, False, None)
