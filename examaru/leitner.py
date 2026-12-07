"""Leitner box logic – pure functions without database access.

Intervals are counted in rounds: a card in box ``b`` that was last answered in
round ``r`` is due again in round ``r + intervals[b - 1]``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

BOXES = 5

MODE_LEITNER = "leitner"
MODE_WRONG = "wrong"
MODE_NEW = "new"
MODE_SEQUENTIAL = "sequential"
MODES = {
    MODE_LEITNER: "Karteikasten",
    MODE_WRONG: "Nur Fehlerfragen",
    MODE_NEW: "Nur neue",
    MODE_SEQUENTIAL: "Der Reihe nach",
}


@dataclass(frozen=True)
class CardInfo:
    qid: int
    topic: int | None = None
    number: int | None = None
    box: int | None = None  # None = new (never answered)
    last_round: int = 0
    times_seen: int = 0
    times_wrong: int = 0
    last_result: bool | None = None
    hidden: bool = False

    @property
    def is_new(self) -> bool:
        return self.box is None

    @property
    def order_key(self) -> tuple[int, int, int]:
        big = 10**9
        return (
            self.topic if self.topic is not None else big,
            self.number if self.number is not None else big,
            self.qid,
        )


def next_box(box: int | None, correct: bool) -> int:
    """New cards start in box 1; correct moves one box up, wrong back to box 1."""
    current = box or 1
    if not correct:
        return 1
    return min(current + 1, BOXES)


def rounds_until_due(card: CardInfo, round_no: int, intervals: list[int]) -> int:
    """<= 0 means due in round `round_no`."""
    if card.box is None:
        return 0
    return card.last_round + intervals[card.box - 1] - round_no


def is_due(card: CardInfo, round_no: int, intervals: list[int]) -> bool:
    return rounds_until_due(card, round_no, intervals) <= 0


def _due_sort_key(card: CardInfo) -> tuple:
    # Lowest box first; within a box the most often failed first, then the longest unseen.
    return (card.box, -card.times_wrong, card.last_round, card.order_key)


def select_leitner(
    cards: list[CardInfo],
    round_no: int,
    size: int,
    intervals: list[int],
    new_ratio: float,
) -> list[int]:
    active = [c for c in cards if not c.hidden]
    known = [c for c in active if not c.is_new]
    new = sorted((c for c in active if c.is_new), key=lambda c: c.order_key)
    due = sorted((c for c in known if is_due(c, round_no, intervals)), key=_due_sort_key)
    not_due = sorted(
        (c for c in known if not is_due(c, round_no, intervals)),
        key=lambda c: (rounds_until_due(c, round_no, intervals),) + _due_sort_key(c),
    )

    max_new = max(1, round(size * new_ratio)) if new else 0
    n_new = min(len(new), max_new)
    n_due = min(len(due), size - n_new)
    # Not enough due cards: allow more new ones.
    n_new = min(len(new), size - n_due)
    chosen = due[:n_due] + new[:n_new]
    # Still room: pull forward the cards that become due next.
    chosen += not_due[: size - len(chosen)]
    return [c.qid for c in chosen]


def select_wrong(cards: list[CardInfo], size: int) -> list[int]:
    """Questions answered wrong at least once – last answer wrong first, then by error rate."""
    candidates = [c for c in cards if not c.hidden and c.times_wrong > 0]
    candidates.sort(
        key=lambda c: (
            c.last_result is not False,
            -(c.times_wrong / c.times_seen if c.times_seen else 1.0),
            -c.times_wrong,
            c.order_key,
        )
    )
    return [c.qid for c in candidates[:size]]


def select_new(cards: list[CardInfo], size: int) -> list[int]:
    new = sorted((c for c in cards if not c.hidden and c.is_new), key=lambda c: c.order_key)
    return [c.qid for c in new[:size]]


def select_sequential(
    cards: list[CardInfo], size: int, after: tuple[int, int, int] | None
) -> list[int]:
    """Next `size` questions in topic/number order after `after`, wrapping around."""
    ordered = sorted((c for c in cards if not c.hidden), key=lambda c: c.order_key)
    if not ordered:
        return []
    start = 0
    if after is not None:
        start = next((i for i, c in enumerate(ordered) if c.order_key > after), 0)
    rotated = ordered[start:] + ordered[:start]
    return [c.qid for c in rotated[:size]]


def make_queue(qids: list[int]) -> list[dict[str, Any]]:
    return [{"qid": qid, "repeat": False} for qid in qids]


def insert_repeat(
    queue: list[dict[str, Any]], position: int, after: int, max_repeats: int
) -> bool:
    """Re-queue the question at `position` `after` items later.

    Returns False if the question already reappeared `max_repeats` times.
    """
    qid = queue[position]["qid"]
    repeats = sum(1 for item in queue if item["qid"] == qid and item.get("repeat"))
    if repeats >= max_repeats:
        return False
    target = min(position + 1 + after, len(queue))
    queue.insert(target, {"qid": qid, "repeat": True})
    return True


def grade(selected: str, answer: str | None) -> bool:
    """Exact set comparison of option letters."""
    if not answer:
        return False
    norm = lambda s: "".join(sorted({c for c in s.upper() if c.isalpha()}))  # noqa: E731
    return norm(selected) == norm(answer)
