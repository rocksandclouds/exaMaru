"""Preparation of examtopics-scraper JSON records.

Pure functions without database access. Everything the importer stores about a
question is derived here, including the community answer and its consensus.
"""

from __future__ import annotations

import hashlib
import json
import html
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

KIND_SINGLE = "single"
KIND_MULTI = "multi"
KIND_FLASHCARD = "flashcard"

BASIS_DISCUSSION = "discussion"
BASIS_VOTE_COUNTS = "vote_counts"
BASIS_MOST_VOTED = "most_voted"
BASIS_COMMUNITY_ANSWER = "community_answer"

_WS_RE = re.compile(r"\s+")
_SHOW_ANSWER_RE = re.compile(r"\s*Show Suggested Answer\s*$", re.I)
_SUBMIT_CANCEL_RE = re.compile(r"\s*\bSubmit Cancel\s*$")
_UPVOTED_RE = re.compile(r"\s*\bupvoted\s+(\d+)\s+times?\b", re.I)
_SELECTED_RE = re.compile(r"^\s*Selected Answer:\s*([A-Za-z]+)\b\s*", re.I)
_LETTERS_RE = re.compile(r"^[A-Za-z]{1,10}$")
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6,
}
_CHOOSE_RE = re.compile(
    r"\b(?:choose|select|pick)\s+(one|two|three|four|five|six|[1-6])\b", re.I
)
_QNO_RE = re.compile(
    r"Exam\s+(?P<code>.+?)\s+topic\s+(?P<topic>\d+)\s+question\s+(?P<number>\d+)", re.I
)
_URL_RE = re.compile(
    r"/discussions/(?P<vendor>[^/]+)/view/\d+-exam-(?P<code>.+?)-topic-(?P<topic>\d+)"
    r"-question-(?P<number>\d+)-discussion",
    re.I,
)
_COMMUNITY_LETTER_RE = re.compile(r"^\s*([A-Za-z])\s*[.)]")


class ParseError(ValueError):
    """A record of the scraper file cannot be used."""


@dataclass
class Comment:
    text: str
    upvotes: int = 0
    selected: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"text": self.text, "upvotes": self.upvotes, "selected": self.selected}


@dataclass
class AnswerResult:
    answer: str | None
    consensus: float | None
    basis: str | None


@dataclass
class ParsedQuestion:
    url: str
    question_no: str
    exam_code: str | None
    vendor: str | None
    topic: int | None
    number: int | None
    text: str
    options: dict[str, str]
    kind: str
    choose_count: int | None
    community_answer: str | None
    community_consensus: float | None
    answer_basis: str | None
    community_answer_raw: str | None
    most_voted: str | None
    vote_counts: dict[str, int]
    discussion: list[Comment] = field(default_factory=list)
    selection_counts: dict[str, int] = field(default_factory=dict)
    content_hash: str = ""


def clean_ws(value: Any) -> str:
    """Collapse whitespace; also decodes HTML entities (newer scraper versions keep '&quot;')."""
    if value is None:
        return ""
    return _WS_RE.sub(" ", html.unescape(str(value)).replace("\xa0", " ")).strip()


def normalize_letters(value: str | None, valid: set[str] | None = None) -> str:
    """'db' -> 'BD'; keeps only letters (and only valid option letters if given)."""
    letters = {c for c in (value or "").upper() if c.isalpha()}
    if valid is not None:
        letters &= valid
    return "".join(sorted(letters))


# --------------------------------------------------------------------------- text


def strip_question_text(text: str, options: dict[str, str]) -> str:
    """Remove the trailing 'Show Suggested Answer' and the repeated option list."""
    text = _SHOW_ANSWER_RE.sub("", clean_ws(text)).strip()
    if not options:
        return text
    letters = sorted(options)
    tail = " ".join(f"{k}. {clean_ws(options[k])}" for k in letters)
    if tail and text.endswith(tail):
        return text[: -len(tail)].strip()
    first = letters[0]
    # Last occurrence of "A. <option A text>" followed by "B." (if there are more options).
    head = f"{first}. {clean_ws(options[first])}"
    pos = text.rfind(head)
    if pos > 0 and (len(letters) == 1 or f" {letters[1]}. " in text[pos:]):
        return text[:pos].strip()
    # Generic fallback: last " A. " that is followed by " B. ".
    matches = [m.start() for m in re.finditer(rf"(?:^|\s){re.escape(first)}\.\s", text)]
    for pos in reversed(matches):
        if len(letters) == 1 or f" {letters[1]}. " in text[pos:]:
            return text[:pos].strip()
    return text


