"""Season term pass (Phase 24 Gate 6): collect recurring names/terms across episodes, approve once.

Local only, no AI and no request. Reads every subtitle given, keeps capitalised words/phrases that recur
in at least two episodes (or many times in one), and writes a glossary draft in the standard
``{"entries": [...]}`` format with ``status: "proposed"`` and an empty ``target_term``. Nothing is used
until the owner fills a rendering and sets ``status`` to ``"approved"``; then the file is loaded with
``--glossary`` or merged into the series with ``nyx-translator series --show NAME --import-glossary``.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from nyx_ai_translator.storage import publication

from .cast_draft import COMMON
from nyx_ai_translator.languages import LANGUAGE_ALIASES

SUBTITLE_SUFFIXES = {".srt", ".ass", ".ssa", ".vtt"}
TERM_RE = re.compile(r"(?<![\w'])([A-Z][\w'-]*[a-z][\w'-]*(?: (?:of |the |de )?[A-Z][\w'-]*[a-z][\w'-]*){0,2})(?![\w'])")


def _plain_lines(path: Path) -> list[str]:
    from nyx_ai_translator.subtitle_encoding import read_subtitle_text
    from nyx_ai_translator.subtitles import parse_subtitle_text
    doc = parse_subtitle_text(read_subtitle_text(path).text, path.suffix.lower())
    return [re.sub(r"<[^>]+>|\{[^}]*\}", " ", unit.text).replace("\\N", " ") for unit in doc.units]


def group_subtitle_files(files: list[Path]) -> dict[str, list[str]]:
    """One vote per episode, not per sidecar/format; avoid inflating occurrences with duplicate lines."""
    groups: dict[str, Counter[str]] = {}
    for path in dict.fromkeys(p.resolve() for p in files):
        stem = path.stem
        while "." in stem:
            base, _, tail = stem.rpartition(".")
            code = re.split(r"[-_]", tail.casefold(), maxsplit=1)[0]
            if not (code in LANGUAGE_ALIASES or len(code) == 2 and code.isalpha()
                    or tail.casefold() in {"forced", "sdh", "cc", "default", "dubtitles"}):
                break
            stem = base
        ep = re.search(r"(?i)\b(?:s\d{1,3}e\d{1,4}(?:e\d{1,4})*|\d{1,3}x\d{1,4})\b", stem)
        identity = (stem[:ep.end()] if ep else stem).strip().casefold()
        key = str(path.parent / identity)
        groups[key] = groups.get(key, Counter()) | Counter(_plain_lines(path))
    return {key: list(counts.elements()) for key, counts in groups.items()}


def collect(episodes: dict[str, list[str]], *, min_episodes: int = 2, min_single: int | None = 5,
            limit: int = 300) -> list[dict[str, Any]]:
    per_episode: dict[str, set[str]] = {}
    total: Counter[str] = Counter()
    for episode, lines in episodes.items():
        for line in lines:
            # a capitalised word that only starts a sentence is not evidence of a name or term
            for match in TERM_RE.finditer(line):
                term = match.group(1).strip("'-")
                first = term.split()[0]
                if first in COMMON or len(term) < 3:
                    continue
                starts_sentence = match.start() == 0 or bool(re.search(r"[.!?…:]\s*$|^\W*-?\s*$",
                                                                       line[:match.start()]))
                if starts_sentence and " " not in term:
                    continue
                total[term] += 1
                per_episode.setdefault(term, set()).add(episode)
    rows = []
    for term, count in total.most_common():
        seen_in = len(per_episode[term])
        if seen_in >= min_episodes or (min_single is not None and count >= min_single):
            rows.append({"source_term": term, "target_term": "", "status": "proposed",
                         "episodes": seen_in, "occurrences": count})
    return rows[:limit]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="nyx-translator season-terms",
                                     description="Collect recurring names/terms from a season for one approval "
                                                 "(local, no request). Fill target_term and set status to "
                                                 "\"approved\" for each row you want used.")
    parser.add_argument("inputs", nargs="+", type=Path, help="Subtitle files or folders (one folder level)")
    parser.add_argument("--out", required=True, type=Path, help="Glossary draft JSON to write")
    parser.add_argument("--min-episodes", type=int, default=2)
    args = parser.parse_args(argv)
    try:
        files: list[Path] = []
        for item in args.inputs:
            files += sorted(p for p in item.iterdir() if p.suffix.lower() in SUBTITLE_SUFFIXES) if item.is_dir() \
                else [item]
        if not files:
            raise ValueError("no subtitle files found")
        groups = group_subtitle_files(files)
        rows = collect(groups, min_episodes=args.min_episodes, min_single=None)
        draft = {"version": 1, "note": "Draft: nothing is used until target_term is filled and status is "
                                         "\"approved\".", "entries": rows}
        publication.publish((json.dumps(draft, ensure_ascii=False, indent=1) + "\n").encode(), [args.out])
        print(json.dumps({"episodes": len(groups), "terms": len(rows), "out": str(args.out)}, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
