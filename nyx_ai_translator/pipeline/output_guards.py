"""Output guards (Phase 24 Gate 2): cheap local checks on a provider's batch reply.

They catch failures that ID and JSON validation cannot see: two cues' meaning merged into one with
the gap padded, a line that slid onto the wrong cue (seen as one translation repeated for different
sources), Persian/Urdu letters in Arabic output, assistant chatter, an error message saved as a
translation, and leaked JSON. A flagged cue is never deleted or rewritten: the scheduler asks for it
again, and only accepted cues reach the context history and memory. Rules are precision-first
(owner rule: false flags on good lines 0%, at most 1%); each needs clear evidence.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from difflib import SequenceMatcher
from typing import Iterable

from nyx_ai_translator.languages import target_is_arabic

PLACEHOLDER_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>")
BIDI_RE = re.compile("[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# Letters used by Persian/Urdu but not by Arabic (Arabic writes ي ك, never ی ک).
PERSIAN_URDU_LETTERS = frozenset("پچژگکیٹڈڑںےۀ")
# An inability to translate can itself be dialogue. Retain assistant framing
# and refusals of assistance explicitly tied to a translation request.
CHAT_EN_RE = re.compile(
    r"\b(?:here(?:'s| is| are) (?:the|your|my) (?:translation|translations|translated|subtitles?)|as an ai\b|"
    r"i(?: cannot| can['’]t|['’]m unable to| am unable to) "
    r"(?:help with|assist)\b[^.!?;]{0,40}\btranslat|"
    r"translations? (?:below|follows?)\b|sure[,!] here (?:is|are)\b)",
    re.IGNORECASE,
)
CHAT_AR_RE = re.compile(
    r"(?:إليك(?:م)? (?:ال)?ترجم|ها هي (?:ال)?ترجم|فيما يلي (?:ال)?ترجم|بصفتي (?:نموذج|مساعد)|"
    r"كنموذج (?:ذكاء|لغوي)|لا أستطيع المساعدة[^.!؟؛]{0,40}ترجم|الترجمة المطلوبة)"
)
# Transport and envelope errors are handled before this point. An error
# label alone could be a sign or speech. Require a code or service diagnostic.
ERROR_RE = re.compile(
    r"(?:^traceback \(most recent call last\):|^(?:error|exception|traceback)\b\W*[45]\d\d\b|"
    r"\b[45]\d\d\b[^\n]{0,30}\b(?:gateway|time-?out|error|unavailable|"
    r"too many requests|bad request)\b|\b(?:rate limit(?:ed)?|internal server error|service unavailable)\b)",
    re.IGNORECASE,
)
STRUCTURE_RE = re.compile(r"""[{\[]\s*["']?(?:id|text|translation)["']?\s*:|["'](?:id|text|translation)["']\s*:""",
                          re.IGNORECASE)


SENTENCE_END_RE = re.compile(r"[.!?…。！？]['\"”’)\]]*\s*$")
# Unambiguous English words only: short romanized Japanese ("no", "de", "to", "wa") must not count.
ENGLISH_FUNCTION_WORDS = frozenset(
    "the an of in on at for with and or but is are was were been you she it we they me him her us them my your "
    "his its our their this that what who where when why how not yes does did will can just if from by all "
    "shall have has".split()
)


def _similar(a: str, b: str) -> bool:
    words_a, words_b = set(a.split()), set(b.split())
    jaccard = len(words_a & words_b) / max(1, len(words_a | words_b))
    return jaccard >= 0.6 or SequenceMatcher(None, a, b).ratio() >= 0.8


ROMAJI_WORD_RE = re.compile(r"^(?:(?:[kgsztdnhbpmyrwfj]|sh|ch|ts|ky|gy|ny|hy|my|ry|by|py)?[aeiou]+n?|n)+$")


def _romanized_japanese(text: str) -> bool:
    words = text.split()
    return len(words) >= 3 and sum(bool(ROMAJI_WORD_RE.match(w)) for w in words) >= 0.8 * len(words) and not any(
        w in ENGLISH_FUNCTION_WORDS for w in words)


def _other_language_twin(a: str, b: str) -> bool:
    """A lyric shown twice (romanized Japanese original + English) legitimately shares one translation."""
    return _romanized_japanese(a) != _romanized_japanese(b)


# Direction overrides/embeddings/isolates, LRM/RLM/ALM, zero-width space, word joiner and BOM. ZWNJ (U+200C)
# and ZWJ (U+200D) are kept: Persian, Urdu and Indic spelling depends on them.
SOURCE_CONTROLS_RE = re.compile("[\u200b\u200e\u200f\u061c\u202a-\u202e⁠\u2066-\u2069\ufeff]")


def strip_source_controls(text: str) -> str:
    return SOURCE_CONTROLS_RE.sub("", text or "")


def visible(text: str) -> str:
    return " ".join(BIDI_RE.sub("", PLACEHOLDER_RE.sub(" ", text or "")).split())


def _letters(text: str) -> int:
    return sum(1 for char in text if char.isalpha())


def short_reply(target: str, sources) -> bool:
    return _words(visible(target)) < 3 and short_sources(sources)


def short_sources(sources) -> bool:
    return all(_letters(visible(s)) < 20 for s in sources)


def _words(text: str) -> int:
    return len(re.findall(r"[^\W\d_]+", text))


def _norm(text: str) -> str:
    stripped = "".join(c for c in unicodedata.normalize("NFKD", visible(text)) if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"[^\W_]+", stripped.casefold()))


def cutoff_suspected(source: str, translated: str) -> bool:
    src, out = visible(source), visible(translated)
    return bool(out and translated.endswith(" ") and len(src.split()) >= 4
                and re.search(r"[,;:.!?…]$", src) and out[-1].isalpha()
                and (len(out.split()) == 1 or len(out) < len(src) * .73)
                and not re.search(r"[\u3040-\u30ff\u3400-\u9fff\u0e00-\u0e7f]", src + out))


LEFTOVER_MARK_RE = re.compile(r"[⟦⟧]")
ASS_OVERRIDE_RE = re.compile(r"\{[^{}\n]*\}")
LEFTOVER_MARK = "leftover internal marker"
UNBALANCED_BRACKETS = "unbalanced brackets; write each name as (Name) with one ( and one )"
# Issues that may stay after the one retry: the translation is still better than keeping the English line.
SOFT_ISSUES = frozenset({UNBALANCED_BRACKETS})


def leftover_marker(source: str, translated: str) -> bool:
    """A Nyx-style marker such as ⟦name⟧ that the source did not contain. Never valid subtitle text."""
    return len(LEFTOVER_MARK_RE.findall(translated or "")) > len(LEFTOVER_MARK_RE.findall(source or ""))


def _brackets_balanced(text: str) -> bool:
    text = ASS_OVERRIDE_RE.sub("", PLACEHOLDER_RE.sub(" ", text or ""))
    for left, right in (("(", ")"), ("（", "）")):
        depth = 0
        for char in text:
            if char == left:
                depth += 1
            elif char == right:
                depth -= 1
                if depth < 0:
                    return False
        if depth:
            return False
    return True


def unbalanced_brackets(source: str, translated: str) -> bool:
    """The reply opened a bracket it never closed (or the reverse) while the source line was balanced."""
    return bool(translated) and _brackets_balanced(source) and not _brackets_balanced(translated)


FRAGMENT_PADDING = "word replaced with punctuation; review the adjacent fragments together"


def cue_issues(source: str, translated: str, target_language: str = "ar") -> list[str]:
    """Problems visible in one cue alone (also used as QA warnings for single-cue retries)."""
    src, out = visible(source), visible(translated)
    issues: list[str] = []
    if not out:
        return issues  # empty output is already a validation error elsewhere
    # A hanging space AND an unfinished, contracting sentence; neither whitespace nor
    # brevity alone is enough. Restrict the word-count signal to space-delimited text.
    if cutoff_suspected(source, translated):
        issues.append("possible cut-off reply ending in a space; return the complete sentence")
    if target_is_arabic(target_language):
        foreign = [c for c in out if c in PERSIAN_URDU_LETTERS and c not in src]
        if len(foreign) >= 2:
            issues.append("persian-urdu letters in arabic output")
    source_talks_about_it = bool(CHAT_EN_RE.search(src) or CHAT_AR_RE.search(src)
                                 or re.search(r"translat|ترجم|\bAI\b", src, re.IGNORECASE))
    if (CHAT_EN_RE.search(out) or CHAT_AR_RE.search(out)) and not source_talks_about_it:
        issues.append("assistant chatter instead of a translation")
    if ERROR_RE.search(out) and not ERROR_RE.search(src):
        issues.append("error message instead of a translation")
    if STRUCTURE_RE.search(out) and not STRUCTURE_RE.search(src):
        issues.append("leaked reply structure")
    if _letters(out) == 0 and not any(c.isdigit() for c in out) and _words(src) >= 2:
        issues.append("padding without words for a spoken line")
    elif _words(src) == 1 and all(c.isspace() or unicodedata.category(c).startswith("P") for c in out):
        issues.append(FRAGMENT_PADDING)
    if leftover_marker(source, translated):
        issues.append(LEFTOVER_MARK)
    if unbalanced_brackets(source, translated):
        issues.append(UNBALANCED_BRACKETS)
    return issues


def batch_issues(rows: Iterable[tuple[str, str, str]], target_language: str = "ar") -> dict[str, list[str]]:
    """``rows`` = (cue id, source text, translated text) of one reply, in order. Returns id -> reasons."""
    rows = list(rows)
    found: dict[str, list[str]] = {}

    def add(cue_id: str, reason: str) -> None:
        if reason not in found.setdefault(cue_id, []):
            found[cue_id].append(reason)

    for cue_id, source, translated in rows:
        for reason in cue_issues(source, translated, target_language):
            add(cue_id, reason)
    if len(rows) < 2:
        return found
    # One translation for different lines: the usual trace of a line that slid onto its neighbour.
    order = {cue_id: i for i, (cue_id, _s, _t) in enumerate(rows)}
    groups: dict[str, list[tuple[str, str]]] = {}
    for cue_id, source, translated in rows:
        key = _norm(translated)
        if key and _words(visible(translated)) >= 3:
            groups.setdefault(key, []).append((cue_id, _norm(source)))
    for members in groups.values():
        sources = sorted({s for _id, s in members})
        if len(members) < 2 or len(sources) < 2:
            continue
        if short_sources(sources):
            continue  # short exclamations and synonyms ("How exciting!" / "How thrilling!") may share a translation
        if any(_similar(a, b) or _other_language_twin(a, b) for i, a in enumerate(sources) for b in sources[i + 1:]):
            continue  # paraphrases, reordered words, or the same lyric shown in two languages
        for cue_id, _s in members:
            add(cue_id, "same translation for different lines")
        positions = sorted(order[cue_id] for cue_id, _s in members)
        if any(b - a == 1 for a, b in zip(positions, positions[1:])):
            # Neighbours sharing one translation is the trace of a slide: every line before them in this
            # reply may sit one cue off, so the whole reply is asked again.
            for cue_id, _s, _t in rows[:positions[-1] + 1]:
                add(cue_id, "lines slid onto the wrong cue")
    # Merge-and-pad: a much longer line next to a much shorter one, measured against this reply's own ratio.
    ratios = [(cue_id, _letters(visible(t)) / _letters(visible(s)))
              for cue_id, s, t in rows if _letters(visible(s)) >= 10]
    if len(ratios) >= 4:
        median = statistics.median(r for _id, r in ratios) or 1.0
        index = {cue_id: i for i, (cue_id, _s, _t) in enumerate(rows)}
        by_id = dict(ratios)
        for cue_id, ratio in ratios:
            if ratio < 1.8 * median:
                continue
            i = index[cue_id]
            for j in (i - 1, i + 1):
                if 0 <= j < len(rows):
                    other = rows[j][0]
                    earlier = rows[min(i, j)][1]
                    if not SENTENCE_END_RE.search(visible(earlier)):
                        continue  # one sentence split over two cues may be reflowed freely between them
                    short = by_id.get(other)
                    padded = "padding without words for a spoken line" in found.get(other, [])
                    long_source = _letters(visible(rows[j][1])) >= 20  # "What's with you?" -> "ما بك؟" is fine
                    if padded or (short is not None and long_source and short <= 0.45 * median):
                        add(cue_id, "two lines merged into one")
                        add(other, "two lines merged into one")
    return found
