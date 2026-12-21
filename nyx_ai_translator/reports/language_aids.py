"""Opt-in local review aids. Never translates, approves or rewrites a cue."""
from __future__ import annotations

import json
from itertools import islice
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path
from typing import Any

from nyx_ai_translator.reports.editing import PROTECTED

STEM_LANGUAGES = {"en": "english", "ar": "arabic", "de": "german", "fr": "french",
                  "es": "spanish", "it": "italian", "pt": "portuguese", "nl": "dutch",
                  "ru": "russian", "tr": "turkish", "sv": "swedish", "fi": "finnish"}
_WORKER = threading.BoundedSemaphore(1)


def word_spans(text: str) -> list[tuple[str, int, int]]:
    """Unicode letters/marks, keeping original offsets and excluding subtitle tags."""
    masked = PROTECTED.sub(lambda m: " " * len(m.group()), text)
    result = []
    start: int | None = None
    for i, char in enumerate(masked + " "):
        category = unicodedata.category(char)
        letter = category.startswith("L") or (start is not None and category.startswith("M"))
        apostrophe = char in "'’" and start is not None and i + 1 < len(masked) and masked[i+1].isalpha()
        if letter or apostrophe:
            if start is None:
                start = i
        elif start is not None:
            result.append((text[start:i], start, i))
            start = None
    return result


def approved_terms(data: Any) -> list[dict[str, str]]:
    if isinstance(data, dict):
        data = data.get("entries", [])
    if not isinstance(data, list) or len(data) > 5000:
        raise ValueError("glossary must contain at most 5000 entries")
    result = []
    for item in data:
        if not isinstance(item, dict) or item.get("status") != "approved" or "cue_scope" in item:
            continue
        source, target = item.get("source_term", ""), item.get("target_term", "")
        if not isinstance(source, str) or not isinstance(target, str) or max(len(source), len(target)) > 200:
            raise ValueError("glossary terms must be text of at most 200 characters")
        if source.strip():
            result.append({"source_term": source, "target_term": target})
    return result


def terminology_matches(text: str, language: str, terms: list[dict[str, str]]) -> list[dict[str, Any]]:
    language = language.lower().replace("_", "-").split("-")[0]
    if language not in STEM_LANGUAGES:
        raise ValueError("word-form suggestions are unavailable for this source language; exact glossary use is unchanged")
    try:
        import snowballstemmer  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValueError("install SubNyx GUI extras for local word-form suggestions") from exc
    # A fresh stemmer per invocation: Snowball instances are not thread safe.
    stemmer = snowballstemmer.stemmer(STEM_LANGUAGES[language])
    def normalize(word: str) -> str:
        return unicodedata.normalize("NFC", word).casefold()
    words = word_spans(text)
    forms = [stemmer.stemWord(normalize(word)) for word, _, _ in words]
    indexed: dict[tuple[str, ...], list[dict[str, str]]] = {}
    for term in terms:
        parts = word_spans(term["source_term"])
        if not parts or len(parts) > 8:
            continue
        if any(term["source_term"][parts[i][2]:parts[i+1][1]].strip() for i in range(len(parts)-1)):
            continue
        key = tuple(stemmer.stemWord(normalize(word)) for word, _, _ in parts)
        indexed.setdefault(key, []).append(term)
    matches = []
    for start in range(len(words)):
        for length in range(1, min(8, len(words)-start)+1):
            end = start + length
            if length > 1 and text[words[end-2][2]:words[end-1][1]].strip():
                break  # Never join across punctuation, markup or ASS breaks.
            for term in indexed.get(tuple(forms[start:end]), []):
                a, b = words[start][1], words[end-1][2]
                surface = text[a:b]
                matches.append({**term, "matched_text": surface, "start": a, "end": b,
                    "match_type": "exact" if surface == term["source_term"] else "possible-word-form",
                    "automatic_reuse": False})
                if len(matches) >= 200:
                    return matches
    return matches


