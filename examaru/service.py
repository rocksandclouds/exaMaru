"""Maintenance: delete exams, image data or a user's learning progress.

Every action has a ``*_counts`` function that reports what would be deleted (for the
confirmation page) and the action itself. Dependent rows go away through the
``ON DELETE CASCADE`` foreign keys; media files no longer referenced are removed.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from examaru.config import Settings, get_settings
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


def _count(session: Session, stmt) -> int:
    return session.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def _question_ids(exam_id: int | None):
    stmt = select(Question.id)
    if exam_id is not None:
        stmt = stmt.where(Question.exam_id == exam_id)
    return stmt


def cleanup_media(session: Session, settings: Settings | None = None) -> int:
    """Delete files in the media directory that no image row references any more."""
    settings = settings or get_settings()
    media = settings.media_dir
    if not media.is_dir():
        return 0
    used = set(session.scalars(select(QuestionImage.file_name).distinct()))
    removed = 0
    for path in media.iterdir():
        if path.is_file() and path.name not in used and not path.name.endswith(".tmp"):
            path.unlink(missing_ok=True)
            removed += 1
    return removed


# ------------------------------------------------------------------------ exams


def exam_counts(session: Session, exam_id: int) -> dict[str, int]:
    qids = _question_ids(exam_id)
    return {
        "questions": _count(session, qids),
        "overrides": _count(session, select(AnswerOverride.question_id)
                            .where(AnswerOverride.question_id.in_(qids))),
        "images": _count(session, select(QuestionImage.id).where(QuestionImage.question_id.in_(qids))),
        "card_states": _count(session, select(CardState.question_id)
                              .where(CardState.question_id.in_(qids))),
        "rounds": _count(session, select(StudyRound.id).where(StudyRound.exam_id == exam_id)),
        "imports": _count(session, select(Import.id).where(Import.exam_id == exam_id)),
    }


def delete_exam(session: Session, exam_id: int, settings: Settings | None = None) -> dict[str, int]:
    """Delete an exam with its questions, overrides, images, learning progress and imports."""
    counts = exam_counts(session, exam_id)
    session.execute(delete(Exam).where(Exam.id == exam_id))
    session.flush()
    session.expire_all()
    counts["files"] = cleanup_media(session, settings)
    return counts


# ----------------------------------------------------------------------- images


def image_counts(session: Session, exam_id: int | None) -> dict[str, int]:
    qids = _question_ids(exam_id)
    checked = select(Question.id).where(Question.id.in_(qids), Question.images_status.is_not(None))
    return {
        "images": _count(session, select(QuestionImage.id).where(QuestionImage.question_id.in_(qids))),
        "checked": _count(session, checked),
    }


def delete_images(session: Session, exam_id: int | None, settings: Settings | None = None
                  ) -> dict[str, int]:
    """Delete stored images and reset the fetch status (questions become 'offen' again)."""
    counts = image_counts(session, exam_id)
    qids = _question_ids(exam_id)
    session.execute(delete(QuestionImage).where(QuestionImage.question_id.in_(qids)))
    session.execute(update(Question).where(Question.id.in_(qids))
                    .values(images_status=None, images_error=None, images_checked_at=None))
    session.flush()
    session.expire_all()
    counts["files"] = cleanup_media(session, settings)
    return counts


# --------------------------------------------------------------------- progress


def progress_counts(session: Session, user_id: int, exam_id: int | None) -> dict[str, int]:
    cards = select(CardState.question_id).where(CardState.user_id == user_id)
    rounds = select(StudyRound.id).where(StudyRound.user_id == user_id)
    answers = select(RoundAnswer.id).where(RoundAnswer.user_id == user_id)
    if exam_id is not None:
        qids = _question_ids(exam_id)
        cards = cards.where(CardState.question_id.in_(qids))
        rounds = rounds.where(StudyRound.exam_id == exam_id)
        answers = answers.where(RoundAnswer.question_id.in_(qids))
    return {
        "card_states": _count(session, cards),
        "hidden": _count(session, cards.where(CardState.hidden.is_(True))),
        "rounds": _count(session, rounds),
        "answers": _count(session, answers),
    }


def delete_progress(session: Session, user_id: int, exam_id: int | None) -> dict[str, int]:
    """Delete a user's boxes, hidden flags, rounds, answers and round counters."""
    counts = progress_counts(session, user_id, exam_id)
    cards = delete(CardState).where(CardState.user_id == user_id)
    rounds = delete(StudyRound).where(StudyRound.user_id == user_id)
    answers = delete(RoundAnswer).where(RoundAnswer.user_id == user_id)
    progress = delete(UserExamProgress).where(UserExamProgress.user_id == user_id)
    if exam_id is not None:
        qids = _question_ids(exam_id)
        cards = cards.where(CardState.question_id.in_(qids))
        rounds = rounds.where(StudyRound.exam_id == exam_id)
        answers = answers.where(RoundAnswer.question_id.in_(qids))
        progress = progress.where(UserExamProgress.exam_id == exam_id)
    for stmt in (answers, rounds, cards, progress):
        session.execute(stmt)
    session.flush()
    session.expire_all()
    return counts
