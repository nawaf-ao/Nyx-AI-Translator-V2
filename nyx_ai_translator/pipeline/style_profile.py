"""Optional Netflix-Arabic style profile (Phase 24 Gate 7): warnings only, dialogue only, off by default.

Owner rules: never shorten or measure signs, on-screen text, songs, titles or notes; never delete text,
never retry in a loop, never summarise meaning away. The checks only ADD warnings to QA and the review
table. Optional shortening (off by default) asks once per over-long dialogue line and keeps the answer
only if it is strictly shorter and keeps every name, number, negation and protected marker.

Rules follow the public Netflix Arabic Timed Text Style Guide (facts, no third-party code): 42 characters
per line, 20 characters per second (adult programmes), two lines, no "?!"/"!?" combinations, the single
ellipsis character, no space before punctuation, no Latin URLs/e-mails/hashtags, hyphen plus space for
two speakers, and no line break between the vocative particle and the person addressed.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from nyx_ai_translator.languages import target_is_arabic
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.pipeline.cue_evidence import STYLE

PROFILES = ("off", "netflix-arabic")
CHARS_PER_LINE, CHARS_PER_SECOND, MAX_LINES = 42, 20.0, 2
DIRECTION_MARKS_RE = re.compile("[\u200e\u200f\u061c\u2066-\u2069\u202a-\u202e]")
PROTECTED_RE = re.compile(r"<(?:TAG|INLINE_TAG|NYX_LITERAL)_\d+>|\{[^{}]*\}")
BREAK_RE = re.compile(r"<ASS_BREAK_\d+>|\\[Nn]|\r?\n")
SIGN_STYLE_WORDS = frozenset(("sign", "signs", "song", "songs", "title", "titles", "karaoke", "lyric", "lyrics",
                              "op", "ed", "insert", "note", "notes", "caption", "captions", "tl", "tn"))
# Negations that must survive a shortened line (each occurrence).
NEGATIONS = ("لا", "لم", "لن", "ليس", "ليست", "لست", "لسنا", "ليسوا", "لستم", "ما", "غير", "بدون", "دون", "إلا")
ARABIC_LETTER_RE = re.compile("[\u0600-\u06ff]")


def presentation_kind(unit: TranslationUnit) -> str:
    """'sign' for on-screen text, songs, titles and notes; 'dialogue' otherwise (conservative: unsure = sign)."""
    style = (unit.tags.get(STYLE.tag) or "").casefold()
    if any(word in SIGN_STYLE_WORDS for word in re.findall(r"[a-z]+", style)):
        return "sign"
    original = unit.original_text or ""
    if re.search(r"\\(?:pos|move|an[789])\b", original):
        return "sign"
    plain = " ".join(PROTECTED_RE.sub(" ", BREAK_RE.sub(" ", unit.text or "")).split())
    if re.fullmatch(r"[\[(（【♪♫#*].*[\])）】♪♫#*]", plain) or plain.startswith(("♪", "♫", "#")):
        return "sign"  # bracketed notes, sound captions and song lines
    if re.match(r"(?i)(?:t/?n|tl note|translator'?s? note)\s*:", plain):
        return "sign"
    letters = [c for c in plain if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters if c.isascii()) and all(c.isascii() for c in letters):
        return "sign"  # ALL-CAPS on-screen text in SRT sources
    return "dialogue"


def visible(text: str) -> str:
    return " ".join(DIRECTION_MARKS_RE.sub("", PROTECTED_RE.sub("", BREAK_RE.sub(" ", text or ""))).split())


def visible_lines(text: str) -> list[str]:
    lines = BREAK_RE.split(DIRECTION_MARKS_RE.sub("", PROTECTED_RE.sub("", text or "")))
    return [" ".join(line.split()) for line in lines if line.strip()]


def _seconds(value: str) -> float | None:
    match = re.match(r"(?:(\d+):)?(\d+):(\d+)[,.](\d+)", (value or "").strip())
    if not match:
        return None
    return (int(match.group(1) or 0) * 3600 + int(match.group(2)) * 60 + int(match.group(3))
            + float("0." + match.group(4)))


def line_issues(translated: str, duration: float | None) -> list[tuple[str, str]]:
    """(code, message) warnings for one dialogue cue's translation."""
    issues: list[tuple[str, str]] = []
    lines = visible_lines(translated)
    text = visible(translated)
    longest = max((len(line) for line in lines), default=0)
    if longest > CHARS_PER_LINE:
        issues.append(("style-line-length", f"line of {longest} characters (limit {CHARS_PER_LINE})"))
    if len(lines) > MAX_LINES:
        issues.append(("style-line-count", f"{len(lines)} lines (limit {MAX_LINES})"))
    if duration and duration > 0 and len(text) / duration > CHARS_PER_SECOND:
        issues.append(("style-reading-speed",
                       f"{len(text) / duration:.1f} characters per second (limit {CHARS_PER_SECOND:g})"))
    if re.search(r"[?؟]\s*!|!\s*[?؟]", text):
        issues.append(("style-interrobang", "uses a ?! or !? combination"))
    if "..." in text:
        issues.append(("style-ellipsis", "three dots instead of the single ellipsis character …"))
    # per displayed line: punctuation that starts the next line is a line-break matter, not a typed space
    if any(re.search(r"\S\s+(?:[،؛؟!:,;?]|\.(?!\.))", line) for line in lines):
        issues.append(("style-space-before-punctuation", "space before punctuation"))
    if re.search(r"(?i)\b(?:https?://|www\.)\S+|\b[\w.+-]+@[\w-]+\.[\w.]+|(?<!\w)#[A-Za-z]\w*", text):
        issues.append(("style-latin-url", "Latin URL, e-mail or hashtag in the Arabic text"))
    turns = [line for line in lines if line.startswith("-")]
    if len(turns) >= 2 and any(re.match(r"-[^\s-]", line) for line in turns):
        issues.append(("style-two-speaker-hyphen", "two-speaker lines need a hyphen followed by a space"))
    if len(lines) >= 2 and any(re.search(r"(?:^|\s)(?:يا|أيها|أيتها)$", line) for line in lines[:-1]):
        issues.append(("style-vocative-break", "line break between the vocative particle and the person addressed"))
    return issues


