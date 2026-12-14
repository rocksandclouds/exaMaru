import json
from pathlib import Path

import pytest
from sqlalchemy import select

from examaru.config import Settings
from examaru.importer import import_questions
from examaru.models import AnswerOverride, CardState, Question, RoundAnswer, User
from examaru.study import (
    StudyError,
    advance,
    can_review,
    current_item,
    hide_answered,
    last_review_position,
    mark_known,
    self_rate,
    start_round,
    submit_answer,
    unhide_all,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"
SETTINGS = Settings(repeat_wrong_after=3, max_repeats_per_round=2)


def make_records(n):
    recs = []
    for i in range(1, n + 1):
        recs.append({
            "url": f"https://www.examtopics.com/discussions/microsoft/view/{i}-exam-sc-300-topic-1-question-{i}-discussion/",
            "question_no": f"Exam SC-300 topic 1 question {i} discussion",
            "question": f"Question {i}? A. yes B. no Show Suggested Answer",
            "options": {"A": "yes", "B": "no"},
            "discussion": [],
            "vote_counts": {"A": 3},
            "most_voted": "A",
            "community_answer": "A. yes",
        })
    return recs


@pytest.fixture
def setup(db):
    user = User(username="u", password_hash="x")
    db.add(user)
    imp = import_questions(db, json.dumps(make_records(10)), filename="SC-300 questions.json")
    db.commit()
    return db, user, imp.exam_id


def q(db, rnd):
    return db.get(Question, current_item(rnd)["qid"])


def test_round_size_and_new_card_ratio(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "leitner", 5, SETTINGS)
    assert len(rnd.queue) == 5  # only new cards available -> filled with new
    assert rnd.round_no == 1


def test_correct_answer_moves_box_up_wrong_back_to_one(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 2, SETTINGS)
    first = q(db, rnd)
    out = submit_answer(db, rnd, first, "a", SETTINGS)
    assert out.correct is True
    assert db.get(CardState, (user.id, first.id)).box == 2
    advance(rnd)
    second = q(db, rnd)
    out = submit_answer(db, rnd, second, "B", SETTINGS)
    assert out.correct is False and out.repeat_queued
    state = db.get(CardState, (user.id, second.id))
    assert (state.box, state.times_wrong) == (1, 1)


def test_wrong_answer_reappears_later_without_changing_box_again(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 6, SETTINGS)
    target = q(db, rnd)
    submit_answer(db, rnd, target, "B", SETTINGS)
    assert [i["qid"] for i in rnd.queue].index(target.id, 1) == 4
    for _ in range(4):
        advance(rnd)
        if current_item(rnd)["qid"] != target.id:
            submit_answer(db, rnd, q(db, rnd), "A", SETTINGS)
    assert current_item(rnd) == {"qid": target.id, "repeat": True}
    submit_answer(db, rnd, target, "A", SETTINGS)
    state = db.get(CardState, (user.id, target.id))
    assert (state.box, state.times_seen, state.times_correct) == (1, 1, 0)


def test_double_answer_rejected(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "new", 3, SETTINGS)
    submit_answer(db, rnd, q(db, rnd), "A", SETTINGS)
    with pytest.raises(StudyError):
        submit_answer(db, rnd, q(db, rnd), "A", SETTINGS)


def test_multi_select_needs_exact_set(db):
    user = User(username="u", password_hash="x")
    db.add(user)
    import_questions(db, FIXTURE.read_text(), filename="SC-300 questions.json")
    db.commit()
    multi = db.scalar(select(Question).where(Question.kind == "multi"))
    rnd = start_round(db, user.id, multi.exam_id, "sequential", 3, SETTINGS)
    while current_item(rnd)["qid"] != multi.id:
        advance(rnd)
    assert submit_answer(db, rnd, multi, "A", SETTINGS).correct is False


def test_override_is_used_for_grading(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 1, SETTINGS)
    question = q(db, rnd)
    question.override = AnswerOverride(answer="B")
    db.flush()
    assert submit_answer(db, rnd, question, "B", SETTINGS).correct is True


def test_flashcard_self_rating(db):
    user = User(username="u", password_hash="x")
    db.add(user)
    import_questions(db, FIXTURE.read_text(), filename="SC-300 questions.json")
    db.commit()
    card = db.scalar(select(Question).where(Question.kind == "flashcard"))
    rnd = start_round(db, user.id, card.exam_id, "sequential", 3, SETTINGS)
    while current_item(rnd)["qid"] != card.id:
        advance(rnd)
    with pytest.raises(StudyError):
        submit_answer(db, rnd, card, "A", SETTINGS)
    self_rate(db, rnd, card, True, SETTINGS)
    assert db.get(CardState, (user.id, card.id)).box == 2


def test_known_hides_question_and_unhide(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 3, SETTINGS)
    target = q(db, rnd)
    mark_known(db, rnd, target, SETTINGS)
    assert rnd.position == 1
    assert db.get(CardState, (user.id, target.id)).hidden
    rnd2 = start_round(db, user.id, exam_id, "leitner", 20, SETTINGS)
    assert target.id not in [i["qid"] for i in rnd2.queue]
    assert len(rnd2.queue) == 9
    assert unhide_all(db, user.id, exam_id) == 1
    db.expire_all()
    assert not db.get(CardState, (user.id, target.id)).hidden


def test_leitner_rounds_respect_intervals(setup):
    db, user, exam_id = setup
    settings = Settings(new_card_ratio=1.0)
    rnd = start_round(db, user.id, exam_id, "leitner", 10, settings)
    # answer all correctly -> box 2 (interval 2 rounds), last_round 1
    while current_item(rnd):
        submit_answer(db, rnd, q(db, rnd), "A", settings)
        advance(rnd)
    assert rnd.finished_at is not None
    # round 2: nothing due -> filled with upcoming cards (all of them)
    rnd2 = start_round(db, user.id, exam_id, "leitner", 3, settings)
    assert rnd2.round_no == 2 and len(rnd2.queue) == 3


def test_wrong_mode_and_empty_mode(setup):
    db, user, exam_id = setup
    with pytest.raises(StudyError):
        start_round(db, user.id, exam_id, "wrong", 5, SETTINGS)
    rnd = start_round(db, user.id, exam_id, "sequential", 2, SETTINGS)
    wrong_q = q(db, rnd)
    submit_answer(db, rnd, wrong_q, "B", SETTINGS)
    rnd = start_round(db, user.id, exam_id, "wrong", 5, SETTINGS)
    assert [i["qid"] for i in rnd.queue] == [wrong_q.id]


def test_sequential_continues_where_it_stopped(setup):
    db, user, exam_id = setup
    r1 = start_round(db, user.id, exam_id, "sequential", 4, SETTINGS)
    r2 = start_round(db, user.id, exam_id, "sequential", 4, SETTINGS)
    numbers = [db.get(Question, i["qid"]).number for i in r1.queue + r2.queue]
    assert numbers == [1, 2, 3, 4, 5, 6, 7, 8]
    assert r1.finished_at is not None  # starting a new round closes the old one


def test_archived_questions_are_not_studied(setup):
    db, user, exam_id = setup
    import_questions(db, json.dumps(make_records(3)), filename="SC-300 questions.json")
    db.flush()
    rnd = start_round(db, user.id, exam_id, "new", 20, SETTINGS)
    assert len(rnd.queue) == 3
    assert db.query(RoundAnswer).count() == 0


def test_shuffle_questions_keeps_selection(setup):
    import random

    db, user, exam_id = setup
    plain = start_round(db, user.id, exam_id, "sequential", 10, SETTINGS)
    expected = [i["qid"] for i in plain.queue]
    mixed = start_round(db, user.id, exam_id, "new", 10, SETTINGS, shuffle_questions=True,
                        shuffle_options=True, rng=random.Random(1))
    order = [i["qid"] for i in mixed.queue]
    assert sorted(order) == sorted(expected) and order != sorted(order)
    assert mixed.shuffle_questions and mixed.shuffle_options


def test_option_order_is_reproducible_and_respects_references():
    from examaru.study import option_order

    letters = list("ABCDE")
    a = option_order(letters, "1:0:5")
    assert a == option_order(letters, "1:0:5") and sorted(a) == letters
    assert any(option_order(letters, f"1:{i}:5") != letters for i in range(5))
    for text in ("All of the above", "Both A and C", "Answer B is wrong", "none of these"):
        assert option_order(letters, "x", ["foo", text]) == letters
    assert option_order(letters, "1:0:5", ["Azure AD and B2C", "Use Option sets"]) == a


def test_option_view_labels(setup):
    from examaru.study import option_view

    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 1, SETTINGS, shuffle_options=True)
    question = q(db, rnd)
    question.options = {"A": "one", "B": "two", "C": "three", "D": "four"}
    seen = set()
    for pos in range(8):
        rnd.position = pos
        view = option_view(question, rnd)
        assert [o["label"] for o in view] == list("ABCD")
        assert {o["letter"]: o["text"] for o in view} == question.options
        seen.add(tuple(o["letter"] for o in view))
    assert len(seen) > 1
    rnd.shuffle_options = False
    assert [o["letter"] for o in option_view(question, rnd)] == list("ABCD")


