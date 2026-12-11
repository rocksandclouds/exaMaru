from pathlib import Path

import pytest

from examaru import ordering

DD_TEXT = ("DRAG DROP You have a Microsoft 365 E5 subscription. You need to prevent users from "
           "accessing https://contoso.com. Which three actions should you perform in sequence? To "
           "answer, move the appropriate actions from the list of actions to the answer area and "
           "arrange them in the correct order.")
EXHIBIT = Path(__file__).parent / "fixtures" / "dd_exhibit.png"
EXHIBIT_ITEMS = [
    "Create a remote network",
    "Create a Conditional Access policy that targets the Global Secure Access traffic profile.",
    "Configure a security profile.",
    "Create a web content filtering policy.",
    "Enable the Internet Access traffic forwarding profile.",
]


def test_candidate_detection():
    assert ordering.is_candidate(DD_TEXT)
    assert ordering.is_candidate("DRAG DROP … In which order should you perform the actions?")
    matching = ("DRAG DROP Which role should you assign? To answer, drag the appropriate roles to "
                "the correct users. Each role may be used once, more than once, or not at all.")
    assert not ordering.is_candidate(matching)
    assert not ordering.is_candidate("Which three actions should you perform in sequence?")
    assert ordering.step_count(DD_TEXT) == 3
    assert ordering.step_count("Which four actions should you perform in sequence?") == 4
    assert ordering.step_count("In which order should you perform the actions?") is None


def test_parse_and_format_spec():
    spec = ordering.parse_spec("""
        - | Create a remote network
        2 | Configure a security profile
        1 | Create a web content filtering policy
        Enable traffic forwarding
        3 | Create a Conditional Access policy
    """)
    assert spec.items == {"A": "Create a remote network", "B": "Configure a security profile",
                          "C": "Create a web content filtering policy",
                          "D": "Enable traffic forwarding", "E": "Create a Conditional Access policy"}
    assert spec.answer == "CBE"
    text = ordering.format_spec(spec.items, spec.answer)
    assert text.splitlines()[0] == "- | Create a remote network"
    assert ordering.parse_spec(text) == spec


@pytest.mark.parametrize("text, message", [
    ("1 | a\n1 | b", "doppelt"),
    ("1 | a\n3 | b", "lückenlos"),
    ("1 | a\n- | b", "mindestens zwei"),
    ("x1 | a\n1 | b\n2 | c", "Unbekannte Position"),
])
def test_parse_spec_errors(text, message):
    with pytest.raises(ValueError, match=message):
        ordering.parse_spec(text)


@pytest.mark.parametrize("comment, expected", [
    ("1- Create a web content filtering policy 2- Configure a security profile 3- Create a "
     "Conditional Access policy",
     ["Create a web content filtering policy", "Configure a security profile",
      "Create a Conditional Access policy"]),
    ("1. Create a policy 2. Create a profile 3. Create a CA policy "
     "https://learn.microsoft.com/x#y", ["Create a policy", "Create a profile", "Create a CA policy"]),
    ("1) Create a remote network 2) Configure a security profile 3) Create a web content filtering "
     "policy. I tested this in my lab.",
     ["Create a remote network", "Configure a security profile",
      "Create a web content filtering policy"]),
    ("Create a remote network → Configure a security profile → Create a web content filtering policy",
     ["Create a remote network", "Configure a security profile",
      "Create a web content filtering policy"]),
    ("Step 1: Sign in. Step 2: Create a TXT record. Step 3: Verify the domain.",
     ["Sign in", "Create a TXT record", "Verify the domain"]),
    ("answer is correct", None),
    ("Use PIM for 2. Then nothing else.", None),
])
def test_parse_sequence(comment, expected):
    assert ordering.parse_sequence(comment) == expected


def test_discussion_sequences_merge_and_rank():
    discussion = [
        {"text": "1. Create a web content filtering policy 2. Create a security profile "
                 "3. Create a Conditional Access policy", "upvotes": 3},
        {"text": "1) Create a remote network 2) Configure a security profile 3) Create a web "
                 "content filtering policy", "upvotes": 5},
        {"text": "1- Create a web content filtering policy 2- Configure a security profile "
                 "3- Create a Conditional Access policy", "upvotes": 1},
        {"text": "answer is correct", "upvotes": 4},
    ]
    seqs = ordering.discussion_sequences(discussion)
    assert [s["score"] for s in seqs] == [6, 6]
    assert {s["comments"] for s in seqs} == {1, 2}


