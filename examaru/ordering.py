"""Ordering (drag & drop) questions: detection, set-up format, prefills (pure functions).

ExamTopics "DRAG DROP … perform in sequence" questions only show the actions in an
exhibit image. An admin sets them up once (Klären → Drag & Drop): the items are stored in
``AnswerOverride.items`` (letter → text) and the correct sequence in
``AnswerOverride.answer`` (order matters). Items not in the sequence are distractors.

Prefills come from the discussion (numbered sequences like ``1. … 2. … 3. …``) and from
OCR of the exhibit (``tesseract``, optional).
"""

from __future__ import annotations

import difflib
import re
import shutil
import string
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from examaru.parsing import _NUMBER_WORDS

LETTERS = string.ascii_uppercase
MAX_ITEMS = 26
MAX_STEPS = 16  # answer column is String(16)

_DRAG_DROP_RE = re.compile(r"\bDRAG\s+DROP\b", re.I)
_SEQUENCE_RE = re.compile(r"in sequence|correct order|arrange (?:them|then) in|in which order", re.I)
_STEP_COUNT_RE = re.compile(
    r"\bwhich\s+(two|three|four|five|six|seven|eight|[2-8])\s+(?:actions|steps|cmdlets|commands)\b",
    re.I)
_MORE_WORDS = {"seven": 7, "eight": 8}

# SQL counterpart of ``is_candidate`` (case-insensitive LIKE patterns).
SQL_DRAG_DROP = "%drag drop%"
SQL_SEQUENCE = ("%in sequence%", "%correct order%", "%arrange them in%", "%arrange then in%",
                "%in which order%")


def is_candidate(text: str | None) -> bool:
    """A drag & drop question that asks for an order of actions."""
    text = text or ""
    return bool(_DRAG_DROP_RE.search(text) and _SEQUENCE_RE.search(text))


def step_count(text: str | None) -> int | None:
    """Number of steps asked for ("Which three actions …"), if stated."""
    m = _STEP_COUNT_RE.search(text or "")
    if not m:
        return None
    word = m.group(1).lower()
    return int(word) if word.isdigit() else (_NUMBER_WORDS.get(word) or _MORE_WORDS.get(word))


# ------------------------------------------------------------------ set-up text format


@dataclass
class Spec:
    items: dict[str, str]  # letter -> text
    answer: str  # letters in the correct order


def parse_spec(text: str) -> Spec:
    """Parse the set-up text: one item per line, ``N | text`` for step N of the correct
    order, ``- | text`` or a plain line for a distractor. Letters follow the line order."""
    steps: dict[int, str] = {}
    items: dict[str, str] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        pos: int | None = None
        if "|" in line:
            head, _, rest = line.partition("|")
            head, rest = head.strip(), rest.strip()
            if head.isdigit():
                pos = int(head)
            elif head not in ("", "-", "x", "X"):
                raise ValueError(f"Unbekannte Position „{head}“ – erlaubt sind Zahlen oder „-“.")
            line = rest
        if not line:
            continue
        if len(items) >= MAX_ITEMS:
            raise ValueError(f"Höchstens {MAX_ITEMS} Elemente.")
        letter = LETTERS[len(items)]
        items[letter] = line
        if pos is not None:
            if pos in steps:
                raise ValueError(f"Position {pos} ist doppelt vergeben.")
            steps[pos] = letter
    if len(steps) < 2:
        raise ValueError("Bitte mindestens zwei Schritte mit Position (1 | …, 2 | …) angeben.")
    if sorted(steps) != list(range(1, len(steps) + 1)):
        raise ValueError("Die Positionen müssen lückenlos bei 1 beginnen (1, 2, 3 …).")
    if len(steps) > MAX_STEPS:
        raise ValueError(f"Höchstens {MAX_STEPS} Schritte.")
    return Spec(items=items, answer="".join(steps[i] for i in sorted(steps)))


def format_spec(items: dict[str, str], answer: str) -> str:
    pos = {letter: i + 1 for i, letter in enumerate(answer)}
    return "\n".join(f"{pos.get(letter, '-')} | {text}" for letter, text in items.items())


def format_prefill(lines: list[str], sequence: list[str], use_step_text: bool = False) -> str:
    """Set-up text from OCR lines (all items) and a sequence of step texts (discussion).
    Steps are matched to the OCR items; unmatched steps are added as new items. With
    ``use_step_text`` matched items get the text of the step (e.g. to fix OCR errors)."""
    items = list(lines)
    positions: dict[int, int] = {}
    for n, step in enumerate(sequence, start=1):
        i = best_match(step, items, exclude=set(positions))
        if i is None:
            items.append(step)
            i = len(items) - 1
        elif use_step_text:
            items[i] = step
        positions[i] = n
    return "\n".join(f"{positions.get(i, '-')} | {text}" for i, text in enumerate(items))


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\s+", " ", text.lower())).strip()