def test_hide_earlier_question_drops_its_pending_repeat(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 3, SETTINGS)
    target = q(db, rnd)
    submit_answer(db, rnd, target, "B", SETTINGS)  # wrong -> repeat queued
    assert last_review_position(db, rnd) is None and not can_review(db, rnd, 0)
    advance(rnd)
    assert last_review_position(db, rnd) == 0 and can_review(db, rnd, 0)
    assert not can_review(db, rnd, 1)
    submit_answer(db, rnd, q(db, rnd), "A", SETTINGS)
    advance(rnd)
    assert len(rnd.queue) == 4
    hide_answered(db, rnd, target.id)  # looking back at position 0
    state = db.get(CardState, (user.id, target.id))
    assert state.hidden and (state.box, state.times_wrong) == (1, 1)  # result stays
    assert [i["qid"] for i in rnd.queue].count(target.id) == 1
    assert len(rnd.queue) == 3 and rnd.finished_at is None
    submit_answer(db, rnd, q(db, rnd), "A", SETTINGS)
    advance(rnd)
    assert rnd.finished_at is not None
    assert last_review_position(db, rnd) == 2 and can_review(db, rnd, 2)


def test_hide_earlier_question_removes_current_unanswered_repeat(setup):
    db, user, exam_id = setup
    rnd = start_round(db, user.id, exam_id, "sequential", 1,
                      Settings(repeat_wrong_after=1, max_repeats_per_round=2))
    target = q(db, rnd)
    submit_answer(db, rnd, target, "B", Settings(repeat_wrong_after=1))
    advance(rnd)
    assert current_item(rnd) == {"qid": target.id, "repeat": True}
    hide_answered(db, rnd, target.id)
    assert len(rnd.queue) == 1 and rnd.finished_at is not None
