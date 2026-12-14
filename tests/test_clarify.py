import json

import pytest

from examaru import clarify
from examaru.auth import create_user
from examaru.importer import import_questions
from examaru.models import Question


def rec(i, votes, community="A. yes", options=None):
    return {
        "url": f"https://www.examtopics.com/discussions/microsoft/view/{i}-exam-sc-300-topic-1-question-{i}-discussion/",
        "question_no": f"Exam SC-300 topic 1 question {i} discussion",
        "question": f"Question {i}? Show Suggested Answer",
        "options": options if options is not None else {"A": "yes", "B": "no", "C": "maybe"},
        "discussion": [], "vote_counts": votes, "most_voted": None,
        "community_answer": community,
    }


@pytest.fixture
def questions(db):
    records = [
        rec(1, {"A": 9, "B": 1}),            # clear (90 %)
        rec(2, {"A": 5, "B": 5}),            # disputed (50 %)
        rec(3, {"B": 4, "C": 3}),            # disputed (57 %)
        rec(4, {}, community=None),          # no answer at all
        rec(5, {}, community=None, options={}),  # hotspot flashcard: not listed
    ]
    import_questions(db, json.dumps(records), filename="SC-300 questions.json")
    db.commit()
    return {q.number: q for q in db.query(Question)}


def test_lists_and_counts(db, questions):
    assert [q.number for q in clarify.list_questions(db, "open", 0.6)] == [2, 3, 4]
    assert clarify.counts(db, 0.6) == {"open": 3, "done": 0, "review": 0, "dd_open": 0, "dd_done": 0}
    clarify.save_override(questions[2], "b", "", "Doku sagt B", None)
    db.commit()
    assert clarify.counts(db, 0.6) == {"open": 2, "done": 1, "review": 0, "dd_open": 0, "dd_done": 0}
    assert questions[2].effective_answer == "B" and questions[2].override.note == "Doku sagt B"
    questions[2].needs_review = True
    db.commit()
    assert clarify.counts(db, 0.6)["review"] == 1 and clarify.counts(db, 0.6)["done"] == 0


def test_next_and_reason(db, questions):
    assert clarify.next_id(db, questions[2], "open", 0.6) == questions[3].id
    assert clarify.next_id(db, questions[4], "open", 0.6) == questions[2].id  # wraps
    clarify.save_override(questions[3], "C", "", "", None)
    db.commit()
    assert clarify.next_id(db, questions[3], "open", 0.6) == questions[4].id  # left the list
    assert clarify.reason(questions[4], 0.6) == "keine Antwort ermittelbar"
    assert clarify.reason(questions[2], 0.6) == "Konsens 50 %"
    with pytest.raises(ValueError):
        clarify.save_override(questions[4], "Z", " ", "", None)


def test_clarify_web_flow(db, questions):
    from fastapi.testclient import TestClient

    from examaru.web.app import app

    create_user(db, "admin", "adminpass1", is_admin=True)
    create_user(db, "learner", "learnpass1")
    db.commit()
    client = TestClient(app)
    client.post("/login", data={"username": "admin", "password": "adminpass1", "next": "/"})
    page = client.get("/clarify").text
    assert "Offen (3)" in page and "Konsens 50 %" in page and 'href="/clarify"' in page
    r = client.get("/clarify/next", follow_redirects=False)
    assert r.headers["location"].startswith(f"/clarify/{questions[2].id}?")
    page = client.get(f"/clarify/{questions[2].id}").text
    assert "1 von 3" in page and "50 %" in page
    r = client.post(f"/clarify/{questions[2].id}", data={"opt": "B", "note": "x", "status": "open",
                                                         "action": "save"}, follow_redirects=False)
    assert r.headers["location"].startswith(f"/clarify/{questions[3].id}?")
    db.expire_all()
    assert db.get(Question, questions[2].id).override.answer == "B"
    r = client.post(f"/clarify/{questions[3].id}", data={"action": "skip", "status": "open"},
                    follow_redirects=False)
    assert r.headers["location"].startswith(f"/clarify/{questions[4].id}?")
    page = client.get("/clarify?status=done").text
    assert "Geklärt (1)" in page and "korrigiert" in page
    client.post(f"/clarify/{questions[2].id}", data={"action": "reset", "status": "done"})
    db.expire_all()
    assert db.get(Question, questions[2].id).override is None
    client.post("/login", data={"username": "learner", "password": "learnpass1", "next": "/"})
    assert client.get("/clarify", follow_redirects=False).status_code in (303, 403)
