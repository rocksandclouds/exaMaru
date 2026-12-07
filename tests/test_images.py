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
