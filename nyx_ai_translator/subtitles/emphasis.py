"""Prepare the local subtitle shell and provider placeholders for one target."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from html import unescape
import re
import unicodedata

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import SubtitleDocument, TranslationUnit
from nyx_ai_translator.pipeline.readability import RTL_LANGUAGES
from nyx_ai_translator.pipeline.sentence_style import _NON_DIALOGUE
from nyx_ai_translator.pipeline.style_profile import presentation_kind
from .ass import (
    ASS_CONTROL_RE, ASS_TAG_RE, INLINE_TAG_RE, markup_view, protect_ass_tags,
    protect_inline_tags_and_linebreaks, strip_bidi_presentation_controls,
)
from .integrity import payload
from .srt import parse_srt_timestamp

# Explicit scripts take precedence over the default writing system of a language.
_SHAPING_SCRIPTS = set(
    "Arab Aran Hebr Syrc Thaa Nkoo Adlm Rohg Mand Samr Mend Yezi "
    "Deva Beng Guru Gujr Orya Taml Telu Knda Mlym Sinh Thai Laoo Khmr Mymr Tibt".split()
)
_SHAPING_LANGUAGES = RTL_LANGUAGES | set(
    "urd arq arz pes prs pus ps sd snd ug uig dv div yi yid syr ckb ks nqo "
    "hi bn as pa gu or ta te kn ml si th lo km my bo ne mr sa "
    "ben asm pan guj ori tam tel kan mal sin lao khm mya bod nep mar san".split()
)


def _shaping_target(target: str) -> bool:
    language, *subtags = normalize_language(target).split("-")
    if subtags and len(subtags[0]) == 4 and subtags[0].isalpha():
        return subtags[0] in _SHAPING_SCRIPTS
    return normalize_language(language) in _SHAPING_LANGUAGES


def _unsafe(text: str, at: int) -> bool:
    if not 0 < at < len(text):
        return False
    left, right = text[at - 1], text[at]
    if left in "\u200c\u200d" or right in "\u200c\u200d":
        return True
    if unicodedata.category(right).startswith("M") or "\U0001f3fb" <= right <= "\U0001f3ff":
        return True
    if "\U0001f1e6" <= left <= "\U0001f1ff" and "\U0001f1e6" <= right <= "\U0001f1ff":
        return True
    return (left.isalnum() or left == "_" or unicodedata.category(left).startswith("M")) and (
        right.isalnum() or right == "_"
    )


_MARKUP = re.compile(f"({ASS_TAG_RE.pattern}|{INLINE_TAG_RE.pattern})")
_EMPHASIS = re.compile(r"(?:[ius]\s*-?[01]|b\s*(?:-?[01]|[1-9]\d\d))", re.I)
# Only static, separable commands. In particular never edit inside transforms,
# drawings, clips, karaoke, fades, motion or unrecognized override syntax.
_NUMBER = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
_STATIC = re.compile(
    rf"pos\(\s*{_NUMBER}\s*,\s*{_NUMBER}\s*\)|an[1-9]|a\d+|q[0-3]|"
    r"(?:fn|r).*|(?:[1-4]?c|[1-4]a|alpha)(?:&H[0-9A-F]+&?)?|"
    rf"(?:fs(?:c[xy]|p)?|fe|[xy]?(?:bord|shad)|fr[xyz]?|fa[xy])(?:{_NUMBER})?", re.I
)
_HTML = re.compile(r"<(/?)([ibus]|strike|font|v|lang|ruby|rt|c)([. \t][^<>]*)?>", re.I)


def _clean(text: str, remove_all: bool, fmt: str) -> str:
    """Pair HTML spans and trace ASS switches independently, including leading ones."""
    view = text if fmt == "vtt" else markup_view(text)
    parts = _MARKUP.split(view)
    visible = [unescape(strip_bidi_presentation_controls(s)) for s in parts[::2]]
    if fmt == "ass":
        visible = [ASS_CONTROL_RE.sub(" ", s) for s in visible]
    plain = "".join(visible)
    if not plain.strip() or any(re.search(r"[{}]|</?[a-z]", s, re.I) for s in parts[::2]):
        return text
    if view != text:
        # The scan ignores literal brackets, but edits always use original bytes.
        offset = 0
        for index, part in enumerate(parts):
            parts[index] = text[offset:offset + len(part)]
            offset += len(part)

    stack: list[tuple[str, int]] = []
    active: dict[str, list[tuple[int, int]]] = {}
    spans: list[list[tuple[int, int]]] = []
    blocks: dict[int, list[str]] = {}
    risky: set[int] = set()
    at = 0
    for i in range(1, len(parts), 2):
        at += len(visible[i // 2])
        if remove_all or _unsafe(plain, at):
            risky.add(i)
        token = parts[i]
        if token.startswith("<"):
            tag = _HTML.fullmatch(token)
            if not tag:
                return text
            closing, name, attrs = tag[1], tag[2].lower(), tag[3]
            emphasis = name in {"b", "i", "u", "s", "strike"}
            if attrs and attrs.strip() and (closing or emphasis or (name == "c" and _NON_DIALOGUE.search(attrs))):
                return text
            if not closing:
                stack.append((name, i))
            else:
                if not stack or stack[-1][0] != name:
                    return text
                _, start = stack.pop()
                if emphasis and (i in risky or start in risky):
                    parts[i] = parts[start] = ""
            continue

        if not token.startswith("{\\") or "\n" in token:
            return text
        commands = blocks[i] = token[2:-1].split("\\")
        for j, raw in enumerate(commands):
            command = raw.strip()
            if _EMPHASIS.fullmatch(command):
                kind = command[0].lower()
                if kind not in active:
                    active[kind] = []
                    spans.append(active[kind])
                active[kind].append((i, j))
                if command[1:].strip() == "0":
                    del active[kind]
            elif not _STATIC.fullmatch(command):
                return text
            elif command.lower().startswith("r"):
                active.clear()

    if any(name != "v" for name, _ in stack):  # WebVTT allows an implicit voice close.
        return text
    for switches in spans:
        if any(k in risky for k, _ in switches):
            for k, index in switches:
                blocks[k][index] = ""
    for i, commands in blocks.items():
        remaining = "".join("\\" + c for c in commands if c)
        parts[i] = "{" + remaining + "}" if remaining else ""
    return "".join(parts)


def _dialogue(unit: TranslationUnit) -> bool:
    # A position alone is not evidence of a sign for this policy. Keep the
    # classifier's other guards, including notes, lyrics and all-caps signs.
    return not (
        unit.tags.get("__effect__") or unit.tags.get("__verbatim__")
        or _NON_DIALOGUE.search(unit.tags.get("__style__", ""))
        or _NON_DIALOGUE.search(unit.tags.get("__speaker__", ""))
        or re.search("[♪♫♬]", unit.original_text)
        or presentation_kind(replace(unit, original_text="")) != "dialogue"
    )


def prepare_document(doc: SubtitleDocument, target: str, mode: str) -> SubtitleDocument:
    """Apply the policy before source preparation. Keep legacy handling downstream."""
    if mode not in {"remove", "automatic"}:
        return doc
    result = deepcopy(doc)
    remove_all = mode == "remove" or _shaping_target(target)
    for unit in result.units:
        if not ("<" in unit.original_text or "{\\" in unit.original_text) or not _dialogue(unit):
            continue
        source = payload(result, unit)
        cleaned = _clean(source, remove_all, result.format)
        if cleaned == source:
            continue
        if unit.line_index is not None:
            protected, tags = protect_ass_tags(cleaned)
            if not protected.strip():
                continue
            result.original_lines[unit.line_index] = (
                unit.tags["__ass_prefix__"] + cleaned + unit.tags.get("__ass_suffix__", "")
            )
        elif unit.cue_index is not None:
            cue = result.cues[unit.cue_index]
            start, end = cue["payload_start"], cue["payload_end"]
            lines = cleaned.split("\n")
            # Never turn a payload into an empty line, timestamp or next cue ID.
            if any(not line.strip() or parse_srt_timestamp(line) for line in lines):
                continue
            if (result.format == "srt" and lines[-1].strip().isdigit()
                    and end < len(result.original_lines) and parse_srt_timestamp(result.original_lines[end])):
                continue
            cleaned = cleaned.strip()
            protected, tags = protect_inline_tags_and_linebreaks(cleaned, srt=result.format == "srt")
            result.original_lines[start:end] = lines
        else:
            continue
        tags.update({k: v for k, v in unit.tags.items() if k.startswith("__") and k != "__leading__"})
        unit.original_text, unit.text, unit.tags = cleaned, protected, tags
    return result