def test_format_prefill_matches_steps_to_items():
    text = ordering.format_prefill(EXHIBIT_ITEMS, ["Create remote network",
                                                   "Configure a security profile",
                                                   "Create a web content filtering policy",
                                                   "Something not in the image"])
    assert text.splitlines() == [
        "1 | Create a remote network",
        "- | Create a Conditional Access policy that targets the Global Secure Access traffic profile.",
        "2 | Configure a security profile.",
        "3 | Create a web content filtering policy.",
        "- | Enable the Internet Access traffic forwarding profile.",
        "4 | Something not in the image",
    ]
    assert ordering.format_prefill([], ["a step", "b step"]) == "1 | a step\n2 | b step"


def _tsv(words, page_width=760):
    """Tesseract-like TSV: words = (left, top, text), height 13."""
    rows = ["level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
            f"1\t1\t0\t0\t0\t0\t0\t0\t{page_width}\t330\t-1\t"]
    for i, (left, top, text) in enumerate(words):
        rows.append(f"5\t1\t1\t1\t1\t{i + 1}\t{left}\t{top}\t{len(text) * 7}\t13\t95.0\t{text}")
    return "\n".join(rows)


def test_parse_tsv_columns_and_items():
    words = [(8, 2, "Actions"), (368, 11, "Answer"), (420, 11, "Area"),
             (16, 40, "Create"), (60, 40, "a"), (71, 40, "network"),
             (16, 76, "Create"), (60, 76, "a"), (71, 76, "policy"), (120, 76, "that"),
             (16, 92, "targets"), (70, 92, "users."),
             (16, 128, "Configure"), (80, 128, "a"), (91, 128, "profile."),
             (16, 164, "enable"), (70, 164, "it"),
             (380, 60, "Configure"), (450, 60, "a"), (470, 60, "profile.")]
    tsv = _tsv(words)
    assert ordering.parse_tsv(tsv) == ["Create a network", "Create a policy that targets users.",
                                       "Configure a profile. enable it"]
    assert ordering.parse_tsv(tsv, side="right") == ["Configure a profile."]
    assert ordering.parse_tsv("") == []


@pytest.mark.skipif(not ordering.tesseract_available(), reason="tesseract not installed")
def test_ocr_exhibit_image():
    assert ordering.ocr_items([EXHIBIT]) == EXHIBIT_ITEMS


def test_ocr_without_tesseract(monkeypatch):
    monkeypatch.setattr(ordering.shutil, "which", lambda name: None)
    assert ordering.ocr_items([EXHIBIT]) == []


def test_junk_tokens_and_step_texts():
    words = [(16, 40, "Create"), (60, 40, "a"), (71, 40, "©"), (90, 40, "session"), (150, 40, "Q)"),
             (180, 40, "policy.")]
    assert ordering.parse_tsv(_tsv(words)) == ["Create a session policy."]
    assert ordering.parse_sequence("1. Publish App1 2. Create a policy Reference -") == [
        "Publish App1", "Create a policy"]
    lines = ["Publish App1 in Azure AD.", "Create a configured. policy Q) controls", "Distractor"]
    text = ordering.format_prefill(lines, ["Publish App1", "Create a policy controls"], True)
    assert text.splitlines() == ["1 | Publish App1", "2 | Create a policy controls", "- | Distractor"]


@pytest.mark.skipif(not ordering.tesseract_available(), reason="tesseract not installed")
def test_ocr_exhibit_with_arrow_icons():
    """Arrow buttons between the columns and a wrapped line must not garble the items."""
    assert ordering.ocr_items([EXHIBIT.with_name("dd_exhibit_icons.png")]) == [
        "Publish App1 in Azure AD.",
        "Create a conditional access policy that has session controls configured.",
        "From Microsoft Defender for Cloud Apps, create a session policy.",
        "From Microsoft Defender for Cloud Apps, modify the Connected apps settings for App1.",
    ]
