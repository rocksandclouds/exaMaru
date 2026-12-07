from examaru.leitner import (
    CardInfo,
    grade,
    insert_repeat,
    is_due,
    make_queue,
    next_box,
    select_leitner,
    select_new,
    select_sequential,
    select_wrong,
)

INTERVALS = [1, 2, 4, 8, 16]


def test_next_box():
    assert next_box(None, True) == 2  # new card starts in box 1, correct -> box 2
    assert next_box(None, False) == 1
    assert next_box(1, True) == 2
    assert next_box(4, True) == 5
    assert next_box(5, True) == 5
    assert next_box(5, False) == 1
    assert next_box(3, False) == 1


def test_due_depends_on_box_interval():
    card = CardInfo(qid=1, box=3, last_round=10)
    assert not is_due(card, 13, INTERVALS)
    assert is_due(card, 14, INTERVALS)
    assert is_due(CardInfo(qid=2, box=1, last_round=10), 11, INTERVALS)
    assert is_due(CardInfo(qid=3), 1, INTERVALS)  # new cards are always eligible


def test_leitner_prefers_low_boxes_and_frequent_errors():
    cards = [
        CardInfo(qid=1, box=2, last_round=1, times_wrong=0),
        CardInfo(qid=2, box=1, last_round=4, times_wrong=1),
        CardInfo(qid=3, box=1, last_round=4, times_wrong=5),
        CardInfo(qid=4, box=5, last_round=4),  # not due
    ]
    assert select_leitner(cards, 5, 3, INTERVALS, 0.3) == [3, 2, 1]


def test_leitner_limits_new_cards_when_enough_due():
    due = [CardInfo(qid=i, box=1, last_round=0) for i in range(1, 21)]
    new = [CardInfo(qid=100 + i, topic=1, number=i) for i in range(10)]
    chosen = select_leitner(due + new, 1, 20, INTERVALS, 0.3)
    assert len(chosen) == 20
    assert sum(1 for q in chosen if q >= 100) == 6
    # new cards are taken in question order
    assert [q for q in chosen if q >= 100] == [100, 101, 102, 103, 104, 105]


def test_leitner_fills_with_new_then_upcoming_cards():
    cards = [
        CardInfo(qid=1, box=1, last_round=0),
        CardInfo(qid=2, topic=1, number=1),
        CardInfo(qid=3, box=5, last_round=1),  # due in round 17
        CardInfo(qid=4, box=3, last_round=1),  # due in round 5
        CardInfo(qid=5, hidden=True),
    ]
    assert select_leitner(cards, 2, 10, INTERVALS, 0.3) == [1, 2, 4, 3]


def test_leitner_skips_hidden():
    cards = [CardInfo(qid=1, box=1, hidden=True), CardInfo(qid=2)]
    assert select_leitner(cards, 1, 5, INTERVALS, 0.3) == [2]


def test_select_wrong_orders_by_last_result_and_error_rate():
    cards = [
        CardInfo(qid=1, box=3, times_seen=10, times_wrong=1, last_result=True),
        CardInfo(qid=2, box=1, times_seen=2, times_wrong=1, last_result=False),
        CardInfo(qid=3, box=1, times_seen=3, times_wrong=3, last_result=False),
        CardInfo(qid=4, box=2, times_seen=5, times_wrong=0, last_result=True),
        CardInfo(qid=5, box=1, times_seen=3, times_wrong=3, last_result=False, hidden=True),
    ]
    assert select_wrong(cards, 10) == [3, 2, 1]


def test_select_new():
    cards = [CardInfo(qid=3, topic=1, number=9), CardInfo(qid=1, topic=1, number=2),
             CardInfo(qid=2, box=1)]
    assert select_new(cards, 10) == [1, 3]


def test_select_sequential_continues_and_wraps():
    cards = [CardInfo(qid=i, topic=1 if i <= 3 else 2, number=i) for i in range(1, 6)]
    assert select_sequential(cards, 2, None) == [1, 2]
    assert select_sequential(cards, 2, (1, 2, 2)) == [3, 4]
    assert select_sequential(cards, 3, (2, 4, 4)) == [5, 1, 2]


def test_insert_repeat_a_few_positions_later_with_limit():
    queue = make_queue([1, 2, 3, 4, 5, 6])
    assert insert_repeat(queue, 0, 3, 2)
    assert [i["qid"] for i in queue] == [1, 2, 3, 4, 1, 5, 6]
    assert queue[4]["repeat"] is True
    assert insert_repeat(queue, 4, 3, 2)
    assert not insert_repeat(queue, 4, 3, 2)
    # at the end of the round the repeat is appended
    queue = make_queue([1, 2])
    insert_repeat(queue, 1, 3, 2)
    assert [i["qid"] for i in queue] == [1, 2, 2]


def test_grade_exact_set():
    assert grade("B", "B")
    assert grade("db", "BD")
    assert not grade("B", "BD")
    assert not grade("BCD", "BD")
    assert not grade("", "A")
    assert not grade("A", None)
