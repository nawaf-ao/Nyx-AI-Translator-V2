"""No-key online translation backends.

The free Google endpoint is undocumented and can change without notice.  Keeping
the small HTTP clients here avoids a third-party package with an unresolved
supply-chain advisory and gives Nyx control over validation and error messages.
"""

from __future__ import annotations

import html
import re
from functools import partial
from typing import Any, Callable
from urllib.parse import urlencode

from nyx_ai_translator.pipeline import control
from nyx_ai_translator.pipeline.edge_breaks import occupied_lines
from nyx_ai_translator.models import ProviderError, ProviderUsage, TranslationUnit
from nyx_ai_translator.providers.fallback import OPTIONAL_REVIEW_TERMINAL
from nyx_ai_translator.providers.http import counted, json_get
from nyx_ai_translator.providers.routing import provider_language_decision


GOOGLE_FREE_ENDPOINT = "https://translate.googleapis.com/translate_a/single"
MYMEMORY_ENDPOINT = "https://api.mymemory.translated.net/get"

# MyMemory accepts generic ISO codes, but locale forms are more reliable for the
# languages that deep-translator historically converted for us.
MYMEMORY_LANGUAGE_CODES = {
    "ar": "ar-SA",
    "de": "de-DE",
    "en": "en-GB",
    "es": "es-ES",
    "fr": "fr-FR",
    "it": "it-IT",
    "pt": "pt-PT",
    "ru": "ru-RU",
    "tr": "tr-TR",
    "zh": "zh-CN",
}


def mymemory_language(language: str) -> str:
    """Return a MyMemory-friendly code while preserving explicit locales."""
    lowered = language.lower()
    if "-" in language:
        return language
    return MYMEMORY_LANGUAGE_CODES.get(lowered, lowered)


# Compatibility name for configurations/tests created before the Nyx-owned
# clients.  The optional class argument is deliberately ignored.
def deep_translator_language(translator_class: Any, language: str) -> str:
    return mymemory_language(language)


class GoogleFreeTranslator:
    """Minimal client for Google's keyless web translation endpoint."""

    def __init__(self, source: str, target: str) -> None:
        self.get = json_get
        self.source = source
        self.target = target

    def translate(self, text: str) -> str:
        query = urlencode(
            {
                "client": "gtx",
                "sl": self.source,
                "tl": self.target,
                "dt": "t",
                "q": text,
            }
        )
        response = self.get(f"{GOOGLE_FREE_ENDPOINT}?{query}")
        if not isinstance(response, list) or not response or not isinstance(response[0], list):
            raise ProviderError("malformed-response", "Google free provider returned an unexpected response")
        segments: list[str] = []
        for item in response[0]:
            if isinstance(item, list) and item and isinstance(item[0], str):
                segments.append(item[0])
        translated = "".join(segments).strip()
        if not translated:
            raise ProviderError("malformed-response", "Google free provider returned no translated text")
        return html.unescape(translated)


class MyMemoryFreeTranslator:
    """Minimal client for MyMemory's public, no-key translation API."""

    def __init__(self, source: str, target: str) -> None:
        if source == "auto":
            raise RuntimeError("MyMemory requires an explicit source language")
        self.get = json_get
        self.source = mymemory_language(source)
        self.target = mymemory_language(target)

    def translate(self, text: str) -> str:
        query = urlencode({"q": text, "langpair": f"{self.source}|{self.target}"})
        response = self.get(f"{MYMEMORY_ENDPOINT}?{query}")
        if not isinstance(response, dict):
            raise RuntimeError("MyMemory returned an unexpected response")
        status = response.get("responseStatus")
        if status not in {None, 200, "200"}:
            if status in (429, "429"):
                raise ProviderError("rate-limit", "MyMemory rate limit", status=429)
            detail = str(response.get("responseDetails", "")).casefold()
            if "quota" in detail or "used all available" in detail:
                raise ProviderError("quota", "MyMemory has exhausted its available quota. Try again later.")
            raise RuntimeError("MyMemory request rejected. Check language support and available quota.")
        data = response.get("responseData")
        translated = data.get("translatedText") if isinstance(data, dict) else None
        if not isinstance(translated, str) or not translated.strip():
            raise RuntimeError("MyMemory returned no translated text")
        return html.unescape(translated.strip())


MARKER_PATTERN = r"<(?:ASS_BREAK|TAG|INLINE_TAG)_\d+>"


