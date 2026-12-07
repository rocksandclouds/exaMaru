import copy
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from examaru.importer import ImportFailed, import_questions
from examaru.models import AnswerOverride, CardState, Exam, Question, User

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"


def records():
    return json.loads(FIXTURE.read_text())


def run(db, recs, filename="SC-300 questions.json", **kw):
    imp = import_questions(db, json.dumps(recs), filename=filename, source="cli", **kw)
    db.commit()
    return imp


def q_by_number(db, number):
    return db.scalar(select(Question).where(Question.number == number))


def test_first_import_creates_exam_and_questions(db):
    imp = run(db, records())
    assert (imp.count_new, imp.count_changed, imp.count_unchanged, imp.count_errors) == (3, 0, 0, 0)
    exam = db.scalar(select(Exam))
    assert exam.code == "SC-300"
    assert exam.vendor == "microsoft"
    q2 = q_by_number(db, 2)
    assert q2.community_answer == "AD"
    assert q2.kind == "multi"
    assert q2.discussion[0]["upvotes"] == 6


def test_reimport_is_idempotent(db):
    run(db, records())
    imp = run(db, records())
    assert (imp.count_new, imp.count_changed, imp.count_unchanged, imp.count_archived) == (0, 0, 3, 0)
    assert db.query(Question).count() == 3


def test_discussion_update_is_not_a_change_but_is_stored(db):
    run(db, records())
    recs = records()
    recs[0]["discussion"].append("Selected Answer: B fresh comment upvoted 9 times")
    recs[0]["vote_counts"] = {"A": 4, "B": 7}
    imp = run(db, recs)
    assert imp.count_changed == 0
    q1 = q_by_number(db, 1)
    assert q1.discussion[-1]["text"] == "fresh comment"
    assert q1.vote_counts == {"A": 4, "B": 7}


def test_changed_text_is_reported(db):
    run(db, records())
    recs = records()
    recs[0]["question"] = recs[0]["question"].replace("Users", "Guests")
    imp = run(db, recs)
    assert imp.count_changed == 1
    assert imp.details["changed"] == [recs[0]["url"]]
    assert q_by_number(db, 1).text.startswith("Guests")


def test_missing_questions_are_archived_and_reactivated_with_learning_state(db):
    run(db, records())
    user = User(username="u", password_hash="x")
    db.add(user)
    db.flush()
    q3 = q_by_number(db, 5)
    db.add(CardState(user_id=user.id, question_id=q3.id, box=4))
    db.commit()

    imp = run(db, records()[:2])
    assert imp.count_archived == 1
    db.refresh(q3)
    assert q3.is_archived and q3.archived_at is not None

    imp = run(db, records())
    assert imp.count_reactivated == 1
    db.refresh(q3)
    assert not q3.is_archived
    assert db.get(CardState, (user.id, q3.id)).box == 4


def test_partial_import_never_archives(db):
    run(db, records())
    imp = run(db, records()[:1], filename="whatever.json", is_partial=True)
    assert imp.is_partial
    assert imp.count_archived == 0
    assert db.query(Question).filter_by(is_archived=True).count() == 0


def test_partial_detected_from_filename(db):
    run(db, records())
    imp = run(db, records()[:1], filename="SC-300 partial questions.json")
    assert imp.is_partial and imp.count_archived == 0


def test_file_with_only_errors_does_not_archive(db):
    run(db, records())
    imp = run(db, [{"url": "x"}], exam_code="SC-300")
    assert imp.count_errors == 1
    assert imp.count_archived == 0


def test_errors_are_reported_and_url_of_broken_record_not_archived(db):
    run(db, records())
    recs = records()
    recs[2] = {"url": recs[2]["url"], "question": ""}  # broken but present
    recs.append("garbage")
    imp = run(db, recs)
    assert imp.count_errors == 2
    assert imp.count_archived == 0
    assert {e["index"] for e in imp.details["errors"]} == {2, 3}


def test_duplicate_url_in_file(db):
    recs = records()
    recs.append(copy.deepcopy(recs[0]))
    imp = run(db, recs)
    assert imp.count_new == 3
    assert imp.count_errors == 1
    assert "doppelt" in imp.details["errors"][0]["error"]


def test_questions_of_other_exam_are_rejected(db):
    recs = records()
    recs[0]["question_no"] = "Exam AZ-104 topic 1 question 1 discussion"
    imp = run(db, recs)
    assert imp.count_new == 2
    assert imp.count_errors == 1


def test_explicit_exam_code_and_filename_fallback(db):
    recs = [{k: v for k, v in r.items() if k != "question_no"} for r in records()]
    for r in recs:  # URL without exam slug -> no code from data
        r["url"] = r["url"].replace("exam-sc-300-", "")
    imp = run(db, recs, filename="AZ-900 questions.json")
    assert db.get(Exam, imp.exam_id).code == "AZ-900"
    imp = run(db, recs, filename="x.json", exam_code="az-900")
    assert imp.exam_id == db.scalar(select(Exam).where(Exam.code == "AZ-900")).id


def test_no_exam_determinable(db):
    with pytest.raises(ImportFailed):
        import_questions(db, json.dumps([{"url": "u"}]), filename="")


def test_invalid_json(db):
    with pytest.raises(ImportFailed):
        import_questions(db, b"{oops", filename="SC-300 questions.json")


# ---------------------------------------------------------------- override protection


def add_override(db, question, answer="A", note="checked docs"):
    question.override = AnswerOverride(answer=answer, note=note)
    db.commit()


def test_reimport_never_touches_override(db):
    run(db, records())
    q1 = q_by_number(db, 1)
    add_override(db, q1, "A")
    run(db, records())
    db.refresh(q1)
    assert q1.override.answer == "A"
    assert q1.override.note == "checked docs"
    assert q1.effective_answer == "A"
    assert not q1.needs_review


def test_changed_community_answer_flags_override_for_review(db):
    run(db, records())
    q1 = q_by_number(db, 1)
    add_override(db, q1, "A")
    recs = records()
    recs[0]["vote_counts"] = {"A": 9, "B": 6}
    imp = run(db, recs)
    db.refresh(q1)
    assert q1.needs_review
    assert "B → A" in q1.review_reason
    assert q1.override.answer == "A"
    assert q1.community_answer == "A"
    assert imp.count_needs_review == 1


def test_changed_text_flags_override_for_review(db):
    run(db, records())
    q2 = q_by_number(db, 2)
    add_override(db, q2, "AB")
    recs = records()
    recs[1]["question"] = "Reworded? (Choose two.) " + recs[1]["question"]
    run(db, recs)
    db.refresh(q2)
    assert q2.needs_review
    assert "Fragetext" in q2.review_reason


def test_changes_without_override_do_not_flag_review(db):
    run(db, records())
    recs = records()
    recs[0]["vote_counts"] = {"A": 9, "B": 6}
    run(db, recs)
    assert not q_by_number(db, 1).needs_review
