from examaru.models import AnswerOverride, Exam, Question


def make_question(db, **kw):
    exam = db.query(Exam).filter_by(code="SC-300").one_or_none() or Exam(code="SC-300", vendor="microsoft")
    defaults = dict(
        url="https://example.org/q1", text="Q?", options={"A": "a", "B": "b"},
        kind="single", choose_count=1, community_answer="A", content_hash="x",
    )
    defaults.update(kw)
    q = Question(exam=exam, **defaults)
    db.add(q)
    db.commit()
    return q


def test_effective_answer_prefers_override(db):
    q = make_question(db)
    assert q.effective_answer == "A"
    assert q.answer_source == "community"
    q.override = AnswerOverride(answer="B", note="docs say B")
    db.commit()
    assert q.effective_answer == "B"
    assert q.answer_source == "override"


def test_override_turns_unanswerable_question_gradeable(db):
    q = make_question(db, kind="flashcard", community_answer=None, choose_count=2,
                      options={"A": "a", "B": "b", "C": "c"})
    assert q.effective_kind == "flashcard"
    q.override = AnswerOverride(answer="AC")
    assert q.effective_kind == "multi"
    assert q.required_count == 2


def test_exam_label(db):
    assert Exam(code="SC-300", vendor="microsoft").label == "Microsoft SC-300"
    assert Exam(code="X").label == "X"