def _markers_preserved(source: str, translated: str) -> bool:
    markers = re.findall(MARKER_PATTERN, source)
    if "<ASS_BREAK_" in source:
        # Let the existing segment repair handle duplicates, swaps and newly
        # empty lines. Source-authored empty lines must stay where they are.
        return (markers == re.findall(MARKER_PATTERN, translated)
                and occupied_lines(source) == occupied_lines(translated))
    return all(translated.count(marker) >= markers.count(marker) for marker in set(markers))


def single_break(text: str) -> tuple[str, str] | None:
    """A single interior ASS break requires a second translation to locate its boundary."""
    if "<ASS_BREAK_" in text and "<NYX_LITERAL_" not in text:
        parts = re.split(f"({MARKER_PATTERN})", text)
        if len(parts) == 3 and parts[1].startswith("<ASS_BREAK_") and occupied_lines(text) == [1, 2]:
            return parts[1], parts[2]
    return None


def _place_break(full: str, marker: str, right: str) -> str:
    probe = right.strip(" \t")
    left, found, tail = full.partition(marker)
    if not occupied_lines(probe) or (found and tail.strip(" \t") == probe):
        return full
    if re.findall(MARKER_PATTERN, full) not in ([], [marker]) or "<NYX_LITERAL_" in full:
        return full

    # Keep a word separator at the old break. Only a unique, complete
    # suffix at an ordinary space can identify a different safe boundary.
    gap = " " if left and tail and not (left[-1].isspace() or tail[0].isspace()) else ""
    joined = left + gap + tail
    visible = joined.rstrip(" \t")
    boundary = len(visible) - len(probe)
    if (boundary <= 0 or not visible.endswith(probe) or visible.find(probe) != boundary
            or visible[boundary - 1] not in " \t" or not occupied_lines(visible[:boundary])):
        return full
    return joined[:boundary].rstrip(" \t") + marker + joined[boundary:]


def _repaired_fragment(source: str, translated: str) -> str:
    """Restore the original separators that providers can trim from isolated words."""
    leading = source[: len(source) - len(source.lstrip())]
    trailing = source[len(source.rstrip()):]
    return leading + translated.strip() + trailing


def translate_batch_with_protected_markers(
    translate: Callable[[list[str]], list[str]], texts: list[str], *, locate_breaks: bool = False,
) -> list[str]:
    """Translate a batch, repairing only entries whose presentation markers were lost."""
    # Probe boundaries first. A failed probe must never discard a paid full group.
    breaks = [(i, match) for i, text in enumerate(texts) if (match := single_break(text))] if locate_breaks else []
    rights = translate([right for _, (_, right) in breaks]) if breaks else []
    translated = translate(texts)
    if len(translated) != len(texts):
        raise ProviderError("malformed-response", "provider returned a different number of translations than requested")
    for (i, (marker, _)), right in zip(breaks, rights, strict=True):
        translated[i] = _place_break(translated[i], marker, right)
    repairs: list[tuple[int, list[str], list[int]]] = []
    visible_segments: list[str] = []
    for index, (source, output) in enumerate(zip(texts, translated)):
        if _markers_preserved(source, output):
            continue
        parts = re.split(f"({MARKER_PATTERN})", source)
        positions: list[int] = []
        for part_index, part in enumerate(parts):
            if part.strip() and not re.fullmatch(MARKER_PATTERN, part):
                positions.append(part_index)
                visible_segments.append(part)
        repairs.append((index, parts, positions))
    if not repairs:
        return translated
    repaired_segments = translate(visible_segments) if visible_segments else []
    if len(repaired_segments) != len(visible_segments):
        raise ProviderError("malformed-response", "provider returned a different number of marker-repair translations than requested")
    cursor = 0
    for output_index, parts, positions in repairs:
        for part_index in positions:
            parts[part_index] = _repaired_fragment(parts[part_index], repaired_segments[cursor])
            cursor += 1
        translated[output_index] = "".join(parts)
    return translated


def translate_with_protected_markers(translate: Callable[[str], str], text: str) -> str:
    """Call a translator while preserving every subtitle presentation token."""
    marker_pattern = MARKER_PATTERN
    parts = re.split(f"({marker_pattern})", text)
    if len(parts) == 1:
        return translate(text)
    full = translate(text)
    if match := single_break(text):
        full = _place_break(full, match[0], translate(match[1]))
    if _markers_preserved(text, full):
        return full
    translated_parts: list[str] = []
    for part in parts:
        if re.fullmatch(marker_pattern, part):
            translated_parts.append(part)
        elif part.strip():
            translated_parts.append(_repaired_fragment(part, translate(part)))
        else:
            translated_parts.append(part)
    return "".join(translated_parts)