def profile_issues(doc: SubtitleDocument, translations: dict[str, str], target_language: str,
                   profile: str) -> list[dict[str, Any]]:
    """Warnings for dialogue cues only. Signs, songs, titles and notes are never measured."""
    if profile != "netflix-arabic" or not target_is_arabic(target_language):
        return []
    found: list[dict[str, Any]] = []
    for unit in doc.units:
        if presentation_kind(unit) != "dialogue":
            continue
        translated = translations.get(unit.id)
        if not translated or not ARABIC_LETTER_RE.search(translated):
            continue
        start, end = _seconds(unit.tags.get("__start__", "")), _seconds(unit.tags.get("__end__", ""))
        duration = end - start if start is not None and end is not None else None
        for code, message in line_issues(translated, duration):
            found.append({"unit_id": unit.id, "category": "translation", "severity": "warning", "code": code,
                          "message": f"Netflix-Arabic style: {message}"})
    return found


def needs_shortening(unit: TranslationUnit, translated: str, duration: float | None) -> bool:
    codes = {code for code, _m in line_issues(translated, duration)}
    return presentation_kind(unit) == "dialogue" and bool(codes & {"style-line-length", "style-reading-speed"})


def _negative_count(text):
    words = _words(_DIACRITICS.sub("", text))
    return sum(word in NEGATIONS or (word[0] in "وف" and word[1:] in NEGATIONS) for word in words)


def _explicit_address(text):
    return set(re.findall(r"(?<!\w)[وف]?(أنتما|أنتم|أنتن|أنتَ|أنتِ)(?!\w)", text))


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text)


def accept_shorter(draft: str, candidate: str, protected_terms: list[str] | tuple[str, ...] = ()) -> tuple[bool, str]:
    """Keep a shortened line only if strictly shorter and nothing that carries meaning was dropped."""
    if not candidate or not candidate.strip():
        return False, "empty"
    from nyx_ai_translator.pipeline.qa import rewrite_damage
    from nyx_ai_translator.pipeline.quality import lost_term
    damage = rewrite_damage(draft, candidate)
    if damage:
        return False, damage
    plain_draft, plain_candidate = visible(draft), visible(candidate)
    if len(plain_candidate) >= len(plain_draft):
        return False, "not shorter"
    if _negative_count(plain_candidate) < _negative_count(plain_draft):
        return False, "negation dropped"
    after = Counter(_words(plain_candidate))
    latin_before = Counter(w for w in _words(plain_draft) if re.fullmatch(r"[A-Z][\w'-]*", w))
    if any(after[w] < n for w, n in latin_before.items()):
        return False, "name dropped"
    marked = re.findall(r'\(([\u0600-\u06ff]+)\)|"([\u0600-\u06ff]+)"', plain_draft)
    if lost_term(plain_draft, plain_candidate, (*protected_terms, *(a or b for a, b in marked))):
        return False, "name dropped"
    for signal, label in ((_feminine_you, "addressee gender changed"), (_plural_or_dual_you, "addressee number changed")):
        if signal(plain_draft) and not signal(plain_candidate):
            return False, label
    explicit = _explicit_address(plain_draft)
    if explicit and _explicit_address(plain_candidate) - explicit:
        return False, "addressee changed"
    from nyx_ai_translator.pipeline.output_guards import cue_issues
    if cue_issues(draft, candidate, "ar"):
        return False, "output check failed"
    return True, "ok"


_DIACRITICS = re.compile("[ً-ٰٟ]")
# Second-person feminine singular: imperfect ت...ين (ترين، تشاهدين، تريدين), أنتِ, and a kasra-marked كِ / تِ.
_FEM_YOU = re.compile(r"(?<![^\s\W])(?:[وفأ]?ت[؀-ۿ]{1,}ين)(?![؀-ۿ])|أنتِ|[كت]ِ(?![؀-ۿ])")
# Second-person dual/plural: أنتما، أنتم، أنتن and verb endings تما / تم / تن / ون after ت.
_PLURAL_YOU = re.compile(r"أنتما|أنتم|أنتن|(?<![؀-ۿ])[وفأ]?ت[؀-ۿ]+(?:ون|ان)(?![؀-ۿ])")


def _feminine_you(text: str) -> bool:
    return bool(_FEM_YOU.search(text))


def _plural_or_dual_you(text: str) -> bool:
    return bool(_PLURAL_YOU.search(_DIACRITICS.sub("", text)))
