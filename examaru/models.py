"""SQLAlchemy models. See CLAUDE.md for the data model overview."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from examaru.parsing import apply_emails


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB}


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Exam(Base):
    __tablename__ = "exams"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(100), unique=True)
    vendor: Mapped[str | None] = mapped_column(String(100))
    name: Mapped[str | None] = mapped_column(String(255))
    # Folder of old-style exhibits on ExamTopics (/assets/media/exam-media/<media_id>/…),
    # needed to resolve '[sampleXML/xmlfile-15_4.png]' placeholders in the question text.
    media_id: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    questions: Mapped[list[Question]] = relationship(back_populates="exam")

    @property
    def label(self) -> str:
        return self.name or (f"{self.vendor.title()} {self.code}" if self.vendor else self.code)


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (
        Index("ix_questions_exam_order", "exam_id", "topic", "number"),
        CheckConstraint("kind IN ('single', 'multi', 'flashcard')", name="ck_questions_kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    exam_id: Mapped[int] = mapped_column(ForeignKey("exams.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(1000), unique=True)
    question_no: Mapped[str] = mapped_column(String(255), default="")
    topic: Mapped[int | None] = mapped_column(Integer)
    number: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    options: Mapped[dict[str, Any]] = mapped_column(default=dict)
    kind: Mapped[str] = mapped_column(String(16))
    choose_count: Mapped[int | None] = mapped_column(Integer)

    # Scraped / derived community data (overwritten by every import)
    community_answer: Mapped[str | None] = mapped_column(String(16))
    community_consensus: Mapped[float | None] = mapped_column(Float)
    answer_basis: Mapped[str | None] = mapped_column(String(32))
    community_answer_raw: Mapped[str | None] = mapped_column(Text)
    most_voted: Mapped[str | None] = mapped_column(String(16))
    vote_counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    selection_counts: Mapped[dict[str, Any]] = mapped_column(default=dict)
    discussion: Mapped[list[Any]] = mapped_column(default=list)

    content_hash: Mapped[str] = mapped_column(String(64))
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    review_reason: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    content_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_import_id: Mapped[int | None] = mapped_column(ForeignKey("imports.id", ondelete="SET NULL"))

    # Image fetcher: NULL = never tried, 'ok', 'none' (no images), 'error'
    images_status: Mapped[str | None] = mapped_column(String(16))
    images_error: Mapped[str | None] = mapped_column(Text)
    # E-mail addresses hidden by Cloudflare ('[email protected]'), decoded from the page in
    # text/option order; applied only for display, never written by the import.
    # NULL = not tried yet, [] = nothing found.
    emails: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    images_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    exam: Mapped[Exam] = relationship(back_populates="questions")
    override: Mapped[AnswerOverride | None] = relationship(
        back_populates="question", uselist=False, cascade="all, delete-orphan"
    )
    images: Mapped[list[QuestionImage]] = relationship(
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="(QuestionImage.role, QuestionImage.position)",
    )

    # --- effective answer -------------------------------------------------
    @property
    def display_text(self) -> str:
        """Text with restored e-mail addresses (see ``emails``)."""
        return apply_emails(self.text, self.options, self.emails)[0]

    @property
    def display_options(self) -> dict[str, str]:
        return apply_emails(self.text, self.options, self.emails)[1]

    @property
    def effective_answer(self) -> str | None:
        if self.override and self.override.answer:
            return self.override.answer
        return self.community_answer

    @property
    def answer_source(self) -> str | None:
        if self.override and (self.override.answer or self.override.answer_text):
            return "override"
        return "community" if self.community_answer else None

    @property
    def effective_kind(self) -> str:
        """A correction can turn a flashcard with options into a gradeable question,
        or a drag & drop flashcard into an ordering question."""
        if self.ordering_items:
            return "ordering"
        answer = self.effective_answer
        if not self.options or not answer:
            return "flashcard"
        return "multi" if len(answer) > 1 or (self.choose_count or 1) > 1 else "single"

    @property
    def ordering_items(self) -> dict[str, str] | None:
        """Items of a set-up ordering question (None otherwise)."""
        o = self.override
        if o is not None and o.items and o.answer:
            return o.items
        return None

    @property
    def required_count(self) -> int:
        answer = self.effective_answer
        return len(answer) if answer else (self.choose_count or 1)

    def is_disputed(self, threshold: float) -> bool:
        return self.community_consensus is not None and self.community_consensus < threshold

    @property
    def sort_label(self) -> str:
        if self.topic is not None and self.number is not None:
            return f"T{self.topic} F{self.number}"
        return f"#{self.id}"


class AnswerOverride(Base):
    """Manual correction of the right answer. Never written by the importer."""

    __tablename__ = "answer_overrides"

    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True
    )
    # Letters like "BD" for questions with options …
    answer: Mapped[str | None] = mapped_column(String(16))
    # … or a free-text answer for flashcards (hotspot, drag & drop).
    answer_text: Mapped[str | None] = mapped_column(Text)
    # Ordering (drag & drop) questions: item letter -> text; ``answer`` then holds the
    # correct sequence of letters (order matters, e.g. "BDE"), other items are distractors.
    items: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    note: Mapped[str | None] = mapped_column(Text)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    question: Mapped[Question] = relationship(back_populates="override")
    user: Mapped[User | None] = relationship()


class QuestionImage(Base):
    __tablename__ = "question_images"
    __table_args__ = (UniqueConstraint("question_id", "role", "position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))  # 'question' | 'answer'
    position: Mapped[int] = mapped_column(Integer, default=0)
    source_url: Mapped[str] = mapped_column(String(1000))
    file_name: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str | None] = mapped_column(String(100))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    question: Mapped[Question] = relationship(back_populates="images")


class Import(Base):
    __tablename__ = "imports"

    id: Mapped[int] = mapped_column(primary_key=True)
    exam_id: Mapped[int | None] = mapped_column(ForeignKey("exams.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(500), default="")
    is_partial: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(16), default="web")  # 'web' | 'cli'
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    count_new: Mapped[int] = mapped_column(Integer, default=0)
    count_changed: Mapped[int] = mapped_column(Integer, default=0)
    count_unchanged: Mapped[int] = mapped_column(Integer, default=0)
    count_archived: Mapped[int] = mapped_column(Integer, default=0)
    count_reactivated: Mapped[int] = mapped_column(Integer, default=0)
    count_errors: Mapped[int] = mapped_column(Integer, default=0)
    count_needs_review: Mapped[int] = mapped_column(Integer, default=0)
    # {"new": [urls], "changed": [...], "archived": [...], "reactivated": [...],
    #  "needs_review": [...], "errors": [{"index": n, "url": .., "error": ..}]}
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)

    exam: Mapped[Exam | None] = relationship()
    user: Mapped[User | None] = relationship()


class CardState(Base):
    """Learning state of one user for one question. No row = new question."""

    __tablename__ = "card_states"
    __table_args__ = (CheckConstraint("box BETWEEN 1 AND 5", name="ck_card_states_box"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    box: Mapped[int] = mapped_column(Integer, default=1)
    last_round: Mapped[int] = mapped_column(Integer, default=0)
    times_seen: Mapped[int] = mapped_column(Integer, default=0)
    times_correct: Mapped[int] = mapped_column(Integer, default=0)
    times_wrong: Mapped[int] = mapped_column(Integer, default=0)
    last_result: Mapped[bool | None] = mapped_column(Boolean)
    last_answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    question: Mapped[Question] = relationship()


class UserExamProgress(Base):
    __tablename__ = "user_exam_progress"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    exam_id: Mapped[int] = mapped_column(ForeignKey("exams.id", ondelete="CASCADE"), primary_key=True)
    round_counter: Mapped[int] = mapped_column(Integer, default=0)
    # Sequential mode: (topic, number) of the last question handed out
    seq_topic: Mapped[int | None] = mapped_column(Integer)
    seq_number: Mapped[int | None] = mapped_column(Integer)


class StudyRound(Base):
    __tablename__ = "study_rounds"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    exam_id: Mapped[int] = mapped_column(ForeignKey("exams.id", ondelete="CASCADE"))
    mode: Mapped[str] = mapped_column(String(16))
    size: Mapped[int] = mapped_column(Integer)
    round_no: Mapped[int] = mapped_column(Integer)
    # [{"qid": 1, "repeat": false}, ...]
    queue: Mapped[list[Any]] = mapped_column(default=list)
    position: Mapped[int] = mapped_column(Integer, default=0)
    # Questions were shuffled when the round was built / options are shown in random order
    shuffle_questions: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    shuffle_options: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    exam: Mapped[Exam] = relationship()


class RoundAnswer(Base):
    __tablename__ = "round_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("study_rounds.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    question_id: Mapped[int] = mapped_column(ForeignKey("questions.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    selected: Mapped[str | None] = mapped_column(String(16))
    # Flashcards: what the user typed before revealing the answer.
    typed: Mapped[str | None] = mapped_column(Text)
    correct: Mapped[bool | None] = mapped_column(Boolean)  # None = skipped / "Weiß ich"
    action: Mapped[str] = mapped_column(String(16), default="answer")  # answer|self|known
    is_repeat: Mapped[bool] = mapped_column(Boolean, default=False)
    answered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