def translate_preserving_ass_breaks(translator: Any, text: str) -> str:
    """Compatibility wrapper for the historical translator-object helper."""
    return translate_with_protected_markers(translator.translate, text)


def _translate(client, text, backend, usage, *, quick_fallback=False):
    client.get = partial(json_get, max_retries=2, on_retry=usage.record_retry if usage else None,
                         quick_fallback=quick_fallback)
    return translate_with_protected_markers(
        lambda part: counted(usage, backend, None, client.translate, part), text)


def translate_free(
    units: list[TranslationUnit],
    source_language: str,
    target_language: str,
    *,
    normalize_language: Callable[[str], str],
    leftover_score: Callable[[str, str, str], int],
    refine_translation: Callable[[str, str, str], str],
    progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
    optional_review: bool = False,
) -> dict[str, str]:
    decision = provider_language_decision("free", source_language, target_language)
    src, dst = decision.source_code or "auto", decision.target_code
    out: dict[str, str] = {}
    throttled = False
    total = len(units)
    google = GoogleFreeTranslator(source="auto" if src == "auto" else src, target=dst)
    fallback_src = None if src == "auto" else src
    memory: MyMemoryFreeTranslator | None = None
    for index, unit in enumerate(units, 1):
        if not unit.text.strip():
            out[unit.id] = unit.text
            if progress:
                progress(f"free provider: skipped blank line {index}/{total}")
            continue
        translated = None
        if not throttled:
            try:
                translated = _translate(google, unit.text, "free:google", usage, quick_fallback=fallback_src is not None)
            except control.JobStopped:
                raise
            except Exception as exc:
                if optional_review and isinstance(exc, ProviderError) and exc.category in OPTIONAL_REVIEW_TERMINAL:
                    raise
                if fallback_src is None:
                    if isinstance(exc, ProviderError):
                        raise
                    raise ProviderError(
                        "malformed-response",
                        "Google free provider returned an unexpected response. "
                        "Select a source language to allow MyMemory. SubNyx will not silently assume English.",
                    ) from None
                throttled = isinstance(exc, ProviderError) and (exc.retryable or exc.category == "rate-limit")
        if fallback_src is not None and (not translated or leftover_score(unit.text, translated, dst)):
            try:
                if memory is None:
                    memory = MyMemoryFreeTranslator(source=fallback_src, target=dst)
                alternative = _translate(memory, unit.text, "free:mymemory", usage)
                if not translated or leftover_score(unit.text, alternative, dst) < leftover_score(unit.text, translated, dst):
                    if translated and progress:
                        progress(f"free provider: quality fallback used for line {index}/{total}")
                    translated = alternative
            except control.JobStopped:
                raise
            except Exception as exc:
                if not translated or (optional_review and isinstance(exc, ProviderError)
                                      and exc.category in OPTIONAL_REVIEW_TERMINAL):
                    raise
        if not translated:
            raise RuntimeError("Free provider returned no translation.")
        out[unit.id] = refine_translation(unit.text, translated, dst)
        if progress:
            progress(f"free provider: translated line {index}/{total}")
    return out


def translate_deep_translator_backend(
    units: list[TranslationUnit],
    source_language: str,
    target_language: str,
    backend: str,
    *,
    normalize_language: Callable[[str], str],
    progress: Callable[[str], None] | None = None,
    usage: ProviderUsage | None = None,
) -> dict[str, str]:
    """Translate with an explicit free backend (legacy function name)."""
    decision = provider_language_decision(backend, source_language, target_language)
    source = decision.source_code or "auto"
    target = decision.target_code
    translator: GoogleFreeTranslator | MyMemoryFreeTranslator
    if backend == "google_free":
        translator = GoogleFreeTranslator(source=source, target=target)
    elif backend == "mymemory":
        translator = MyMemoryFreeTranslator(source=source, target=target)
    else:
        raise ValueError(f"Unsupported free backend: {backend}")
    out: dict[str, str] = {}
    total = len(units)
    for index, unit in enumerate(units, 1):
        if not unit.text.strip():
            out[unit.id] = unit.text
        else:
            out[unit.id] = _translate(translator, unit.text, backend, usage)
        if progress:
            progress(f"{backend}: translated line {index}/{total}")
    return out
