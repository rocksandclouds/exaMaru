import json
from pathlib import Path

import pytest

from examaru.parsing import (
    BASIS_COMMUNITY_ANSWER,
    BASIS_DISCUSSION,
    BASIS_MOST_VOTED,
    BASIS_VOTE_COUNTS,
    KIND_FLASHCARD,
    KIND_MULTI,
    KIND_SINGLE,
    ParseError,
    compute_content_hash,
    determine_answer,
    exam_code_from_filename,
    load_records,
    looks_partial,
    parse_choose_count,
    parse_comment,
    parse_exam_info,
    parse_question,
    strip_question_text,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sample_questions.json"
OPTS4 = {"A": "a", "B": "b", "C": "c", "D": "d"}


def records():
    return json.loads(FIXTURE.read_text())


# --------------------------------------------------------------- question text

def test_strip_question_text_removes_options_and_suggested_answer():
    text = "Is this true? A. Yes B. No Show Suggested Answer"
    assert strip_question_text(text, {"A": "Yes", "B": "No"}) == "Is this true?"


def test_strip_question_text_with_differing_whitespace():
    text = "Pick one.\n A.  Option   one\n B. Option two\nShow Suggested Answer "
    assert strip_question_text(text, {"A": "Option one", "B": "Option two"}) == "Pick one."


def test_strip_question_text_keeps_text_mentioning_option():
    # "A. Yes" also appears inside the question; the last occurrence is cut.
    text = "Answer A. Yes is common. Is it? A. Yes B. No Show Suggested Answer"
    assert strip_question_text(text, {"A": "Yes", "B": "No"}) == "Answer A. Yes is common. Is it?"


def test_strip_question_text_fallback_when_option_text_differs():
    text = "Question? A. Slightly different B. Other Show Suggested Answer"
    assert strip_question_text(text, {"A": "Different text", "B": "Other"}) == "Question?"


def test_strip_question_text_without_options():
    assert strip_question_text("HOTSPOT - Match. Show Suggested Answer", {}) == "HOTSPOT - Match."


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Which? (Choose two.)", 2),
        ("Which? (Choose three.)", 3),
        ("Select TWO answers.", 2),
        ("Choose 2", 2),
        ("Which one is right?", None),
    ],
)
def test_parse_choose_count(text, expected):
    assert parse_choose_count(text) == expected


# ------------------------------------------------------------------- comments

def test_parse_comment_extracts_upvotes_and_selection():
    c = parse_comment("Selected Answer: db Because. upvoted 12 times", set("ABCD"))
    assert c.selected == "BD"
    assert c.upvotes == 12
    assert c.text == "Because."


def test_parse_comment_cuts_nested_replies():
    c = parse_comment("Great answer upvoted 3 times other 1 year ago I agree upvoted 2 times ...", set("AB"))
    assert c.text == "Great answer"
    assert c.upvotes == 3


def test_parse_comment_rejects_invalid_letters():
    c = parse_comment("Selected Answer: E nope upvoted 1 times", set("ABCD"))
    assert c.selected is None
    c = parse_comment("Selected Answer: AE partly invalid upvoted 1 times", set("ABCD"))
    assert c.selected is None


def test_parse_comment_without_upvotes():
    c = parse_comment("Just text ...", set("AB"))
    assert c.upvotes == 0
    assert c.text == "Just text"


# --------------------------------------------------------------------- answer

def test_single_answer_from_vote_counts():
    r = determine_answer({"A": "x", "B": "y"}, None, {}, {"A": 4, "B": 6}, "B", "B. y")
    assert (r.answer, r.consensus, r.basis) == ("B", 0.6, BASIS_VOTE_COUNTS)


def test_single_tie_prefers_most_voted():
    r = determine_answer(OPTS4, None, {}, {"A": 3, "C": 3}, "C", None)
    assert r.answer == "C"
    assert r.consensus == 0.5


def test_single_answer_falls_back_to_discussion_then_most_voted_then_text():
    r = determine_answer(OPTS4, None, {"C": 2, "A": 1}, {}, "", None)
    assert (r.answer, r.basis) == ("C", BASIS_DISCUSSION)
    r = determine_answer(OPTS4, None, {}, {}, "d", None)
    assert (r.answer, r.consensus, r.basis) == ("D", None, BASIS_MOST_VOTED)
    r = determine_answer(OPTS4, None, {}, {}, "", "B. b")
    assert (r.answer, r.basis) == ("B", BASIS_COMMUNITY_ANSWER)
    r = determine_answer(OPTS4, None, {}, {}, "", "Not available")
    assert r.answer is None


def test_multi_answer_from_discussion_selections():
    r = determine_answer(OPTS4, 2, {"AD": 3, "AB": 1, "A": 1}, {"A": 5, "D": 3, "B": 1}, "A", None)
    assert r.answer == "AD"
    assert r.basis == BASIS_DISCUSSION
    assert r.consensus == 0.6  # 3 of 5 selections


