import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from examaru.auth import create_user
from examaru.models import AnswerOverride, CardState, Question, StudyRound

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"


@pytest.fixture
def client(db):
    from examaru.web.app import app

    create_user(db, "admin", "adminpass1", is_admin=True)
    create_user(db, "learner", "learnpass1")
    db.commit()
    return TestClient(app)


def login(client, name="admin", pw="adminpass1"):
    r = client.post("/login", data={"username": name, "password": pw, "next": "/"},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    return client


def upload(client, content=None, filename="SC-300 questions.json", **form):
    content = content if content is not None else FIXTURE.read_bytes()
    return client.post("/admin/imports", files={"file": (filename, content, "application/json")},
                       data=form, follow_redirects=False)


def test_requires_login(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    r = client.get("/stats", follow_redirects=False)
    assert r.headers["location"] == "/login?next=/stats"
    assert client.get("/login").status_code == 200


def test_wrong_password(client):
    r = client.post("/login", data={"username": "admin", "password": "nope"})
    assert r.status_code == 401
    assert "falsch" in r.text


def test_cross_site_post_rejected(client):
    login(client)
    r = client.post("/logout", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/logout", headers={"origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 303


def test_admin_only(client):
    login(client, "learner", "learnpass1")
    assert client.get("/admin/questions").status_code == 403
    assert upload(client).status_code == 403


def test_upload_and_report(client, db):
    login(client)
    r = upload(client)
    assert r.status_code == 303
    report = client.get(r.headers["location"])
    assert "Importbericht" in report.text
    assert db.query(Question).count() == 3
    r = upload(client, b"not json")
    assert r.status_code == 303
    assert "fehlgeschlagen" in client.get("/admin/imports").text


def test_admin_question_list_filters_and_override(client, db):
    login(client)
    upload(client)
    q = db.query(Question).filter_by(number=1).one()
    assert "Users cannot reset" in client.get("/admin/questions").text
    assert client.get("/admin/questions?f=override").text.count("qrow") == 0
    r = client.post(f"/admin/questions/{q.id}/override",
                    data={"opt": ["A"], "note": "Microsoft Docs", "back": ""}, follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert q.override.answer == "A" and q.override.note == "Microsoft Docs"
    assert client.get("/admin/questions?f=override").text.count("qrow") == 1
    detail = client.get(f"/admin/questions/{q.id}")
    assert "Quelle: Korrektur" in detail.text
    client.post(f"/admin/questions/{q.id}/override/delete", data={"back": ""})
    db.expire_all()
    assert db.get(Question, q.id).override is None


def test_needs_review_flow(client, db):
    login(client)
    upload(client)
    q = db.query(Question).filter_by(number=1).one()
    q.override = AnswerOverride(answer="A")
    db.commit()
    recs = json.loads(FIXTURE.read_text())
    recs[0]["vote_counts"] = {"A": 1, "B": 0}
    upload(client, json.dumps(recs).encode())
    assert "zu prüfen" in client.get("/admin/questions?f=review").text
    client.post(f"/admin/questions/{q.id}/reviewed", data={"back": ""})
    db.expire_all()
    assert not db.get(Question, q.id).needs_review


def _form_value(html, name):
    m = re.search(rf'name="{name}" value="([^"]+)"', html)
    return m.group(1) if m else None


def test_full_study_round(client, db):
    login(client)
    upload(client)
    exam_id = db.query(Question).first().exam_id
    assert "Neue Runde" in client.get("/").text
    r = client.post("/study/start", data={"exam_id": exam_id, "mode": "sequential", "size": 3},
                    follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/study/{rid}").text
    assert "Users cannot reset" in page and 'data-letter="A"' in page
    qid = _form_value(page, "qid")
    page = client.post(f"/study/{rid}/answer", data={"qid": qid, "opt": "A"}).text
    assert "Leider falsch" in page and "Richtige Antwort" in page
    assert "Konsens 60 %" in page
    # double "next" must advance only once
    client.post(f"/study/{rid}/next", data={"pos": 0})
    page = client.post(f"/study/{rid}/next", data={"pos": 0}).text
    assert "Wähle 2" in page
    qid = _form_value(page, "qid")
    page = client.post(f"/study/{rid}/answer", data={"qid": qid, "opt": ["A", "D"]}).text
    assert "Richtig!" in page
    client.post(f"/study/{rid}/next", data={"pos": 1})
    page = client.get(f"/study/{rid}").text
    assert "Antwort zeigen" in page  # hotspot flashcard
    page = client.get(f"/study/{rid}?reveal=1").text
    assert "Gewusst" in page and "A2,B1,C3,D4" in page
    qid = _form_value(page, "qid")
    client.post(f"/study/{rid}/self", data={"qid": qid, "knew": 1})
    client.post(f"/study/{rid}/next", data={"pos": 2})
    page = client.get(f"/study/{rid}").text
    # wrong answer of question 1 is repeated in the same round
    assert "Wiederholung" in page
    qid = _form_value(page, "qid")
    page = client.post(f"/study/{rid}/known", data={"qid": qid}).text
    assert "Runde beendet" in page
    assert db.query(CardState).filter_by(hidden=True).count() == 1
    assert "Ausgeblendete Fragen" in client.get("/hidden").text
    client.post("/hidden/unhide-all", data={"exam_id": ""})
    db.expire_all()
    assert db.query(CardState).filter_by(hidden=True).count() == 0
    stats = client.get(f"/stats?exam={exam_id}").text
    assert "Trefferquote" in stats


def test_other_users_round_is_not_accessible(client, db):
    login(client)
    upload(client)
    exam_id = db.query(Question).first().exam_id
    client.post("/study/start", data={"exam_id": exam_id, "mode": "leitner", "size": 5})
    rid = db.query(StudyRound).one().id
    other = TestClient(client.app)
    login(other, "learner", "learnpass1")
    assert other.get(f"/study/{rid}").status_code == 404


def test_admin_users_and_password(client, db):
    login(client)
    client.post("/admin/users", data={"username": "neo", "password": "matrix123"})
    assert "neo" in client.get("/admin/users").text
    r = client.post("/account/password", data={"current": "adminpass1", "new": "newpass123",
                                               "repeat": "newpass123"})
    assert "Passwort geändert" in r.text
    client.post("/logout")
    login(client, "admin", "newpass123")


def test_images_page(client, db):
    login(client)
    upload(client)
    q = db.query(Question).filter_by(number=1).one()
    q.text += " Shared by [email protected]."
    db.commit()
    page = client.get("/admin/images").text
    assert "Daten nachladen" in page and "E-Mail-Adressen" in page
    # one question with a hidden address, not tried yet
    assert re.search(r'<td class="num">1</td><td class="num">0</td><td class="num">0</td></tr>', page)


def test_healthz(client):
    assert client.get("/healthz").json()["status"] == "ok"


def test_admin_exam_media_id_reopens_placeholder_questions(client, db):
    from examaru.models import Exam
    login(client)
    upload(client)
    exam = db.query(Exam).one()
    q = db.query(Question).filter_by(number=1).one()
    q.text += " [sampleXML/xmlfile-15_4.png]"
    q.images_status = "none"
    db.commit()
    r = client.post(f"/admin/exams/{exam.id}", data={"name": "", "media_id": "abc"},
                    follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    assert db.get(Exam, exam.id).media_id is None
    client.post(f"/admin/exams/{exam.id}", data={"name": "", "media_id": "04262"})
    db.expire_all()
    assert db.get(Exam, exam.id).media_id == "04262"
    assert db.get(Question, q.id).images_status is None
    assert 'value="04262"' in client.get("/admin/imports").text


def test_scrape_page_and_validation(client, monkeypatch):
    from examaru import scrape

    login(client)
    page = client.get("/admin/scrape").text
    assert "Prüfung von ExamTopics scrapen" in page and 'href="/admin/scrape"' in page
    monkeypatch.setattr(scrape, "scraper_available", lambda: True)
    r = client.post("/admin/scrape/start", data={"provider": "microsoft", "exam": "../x"},
                    follow_redirects=True)
    assert "Ungültige Angabe" in r.text and not scrape.job.running
    assert client.get("/admin/scrape/log").status_code == 200
    login(client, "learner", "learnpass1")
    assert client.get("/admin/scrape", follow_redirects=False).status_code in (303, 403)


def test_import_local_file_and_clear_cache(client, tmp_path, monkeypatch):
    from examaru import scrape
    from examaru.config import Settings

    settings = Settings(data_dir=tmp_path)
    monkeypatch.setattr(scrape, "get_settings", lambda: settings)
    dirs = scrape.scraper_dirs(settings)
    dirs["out"].mkdir(parents=True)
    dirs["cache"].mkdir(parents=True)
    (dirs["out"] / "SC-300 questions.json").write_bytes(FIXTURE.read_bytes())
    (dirs["cache"] / "a.html").write_text("x")
    login(client)
    assert "SC-300 questions.json" in client.get("/admin/imports").text
    r = client.post("/admin/imports/local", data={"name": "SC-300 questions.json"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/admin/imports/")
    r = client.post("/admin/imports/local", data={"name": "../etc.json"}, follow_redirects=True)
    assert "Ungültiger Dateiname" in r.text
    assert "1 Seiten" in client.get("/admin/service").text
    assert "CACHE" in client.get("/admin/service/confirm?action=cache").text
    r = client.post("/admin/service/run", data={"action": "cache", "confirm": "cache"},
                    follow_redirects=True)
    assert "Scraper-Cache geleert" in r.text and not (dirs["cache"] / "a.html").exists()
    assert "Zwischengespeicherte" not in client.get("/admin/scrape").text


def test_shuffled_round_shows_original_letters(client, db):
    login(client)
    upload(client)
    exam_id = db.query(Question).first().exam_id
    assert "Antworten mischen" in client.get("/").text
    r = client.post("/study/start", data={"exam_id": exam_id, "mode": "sequential", "size": 3,
                                          "shuffle_options": "1", "shuffle_questions": "1"},
                    follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    rnd = db.get(StudyRound, rid)
    assert rnd.shuffle_options and rnd.shuffle_questions
    page = client.get(f"/study/{rid}").text
    while "Antwort zeigen" in page:  # skip flashcards
        client.post(f"/study/{rid}/known", data={"qid": _form_value(page, "qid")})
        page = client.get(f"/study/{rid}").text
    qid = _form_value(page, "qid")
    question = db.get(Question, int(qid))
    page = client.post(f"/study/{rid}/answer", data={"qid": qid, "opt": question.effective_answer[0]}).text
    assert "Richtige Antwort" in page
    if 'class="orig"' in page:  # order actually changed
        assert "für die Diskussion" in page
    assert 'checked' in client.get("/").text  # switches remembered


def test_all_exams_filter_with_empty_value(client):
    login(client)
    for url in ("/admin/questions?exam=&f=all&q=", "/hidden?exam=", "/stats?exam=",
                "/clarify?exam=&status=open"):
        assert client.get(url).status_code == 200, url


def test_look_back_and_hide_previous_question(client, db):
    login(client)
    upload(client)
    exam_id = db.query(Question).first().exam_id
    r = client.post("/study/start", data={"exam_id": exam_id, "mode": "sequential", "size": 3},
                    follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/study/{rid}").text
    assert "Vorherige Frage" not in page
    # not answered yet -> no look back
    assert client.get(f"/study/{rid}/review/0", follow_redirects=False).status_code == 303
    qid = _form_value(page, "qid")
    client.post(f"/study/{rid}/answer", data={"qid": qid, "opt": "A"})  # wrong -> repeat
    page = client.post(f"/study/{rid}/next", data={"pos": 0}).text
    assert f"/study/{rid}/review/0" in page and "Vorherige Frage" in page
    page = client.get(f"/study/{rid}/review/0").text
    assert "Rückblick" in page and "Leider falsch" in page and "deine Wahl" in page
    page = client.post(f"/study/{rid}/review/0/hide", data={"hidden": 1}).text
    assert "ausgeblendet" in page and "Wieder einblenden" in page
    db.expire_all()
    state = db.get(CardState, (db.query(CardState).first().user_id, int(qid)))
    assert state.hidden
    rnd = db.get(StudyRound, rid)
    assert [i["qid"] for i in rnd.queue].count(int(qid)) == 1  # repeat dropped
    # undo
    client.post(f"/study/{rid}/review/0/hide", data={"hidden": 0})
    db.expire_all()
    assert not db.get(CardState, (state.user_id, int(qid))).hidden
    # the current question is unchanged and still answerable
    assert "Wähle 2" in client.get(f"/study/{rid}").text
    # ended round: last question can be looked at from the summary
    page = client.post(f"/study/{rid}/end").text
    assert "Runde beendet" in page and f"/study/{rid}/review/0" in page

DD_RECORD = {
    "url": "https://www.examtopics.com/discussions/microsoft/view/9-exam-sc-300-topic-2-question-73-discussion/",
    "question_no": "Exam SC-300 topic 2 question 73 discussion",
    "question": ("DRAG DROP You need to prevent users from accessing https://contoso.com. Which three "
                 "actions should you perform in sequence? To answer, move the appropriate actions "
                 "from the list of actions to the answer area and arrange them in the correct order."),
    "options": {},
    "discussion": [
        "1) Create a remote network 2) Configure a security profile 3) Create a web content "
        "filtering policy upvoted 5 times Submit Cancel",
        "answer is correct upvoted 4 times Submit Cancel",
    ],
    "vote_counts": {}, "most_voted": "", "community_answer": "Not available",
}


def test_drag_drop_setup_and_study(client, db):
    login(client)
    upload(client, json.dumps([DD_RECORD]).encode(), filename="SC-300 dd.json")
    q = db.query(Question).one()
    assert q.effective_kind == "flashcard"
    listing = client.get("/clarify?status=dd_open").text
    assert "Drag &amp; Drop (1)" in listing and f"/clarify/{q.id}/ordering" in listing
    page = client.get(f"/clarify/{q.id}/ordering").text
    assert "1 | Create a remote network" in page and "Vorbelegt: Reihenfolge aus der Diskussion" in page
    r = client.post(f"/clarify/{q.id}/ordering", data={"spec": "1 | x\n1 | y"}, follow_redirects=False)
    assert "/ordering" in r.headers["location"]
    spec = ("1 | Create a remote network\n2 | Configure a security profile\n"
            "3 | Create a web content filtering policy\n- | Enable traffic forwarding")
    r = client.post(f"/clarify/{q.id}/ordering", data={"spec": spec, "status": "dd_open"},
                    follow_redirects=False)
    assert r.status_code == 303
    db.expire_all()
    q = db.get(Question, q.id)
    assert q.effective_kind == "ordering" and q.effective_answer == "ABC"
    assert q.override.items["D"] == "Enable traffic forwarding"
    assert "Drag &amp; Drop eingerichtet (1)" in client.get("/clarify?status=dd_done").text
    assert "Drag &amp; Drop bearbeiten" in client.get(f"/admin/questions/{q.id}").text

    def start():
        r = client.post("/study/start", data={"exam_id": q.exam_id, "mode": "sequential", "size": 5},
                        follow_redirects=False)
        return int(r.headers["location"].rsplit("/", 1)[1])

    rid = start()
    page = client.get(f"/study/{rid}").text
    assert 'class="dd-item"' in page and page.count('data-letter="') == 4
    assert "Antwortbereich (3 Schritte)" in page
    page = client.post(f"/study/{rid}/answer", data={"qid": q.id, "opt": ["A", "C", "B"]}).text
    assert "Leider falsch" in page and "Richtige Reihenfolge" in page and "Nicht benötigt" in page
    client.post(f"/study/{rid}/end")
    page = client.get(f"/study/{rid}/review/0").text
    assert "Rückblick" in page and "Deine Reihenfolge" in page and "Nicht benötigt" in page
    rid = start()
    page = client.post(f"/study/{rid}/answer", data={"qid": q.id, "opt": ["A", "B", "C"]}).text
    assert "Richtige Reihenfolge!" in page
    # A normal correction replaces the set-up.
    client.post(f"/admin/questions/{q.id}/override", data={"answer_text": "frei", "back": ""})
    db.expire_all()
    assert db.get(Question, q.id).effective_kind == "flashcard"


def test_flashcard_typed_answer(client, db):
    from examaru.models import RoundAnswer

    login(client)
    upload(client)
    exam_id = db.query(Question).first().exam_id
    r = client.post("/study/start", data={"exam_id": exam_id, "mode": "new", "size": 3},
                    follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    page = client.get(f"/study/{rid}").text
    while "Antwort zeigen" not in page:
        client.post(f"/study/{rid}/known", data={"qid": _form_value(page, "qid")})
        page = client.get(f"/study/{rid}").text
    assert 'name="mine"' in page
    page = client.get(f"/study/{rid}", params={"reveal": 1, "mine": "A2 B1\n<C3>"}).text
    assert "Deine Antwort" in page and "&lt;C3&gt;" in page
    qid = _form_value(page, "qid")
    page = client.post(f"/study/{rid}/self", data={"qid": qid, "knew": 0, "mine": "A2 B1\n<C3>"}).text
    assert "Deine Antwort" in page
    ans = db.query(RoundAnswer).filter_by(question_id=int(qid)).one()
    assert ans.typed == "A2 B1\n<C3>" and ans.correct is False
    client.post(f"/study/{rid}/end")
    page = client.get(f"/study/{rid}/review/{ans.position}").text
    assert "Rückblick" in page and "&lt;C3&gt;" in page and "Nicht gewusst" in page


def test_drag_drop_suggestions_merged_and_applied(client, db):
    rec = dict(DD_RECORD)
    rec["discussion"] = [
        "1) Create a remote network 2) Configure a security profile 3) Create a web content "
        "filtering policy upvoted 5 times",
        "1. Configure a security profile 2. Create a remote network 3. Create a web content "
        "filtering policy upvoted 1 times",
    ]
    login(client)
    upload(client, json.dumps([rec]).encode(), filename="SC-300 dd.json")
    q = db.query(Question).one()

    def spec(html):
        return re.search(r'name="spec"[^>]*>(.*?)</textarea>', html, re.S).group(1)

    page = client.get(f"/clarify/{q.id}/ordering?status=dd_open").text
    assert spec(page).startswith("1 | Create a remote network")
    assert "aktuell im Feld" in page and "use=d1" in page and "use=d0" not in page
    page = client.get(f"/clarify/{q.id}/ordering?status=dd_open&use=d1").text
    assert spec(page).startswith("1 | Configure a security profile")
    assert "use=d0" in page


def test_static_assets_versioned_by_content(client):
    from examaru.web.common import templates

    login(client)
    page = client.get("/").text
    v = templates.env.globals["asset_version"]
    assert f"/static/app.css?v={v}" in page and f"/static/app.js?v={v}" in page
    assert v != templates.env.globals["version"]
