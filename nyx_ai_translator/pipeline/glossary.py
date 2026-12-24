"""Optional glossary candidate extraction and approval store."""

from __future__ import annotations

import collections
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from nyx_ai_translator.languages import normalize_language
from nyx_ai_translator.models import TranslationUnit


_PROTECTED_MARKER_RE = re.compile(r"<(?:TAG|ASS_BREAK|INLINE_TAG)_\d+>|\{[^{}]*\}")
_NAME_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from",
    "he", "her", "hers", "him", "his", "i", "i'm", "i’ll", "i've", "if", "in",
    "is", "it", "its", "me", "my", "no", "not", "of", "on", "or", "our",
    "she", "so", "that", "the", "their", "them", "they", "this", "those", "to",
    "we", "what", "when", "where", "who", "why", "will", "with", "you", "your",
}


@dataclass(frozen=True)
class GlossaryCandidate:
    source_term: str
    occurrences: int
    kind: str
    status: str = "proposed"
    example_cue_ids: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def analyze_glossary_local(units: list[TranslationUnit], minimum_occurrences: int = 2) -> list[GlossaryCandidate]:
    counts: collections.Counter[tuple[str, str]] = collections.Counter()
    examples: dict[tuple[str, str], Any] = {}
    def observe(term, kind, cue_id):
        key = (term, kind)
        counts[key] += 1
        ids = examples.setdefault(key, [])
        if len(ids) < 3 and cue_id not in ids:
            ids.append(cue_id)
    for unit in units:
        # Subtitle parsers protect styling and control sequences before any
        # provider or analysis step. Those placeholders must never become
        # user-facing glossary proposals.
        text = _PROTECTED_MARKER_RE.sub(" ", unit.text)
        for term in re.findall(r"\b[^\W\d_][\w'’-]*\b", text):
            if term[0].isupper() and len(term) >= 2 and term.casefold() not in _NAME_STOPWORDS:
                observe(term, "name-or-place", unit.id)
        # Surface forms, not inferred identities. Do not tokenize whole Japanese
        # sentences as terms; contiguous Katakana is a useful bounded candidate.
        for term in re.findall(r"[ァ-ヺー]{2,28}(?![ァ-ヺー])|(?<![\u0621-\u064a])[\u0621-\u064a]{3,24}(?![\u0621-\u064a])", text):
            observe(term, "repeated-term", unit.id)
        for term in re.findall(r"\b[A-Za-z][A-Za-z'’-]{4,}\b", text.casefold()):
            if term not in {"about", "after", "before", "could", "there", "their", "would", "should"}:
                observe(term, "repeated-term", unit.id)
    qualified_names = {
        term.casefold() for (term, kind), count in counts.items()
        if kind == "name-or-place" and count >= minimum_occurrences
    }
    return [
        GlossaryCandidate(term, count, kind, example_cue_ids=tuple(examples[term, kind]))
        for (term, kind), count in sorted(counts.items())
        if count >= minimum_occurrences
        and not (kind == "repeated-term" and term.casefold() in qualified_names)
    ]


def glossary_analysis_prompt(units: list[TranslationUnit], target_language: str) -> str:
    from nyx_ai_translator.languages import prompt_language
    lines = "\n".join(_PROTECTED_MARKER_RE.sub(" ", unit.text).strip() for unit in units)
    return (
        f"Identify only character names, places, organizations, and recurring domain terms that need consistent translation into {prompt_language(target_language)}. "
        "Return JSON array with source_term, suggested_target, kind, and reason. Do not translate the subtitle.\n\n" + lines
    )


