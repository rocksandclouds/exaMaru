"""Learning statistics per user and exam."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from examaru import leitner
from examaru.config import Settings, get_settings
from examaru.models import CardState, Exam, Question, RoundAnswer, StudyRound, UserExamProgress
from examaru.study import load_cards


@dataclass
class ExamOverview:
    exam: Exam
    total: int = 0
    new: int = 0
    hidden: int = 0
    due: int = 0
    boxes: list[int] = field(default_factory=lambda: [0] * leitner.BOXES)
    rounds: int = 0
    active_round_id: int | None = None
    active_round_pos: str | None = None

    @property
    def learned(self) -> int:
        return self.total - self.new - self.hidden

    @property
    def mastered_ratio(self) -> float:
        """Share of studyable questions in box 4 and 5 (or hidden as known)."""
        if not self.total:
            return 0.0
        return (self.boxes[3] + self.boxes[4] + self.hidden) / self.total


def exam_overviews(session: Session, user_id: int, settings: Settings | None = None) -> list[ExamOverview]:
    settings = settings or get_settings()
    exams = session.scalars(select(Exam).order_by(Exam.code)).all()
    result = []
    for exam in exams:
        cards = load_cards(session, user_id, exam.id)
        if not cards:
            continue
        progress = session.get(UserExamProgress, (user_id, exam.id))
        next_round = (progress.round_counter if progress else 0) + 1
        ov = ExamOverview(exam=exam, total=len(cards), rounds=progress.round_counter if progress else 0)
        for c in cards:
            if c.hidden:
                ov.hidden += 1
            elif c.is_new:
                ov.new += 1
            else:
                ov.boxes[c.box - 1] += 1
                if leitner.is_due(c, next_round, settings.intervals):
                    ov.due += 1
        active = session.scalar(
            select(StudyRound).where(StudyRound.user_id == user_id, StudyRound.exam_id == exam.id,
                                     StudyRound.finished_at.is_(None))
        )
        if active:
            ov.active_round_id = active.id
            ov.active_round_pos = f"{min(active.position + 1, len(active.queue))}/{len(active.queue)}"
        result.append(ov)
    return result


@dataclass
class ExamStats:
    overview: ExamOverview
    answers_total: int
    correct_total: int
    answers_7d: int
    correct_7d: int
    per_day: list[tuple[date, int, int]]  # (day, answered, correct)
    hardest: list[tuple[Question, CardState]]

    @property
    def accuracy(self) -> float | None:
        return self.correct_total / self.answers_total if self.answers_total else None

    @property
    def accuracy_7d(self) -> float | None:
        return self.correct_7d / self.answers_7d if self.answers_7d else None

    @property
    def max_per_day(self) -> int:
        return max((n for _, n, _ in self.per_day), default=0)


def exam_stats(session: Session, user_id: int, overview: ExamOverview, days: int = 14,
               settings: Settings | None = None) -> ExamStats:
    settings = settings or get_settings()
    exam_id = overview.exam.id
    graded = (
        select(RoundAnswer)
        .join(Question, Question.id == RoundAnswer.question_id)
        .where(RoundAnswer.user_id == user_id, Question.exam_id == exam_id,
               RoundAnswer.correct.is_not(None), RoundAnswer.is_repeat.is_(False))
        .subquery()
    )
    total, correct = session.execute(
        select(func.count(), func.count().filter(graded.c.correct.is_(True))).select_from(graded)
    ).one()
    since7 = datetime.now(timezone.utc) - timedelta(days=7)
    total7, correct7 = session.execute(
        select(func.count(), func.count().filter(graded.c.correct.is_(True)))
        .select_from(graded).where(graded.c.answered_at >= since7)
    ).one()

    try:
        tz = ZoneInfo(settings.timezone)
    except Exception:  # pragma: no cover
        tz = timezone.utc
    today = datetime.now(tz).date()
    start = today - timedelta(days=days - 1)
    rows = session.execute(
        select(graded.c.answered_at, graded.c.correct)
        .where(graded.c.answered_at >= datetime.combine(start, datetime.min.time(), tz))
    ).all()
    buckets: dict[date, list[int]] = {start + timedelta(days=i): [0, 0] for i in range(days)}
    for answered_at, ok in rows:
        day = answered_at.astimezone(tz).date()
        if day in buckets:
            buckets[day][0] += 1
            buckets[day][1] += 1 if ok else 0
    per_day = [(d, v[0], v[1]) for d, v in sorted(buckets.items())]

    hardest = session.execute(
        select(Question, CardState)
        .join(CardState, CardState.question_id == Question.id)
        .where(CardState.user_id == user_id, Question.exam_id == exam_id,
               Question.is_archived.is_(False), CardState.times_wrong > 0)
        .order_by(CardState.times_wrong.desc(), CardState.times_seen.asc())
        .limit(10)
    ).all()
    return ExamStats(overview=overview, answers_total=total, correct_total=correct,
                     answers_7d=total7, correct_7d=correct7, per_day=per_day,
                     hardest=[(q, s) for q, s in hardest])
