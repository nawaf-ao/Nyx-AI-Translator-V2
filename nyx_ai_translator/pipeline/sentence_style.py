"""Translate ordinary dialogue first. Styling is an optional annotation, never a word boundary."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass

from .wrap_groups import cjk_gaps, preferred_wrap, whole_span

TOKEN = re.compile(r"<(?:TAG|INLINE_TAG|ASS_BREAK)_\d+>")
SUFFIX = "NYX_STYLE_SPANS="
HINT = "__sentence_first_spans__"
VERSION = "sentence-layout-v6"


def _switch(value):
    html = re.fullmatch(r"<(/?)(i|b|u|s)>", value, re.I)
    if html:
        return html[2].lower(), not bool(html[1])
    simple = re.fullmatch(r"\{\\([ibus])([01])\}", value)
    if simple:
        return simple[1], simple[2] == "1"
    font = re.fullmatch(r"\{\\(fn|fs|[1-4]?c)([^\\{}]*)\}", value)
    if font and (
        not font[2]
        or (font[1] == "fn" and font[2].strip())
        or re.fullmatch(r"\d+(?:\.\d+)?|&H[0-9a-fA-F]+&?", font[2])
    ):
        return font[1], bool(font[2])
    return None


@dataclass
class Plan:
    plain: str
    spans: list  # (source phrase, original opening and closing tokens)
    breaks: list


_BASE_STYLE = re.compile(
    r"default|main|dialog(?:ue)?|internal|thoughts?|narration|normal|italics?|flashback(?:[ _-]+italics?)?", re.I
)
_NON_DIALOGUE = re.compile(
    r"sign|song|kara|lyric|title|typeset|credit|caption|screen|banner|logo|preview|opening|ending|"
    r"effect|drawing|graphic|label|text|(?:^|[\W_])(?:op|ed|fx|sfx|txt|ts)(?:$|[\W_\d])", re.I
)


def _simple_variant(unit, style):
    """Allow qualified dialogue styles only for a single ordinary break with a speaker."""
    speaker = unit.tags.get("__speaker__", "").strip()
    if not speaker or _NON_DIALOGUE.search(style) or _NON_DIALOGUE.search(speaker):
        return False
    tokens = TOKEN.findall(unit.text)
    if len(tokens) != 1 or unit.tags.get(tokens[0]) not in (r"\N", r"\n", "\n"):
        return False
    if re.search(r"[{}♪♫♬]", unit.text):
        return False
    # Separate project prefixes and modifiers, including XMLMainTop and Main - Italics.
    words = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", style)
    parts = re.findall(r"[^\W\d_]+", words.casefold())
    if any(p in {"op", "ed", "fx", "sfx", "txt", "ts"} for p in parts):
        return False
    return any(_BASE_STYLE.fullmatch(p) or p in {"alt", "overlap"} for p in parts)


def plan(unit):
    """Deliberately conservative: unknown styles, mixed overrides and multi-speaker lines stay protected."""
    if (
        not TOKEN.search(unit.text)
        or unit.tags.get("__leading__")
        or unit.tags.get("__effect__")
    ):
        return None
    style = unit.tags.get("__style__", "")
    if style and not _BASE_STYLE.fullmatch(style) and not _simple_variant(unit, style):
        return None
    if re.search(r"sign|karaoke|typeset", unit.tags.get("__speaker__", ""), re.I):
        return None
    if "<NYX_LITERAL_" in unit.text or SUFFIX in unit.text:
        return None
    parts = TOKEN.split(unit.text)
    if not parts[0].strip() and not parts[-1].strip():
        return None  # preserve whole-line formatting
    spans, breaks, active, plain = [], [], None, parts[0]
    for match, tail in zip(TOKEN.finditer(unit.text), parts[1:]):
        key = match[0]
        value = unit.tags.get(key, "")
        if value in (r"\N", r"\n", "\n"):
            if (
                active
                or not plain.strip()
                or not unit.text[match.end() :].strip()
                or re.match(r"\s*[-–—]", tail)
            ):
                return None
            breaks.append(key)
            # A hard break is not a word boundary in an unspaced CJK sentence.
            if not (re.search(r"[\u3040-\u30ff\u3400-\u9fff]$", plain) and re.match(r"[\u3040-\u30ff\u3400-\u9fff]", tail)):
                plain += " "
        else:
            switch = _switch(value)
            if not switch:
                return None
            kind, opening = switch
            if opening and not active:
                active = kind, key, len(plain)
            elif not opening and active and active[0] == kind:
                phrase = plain[active[2] :].strip()
                if not phrase:
                    return None
                spans.append((phrase, active[1], key))
                active = None
            else:
                return None
        plain += tail
    if active or not (spans or breaks) or not any(ch.isalnum() for ch in TOKEN.sub("", unit.text)):
        return None
    if not spans and breaks:
        if any(not part.strip() or part.lstrip().startswith(("-", "–", "—", "♪")) for part in parts):
            return None
        return Plan(" ".join(plain.split()), [], breaks)
    # Do not alter a fully styled line with only whitespace/punctuation outside.
    outside = unit.text
    for _, op, cl in spans:
        outside = re.sub(
            re.escape(op) + ".*?" + re.escape(cl), "", outside, count=1, flags=re.S
        )
    if not any(ch.isalnum() for ch in TOKEN.sub("", outside)):
        return None
    return Plan(" ".join(plain.split()), spans, breaks)


def plain_unit(unit, p, ask):
    u = copy.copy(unit)
    u.text = u.original_text = p.plain
    u.tags = {k: v for k, v in unit.tags.items() if k.startswith("__")}
    if ask and p.spans:
        u.tags[HINT] = [s[0] for s in p.spans]
    return u


def expose_leading_span(unit):
    # ASS normally pins prefix overrides. Only move a cosmetic opening
    # that actually closes inside the sentence, never a positioned prefix.
    prefix = unit.tags.get("__leading__", "")
    if prefix:
        candidate = copy.copy(unit)
        candidate.tags = dict(unit.tags)
        candidate.tags.pop("__leading__")
        candidate.text = prefix + unit.text
        if plan(candidate):
            unit.text, unit.tags = candidate.text, candidate.tags


def _dialogue_wrappers(unit, answer):
    """Only a complete cue gives us an unambiguous local placement for a moved pair."""
    if "<INLINE_TAG_" not in unit.text:
        return answer
    tokens = TOKEN.findall(unit.text)
    edges = [key for key in tokens if unit.tags.get(key) in ("<", ">", "#")]
    if not edges:
        return answer
    if TOKEN.findall(answer) != tokens:
        raise ValueError("lost or reordered placeholder in wrapped dialogue")
    source = unit.text.strip()
    if len(edges) == 2 and source.startswith(edges[0]) and source.endswith(edges[1]):
        left, right = edges
        if not (answer.strip().startswith(left) and answer.strip().endswith(right)):
            body = answer.replace(left, "").replace(right, "").strip()
            answer = left + body + right
    # Hashes can surround bracketed dialogue. Pair the two kinds independently.
    for kind in (("<", ">"), ("#",)):
        keys = [key for key in edges if unit.tags[key] in kind]
        for left, right in zip(keys[::2], keys[1::2]):
            body = answer.partition(left)[2].partition(right)[0]
            if not TOKEN.sub("", body).strip():
                raise ValueError("empty protected dialogue")
    return answer


def finish(units, plans, mapping, cfg, target_language, progress):
    """Consume annotations before normalizing physical breaks in provider dialogue."""
    from nyx_ai_translator.models import PartialTranslationError, ProviderValidationError
    from nyx_ai_translator.providers.protocol import InvalidReplyUnicode, require_text
    from .output_guards import cutoff_suspected
    from .readability import configured_line_width

    output = copy.copy(mapping)  # Preserve per-answer metadata through layout checks.
    errors = []
    for unit in units:
        uid = unit.id
        if uid not in output:
            continue
        try:
            answer = require_text(output[uid])
            plain, sep, hints = answer.partition(SUFFIX) if SUFFIX not in unit.text else (answer, "", "")
            if sep:
                if not plain.strip():
                    raise ProviderValidationError("empty translation before unexpected style metadata")
                if uid not in plans:
                    try:
                        spans = json.loads(hints)
                    except ValueError:
                        spans = None
                    if not isinstance(spans, list):
                        raise ProviderValidationError("ambiguous style metadata")
                plain = plain.rstrip()
            if "\n" in plain or "\r" in plain:
                lines = [line for line in re.split(r"\r\n?|\n", plain) if line.strip()]
                plain = (" " if "__ass_prefix__" in unit.tags else "\n").join(lines)
            if unit.text.strip() and not plain.strip():
                raise ProviderValidationError("empty translation")
            output[uid] = _dialogue_wrappers(unit, plain)
            if uid in plans and not cutoff_suspected(plans[uid].plain, plain):
                output[uid], omitted = restore(plans[uid], plain + sep + hints,
                                               line_width=configured_line_width(cfg, target_language))
                remember(cfg, uid, output[uid])
                if omitted and progress:
                    progress(f"Warning: cue {uid}: inline styling omitted ({omitted} span(s)); kept whole translation")
        except ValueError as exc:
            if isinstance(exc, InvalidReplyUnicode) and len(mapping) == 1:
                raise
            del output[uid]
            errors.append(f"cue {uid}: {exc}")
    if errors:
        if output:
            raise PartialTranslationError("; ".join(errors), output)
        raise ProviderValidationError("; ".join(errors))
    return output


def restore(p, answer, *, line_width=42):
    text, sep, meta = answer.partition(SUFFIX)
    text = text.strip()
    if not text or re.search(
        r"<(?:/?(?:TAG|INLINE_TAG|ASS_BREAK|NYX_LITERAL)_|/?[a-zA-Z][^>]*>)|\{\\|\\[Nnh]",
        text,
    ):
        raise ValueError("invalid whole-cue reply; expected plain dialogue")
    try:
        hints = json.loads(meta.strip()) if sep else []
    except ValueError:
        hints = []
    if not isinstance(hints, list) or len(hints) != len(p.spans):
        hints = []
    regions = []
    for hint, (_, op, cl) in zip(hints, p.spans):
        if (
            isinstance(hint, str)
            and hint.strip() == hint
            and hint
            and text.find(hint) >= 0
            and text.find(hint) == text.rfind(hint)
        ):
            start = text.index(hint)
            end = start + len(hint)

            if not whole_span(text, start, end):
                continue
            regions.append((start, end, op, cl))
    valid = [
        row
        for i, row in enumerate(regions)
        if not any(
            i != j and row[0] < other[1] and other[0] < row[1]
            for j, other in enumerate(regions)
        )
    ]
    # Split at spaces, without altering Arabic clitics or splitting graphemes.
    gaps = [
        m.start()
        for m in re.finditer(" ", text)
        if not any(a < m.start() < b for a, b, *_ in valid)
    ]
    if len(gaps) < len(p.breaks):
        valid = []  # line structure takes precedence over optional decoration
        gaps = [m.start() for m in re.finditer(" ", text)]
    # For unspaced CJK target text, insert breaks between ordinary CJK letters.
    if len(gaps) < len(p.breaks):
        gaps = sorted(set(gaps) | set(cjk_gaps(text)))
    gaps = [i for i in gaps if any(c.isalnum() for c in text[:i]) and
            any(c.isalnum() for c in text[i:]) and
            not text[i:].lstrip().startswith(tuple("،؛,.!?؟:;。！？、"))]
    breaks = p.breaks[:len(gaps)]
    ops = []
    available = gaps
    baseline = []
    for i in range(len(breaks)):
        n = len(breaks) - i
        choices = gaps[: len(gaps) - n + 1]
        at = min(
            choices,
            key=lambda pos: abs(pos - len(text) * (i + 1) / (len(breaks) + 1)),
        )
        gaps = gaps[gaps.index(at) + 1 :]
        baseline.append(at)
    for mark, at in zip(breaks, preferred_wrap(text, available, baseline, line_width, optional_breaks=True)):
        ops.append((at, 1, mark, 1 if text[at] == " " else 0))
    for a, b, op, cl in valid:
        ops.extend(((a, 2, op, 0), (b, 0, cl, 0)))
    for pos, _, marker, skip in sorted(ops, reverse=True):
        text = text[:pos] + marker + text[pos + skip :]
    return text, len(p.spans) - len(valid)


def validation_reference(doc, translations, ids):
    """Authorize only permutations/subsets of complete cosmetic pairs; never trust target markup."""
    if not ids:
        return doc
    result = copy.copy(doc)
    result.units = []
    for u in doc.units:
        ref = u
        if u.id in ids:
            p = plan(u)
            if p is None:
                result.units.append(u)
                continue
            seq = TOKEN.findall(translations.get(u.id, ""))
            pairs = {a: b for _, a, b in p.spans}
            target_breaks = [t for t in seq if t in p.breaks]
            order = [t for t in seq if t not in p.breaks]
            if (
                target_breaks == p.breaks[:len(target_breaks)]
                and len(set(seq)) == len(seq)
                and len(order) % 2 == 0
                and all(pairs.get(a) == b for a, b in zip(order[::2], order[1::2]))
            ):
                ref = copy.copy(u)
                # Only source-owned controls are permitted. Any injected target
                # markup still disagrees with this reference in the ordinary QA.
                ref.original_text = " x ".join(u.tags[k] for k in seq)
                ref.tags = {
                    k: v for k, v in u.tags.items() if k.startswith("__") or k in seq
                }
        result.units.append(ref)
    return result


def remember(cfg, uid, value):
    allowed = (cfg.get("_runtime") or {}).get("sentence_layouts")
    if allowed is not None:
        allowed.setdefault(uid, set()).add(tuple(TOKEN.findall(value)))