def best_match(text: str, candidates: list[str], exclude: set[int] | None = None,
               cutoff: float = 0.6) -> int | None:
    best, best_ratio = None, cutoff
    a = _norm(text)
    for i, cand in enumerate(candidates):
        if exclude and i in exclude:
            continue
        b = _norm(cand)
        ratio = difflib.SequenceMatcher(None, a, b).ratio()
        if a and b and (a in b or b in a):
            ratio = max(ratio, 0.9)
        if ratio > best_ratio:
            best, best_ratio = i, ratio
    return best


# ------------------------------------------------------------------ discussion


_STEP_MARK_RE = re.compile(r"(?:(?<=\s)|^)(?:step\s*)?([1-9])\s*(?:[.):\-–]|\s-)\s+", re.I)
_ARROW_RE = re.compile(r"\s*(?:→|->|=>|⇒)\s*")
_URL_RE = re.compile(r"https?://\S+")


_TRAILER_RE = re.compile(r"\s*\b(?:references?|refs?|sources?|links?)\b\s*[:\-–]*\s*$", re.I)


def _clean_step(text: str) -> str:
    text = _URL_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" ,;")
    text = _TRAILER_RE.sub("", text).strip(" ,;-–")
    return text[:300]


def parse_sequence(comment: str) -> list[str] | None:
    """A numbered (1. … 2. …) or arrow (a → b → c) sequence in a comment, else None."""
    text = _URL_RE.sub(" ", comment or "")
    marks = list(_STEP_MARK_RE.finditer(text))
    # Keep the first run of consecutive numbers starting at 1.
    run: list[re.Match] = []
    for m in marks:
        n = int(m.group(1))
        if n == len(run) + 1:
            run.append(m)
        elif n == 1 and len(run) < 2:
            run = [m]
    if len(run) >= 2:
        steps = []
        for i, m in enumerate(run):
            end = run[i + 1].start() if i + 1 < len(run) else len(text)
            steps.append(_clean_step(text[m.end():end]))
        # The last step runs to the end of the comment: cut trailing remarks.
        steps[-1] = re.split(r"(?<=[.!?])\s+(?=[A-Z])", steps[-1])[0].rstrip(".")
        steps = [s.rstrip(".") for s in steps]
        return steps if all(steps) else None
    if _ARROW_RE.search(text):
        parts = [_clean_step(p) for p in _ARROW_RE.split(text.strip())]
        if len(parts) >= 2:
            parts[0] = re.split(r"[:\n]\s*", parts[0])[-1]
            parts[-1] = re.split(r"(?<=[.!?])\s+(?=[A-Z])", parts[-1])[0]
            parts = [p.rstrip(".") for p in parts]
            if all(parts) and all(len(p) <= 200 for p in parts):
                return parts
    return None


def discussion_sequences(discussion: list[dict] | None) -> list[dict]:
    """Sequences proposed in the discussion, merged by similarity, best first.
    Score = number of comments + their upvotes."""
    groups: list[dict] = []
    for c in discussion or []:
        seq = parse_sequence(str(c.get("text") or ""))
        if not seq:
            continue
        weight = 1 + int(c.get("upvotes") or 0)
        key = [_norm(s) for s in seq]
        for g in groups:
            if len(g["key"]) == len(key) and all(
                    difflib.SequenceMatcher(None, a, b).ratio() > 0.75
                    for a, b in zip(g["key"], key)):
                g["score"] += weight
                g["comments"] += 1
                break
        else:
            groups.append({"steps": seq, "key": key, "score": weight, "comments": 1})
    groups.sort(key=lambda g: -g["score"])
    return [{"steps": g["steps"], "score": g["score"], "comments": g["comments"]} for g in groups]


# ------------------------------------------------------------------ OCR


_HEADER_WORDS = {"actions", "action", "answer", "area", "steps", "commands", "cmdlets", "list", "of"}


def _is_header(text: str) -> bool:
    words = _norm(text).split()
    return bool(words) and all(w in _HEADER_WORDS for w in words)


# Icons in the exhibits are read as stray symbols ("©", "Q)", "|").
_JUNK_RE = re.compile(r"[\W_]+|[A-Za-z0-9][)\]}>]|[(\[{<][A-Za-z0-9]")


def _is_junk(word: str) -> bool:
    return bool(_JUNK_RE.fullmatch(word))