# Option letters as typed on ExamTopics, including Cyrillic look-alikes ('В. Windows Hello').
_LETTER_CLASS = {"A": "[AА]", "B": "[BВ]", "C": "[CС]", "E": "[EЕ]", "H": "[HН]"}


def split_inline_options(text: str) -> tuple[str, dict[str, str]]:
    """Split 'Question? A. foo B. bar' into ('Question?', {'A': 'foo', 'B': 'bar'}).

    Newer scraper versions leave 'options' empty and append the options to the
    question text. Uses the last 'A.' that starts a run of consecutive letters
    (A., B., C., …) up to the end of the text; at least two options are required.
    """
    text = clean_ws(text)
    starts = [m.start() for m in re.finditer(rf"(?:^|(?<=\s)){_LETTER_CLASS['A']}\.\s", text)]
    for start in reversed(starts):
        markers = [(start, "A")]
        pos = start
        for letter in "BCDEFGH":
            m = re.compile(rf"\s{_LETTER_CLASS.get(letter, letter)}\.\s").search(text, pos + 2)
            if not m:
                break
            markers.append((m.start() + 1, letter))
            pos = m.start() + 1
        if len(markers) < 2:
            continue
        options: dict[str, str] = {}
        for i, (mpos, letter) in enumerate(markers):
            end = markers[i + 1][0] if i + 1 < len(markers) else len(text)
            options[letter] = text[mpos + 2:end].strip()
        if all(options.values()) and start > 0:
            return text[:start].strip(), options
    return text, {}


# Cloudflare hides e-mail addresses on ExamTopics; the scraper only sees this text.
EMAIL_PLACEHOLDER_RE = re.compile(r"\[email\s*protected\]", re.I)


def decode_cfemail(encoded: str) -> str | None:
    """Decode Cloudflare's data-cfemail hex string (first byte is the XOR key)."""
    try:
        data = bytes.fromhex(encoded.strip())
    except ValueError:
        return None
    if len(data) < 2:
        return None
    try:
        return bytes(b ^ data[0] for b in data[1:]).decode("utf-8")
    except UnicodeDecodeError:
        return None


def count_email_placeholders(text: str, options: dict[str, str]) -> int:
    return len(EMAIL_PLACEHOLDER_RE.findall(text or "")) + sum(
        len(EMAIL_PLACEHOLDER_RE.findall(v or "")) for _, v in sorted((options or {}).items()))


def apply_emails(text: str, options: dict[str, str], emails: list[str] | None
                 ) -> tuple[str, dict[str, str]]:
    """Put decoded addresses back in place of '[email protected]' (text first, then the
    options in letter order). Only if the numbers match; otherwise nothing changes."""
    if not emails or count_email_placeholders(text, options) != len(emails):
        return text, options
    it = iter(emails)

    def fill(value: str) -> str:
        return EMAIL_PLACEHOLDER_RE.sub(lambda _m: next(it), value or "")

    text = fill(text)
    return text, {k: fill(v) for k, v in sorted((options or {}).items())}


def parse_choose_count(text: str) -> int | None:
    m = _CHOOSE_RE.search(text or "")
    if not m:
        return None
    return _NUMBER_WORDS[m.group(1).lower()]


# --------------------------------------------------------------------- discussion


def parse_comment(raw: str, valid: set[str]) -> Comment:
    """Split a scraped comment into text, upvotes and selected answer.

    The scraper sometimes appends nested replies after the first
    'upvoted N times' – those replies are also present as separate entries,
    so everything after the first marker is dropped.
    """
    text = _SUBMIT_CANCEL_RE.sub("", clean_ws(raw))
    upvotes = 0
    m = _UPVOTED_RE.search(text)
    if m:
        upvotes = int(m.group(1))
        text = text[: m.start()].strip()
    else:
        text = re.sub(r"\s*\.\.\.\s*$", "", text)
    selected = None
    sm = _SELECTED_RE.match(text)
    if sm:
        token = sm.group(1)
        if _LETTERS_RE.match(token):
            letters = normalize_letters(token, valid)
            # Only accept if every letter of the token is a valid option.
            if letters and len(set(token.upper())) == len(letters):
                selected = letters
        text = text[sm.end():].strip()
    return Comment(text=text, upvotes=upvotes, selected=selected)


