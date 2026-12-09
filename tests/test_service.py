from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from examaru import service
from examaru.auth import create_user
from examaru.config import Settings
from examaru.importer import import_questions
from examaru.models import (
    AnswerOverride,
    CardState,
    Exam,
    Import,
    Question,
    QuestionImage,
    RoundAnswer,
    StudyRound,
    UserExamProgress,
)
from examaru.study import current_item, mark_known, start_round, submit_answer

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"


def _other_exam_json() -> str:
    data = FIXTURE.read_text().replace("sc-300", "ms-102").replace("SC-300", "MS-102")
    return data


@pytest.fixture
def setup(db, tmp_path):
    settings = Settings(data_dir=tmp_path)
    import_questions(db, FIXTURE.read_text(), filename="SC-300 questions.json")
    import_questions(db, _other_exam_json(), filename="MS-102 questions.json")
    alice = create_user(db, "alice", "alicepass1")
    bob = create_user(db, "bob", "bobpass123")
    sc300 = db.query(Exam).filter_by(code="SC-300").one()
    ms102 = db.query(Exam).filter_by(code="MS-102").one()
    for user in (alice, bob):
        for exam in (sc300, ms102):
            rnd = start_round(db, user.id, exam.id, "sequential", 3, settings)
            q = db.get(Question, current_item(rnd)["qid"])
            submit_answer(db, rnd, q, "A", settings)
            rnd.position = 1
            q2 = db.get(Question, current_item(rnd)["qid"])
            mark_known(db, rnd, q2, settings)
    # an override and images (one file shared by both exams, one only SC-300)
    sc_q = db.query(Question).filter_by(exam_id=sc300.id).first()
    ms_q = db.query(Question).filter_by(exam_id=ms102.id).first()
    db.add(AnswerOverride(question_id=sc_q.id, answer="A"))
    settings.media_dir.mkdir(parents=True)
    for name in ("a" * 40 + ".png", "b" * 40 + ".png"):
        (settings.media_dir / name).write_bytes(b"png")
    sc_q.images_status = "ok"
    db.add_all([
        QuestionImage(question_id=sc_q.id, role="question", position=0, source_url="x",
                      file_name="a" * 40 + ".png"),
        QuestionImage(question_id=sc_q.id, role="answer", position=0, source_url="y",
                      file_name="b" * 40 + ".png"),
        QuestionImage(question_id=ms_q.id, role="question", position=0, source_url="x",
                      file_name="a" * 40 + ".png"),
    ])
    db.commit()
    return db, settings, alice, bob, sc300, ms102


def test_delete_exam(setup):
    db, settings, alice, bob, sc300, ms102 = setup
    sc_id, ms_id = sc300.id, ms102.id
    counts = service.exam_counts(db, sc_id)
    assert counts["questions"] == 3 and counts["overrides"] == 1 and counts["images"] == 2
    assert counts["rounds"] == 2 and counts["imports"] == 1 and counts["card_states"] == 4
    result = service.delete_exam(db, sc_id, settings)
    db.commit()
    assert result["files"] == 1  # b… only used by SC-300, a… still used by MS-102
    assert not (settings.media_dir / ("b" * 40 + ".png")).exists()
    assert (settings.media_dir / ("a" * 40 + ".png")).exists()
    assert db.query(Exam).filter_by(code="SC-300").count() == 0
    assert db.query(Question).filter_by(exam_id=sc_id).count() == 0
    assert db.query(AnswerOverride).count() == 0
    assert db.query(StudyRound).filter_by(exam_id=sc_id).count() == 0
    assert db.query(UserExamProgress).filter_by(exam_id=sc_id).count() == 0
    assert db.query(Import).count() == 1
    # the other exam is untouched
    assert db.query(Question).filter_by(exam_id=ms_id).count() == 3
    assert db.query(StudyRound).filter_by(exam_id=ms_id).count() == 2


def test_delete_images(setup):
    db, settings, *_rest, sc300, ms102 = setup
    assert service.image_counts(db, sc300.id) == {"images": 2, "checked": 1}
    result = service.delete_images(db, sc300.id, settings)
    db.commit()
    assert result["files"] == 1
    assert db.query(QuestionImage).count() == 1
    assert db.query(Question).filter(Question.exam_id == sc300.id,
                                     Question.images_status.is_not(None)).count() == 0
    service.delete_images(db, None, settings)
    db.commit()
    assert db.query(QuestionImage).count() == 0
    assert list(settings.media_dir.iterdir()) == []


def test_delete_progress_for_one_exam_and_all(setup):
    db, settings, alice, bob, sc300, ms102 = setup
    counts = service.progress_counts(db, alice.id, sc300.id)
    assert counts == {"card_states": 2, "hidden": 1, "rounds": 1, "answers": 2}
    service.delete_progress(db, alice.id, sc300.id)
    db.commit()
    sc_qids = [q.id for q in db.query(Question).filter_by(exam_id=sc300.id)]
    assert db.query(CardState).filter(CardState.user_id == alice.id,
                                      CardState.question_id.in_(sc_qids)).count() == 0
    assert db.query(CardState).filter_by(user_id=alice.id).count() == 2  # MS-102 kept
    assert db.query(UserExamProgress).filter_by(user_id=alice.id).count() == 1
    assert db.query(CardState).filter_by(user_id=bob.id).count() == 4  # other user kept
    service.delete_progress(db, alice.id, None)
    db.commit()
    for model in (CardState, StudyRound, RoundAnswer, UserExamProgress):
        assert db.query(model).filter_by(user_id=alice.id).count() == 0
    assert db.query(StudyRound).filter_by(user_id=bob.id).count() == 2


def test_service_web_flow_requires_confirmation(setup):
    from examaru.web.app import app

    db, settings, alice, bob, sc300, ms102 = setup
    sc_id, bob_id = sc300.id, bob.id
    create_user(db, "admin", "adminpass1", is_admin=True)
    db.commit()
    client = TestClient(app)
    client.post("/login", data={"username": "admin", "password": "adminpass1", "next": "/"})
    assert "Lernfortschritt eines Benutzers löschen" in client.get("/admin/service").text
    page = client.get(f"/admin/service/confirm?action=exam&exam_id={sc_id}&user_id=").text
    assert "Microsoft SC-300" in page and "<code>SC-300</code>" in page
    # wrong confirmation: nothing happens
    r = client.post("/admin/service/run", data={"action": "exam", "exam_id": str(sc_id),
                                                "user_id": "", "confirm": "MS-102"},
                    follow_redirects=False)
    assert r.status_code == 303 and "confirm" in r.headers["location"]
    db.expire_all()
    assert db.get(Exam, sc_id) is not None
    client.post("/admin/service/run", data={"action": "progress", "exam_id": "",
                                            "user_id": str(bob_id), "confirm": "bob"})
    db.expire_all()
    assert db.query(CardState).filter_by(user_id=bob_id).count() == 0
    client.post("/admin/service/run", data={"action": "exam", "exam_id": str(sc_id),
                                            "user_id": "", "confirm": "sc-300"})
    db.expire_all()
    assert db.get(Exam, sc_id) is None
    # learners have no access
    learner = TestClient(app)
    learner.post("/login", data={"username": "alice", "password": "alicepass1", "next": "/"})
    assert learner.get("/admin/service", follow_redirects=False).status_code in (303, 403)