def test_multi_only_considers_sets_of_required_size():
    r = determine_answer(OPTS4, 2, {"ABC": 5, "BC": 2}, {}, "", None)
    assert r.answer == "BC"
    assert r.consensus == round(2 / 7, 4)


def test_multi_detected_from_discussion_without_choose_text():
    r = determine_answer(OPTS4, None, {"BC": 4, "B": 1}, {}, "B", None)
    assert r.answer == "BC"


def test_multi_falls_back_to_top_n_vote_counts():
    r = determine_answer(OPTS4, 2, {}, {"A": 3, "D": 3, "B": 1}, "A", None)
    assert (r.answer, r.basis) == ("AD", BASIS_VOTE_COUNTS)
    assert r.consensus == pytest.approx(3 / 3.5, abs=1e-3)


def test_multi_with_only_most_voted_is_undeterminable():
    r = determine_answer(OPTS4, 2, {}, {}, "A", "A. a")
    assert r.answer is None


def test_no_options_means_no_answer():
    assert determine_answer({}, None, {}, {"A": 1}, "A", "A. x").answer is None


# ------------------------------------------------------------------ metadata

def test_parse_exam_info():
    code, vendor, topic, number = parse_exam_info(
        "Exam SC-300 topic 2 question 17 discussion",
        "https://www.examtopics.com/discussions/microsoft/view/5-exam-sc-300-topic-2-question-17-discussion/",
    )
    assert (code, vendor, topic, number) == ("SC-300", "microsoft", 2, 17)


def test_parse_exam_info_from_url_only():
    code, vendor, topic, number = parse_exam_info(
        "", "https://www.examtopics.com/discussions/amazon/view/9-exam-aws-certified-cloud-practitioner-topic-1-question-3-discussion/"
    )
    assert (code, vendor, topic, number) == ("AWS-CERTIFIED-CLOUD-PRACTITIONER", "amazon", 1, 3)


@pytest.mark.parametrize(
    "name,code,partial",
    [
        ("SC-300 questions.json", "SC-300", False),
        ("SC-300 partial questions.json", "SC-300", True),
        ("/tmp/x/AZ-104_partial.json", "AZ-104", True),
        ("CIS-CSM questions (1).json", "CIS-CSM (1)", False),
    ],
)
def test_exam_code_from_filename(name, code, partial):
    assert exam_code_from_filename(name) == code
    assert looks_partial(name) is partial


def test_content_hash_ignores_whitespace_but_not_answer():
    h1 = compute_content_hash("Q  text", {"A": "x", "B": "y"}, "A")
    h2 = compute_content_hash("Q text", {"B": "y", "A": "x "}, "A")
    h3 = compute_content_hash("Q text", {"A": "x", "B": "y"}, "B")
    assert h1 == h2
    assert h1 != h3


# -------------------------------------------------------------- full records

def test_parse_single_question_record():
    p = parse_question(records()[0])
    assert p.text == "Users cannot reset their own passwords."
    assert p.kind == KIND_SINGLE
    assert p.choose_count == 1
    assert p.community_answer == "B"
    assert p.community_consensus == 0.6
    assert p.exam_code == "SC-300"
    assert (p.topic, p.number) == (1, 1)
    assert p.discussion[0].upvotes == 6
    assert p.selection_counts == {"A": 1, "B": 2}


def test_parse_multi_question_record():
    p = parse_question(records()[1])
    assert p.kind == KIND_MULTI
    assert p.choose_count == 2
    assert p.community_answer == "AD"
    assert p.answer_basis == BASIS_DISCUSSION
    assert p.community_consensus == round(2 / 3, 4)
    nested = [c for c in p.discussion if c.text == "AD is correct."][0]
    assert nested.upvotes == 3 and nested.selected == "AD"


def test_parse_hotspot_is_flashcard():
    p = parse_question(records()[2])
    assert p.kind == KIND_FLASHCARD
    assert p.community_answer is None
    assert p.text == "HOTSPOT - Match the roles to their permissions."
    assert (p.topic, p.number) == (2, 5)


def test_discussion_changes_do_not_change_hash():
    rec = records()[0]
    h1 = parse_question(rec).content_hash
    rec["discussion"].append("Selected Answer: B new comment upvoted 1 times")
    rec["vote_counts"] = {"A": 4, "B": 7}
    assert parse_question(rec).content_hash == h1
    rec["vote_counts"] = {"A": 9, "B": 7}
    assert parse_question(rec).content_hash != h1


@pytest.mark.parametrize(
    "bad",
    [[], "x", {"question": "q"}, {"url": "u"}, {"url": "u", "question": "q", "options": []}],
)
def test_parse_question_rejects_invalid(bad):
    with pytest.raises(ParseError):
        parse_question(bad)


