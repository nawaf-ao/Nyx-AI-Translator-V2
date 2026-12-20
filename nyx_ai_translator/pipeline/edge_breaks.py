"""Conservative, provider-free repair for a single displaced SRT wrapping break."""

import re
import unicodedata

from nyx_ai_translator.models import SubtitleDocument
from .wrap_groups import preferred_wrap


_MARK = "<ASS_BREAK_1>"
_BREAK = re.compile(r"<ASS_BREAK_\d+>")
_STYLE = re.compile(r"<(?:TAG|INLINE_TAG)_\d+>|\{[^{}]*\}|[\u200e\u200f\u202a-\u202e]")


def occupied_lines(text):
    """One-based displayed lines with actual content, excluding parser markup."""
    return [i for i, segment in enumerate(_BREAK.split(text), 1)
            if _STYLE.sub("", segment).strip()]


def displaced_edge_break(unit, target):
    """Report any newly empty protected line; source-empty boundaries may be intentional."""
    source = unit.text
    markers = _BREAK.findall(source)
    if not markers or _BREAK.findall(target) != markers:
        return False
    left, right = _BREAK.split(source), _BREAK.split(target)
    return any(_STYLE.sub("", left[i]).strip() and not _STYLE.sub("", right[i]).strip()
               for i in range(len(left)))


def punctuation_edge(unit, target):
    """Warn on newly punctuation-only lines, preserving intentional source layout."""
    markers = _BREAK.findall(unit.text)
    if not markers or markers != _BREAK.findall(target):
        return False
    for before, after in zip(_BREAK.split(unit.text), _BREAK.split(target)):
        text = _STYLE.sub("", after).strip()
        if (text and any(c.isalpha() for c in _STYLE.sub("", before))
                and all(c.isspace() or unicodedata.category(c).startswith("P") for c in text)):
            return True
    return False


_UNSAFE = re.compile(r"[<>{}\[\]♪♫♬#\\\r\n]|(?:^|(?<=\s))[-–—]\s|:\s")


def repair_plain_srt_wraps(doc: SubtitleDocument, mapping: dict[str, str], *, line_width=42) -> list[str]:
    """Keep text, punctuation and unaffected whitespace; never guess in styled cues."""
    fixed: list[str] = []
    if doc.format != "srt":
        return fixed
    for u in doc.units:
        target = mapping.get(u.id, "")
        if (
            u.tags.get(_MARK) != "\n"
            or u.text.count(_MARK) != 1
            or target.count(_MARK) != 1
        ):
            continue
        left, right = u.text.split(_MARK)
        tl, tr = target.split(_MARK)
        if not (left.strip() and right.strip()) or bool(tl.strip()) == bool(tr.strip()):
            continue
        if any(
            _UNSAFE.search(s.strip()) or s.lstrip().startswith(("-", "–", "—"))
            for s in (left, right, tl, tr)
        ):
            continue
        words = (tl if tl.strip() else tr).strip()
        # Cut only at an existing ordinary space between letters/words. Preserve
        # NBSP, multi-space alignment, and whitespace used as punctuation spacing.
        gaps = [
            m
            for m in re.finditer(r"(?<=\S) (?=\S)", words)
            if any(c.isalnum() for c in words[: m.start()].rsplit(" ", 1)[-1])
            and any(c.isalnum() for c in words[m.end() :].split(" ", 1)[0])
        ]
        if not gaps:
            continue
        ideal = (
            len(words) * len(left.strip()) / (len(left.strip()) + len(right.strip()))
        )
        gap = min(gaps, key=lambda m: abs(m.start() - ideal))
        at, = preferred_wrap(words, [m.start() for m in gaps], [gap.start()], line_width)
        mapping[u.id] = words[:at] + _MARK + words[at + 1:]
        fixed.append(u.id)
    return fixed