def analyze_glossary_ai(units: list[TranslationUnit], target_language: str, analyzer: Callable[[str], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Run optional paid analysis only through an explicitly supplied provider callback."""
    return analyzer(glossary_analysis_prompt(units, target_language))


def visible_term_text(text: str) -> str:
    text = re.sub(r"<ASS_BREAK_\d+>|\\[Nn]", " ", text)
    return re.sub(r"<(?:TAG|INLINE_TAG)_\d+>|<NYX_LITERAL_[a-f0-9]+_\d+>", "", text)


def term_pattern(term: str, *, exact: bool = False) -> re.Pattern[str]:
    def edge(char):
        return (char.isalnum() or char == "_") and not re.match(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", char)

    left = r"(?<!\w)" if edge(term[0]) else ""
    right = r"(?!\w)" if edge(term[-1]) else ""
    body = re.escape(term) if exact else r"\s+".join(re.escape(part) for part in term.split())
    return re.compile(left + body + right, 0 if exact else re.IGNORECASE)


def term_matches(term: str, visible: str) -> bool:
    """Capitalized names follow the cast rule. Lowercase terms may start a sentence."""
    if not visible or not term.strip():
        return False
    pattern = term_pattern(term)
    if term[0].isupper():
        return any(m[0][0].isupper() for m in pattern.finditer(visible))
    return bool(pattern.search(visible))


def approved_forms(row):
    aliases = row.get("approved_aliases", [])
    if (not isinstance(aliases, list) or len(aliases) > 16
            or any(not isinstance(a, str) or not 0 < len(a.strip()) <= 160 for a in aliases)):
        raise ValueError("Use at most 16 approved aliases per term.")
    return dict.fromkeys([row["source_term"].strip(), *(a.strip() for a in aliases)])


def read_glossary(path):
    """A flat legacy map or structured rows. Keep the distinction for name formatting."""
    if not path:
        return {}
    source = Path(path)
    if not source.is_file():
        raise ValueError(f"Glossary file not found: {source}")
    if source.stat().st_size > 1_000_000:
        raise ValueError("Glossary file exceeds the 1 MB safety limit")
    data = json.loads(source.read_text(encoding="utf-8-sig"))
    entries = data.get("entries") if isinstance(data, dict) else data
    if isinstance(entries, list):
        return entries
    if not isinstance(data, dict) or not all(
        isinstance(key, str) and key.strip() and isinstance(value, str) and value.strip()
        for key, value in data.items()
    ):
        raise ValueError("Glossary must be a JSON object mapping non-empty source terms to target terms")
    return {key.strip(): value.strip() for key, value in data.items()}


def validate_scope(e):
    scope = e["cue_scope"]
    term = e.get("source_term")
    equiv = e.get("target_term")
    if not (
        isinstance(scope, dict)
        and isinstance(term, str)
        and 0 < len(term.strip()) <= 160
        and isinstance(equiv, str)
        and 0 < len(equiv.strip()) <= 300
        and isinstance(scope.get("source_sha256"), str)
        and re.fullmatch("[0-9a-f]{64}", scope["source_sha256"])
        and isinstance(scope.get("target_language"), str)
        and scope["target_language"].strip()
        and type(scope.get("first")) is int
        and type(scope.get("last")) is int
        and 1 <= scope["first"] <= scope["last"]
    ):
        raise ValueError(
            "Invalid cue_scope: require source_sha256, target_language and inclusive first/last cue numbers"
        )
    if e.get("target_language") and normalize_language(str(e["target_language"])) != normalize_language(scope["target_language"]):
        raise ValueError("Conflicting target languages in cue_scope and glossary entry")
    return scope


def _job_labels(code):
    # Only relax the job's region. Keep script distinctions such as ar-Latn.
    code = normalize_language(code)
    return code, re.sub(r"-(?:[A-Z]{2}|[0-9]{3})$", "", code)


def pair_rank(row) -> tuple[int, int]:
    """Prefer regional approvals over equally scoped base-language approvals."""
    target = row.get("cue_scope", row).get("target_language")
    source = normalize_language(str(row.get("source_language") or ""))
    return (1 + int("-" in normalize_language(str(target))) if target else 0,
            1 + int("-" in source) if source != "auto" else 0)


def select_glossary(data, source, target, diagnostics=None):
    if isinstance(data, dict):
        return data
    sources, targets = _job_labels(source), _job_labels(target)
    selected = []
    for row in data:
        if not isinstance(row, dict) or row.get("status") != "approved":
            continue
        src = normalize_language(str(row.get("source_language") or ""))
        dst = row.get("target_language")
        if "cue_scope" in row:
            scope = validate_scope(row)
            dst = scope["target_language"]
        if ((source and src != "auto" and src not in sources)
                or (target and dst and normalize_language(str(dst)) not in targets)):
            if diagnostics is not None:
                diagnostics["glossary_pair_skipped"] = diagnostics.get("glossary_pair_skipped", 0) + 1
            continue
        selected.append(row)
    return selected


def global_terms(selected):
    if isinstance(selected, dict):
        return selected
    result = {}
    ranks = {}
    conflicts = set()
    for row in selected:
        if "cue_scope" in row:
            continue
        src, dst = row.get("source_term"), row.get("target_term") or row.get("suggested_target")
        if not isinstance(src, str) or not src.strip() or not isinstance(dst, str) or not dst.strip():
            continue
        rank = (*pair_rank(row), row.get("scope") == "project")
        for form in approved_forms(row):
            if form in ranks and rank == ranks[form] and result[form] != dst.strip():
                conflicts.add(form)
            if form not in ranks or rank > ranks[form]:
                conflicts.discard(form)
                result[form] = dst.strip()
                ranks[form] = rank
    if conflicts:
        from nyx_ai_translator.security import redact_text
        name = redact_text(min(conflicts))[:100]
        raise ValueError(f"Conflicting approved terms or aliases for {name!r} in this language pair. Check the glossary.")
    return result


def skipped_notice(count):
    noun = "entry" if count == 1 else "entries"
    return f"Skipped {count} approved {noun} for a different language pair. Check the glossary languages."


def job_candidates(candidates, context, source, target):
    """Label new local artifacts without changing checkpoint proposal metadata."""
    # A repeated source with no rendering is separate from a proposed spelling.
    known = {(row.get("source_term"), row.get("suggested_target")) for row in candidates}
    if context:
        for proposal in context.proposed_terms:
            key = (proposal["source_term"], proposal.get("suggested_target"))
            if key not in known:
                candidates.append(dict(proposal))
                known.add(key)
    for row in candidates:
        row["target_language"] = normalize_language(target)
        if source and source != "auto":
            row["source_language"] = normalize_language(source)