def test_load_records():
    assert len(load_records(FIXTURE.read_bytes())) == 3
    with pytest.raises(ParseError):
        load_records(b"{}")
    with pytest.raises(ParseError):
        load_records(b"not json")


# --- newer scraper format: options inline in the question text -----------------------

def test_split_inline_options():
    from examaru.parsing import split_inline_options
    stem, opts = split_inline_options(
        "Contoso, Ltd. A. Datum uses Azure AD. Which cmdlet should you run? "
        "A. Set-MsolCompanySettings B. Set-MsolDomain C. Update-MsolFederatedDomain")
    assert stem == "Contoso, Ltd. A. Datum uses Azure AD. Which cmdlet should you run?"
    assert opts == {"A": "Set-MsolCompanySettings", "B": "Set-MsolDomain",
                    "C": "Update-MsolFederatedDomain"}


def test_split_inline_options_cyrillic_letter_and_none():
    from examaru.parsing import split_inline_options
    _, opts = split_inline_options("Which method? A. email В. Windows Hello C. voice")
    assert opts == {"A": "email", "B": "Windows Hello", "C": "voice"}
    assert split_inline_options("Hot Area: [sampleXML/x-1.png]") == ("Hot Area: [sampleXML/x-1.png]", {})


def test_parse_question_with_empty_options_and_entities():
    from examaru.parsing import parse_question
    raw = {
        "url": "https://www.examtopics.com/discussions/microsoft/view/1-exam-sc-300-topic-1-question-2-discussion/",
        "question_no": "Exam SC-300 topic 1 question 2 discussion",
        "question": "Which cmdlet should you run? A. Set-A B. Set-B C. Set-C D. Set-D",
        "options": {},
        "discussion": [
            "Selected Answer: A use &quot;Set-A&quot; upvoted 3 times Submit Cancel",
            "Selected Answer: C no upvoted 1 time Submit Cancel",
            "Selected Answer: A agreed Submit Cancel",
        ],
        "vote_counts": {"A": 14, "C": 1},
        "most_voted": "A",
        "community_answer": "A",
    }
    q = parse_question(raw)
    assert q.text == "Which cmdlet should you run?"
    assert q.options == {"A": "Set-A", "B": "Set-B", "C": "Set-C", "D": "Set-D"}
    assert q.kind == "single" and q.community_answer == "A"
    assert q.discussion[0].text == 'use "Set-A"'
    assert q.discussion[2].text == "agreed" and q.discussion[2].selected == "A"


def test_format_question_text():
    from examaru.web.common import format_question_text
    out = format_question_text("You have <b>X</b>. You need to fix it. Hot Area: [sampleXML/a-1.png]")
    assert "&lt;b&gt;" in out
    assert "\n\nYou need to fix it." in out
    assert '<span class="img-ph">[Abbildung]</span>' in out


def test_format_question_text_lead_and_note():
    from examaru.web.common import format_question_text
    out = format_question_text("HOTSPOT You have X. NOTE: Each correct selection is worth one point.")
    assert out.startswith("HOTSPOT\nYou have X.")
    assert "NOTE: Each correct" in out


def test_format_question_text_arrow_bullets():
    from examaru.web.common import format_question_text
    out = format_question_text("objects: ➾ A device ➾ Users named User1")
    assert out == "objects:\n• A device\n• Users named User1"
    out = format_question_text("objects: ✑ A device named Device1 ✑ Groups named Group1 and "
                               "Group5 The groups are configured as shown.")
    assert out == ("objects:\n• A device named Device1\n• Groups named Group1 and Group5"
                   "\n\nThe groups are configured as shown.")


def _cf(email: str, key: int = 0x5A) -> str:
    return f"{key:02x}" + "".join(f"{ord(c) ^ key:02x}" for c in email)


def test_decode_cfemail_and_apply():
    from examaru.parsing import apply_emails, decode_cfemail
    assert decode_cfemail(_cf("bsmith@fabrikam.com")) == "bsmith@fabrikam.com"
    assert decode_cfemail("zz") is None and decode_cfemail("") is None
    text, opts = apply_emails("A user named [email protected] shares with [email protected].",
                              {"B": "[email protected] only", "A": "none"},
                              ["bsmith@fabrikam.com", "user1@contoso.com", "user2@outlook.com"])
    assert text == "A user named bsmith@fabrikam.com shares with user1@contoso.com."
    assert opts == {"A": "none", "B": "user2@outlook.com only"}
    # count mismatch -> unchanged
    assert apply_emails("x [email protected]", {}, ["a@b.c", "d@e.f"]) == ("x [email protected]", {})
    assert apply_emails("x [email protected]", {}, None) == ("x [email protected]", {})