def spelling_scan(payload: dict[str, Any]) -> dict[str, Any]:
    """Executed in a deadline-limited child; custom dictionaries are local data."""
    try:
        from spylls.hunspell import Dictionary  # type: ignore[import-untyped]
    except ImportError as exc:
        raise ValueError("install SubNyx GUI extras for local spelling checks") from exc
    language = str(payload.get("language", "")).lower().replace("_", "-")
    if not language or language == "auto":
        raise ValueError("select the subtitle language explicitly for spelling")
    dictionary_path = str(payload.get("dictionary_path", "")).strip()
    if dictionary_path:
        path = Path(dictionary_path)
        if path.suffix.lower() != ".aff" or not path.is_file() or not path.with_suffix(".dic").is_file():
            raise ValueError("select a local .aff file with its same-name .dic alongside it")
        if payload.get("confirm_dictionary_language") is not True:
            raise ValueError("confirm that the selected dictionary matches the subtitle language")
        if any(p.stat().st_size > 20 * 1024 * 1024 for p in (path, path.with_suffix('.dic'))):
            raise ValueError("dictionary files must each be at most 20 MB")
        dictionary = Dictionary.from_files(str(path.with_suffix("")))
        identity = path.name
    else:
        if language not in {"en", "en-us"}:
            raise ValueError("this language needs its own .aff/.dic dictionary; English is not used as a fallback")
        dictionary = Dictionary.from_files("en_US")
        identity = "en_US (bundled)"
    exclusions = {unicodedata.normalize('NFC', word).casefold() for word in payload.get("ignore_words", [])}
    checked: dict[str, bool] = {}
    findings = []
    suggestions: dict[str, list[str]] = {}
    skipped = 0
    for cue_id, text in payload["edits"].items():
        for word, start, end in word_spans(text):
            normalized = unicodedata.normalize("NFC", word)
            if normalized.casefold() in exclusions:
                continue
            if len(normalized) > 64:
                skipped += 1
                continue
            if normalized not in checked:
                checked[normalized] = dictionary.lookup(normalized)
            if not checked[normalized]:
                if normalized not in suggestions and len(suggestions) < 20:
                    suggestions[normalized] = list(islice(dictionary.suggest(normalized), 3))
                findings.append({"id": cue_id, "word": word, "start": start, "end": end,
                                 "suggestions": suggestions.get(normalized, [])})
                if len(findings) >= 200:
                    return {"findings": findings, "truncated": True, "dictionary": identity, "skipped_long_words": skipped}
    return {"findings": findings, "truncated": False, "dictionary": identity, "skipped_long_words": skipped}


def run_spelling(payload: dict[str, Any]) -> dict[str, Any]:
    edits = payload.get("edits")
    if not isinstance(edits, dict) or not 1 <= len(edits) <= 100 or not all(isinstance(k, str) and isinstance(v, str) and len(v) <= 8000 for k, v in edits.items()):
        raise ValueError("select 1–100 cues, each at most 8000 characters, for spelling")
    ignores = payload.get("ignore_words", [])
    if not isinstance(ignores, list) or len(ignores) > 5000 or not all(isinstance(w, str) and len(w) <= 200 for w in ignores):
        raise ValueError("spelling exclusions exceed limits")
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(encoded) > 512000:
        raise ValueError("spelling request exceeds the local size limit")
    if not _WORKER.acquire(blocking=False):
        raise ValueError("a local spelling check is already running; try again after it finishes")
    try:
        result = subprocess.run([sys.executable, "-m", "nyx_ai_translator.reports.language_aids"],
            input=encoded, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
        if result.returncode:
            raise ValueError("local dictionary could not be loaded; check the .aff/.dic pair")
        reply = json.loads(result.stdout)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply
    except subprocess.TimeoutExpired as exc:
        raise ValueError("local spelling check exceeded 20 seconds; select fewer cues or a smaller dictionary") from exc
    finally:
        _WORKER.release()


if __name__ == "__main__":
    try:
        answer = spelling_scan(json.loads(sys.stdin.buffer.read(512001)))
    except ValueError as error:
        answer = {"error": str(error)}
    except Exception:
        answer = {"error": "local dictionary is invalid or unsupported"}
    sys.stdout.buffer.write(json.dumps(answer, ensure_ascii=False).encode("utf-8"))