def count_selections(comments: list[Comment]) -> dict[str, int]:
    counter = Counter(c.selected for c in comments if c.selected)
    return dict(sorted(counter.items()))


# ------------------------------------------------------------------------- answer


def _best(counts: dict[str, int], prefer: str | None = None) -> str:
    """Key with the highest count; ties: `prefer` if tied, else alphabetical."""
    top = max(counts.values())
    tied = sorted(k for k, v in counts.items() if v == top)
    if prefer in tied:
        return prefer  # type: ignore[return-value]
    return tied[0]


def determine_answer(
    options: dict[str, str],
    choose_count: int | None,
    selection_counts: dict[str, int],
    vote_counts: dict[str, int] | None,
    most_voted: str | None,
    community_answer_raw: str | None,
) -> AnswerResult:
    valid = set(options)
    if not valid:
        return AnswerResult(None, None, None)

    sel = {normalize_letters(k, valid): 0 for k in selection_counts}
    for k, v in selection_counts.items():
        key = normalize_letters(k, valid)
        if key:
            sel[key] = sel.get(key, 0) + int(v)
    sel = {k: v for k, v in sel.items() if k and v > 0}
    sel_total = sum(sel.values())

    votes = {
        normalize_letters(k, valid): int(v)
        for k, v in (vote_counts or {}).items()
        if len(normalize_letters(k, valid)) == 1 and int(v or 0) > 0
    }
    mv = normalize_letters(most_voted, valid)
    if len(mv) != 1:
        mv = ""

    n = choose_count
    top_sel = _best(sel) if sel else None
    is_multi = (n is not None and n > 1) or (n is None and top_sel is not None and len(top_sel) > 1)

    if is_multi:
        candidates = {k: v for k, v in sel.items() if n is None or len(k) == n}
        if candidates:
            best = _best(candidates)
            return AnswerResult(best, round(candidates[best] / sel_total, 4), BASIS_DISCUSSION)
        if votes and n and len(votes) >= n:
            ranked = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
            answer = "".join(sorted(k for k, _ in ranked))
            voters = sum(votes.values()) / n
            consensus = min(1.0, min(v for _, v in ranked) / voters) if voters else None
            return AnswerResult(answer, round(consensus, 4) if consensus is not None else None,
                                BASIS_VOTE_COUNTS)
        # A single letter cannot be a complete answer for "choose N" -> undeterminable.
        if n is None and mv:
            return AnswerResult(mv, None, BASIS_MOST_VOTED)
        return AnswerResult(None, None, None)

    if votes:
        best = _best(votes, prefer=mv or None)
        return AnswerResult(best, round(votes[best] / sum(votes.values()), 4), BASIS_VOTE_COUNTS)
    singles = {k: v for k, v in sel.items() if len(k) == 1}
    if singles:
        best = _best(singles, prefer=mv or None)
        return AnswerResult(best, round(singles[best] / sel_total, 4), BASIS_DISCUSSION)
    if mv:
        return AnswerResult(mv, None, BASIS_MOST_VOTED)
    m = _COMMUNITY_LETTER_RE.match(community_answer_raw or "")
    if m and m.group(1).upper() in valid:
        return AnswerResult(m.group(1).upper(), None, BASIS_COMMUNITY_ANSWER)
    return AnswerResult(None, None, None)


# ----------------------------------------------------------------- exam metadata


def parse_exam_info(question_no: str, url: str) -> tuple[str | None, str | None, int | None, int | None]:
    """Returns (exam_code, vendor, topic, number)."""
    code = vendor = None
    topic = number = None
    um = _URL_RE.search(url or "")
    if um:
        vendor = um.group("vendor").lower()
        code = um.group("code").upper()
        topic, number = int(um.group("topic")), int(um.group("number"))
    qm = _QNO_RE.search(question_no or "")
    if qm:
        code = clean_ws(qm.group("code"))
        topic, number = int(qm.group("topic")), int(qm.group("number"))
    return code, vendor, topic, number