def parse_tsv(tsv: str, side: str = "left") -> list[str]:
    """Items from tesseract TSV output: lines of the left column (list of actions) or,
    with ``side="right"``, of the answer area (solution images), grouped into items by
    vertical gaps; headers like "Actions" are dropped.

    The column boundary is the "Answer Area" header if found, else half the page width."""
    page_width = 0
    words: list[dict] = []
    for row in tsv.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        try:
            level = int(cols[0])
            left, top, width, height = (int(c) for c in cols[6:10])
            conf = float(cols[10])
        except ValueError:
            continue
        if level == 1:
            page_width = width
            continue
        text = cols[11].strip().strip("‘’'\"|")
        if level != 5 or not text or conf < 20 or _is_junk(text):
            continue
        words.append({"text": text, "left": left, "top": top, "height": height, "width": width,
                      "center": top + height / 2})
    # Icons (arrow buttons) are read as short "words" with a much taller box.
    if words:
        heights = sorted(w["height"] for w in words)
        typical = heights[len(heights) // 2]
        words = [w for w in words
                 if not (len(w["text"]) <= 3 and w["height"] > 2.2 * typical and w["width"] < 3 * w["height"])]
    # Column boundary: the word "Answer" directly followed by "Area".
    boundary = page_width / 2 if page_width else None
    ordered = sorted(words, key=lambda w: (round(w["center"] / 4), w["left"]))
    for a, b in zip(ordered, ordered[1:]):
        if (a["text"].lower() == "answer" and b["text"].lower().startswith("area")
                and abs(a["center"] - b["center"]) < a["height"] and a["left"] > 0):
            boundary = a["left"] - 2
            break
    if boundary is not None:
        words = [w for w in words if (w["left"] < boundary) == (side == "left")]
    # Own line grouping (tesseract sometimes joins lines of different heights). Words are
    # compared by the smaller height: tesseract occasionally reports far too tall boxes
    # (e.g. a wrapped word next to an icon), which would swallow the line above.
    lines: list[dict] = []
    for w in sorted(words, key=lambda w: w["center"]):
        line = next((ln for ln in lines
                     if abs(ln["center"] - w["center"]) < 0.6 * min(ln["ref"], w["height"])),
                    None)
        if line is None:
            line = {"words": [], "center": w["center"], "top": w["top"],
                    "bottom": w["top"] + w["height"], "height": w["height"], "ref": w["height"]}
            lines.append(line)
        line["words"].append(w)
        line["top"] = min(line["top"], w["top"])
        line["bottom"] = max(line["bottom"], w["top"] + w["height"])
        line["height"] = max(line["height"], w["height"])
        line["ref"] = min(line["ref"], w["height"])
    rows = []
    for line in sorted(lines, key=lambda ln: ln["top"]):
        text = " ".join(w["text"] for w in sorted(line["words"], key=lambda w: w["left"]))
        if text and not _is_header(text):
            rows.append({"text": text, "top": line["top"], "bottom": line["bottom"],
                         "height": line["height"]})
    if not rows:
        return []
    heights = sorted(r["height"] for r in rows)
    median = heights[len(heights) // 2] or 1
    items: list[str] = []
    prev = None
    for r in rows:
        continues = prev is not None and (r["top"] - prev["bottom"] < 0.8 * median
                                          or r["text"][:1].islower())
        if continues and items:
            items[-1] = f"{items[-1]} {r['text']}"
        else:
            items.append(r["text"])
        prev = r
    return [re.sub(r"\s+", " ", i).strip() for i in items if len(i) > 2]


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


UPSCALE_BELOW = 1600  # px width: exhibits are small, tesseract reads 2x enlarged text better


def _upscaled(path: Path, target: Path) -> Path:
    """A 2x enlarged grayscale copy of small images (Pillow), else the original path."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is a dependency
        return path
    try:
        with Image.open(path) as img:
            if img.width >= UPSCALE_BELOW:
                return path
            img = img.convert("L").resize((img.width * 2, img.height * 2), Image.LANCZOS)
            img.save(target, "PNG")
            return target
    except (OSError, ValueError):
        return path


def ocr_image(path: Path | str, side: str = "left", timeout: float = 60) -> list[str]:
    """Items read from an exhibit image with tesseract; [] if unavailable or failed."""
    if not tesseract_available():
        return []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            source = _upscaled(Path(path), Path(tmp) / "ocr.png")
            proc = subprocess.run(["tesseract", str(source), "stdout", "--psm", "6", "tsv"],
                                  capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return parse_tsv(proc.stdout, side)


def ocr_items(paths: list[Path], side: str = "left") -> list[str]:
    """OCR all exhibit images, de-duplicated (first image first)."""
    seen: dict[str, None] = {}
    for path in paths:
        if not Path(path).is_file():
            continue
        for item in ocr_image(path, side):
            if best_match(item, list(seen), cutoff=0.85) is None:
                seen[item] = None
    return list(seen)

