"""Opt-in export typography. Never identify a person from a speaker label or a guess."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

from nyx_ai_translator.pipeline.glossary import approved_forms, read_glossary, select_glossary

MARKS = {"quotes": ('"', '"'), "parentheses": ("(", ")")}
CONTROL = re.compile(r"(<[^<>\n]+>|\{[^{}\n]*\})")
AMBIGUOUS = frozenset("will may hope grace rose bill mark pat sue dawn summer faith he she they you i me us it".split())


def _word_char(c):
    return c.isalnum() or c in "_\u200c\u200d" or unicodedata.category(c).startswith("M")


def _whole_word(text, a, b):
    return not (a and _word_char(text[a-1]) or b < len(text) and _word_char(text[b]))


def _name(text):
    return (isinstance(text, str) and 0 < len(text) <= 80 and text == text.strip()
            and any(c.isalpha() for c in text)
            and all(c.isalpha() or c.isdecimal() or unicodedata.category(c).startswith("M")
                    or c in " .-'’・" for c in text))


def approved_pairs(cast, terms, glossary, source, target, *, selected=None):
    """Untyped glossary words need cast confirmation. Typed entries must be approved and in scope."""
    cast_names = {s for row in cast.get("cast", []) for s in [row["name"], *row.get("aliases", [])]}
    pairs = {}
    if selected is None:
        selected = select_glossary(read_glossary(glossary), source, target)
    if isinstance(selected, list):
        for row in selected:
            if "cue_scope" in row or not _name(row.get("source_term")):
                continue
            t = row.get("target_term") or row.get("suggested_target")
            for s in approved_forms(row):
                if _name(s) and _name(t) and (s in cast_names or row.get("category") in {"name", "person", "character", "character-name"}):
                    if terms.get(s, t) == t:
                        pairs.setdefault(s, set()).add(t)
    else:
        for s in cast_names:
            pairs.setdefault(s, set()).add(terms.get(s, s))
    return {s: next(iter(ts)) for s, ts in pairs.items()
            if len(ts) == 1 and _name(s) and _name(next(iter(ts))) and s.casefold() not in AMBIGUOUS}


def _pattern(words):
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(s) for s in sorted(words, key=lambda s: (-len(s), s))) + r")(?!\w)")


def _visible(control):
    return " " if control.startswith("<ASS_BREAK_") or control == "\n" else ""


def format_names(units, translated, pairs, mode, excluded=()):
    if mode == "off" or not pairs:
        return translated, 0
    left, right = MARKS[mode]
    source_pattern = _pattern(pairs)
    output, changed = dict(translated), 0
    for unit in units:
        if unit.id in excluded or "__verbatim__" in unit.tags or unit.id not in translated:
            continue
        source = CONTROL.sub(lambda m: _visible(m[0]), unit.text)
        counts = Counter(pairs[m[0]] for m in source_pattern.finditer(source) if _whole_word(source, *m.span()))
        if not counts:
            continue
        pattern = _pattern(counts)
        parts = CONTROL.split(translated[unit.id])
        # A whole visible name must sit within one span. Never move/split markup.
        visible = "".join(_visible(s) if i % 2 else s for i, s in enumerate(parts))
        matches = Counter(m[0] for m in pattern.finditer(visible))
        offset = 0
        for i in range(0, len(parts), 2):
            part = parts[i]
            def replace(m):
                nonlocal changed
                a, b = offset + m.start(), offset + m.end()
                if (not _whole_word(visible, a, b)
                    or matches[m[0]] > counts[m[0]]
                    or (a and visible[a-1] in "“‘«(\"") or (b < len(visible) and visible[b] in "”’»)\"")):
                    return m[0]
                changed += 1
                return left + m[0] + right
            parts[i] = pattern.sub(replace, part)
            offset += len(part) + (len(_visible(parts[i+1])) if i+1 < len(parts) else 0)
        output[unit.id] = "".join(parts)
    return output, changed