def exam_code_from_filename(filename: str) -> str | None:
    """'SC-300 questions.json' -> 'SC-300'. Best effort, there is no fixed format."""
    stem = PurePath(filename).name
    stem = re.sub(r"\.json$", "", stem, flags=re.I)
    stem = re.sub(r"(?<![A-Za-z])(partial|questions?)(?![A-Za-z])", " ", stem, flags=re.I)
    stem = re.sub(r"[\s_]+", " ", stem).strip(" -_")
    return stem or None


def looks_partial(filename: str) -> bool:
    return "partial" in PurePath(filename).name.lower()


# --------------------------------------------------------------------- hashing


def compute_content_hash(text: str, options: dict[str, str], answer: str | None) -> str:
    payload = json.dumps(
        {
            "text": clean_ws(text),
            "options": {k: clean_ws(v) for k, v in sorted(options.items())},
            "answer": answer or "",
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------ record


def parse_question(raw: Any) -> ParsedQuestion:
    if not isinstance(raw, dict):
        raise ParseError("Eintrag ist kein Objekt")
    url = clean_ws(raw.get("url"))
    if not url:
        raise ParseError("Feld 'url' fehlt")
    raw_options = raw.get("options")
    if raw_options is None:
        raw_options = {}
    if not isinstance(raw_options, dict):
        raise ParseError("Feld 'options' ist kein Objekt")
    options = {
        str(k).strip().upper(): clean_ws(str(v))
        for k, v in raw_options.items()
        if str(k).strip() and len(str(k).strip()) == 1 and str(k).strip().isalpha()
    }
    options = dict(sorted(options.items()))
    question_raw = raw.get("question")
    if not isinstance(question_raw, str) or not question_raw.strip():
        raise ParseError("Feld 'question' fehlt oder ist leer")
    text = strip_question_text(question_raw, options)
    if not options:
        text, options = split_inline_options(text)
    if not text:
        raise ParseError("Fragetext ist leer")

    question_no = clean_ws(raw.get("question_no"))
    exam_code, vendor, topic, number = parse_exam_info(question_no, url)

    valid = set(options)
    discussion_raw = raw.get("discussion") or []
    if not isinstance(discussion_raw, list):
        raise ParseError("Feld 'discussion' ist keine Liste")
    comments = [parse_comment(str(c), valid) for c in discussion_raw if clean_ws(str(c))]
    comments = [c for c in comments if c.text or c.selected]
    selection_counts = count_selections(comments)

    vote_counts_raw = raw.get("vote_counts") or {}
    vote_counts: dict[str, int] = {}
    if isinstance(vote_counts_raw, dict):
        for k, v in vote_counts_raw.items():
            try:
                vote_counts[str(k).upper()] = int(v)
            except (TypeError, ValueError):
                continue
    most_voted = clean_ws(raw.get("most_voted")) or None
    community_raw = clean_ws(raw.get("community_answer")) or None

    choose_count = parse_choose_count(text)
    result = determine_answer(options, choose_count, selection_counts, vote_counts,
                              most_voted, community_raw)
    if not options or not result.answer:
        kind = KIND_FLASHCARD
    elif len(result.answer) > 1 or (choose_count or 1) > 1:
        kind = KIND_MULTI
    else:
        kind = KIND_SINGLE
    if kind == KIND_MULTI and choose_count is None:
        choose_count = len(result.answer or "")
    elif kind == KIND_SINGLE:
        choose_count = 1

    return ParsedQuestion(
        url=url,
        question_no=question_no,
        exam_code=exam_code,
        vendor=vendor,
        topic=topic,
        number=number,
        text=text,
        options=options,
        kind=kind,
        choose_count=choose_count,
        community_answer=result.answer,
        community_consensus=result.consensus,
        answer_basis=result.basis,
        community_answer_raw=community_raw,
        most_voted=most_voted,
        vote_counts=vote_counts,
        discussion=comments,
        selection_counts=selection_counts,
        content_hash=compute_content_hash(text, options, result.answer),
    )


def load_records(data: bytes | str) -> list[Any]:
    try:
        parsed = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ParseError(f"Ungültiges JSON: {exc}") from exc
    if not isinstance(parsed, list):
        raise ParseError("JSON muss eine Liste von Fragen sein")
    return parsed
